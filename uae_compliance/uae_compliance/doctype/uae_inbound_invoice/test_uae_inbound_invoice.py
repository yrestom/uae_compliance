from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.desk.query_report import run
from frappe.tests.utils import FrappeTestCase

from uae_compliance.tests import (
	configure_vat_settings,
	create_submitted_purchase_invoice,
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
	make_debit_note,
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


def credit_detail(reference="credit-ref", number="CN-42", reason="DL8.61.1.A"):
	detail = purchase_detail(reference)
	detail["Invoice"].update(
		InvoiceNumber=number,
		UUID=f"uuid-{number}",
		InvoiceTypeCode="Tax credit note",
		CreditNoteReasonCode=reason,
		PrecedingInvoices=[{"PrecedingInvoiceReference": "INV-42", "PrecedingInvoiceIssueDate": DATE}],
	)
	detail["InvoiceDetail"].update(
		InvoiceTotalAmountWithoutTax=75,
		InvoiceTotalTaxAmount=0,
		InvoiceTotalAmountWithTax=75,
		AmountDueForPayment=75,
	)
	detail["Additional"].clear()
	detail["Items"][0].update(
		ItemName="Service",
		ItemType="Service",
		ItemSellerIdentifier=None,
		InvoicedQuantity=1,
		InvoicedQuantityUnitOfMeasureCode="accounting unit",
		ItemNetPrice=75,
		ItemPriceBaseQuantityUnitOfMeasureCode="E50",
		InvoiceLineNetAmount=75,
		InvoicedItemTaxCategoryCode="Zero rated",
		InvoicedItemTaxRate=0,
		VatLineAmount=0,
		InvoiceLinePurchaseOrderReference=None,
		ReferencedPurchaseOrderLineReference=None,
	)
	return detail


class TestSourceVAT(TestCase):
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

	def test_missing_detail_totals_are_distinct_from_zero_and_list_values(self):
		detail = purchase_detail()
		row = {"invoiceMasterId": "ref-42", "totalAmount": 700, "taxAmount": 30}
		detail["InvoiceDetail"] = {"InvoiceTotalTaxAmount": " ", "AmountDueForPayment": None}
		document = read_purchase(row, detail)
		self.assertEqual(
			document.preparation["missing_totals"], "VAT, Net Total, Total incl. VAT, Amount Due"
		)

		detail["InvoiceDetail"].update(
			InvoiceTotalTaxAmount=30,
			InvoiceTotalAmountWithoutTax=700,
			InvoiceTotalAmountWithTax=730,
			PaidAmount=730,
			AmountDueForPayment=0,
		)
		document = read_purchase(row, detail)
		self.assertEqual(document.preparation["missing_totals"], "")
		self.assertEqual(document.model["payable"], 0)


class TestInboundUnits(FrappeTestCase):
	def test_incomplete_totals_warn_without_blocking_either_draft(self):
		frappe.db.savepoint("missing_totals")
		self.addCleanup(frappe.db.rollback, save_point="missing_totals")

		def without_totals(order, document):
			detail = purchase_detail()
			detail["InvoiceDetail"].clear()
			detail["Additional"]["PurchaseOrderReference"] = order.name
			detail["Items"][0].update(
				ItemBuyerIdentifier=order.items[0].item_code, InvoiceLinePurchaseOrderReference=order.name
			)
			with patch("frappe.translate.get_all_translations", return_value={"VAT": "MwSt."}):
				received = read_purchase({"invoiceMasterId": "ref-42"}, detail)
			document.model, document.preparation = received.model, received.preparation

		source = make_source(before_fetch=without_totals)
		self.assertEqual(source.status, "Needs Review")
		self.assertIn("Microvista omitted", source.review_reason)
		source.save().reload()
		self.assertEqual(source.missing_totals, "VAT, Net Total, Total incl. VAT, Amount Due")
		with patch("frappe.translate.get_all_translations", return_value={"VAT": "TVA"}):
			status = purchase_status(source.name)
		self.assertEqual(status["status"], "Needs Review")
		self.assertIn("TVA, Net Total, Total incl. VAT, Amount Due", status["review_reason"])
		result = check_readiness(source.name)
		self.assertEqual((result["invoice"]["status"], result["receipt"]["status"]), ("Ready", "Ready"))
		self.assertTrue(any("Microvista omitted" in warning for warning in result["warnings"]))
		self.assertFalse(any("supplier total 0" in warning for warning in result["warnings"]))
		for create in (make_purchase_receipt, create_invoice):
			draft = create(source.name)
			self.assertTrue(draft.is_new())
			self.assertEqual(draft.grand_total, 945)

	def test_only_omitted_totals_are_provisional(self):
		frappe.db.savepoint("supplier_totals")
		self.addCleanup(frappe.db.rollback, save_point="supplier_totals")

		def receive(order, document):
			detail = purchase_detail()
			detail["InvoiceDetail"].update(
				InvoiceTotalAmountWithoutTax=700,
				InvoiceTotalTaxAmount=vat,
				InvoiceTotalAmountWithTax=700 + vat,
				PaidAmount=paid,
				AmountDueForPayment=700 + vat - paid,
			)
			if omitted:
				del detail["InvoiceDetail"][omitted]
			detail["Additional"]["PurchaseOrderReference"] = order.name
			detail["Items"][0].update(
				ItemBuyerIdentifier=order.items[0].item_code,
				InvoiceLinePurchaseOrderReference=order.name,
				ItemNetPrice=350,
				InvoiceLineNetAmount=700,
				VatLineAmount=35 if vat else 0,
			)
			received = read_purchase({"invoiceMasterId": "ref-42", "taxAmount": 30}, detail)
			document.model, document.preparation = received.model, received.preparation

		for omitted, missing, vat, paid in (
			("AmountDueForPayment", "Amount Due", 30, 0),
			("InvoiceTotalTaxAmount", "VAT", 30, 0),
			("InvoiceTotalAmountWithTax", "Total incl. VAT", 30, 0),
			(None, "", 30, 730),
			(None, "", 0, 0),
		):
			with self.subTest(omitted=omitted, vat=vat):
				frappe.db.rollback(save_point="supplier_totals")
				source = make_source(rate=350, before_fetch=receive)
				source.save().reload()
				self.assertEqual(source.missing_totals, missing)
				self.assertEqual(source.status, "Needs Review" if missing else "Ready")
				self.assertEqual(
					(source.net_total, source.tax_amount, source.grand_total), (700, vat, 700 + vat)
				)
				self.assertEqual(source.amount_due, 700 + vat - paid)
				result = check_readiness(source.name)
				self.assertEqual(
					(result["invoice"]["status"], result["receipt"]["status"]), ("Ready", "Ready")
				)
				checks = ["\n".join(result["warnings"])]
				for create in (make_purchase_receipt, create_invoice):
					frappe.db.savepoint("draft")
					draft = create(source.name)
					self.assertEqual((draft.net_total, draft.grand_total), (700, 735))
					draft.set("taxes", [])
					frappe.clear_messages()
					draft.insert().reload()
					self.assertEqual(draft.grand_total, 700)
					checks.append("\n".join(m["message"] for m in frappe.get_message_log()))
					frappe.db.rollback(save_point="draft")

				if not vat:
					for messages in checks[1:]:
						self.assertNotIn("calculated total", messages)
					continue
				vat_label = "provisional" if missing == "VAT" else "supplier"
				gross_label = "provisional" if missing == "Total incl. VAT" else "supplier"
				for messages in checks:
					self.assertIn(f"Input VAT: {vat_label} total 30", messages)
					self.assertIn(f"VAT on supplier lines: {vat_label} total 30", messages)
					self.assertIn(f"Grand Total: {gross_label} total 730", messages)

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


class TestInboundInvoice(FrappeTestCase):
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
		self.assertEqual(doc.document_type, "Invoice")
		self.assertRaises(frappe.ValidationError, make_debit_note, doc.name)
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

	def test_unsupported_and_conflicting_types_stay_in_the_log(self):
		for kind in (261, "Self billed credit note", "Commercial invoice"):
			detail = purchase_detail(str(kind))
			detail["Invoice"]["InvoiceTypeCode"] = kind
			log = self.receive(detail)
			self.assertFalse(frappe.db.exists(INVOICE, {"einvoice_log": log.name}))
		log = self.receive(purchase_detail(), listed_type="381")
		self.assertEqual(log.document_type, "Credit Note")
		for old_type in ("", "380"):
			if old_type:
				payload = frappe.parse_json(log.payload)
				payload["type_code"] = old_type
				log.db_set("payload", frappe.as_json(payload))
			self.call.side_effect = [{"data": purchase_detail()}]
			result = inbound.recover_microvista(self.company, "Sandbox", [log.name])
			self.assertIn("conflicting", result[log.name])
			self.assertFalse(frappe.db.exists(INVOICE, {"einvoice_log": log.name}))
		detail = credit_detail()
		detail["Buyer"]["ElectronicAddress"] = "1654321098"
		log = self.receive(detail)
		self.assertEqual(log.status, "Invalid")
		self.assertFalse(frappe.db.exists(INVOICE, {"einvoice_log": log.name}))

	def test_volume_discount_and_multiple_invoices_are_for_review(self):
		for index, kind in enumerate(
			("Commercial credit note", "Credit note related to goods or services", 81)
		):
			detail = credit_detail(f"discount-{index}", f"VD-{index}", "VD")
			detail["Invoice"].update(InvoiceTypeCode=None if index == 0 else kind, PrecedingInvoices=[])
			detail["Items"][0].update(InvoicedItemTaxCategoryCode="Exempt")
			log = self.receive(detail, listed_type=kind if index == 0 else None)
			doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
			self.assertEqual((doc.document_type, doc.credit_note_type_code), ("Credit Note", "81"))
			self.assertEqual((doc.status, doc.preceding_invoices), ("Needs Review", []))
			self.assertEqual(doc.credit_note_reason, "Volume discount")
			self.assertRaises(frappe.ValidationError, make_debit_note, doc.name)

		detail = credit_detail()
		detail["Invoice"]["InvoiceTypeCode"] = 381
		detail["Invoice"]["PrecedingInvoices"].append({"PrecedingInvoiceReference": "INV-43"})
		log = self.receive(detail)
		doc = frappe.get_doc(INVOICE, {"einvoice_log": log.name})
		self.assertEqual([ref.invoice_number for ref in doc.preceding_invoices], ["INV-42", "INV-43"])
		self.assertFalse(doc.original_inbound_invoice())
		self.assertRaises(frappe.ValidationError, make_debit_note, doc.name)
		doc.preceding_invoices.pop()
		self.assertRaises(frappe.CannotChangeConstantError, doc.save)

	def test_recover_historical_service_credit_without_rewriting_or_matching_a_positive_bill(self):
		self.make_supplier()
		service = credit_detail("service", "INV-75")
		service["Invoice"].update(InvoiceTypeCode="380", CreditNoteReasonCode="", PrecedingInvoices=[])
		original = self.receive(service)
		detail = credit_detail(reason="If the supply was cancelled.")
		detail["Invoice"]["PrecedingInvoices"][0]["PrecedingInvoiceReference"] = "INV-75"
		with patch.object(inbound, "prepare_invoice", return_value="Historical receipt"):
			log = self.receive(detail)
		payload = frappe.parse_json(log.payload)
		payload.update(kind="Invoice", type_code="Tax credit note")
		log.db_set({"document_type": "Invoice", "payload": frappe.as_json(payload), "taxable_amount": 70})
		self.call.side_effect = [{"data": detail}]
		name = inbound.recover_microvista(self.company, "Sandbox", [log.name])[log.name]
		doc = frappe.get_doc(INVOICE, name)
		self.assertEqual((doc.document_type, doc.credit_note_type_code), ("Credit Note", "381"))
		self.assertEqual(
			(doc.credit_note_reason_code, doc.credit_note_reason),
			("DL8.61.1.A", "If the supply was cancelled."),
		)
		self.assertEqual(
			(doc.items[0].qty, doc.items[0].price, doc.net_total, doc.tax_amount), (1, 75, 75, 0)
		)
		self.assertEqual(doc.items[0].item_type, "Service")
		self.assertEqual(str(doc.preceding_invoices[0].invoice_date), DATE)
		state = purchase_status(name)
		self.assertEqual(state["original_inbound_invoice"], original.status_detail)
		self.assertFalse(state["original_purchase_invoice"])
		self.assertEqual((state["status"], state["receipt_status"]), ("Needs Review", "Not Required"))
		for create in (create_invoice, make_purchase_receipt, make_debit_note):
			self.assertRaises(frappe.ValidationError, create, name)
		doc.save().reload()
		doc.document_type = "Invoice"
		self.assertRaises(frappe.CannotChangeConstantError, doc.save)

		bill = (
			make_purchase_invoice(
				[{"rate": 75}],
				company=self.company,
				supplier=self.supplier,
				bill_no="CN-42",
				posting_date=DATE,
				bill_date=DATE,
			)
			.insert()
			.submit()
		)
		reconciliation.run_matching(self.company, DATE, DATE)
		self.assertFalse(log.reload().link_name)
		self.assertRaises(frappe.ValidationError, reconciliation.link_documents, log.name, bill.name)
		self.assertEqual(
			(log.document_type, log.taxable_amount, log.status_detail), ("Invoice", 70, "Historical receipt")
		)
		received = reconciliation.get_received(self.company, DATE, DATE)
		credit = next(row for row in received if row["name"] == log.name)
		self.assertEqual((credit["is_return"], credit["taxable"], credit["tax"]), (True, 75, 0))

		detail["Invoice"]["InvoiceMasterId"] = "repeat-credit"
		self.assertIn(name, self.receive(detail).status_detail)
		self.assertFalse(doc.reload().source_issue)
		detail["Invoice"]["InvoiceMasterId"] = "changed-credit"
		detail["Invoice"]["PrecedingInvoices"][0]["PrecedingInvoiceReference"] = "INV-99"
		self.receive(detail)
		self.assertIn("different details", doc.reload().source_issue)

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

		_, tax = configure_vat_settings(self.company)
		bill = create_submitted_purchase_invoice(
			[{"qty": 2, "rate": 450}],
			supplier=self.supplier,
			bill_no="INV-42",
			posting_date=DATE,
			bill_date=DATE,
			taxes=[(tax, 5, "Add")],
		)
		reconciliation.run_matching(self.company, DATE, DATE)
		filters = {"company": self.company, "from_date": DATE, "to_date": DATE}
		rows = run("UAE Purchase Reconciliation", filters)["result"]
		row = next(row for row in rows if row.get("received") == log.name)
		self.assertEqual((row["status"], row["invoice"], row["differences"]), ("Exact Match", bill.name, ""))
		self.assertEqual((row["received_taxable"], row["received_tax"]), (900, 45))
		self.assertEqual(log.reload().link_name, bill.name)
		self.assertEqual(
			(log.taxable_amount, log.total_amount, log.status_detail), (855, 900, "Original receipt")
		)
