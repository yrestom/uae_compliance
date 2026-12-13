from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from uae_compliance.tests import (
	configure_vat_settings,
	enable_einvoicing,
	get_uae_test_company,
	make_item,
	make_purchase_invoice,
)
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import (
	INVOICE,
	LOG,
	_source_issues,
	check_readiness,
	make_purchase_receipt,
	purchase_status,
)
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import (
	make_purchase_invoice as create_invoice,
)
from uae_compliance.uae_compliance.einvoice import inbound, reconciliation
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import MicrovistaASP
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import read_purchase
from uae_compliance.uae_compliance.tests.test_inbound_purchase import make_source

IGNORE_TEST_RECORD_DEPENDENCIES = [
	"Company",
	"Currency",
	"Item",
	"Purchase Invoice",
	"Purchase Order",
	"Purchase Receipt",
	"Supplier",
	"UAE E-Invoice Log",
	"UOM",
	"Warehouse",
]
DATE = "2026-10-05"
TIN = "1555555555"


def purchase_detail(reference="ref-42"):
	return {
		"Invoice": {
			"InvoiceMasterId": reference,
			"InvoiceNumber": "INV-42",
			"InvoiceTypeCode": "Tax invoice",
			"UUID": "uuid-42",
			"InvoiceIssueDate": DATE + "T00:00:00",
			"InvoiceCurrencyCode": "UAE Dirham",
		},
		"Seller": {"Name": "Example Seller", "ElectronicAddress": TIN, "TIN": None},
		"Buyer": {"ElectronicAddress": "1234567890", "TIN": None},
		"InvoiceDetail": {
			"InvoiceTotalAmountWithoutTax": 900,
			"InvoiceTotalTaxAmount": 45,
			"InvoiceTotalAmountWithTax": 945,
			"PaidAmount": 0,
			"AmountDueForPayment": 945,
		},
		"Additional": {"PurchaseOrderReference": "PO-3"},
		"Items": [
			{
				"InvoiceLineIdentifier": "10",
				"ItemName": "Office chair " * 15,
				"ItemSellerIdentifier": "CH-450",
				"ItemBuyerIdentifier": "",
				"InvoicedQuantity": 2,
				"InvoicedQuantityUnitOfMeasureCode": "H87",
				"ItemNetPrice": 450,
				"ItemPriceBaseQuantity": 1,
				"ItemPriceBaseQuantityUnitOfMeasureCode": "H87",
				"InvoiceLineNetAmount": 900,
				"InvoicedItemTaxCategoryCode": "Standard rate",
				"InvoicedItemTaxRate": 5,
				"VatLineAmount": 45,
				"InvoiceLinePurchaseOrderReference": "PO-3",
				"ReferencedPurchaseOrderLineReference": "1",
			}
		],
	}


class TestSourceVAT(UnitTestCase):
	def test_required_vat_fields_by_category(self):
		for category, amount, needs_review in (
			("O", 0, False),
			("Services outside scope of tax / Not subject to tax", 0, False),
			("O", None, True),
			("E", None, False),
			("Exempt from tax", None, False),
			("S", 45, True),
		):
			with self.subTest(category=category, amount=amount):
				detail = purchase_detail()
				detail["Items"][0].update(
					InvoicedItemTaxCategoryCode=category, InvoicedItemTaxRate=None, VatLineAmount=amount
				)
				document = read_purchase({"invoiceMasterId": "ref-42"}, detail)
				issues = list(_source_issues(document.model, document.preparation))
				self.assertEqual(bool(issues), needs_review)


class TestInboundUnits(IntegrationTestCase):
	def test_group_price_basis_reaches_both_purchase_drafts(self):
		frappe.db.savepoint("group_price")
		self.addCleanup(frappe.db.rollback, save_point="group_price")

		def group_price(order, document):
			frappe.db.set_value("UOM", order.items[0].uom, "uae_uncefact_code", "10")
			document.preparation["items"][0].update(source_uom="group", price_base_uom="10")

		source = make_source(qty=1, rate=100000, base_qty=11, before_fetch=group_price)
		line = source.items[0]
		self.assertEqual((line.mapping_status, line.uom), ("Mapped", "Nos"))
		self.assertEqual((source.invoice_status, source.receipt_status), ("Ready", "Ready"))
		for create in (make_purchase_receipt, create_invoice):
			draft = create(source.name)
			self.assertTrue(draft.is_new())
			self.assertEqual((draft.items[0].qty, draft.items[0].uom), (1, line.uom))
			self.assertEqual(
				(draft.net_total, draft.total_taxes_and_charges, draft.grand_total),
				(9090.91, 454.55, 9545.46),
			)


class TestInboundInvoice(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_receipt")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="before_receipt")
		self.company = get_uae_test_company()
		frappe.db.set_value("Company", self.company, "uae_tin", "1234567890")
		enable_einvoicing(
			self.company,
			provider="Microvista",
			endpoint_url="https://asp.invalid",
			client_id="test-id",
			client_secret="test-secret",
			extra_config=frappe.as_json({"client_code": "C123"}),
		)
		self.enterContext(patch.object(frappe.local.db, "commit"))
		self.call = self.enterContext(patch.object(MicrovistaASP, "_call"))
		self.filters = {"company": self.company, "environment": "Sandbox", "uuid": "uuid-42"}

	def make_supplier(self, tin=TIN):
		self.supplier = (
			frappe.get_doc(doctype="Supplier", supplier_name="_Test Chair Seller", uae_tin=tin).insert().name
		)
		self.item = make_item("_Test Chair")
		self.item.append("supplier_items", {"supplier": self.supplier, "supplier_part_no": "CH-450"})
		self.item.save()
		frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", "H87")

	def receive(self, detail, listed_type=None):
		ref = detail["Invoice"]["InvoiceMasterId"]
		listing = {"data": {"paginationData": [{"invoiceMasterId": ref, "invoiceType": listed_type}]}}
		self.call.side_effect = [listing, {"data": detail}, listing]
		self.assertEqual(inbound.receive(self.company), 1)
		self.assertEqual(inbound.receive(self.company), 0)
		return frappe.get_doc(LOG, {"company": self.company, "provider_reference": ref})

	def test_receive_once_with_original_prices_and_no_purchase(self):
		self.make_supplier()
		tables = ["Purchase Invoice", "Purchase Receipt", "Item", "Supplier"]
		counts = [frappe.db.count(table) for table in tables]
		detail = purchase_detail()
		log = self.receive(detail)
		self.assertEqual(log.status, "Delivered")
		self.assertEqual(frappe.parse_json(log.payload)["lines"], 1)
		self.assertNotIn("CH-450", log.payload)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertEqual(
			(doc.invoice_number, doc.items[0].mapping_status, doc.supplier, doc.currency),
			("INV-42", "Mapped", self.supplier, "AED"),
		)
		self.assertEqual(doc.receipt_status, "Not Required")
		self.assertEqual(purchase_status(doc.name)["purchases"], [])
		self.assertEqual(
			(doc.net_total, doc.tax_amount, doc.grand_total, doc.amount_due), (900, 45, 945, 945)
		)
		self.assertEqual(doc.purchase_order_reference, "PO-3")
		(line,) = doc.items
		self.assertEqual((line.item_code, line.uom, line.qty, line.price), (self.item.name, "Nos", 2, 450))
		self.assertEqual((line.net_amount, line.tax_rate, line.tax_amount), (900, 5, 45))
		self.assertEqual((line.line_id, line.purchase_order_line_reference), ("10", "1"))
		self.assertGreater(len(line.description), 140)
		self.assertEqual(counts, [frappe.db.count(table) for table in tables])

		duplicate = self.receive(purchase_detail("second-ref"))
		self.assertIn(doc.name, duplicate.status_detail)
		self.assertEqual(frappe.db.count(INVOICE, self.filters), 1)
		self.assertEqual(doc.reload().items[0].mapping_status, "Mapped")
		changed = purchase_detail("changed-ref")
		changed["Items"][0]["InvoicedQuantity"] = 3
		self.receive(changed)
		self.assertEqual(frappe.db.count(INVOICE, self.filters), 1)
		self.assertEqual(doc.reload().status, "Needs Review")
		self.assertEqual((doc.invoice_status, doc.receipt_status), ("Needs Review", "Needs Review"))
		self.assertEqual(doc.items[0].qty, 2)

	def test_manual_supplier_and_mapping_survive_and_match_only_submitted_books(self):
		self.make_supplier(tin="")
		log = self.receive(purchase_detail())
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertEqual(doc.status, "Needs Review")
		self.assertFalse(doc.supplier)
		self.assertFalse(doc.items[0].item_code)
		results = check_readiness(doc.name)
		for path in ("invoice", "receipt"):
			self.assertEqual(results[path]["status"], "Needs Review")
			self.assertIn("Select a Supplier.", results[path]["issues"])
		doc.supplier = self.supplier
		doc.save().reload()
		self.assertEqual((doc.items[0].item_code, doc.items[0].uom), (self.item.name, "Nos"))
		self.assertFalse(log.reload().supplier)
		self.assertEqual(log.party_tin, TIN)
		_, tax = configure_vat_settings(self.company)
		draft = make_purchase_invoice(
			[{"qty": 2, "rate": 450}],
			supplier=self.supplier,
			bill_no="INV-42",
			posting_date=DATE,
			bill_date=DATE,
			taxes=[(tax, 5, "Add")],
		).insert()
		doc.existing_invoice = draft.name
		self.assertRaisesRegex(frappe.ValidationError, "submitted Purchase Invoice", doc.save)
		reconciliation.run_matching(self.company, DATE, DATE)
		self.assertFalse(log.reload().link_name)
		draft.submit()
		reconciliation.run_matching(self.company, DATE, DATE)
		self.assertEqual(log.reload().link_name, draft.name)

	def test_conflicting_identifiers_and_manual_row_selection(self):
		self.make_supplier()
		other = make_item("_Test Different Chair")
		detail = purchase_detail()
		detail["Items"][0]["ItemBuyerIdentifier"] = other.name
		log = self.receive(detail)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertFalse(doc.items[0].item_code)
		self.assertEqual(doc.status, "Needs Review")
		doc.items[0].item_code = other.name
		doc.items[0].uom = "Nos"
		doc.save().reload()
		self.assertEqual(doc.items[0].item_code, other.name)
		self.assertEqual(doc.items[0].mapping_status, "Mapped")
		doc.items[0].qty = 10
		self.assertRaises(frappe.ValidationError, doc.save)
		doc.reload().items.clear()
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_kilogram_maps_but_a_different_price_unit_still_needs_review(self):
		self.make_supplier()
		frappe.db.set_value("UOM", "Kg", "uae_uncefact_code", "KGM")
		self.item.append("uoms", {"uom": "Kg", "conversion_factor": 1})
		self.item.save()
		detail = purchase_detail()
		line = detail["Items"][0]
		line.update(
			InvoicedQuantity=1,
			InvoicedQuantityUnitOfMeasureCode="kilogram",
			ItemPriceBaseQuantityUnitOfMeasureCode="KGM",
			InvoiceLineNetAmount=450,
			VatLineAmount=22.5,
		)
		detail["Items"].append(
			dict(line, InvoiceLineIdentifier="11", ItemPriceBaseQuantityUnitOfMeasureCode="10")
		)
		log = self.receive(detail)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertEqual(
			[(row.uom, row.mapping_status) for row in doc.items], [("Kg", "Mapped"), ("Kg", "Needs Review")]
		)
		self.assertIn("Row 2: check the different Source UOM and Price Base UOM.", doc.review_reason)
		for create in (make_purchase_receipt, create_invoice):
			self.assertRaisesRegex(frappe.ValidationError, "Source UOM and Price Base UOM", create, doc.name)

	def test_ambiguous_units_and_supplier_change(self):
		self.make_supplier()
		frappe.db.set_value("UOM", "Unit", "uae_uncefact_code", "H87")
		self.item.append("uoms", {"uom": "Unit", "conversion_factor": 1})
		self.item.save()
		log = self.receive(purchase_detail())
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertFalse(doc.items[0].uom)
		doc.items[0].uom = "Unit"
		doc.save().reload()
		self.assertEqual((doc.items[0].uom, doc.items[0].mapping_status), ("Unit", "Mapped"))

		other = frappe.get_doc(doctype="Supplier", supplier_name="_Test Different Seller").insert()
		doc.supplier = other.name
		doc.save().reload()
		self.assertFalse(doc.items[0].item_code)
		self.assertIn("differs", doc.review_reason)
		self.assertEqual(log.reload().supplier, self.supplier)

	def test_missing_codes_and_zero_price_do_not_create_masters(self):
		detail = purchase_detail()
		detail["Items"][0].update(
			ItemSellerIdentifier=None,
			InvoicedQuantityUnitOfMeasureCode="accounting unit",
			ItemPriceBaseQuantityUnitOfMeasureCode="E50",
			ItemNetPrice=0,
			InvoiceLineNetAmount=0,
			InvoicedItemTaxCategoryCode="Zero rated",
			InvoicedItemTaxRate=0,
			VatLineAmount=0,
		)
		detail["InvoiceDetail"].update(
			InvoiceTotalAmountWithoutTax=0,
			InvoiceTotalTaxAmount=0,
			InvoiceTotalAmountWithTax=0,
			AmountDueForPayment=0,
		)
		counts = [frappe.db.count(table) for table in ("Item", "Supplier")]
		log = self.receive(detail)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertEqual(counts, [frappe.db.count(table) for table in ("Item", "Supplier")])
		self.assertFalse(doc.supplier)
		self.assertFalse(doc.items[0].item_code)
		self.assertFalse(doc.items[0].uom)
		self.assertEqual((doc.items[0].price, doc.items[0].tax_rate, doc.items[0].tax_amount), (0, 0, 0))
		self.assertFalse(doc.source_issue)
		self.assertEqual(doc.status, "Needs Review")

	def test_conflicting_supplier_ids_and_same_number_from_another_sender(self):
		self.make_supplier()
		trn = "100123123123003"
		other = frappe.get_doc(doctype="Supplier", supplier_name="_Test Other TRN", uae_trn=trn).insert()
		detail = purchase_detail()
		detail["Seller"]["VATIdentifier"] = trn
		log = self.receive(detail)
		self.assertFalse(log.supplier)
		detail = purchase_detail("other-seller")
		detail["Seller"] = {"Name": "Other Seller", "VATIdentifier": trn}
		detail["Items"][0]["ItemBuyerIdentifier"] = self.item.name
		detail["Invoice"]["UUID"] = "other-uuid"
		other_log = self.receive(detail)
		self.assertEqual(other_log.supplier, other.name)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": other_log.name})
		self.assertEqual(doc.items[0].item_code, self.item.name)
		self.assertEqual(doc.items[0].mapping_status, "Mapped")

	def test_base_quantity_and_prepayment_are_kept_separate(self):
		self.make_supplier()
		detail = purchase_detail()
		detail["Items"][0].update(
			InvoicedQuantity=1,
			InvoicedQuantityUnitOfMeasureCode="group",
			ItemNetPrice=100000,
			ItemPriceBaseQuantity=11,
			ItemPriceBaseQuantityUnitOfMeasureCode="10",
			InvoiceLineNetAmount=9090.91,
			VatLineAmount=454.55,
		)
		detail["InvoiceDetail"].update(
			InvoiceTotalAmountWithoutTax=9090.91,
			InvoiceTotalTaxAmount=454.55,
			InvoiceTotalAmountWithTax=9545.46,
			PaidAmount=9545.46,
			AmountDueForPayment=0,
		)
		log = self.receive(detail)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		(line,) = doc.items
		self.assertEqual(
			(line.price, line.price_base_qty, line.source_uom, line.price_base_uom),
			(100000, 11, "group", "10"),
		)
		self.assertEqual((line.net_amount, line.tax_amount), (9090.91, 454.55))
		self.assertEqual((doc.grand_total, doc.paid_amount, doc.amount_due), (9545.46, 9545.46, 0))
		self.assertEqual(doc.status, "Needs Review")
		self.assertFalse(line.uom)

	def test_credit_notes_and_uncertain_types_stay_in_the_log(self):
		for kind in ("Tax credit note", 381, "81", "Commercial invoice"):
			detail = purchase_detail(str(kind))
			detail["Invoice"]["InvoiceTypeCode"] = kind
			log = self.receive(detail)
			self.assertFalse(frappe.db.exists(INVOICE, {"einvoice_log": log.name}))
			if kind != "Commercial invoice":
				self.assertEqual(log.document_type, "Credit Note")
		detail = purchase_detail()
		detail["Buyer"]["ElectronicAddress"] = "1654321098"
		self.assertEqual(self.receive(detail).status, "Invalid")
		self.assertFalse(frappe.db.exists(INVOICE, self.filters))

	def test_commercial_credit_note_labels_in_list_or_detail_are_returns(self):
		for label in ("Commercial credit note", "Credit note related to goods or services"):
			for source in ("list", "detail"):
				with self.subTest(label=label, source=source):
					detail = purchase_detail(f"{source}-{label}")
					detail["Invoice"]["InvoiceTypeCode"] = label if source == "detail" else None
					log = self.receive(detail, listed_type=label if source == "list" else None)
					self.assertEqual(log.document_type, "Credit Note")
					self.assertFalse(frappe.db.exists(INVOICE, {"einvoice_log": log.name}))
					received = reconciliation.get_received(self.company, DATE, DATE)
					self.assertTrue(next(row["is_return"] for row in received if row["name"] == log.name))

	def test_recover_by_saved_reference_and_keep_old_log(self):
		detail = purchase_detail()
		detail["InvoiceDetail"].update(AmountDueForPayment=0, PaidAmount=945)
		with patch.object(inbound, "prepare_invoice", return_value="Original receipt"):
			log = self.receive(detail)
		log.db_set({"taxable_amount": 855, "total_amount": 900})

		def recover():
			return inbound.recover_microvista(self.company, "Sandbox", [log.name])[log.name]

		wrong = purchase_detail()
		wrong["Invoice"]["UUID"] = "another-uuid"
		self.call.side_effect = [{"success": False}, {"data": wrong}, {"data": detail}]
		self.assertIn("unavailable", recover())
		self.assertIn("do not match", recover())
		self.assertFalse(frappe.db.exists(INVOICE, self.filters))
		name = recover()
		self.assertEqual(self.call.call_args.kwargs["params"], {"invoiceId": "ref-42"})
		doc = frappe.get_doc(INVOICE, name)
		self.assertEqual((doc.net_total, doc.grand_total, doc.amount_due), (900, 945, 0))
		self.assertEqual((log.reload().taxable_amount, log.total_amount), (855, 900))
		self.make_supplier()
		doc.supplier = self.supplier
		doc.save()
		self.assertIn(name, recover())
		self.assertEqual(doc.reload().supplier, self.supplier)
