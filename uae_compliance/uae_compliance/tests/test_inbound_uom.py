import frappe
from frappe.tests import IntegrationTestCase

from uae_compliance.tests import get_vat_accounts
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import (
	preview_uom,
	purchase_status,
)
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import read_purchase
from uae_compliance.uae_compliance.tests.test_inbound_debit_note import debit, purchase, receive_credit
from uae_compliance.uae_compliance.tests.test_inbound_purchase import PI, PR, draft, make_source


def box_setup(order, document):
	row = document.preparation["items"][0]
	frappe.db.set_value("UOM", "Box", "uae_uncefact_code", "BX")
	item = frappe.get_doc("Item", row["buyer_item_code"])
	item.append("uoms", {"uom": "Box", "conversion_factor": 24})
	item.save()
	row.update(source_uom="XBX", price_base_uom="XBX")


def missing_base(order, document):
	item = document.preparation["items"][0]
	detail = {
		"Items": [
			dict(
				ItemBuyerIdentifier=item["buyer_item_code"],
				InvoicedQuantity=item["qty"],
				InvoicedQuantityUnitOfMeasureCode="H87",
				ItemNetPrice=item["price"],
				InvoiceLineNetAmount=item["net_amount"],
				InvoicedItemTaxCategoryCode="S",
				InvoicedItemTaxRate=5,
				VatLineAmount=item["tax_amount"],
			)
		]
	}
	document.preparation["items"] = read_purchase({"invoiceMasterId": "ref-42"}, detail).preparation["items"]


class TestInboundUOM(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("uom_conversion")
		self.addCleanup(frappe.db.rollback, save_point="uom_conversion")

	def test_legacy_box_order_partial_receipts_and_invoice(self):
		source = make_source(qty=10, rate=120, order_qty=240, order_rate=5, before_fetch=box_setup)
		row = source.items[0]
		self.assertEqual((row.source_uom, row.uom, row.mapping_status), ("XBX", "Nos", "Mapped"))
		preview = purchase_status(source.name)["uom_previews"][row.name]
		self.assertEqual((preview.qty, preview.rate, preview.stock_qty), (240, 5, 240))
		receipt = draft(source, PR).insert()
		receipt.items[0].qty = receipt.items[0].received_qty = 96
		receipt.save().submit().reload()
		self.assertEqual(receipt.items[0].stock_qty, 96)
		last = draft(source, PR).insert().submit().reload()
		self.assertEqual(last.items[0].stock_qty, 144)
		bill = draft(source, PI).insert().submit().reload()
		self.assertEqual((bill.net_total, sum(i.qty for i in bill.items)), (1200, 240))
		self.assertEqual({(i.uom, i.rate) for i in bill.items}, {("Nos", 5)})
		self.assertEqual(frappe.db.get_value("UOM", "Box", "uae_uncefact_code"), "BX")

	def test_box_preview_and_original_invoice_determine_different_targets(self):
		source = make_source(order=False, qty=10, rate=120, before_fetch=box_setup)
		row = source.items[0]
		view = preview_uom(source.name, row.name, row.item_code, "Nos")
		self.assertEqual((view.source_unit, view.qty, view.rate, view.stock_qty), ("Box", 240, 5, 240))
		bill = purchase(source)
		bill.set("taxes", [])
		bill.append(
			"taxes",
			dict(
				category="Total",
				charge_type="On Net Total",
				account_head=get_vat_accounts(source.company)[1],
				rate=5,
				description="VAT",
			),
		)
		bill.insert().submit().reload()
		item = bill.items[0]
		self.assertEqual((item.uom, item.qty, item.rate, item.stock_qty), ("Box", 10, 120, 240))
		credit = receive_credit(source, qty=24, price=5)
		self.assertEqual(credit.items[0].uom, "Box")
		note = debit(credit).insert().submit().reload()
		self.assertEqual((note.items[0].qty, note.items[0].stock_qty, note.net_total), (-1, -24, -120))

	def test_each_does_not_inherit_purchase_factor(self):
		def each(order, document):
			box_setup(order, document)
			document.preparation["items"][0].update(source_uom="each", price_base_uom="EA")

		source = make_source(order=False, before_fetch=each, qty=24, rate=5)
		row = source.items[0]
		row.uom = "Box"
		source.save().reload()
		self.assertEqual(source.items[0].mapping_status, "Needs Review")
		self.assertRaisesRegex(frappe.ValidationError, "Supplier Unit Equivalent", draft, source, PI)
		view = preview_uom(source.name, row.name, row.item_code, "Box")
		self.assertEqual((view.source_code, view.suggestion), ("EA", "Nos"))
		self.assertNotIn("Box", view.allowed_supplier_uoms)
		source.items[0].supplier_uom = "Box"
		source.save()
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		source.items[0].supplier_uom = "Nos"
		source.save().reload()
		bill = draft(source, PI).insert().submit().reload()
		item = bill.items[0]
		self.assertEqual((item.qty, item.rate, item.stock_qty, item.net_amount), (1, 120, 24, 120))
		self.assertEqual((source.items[0].source_uom, source.items[0].qty), ("each", 24))

	def test_price_unit_resolves_ambiguous_labels_but_cannot_override_explicit_codes(self):
		def labels(order, document):
			items = document.preparation["items"]
			line = items.pop()
			for source, base in [
				("piece", "H87"),
				("Piece", "XPP"),
				("piece", ""),
				("one", "C62"),
				("EA", "H87"),
			]:
				items.append(dict(line, source_uom=source, price_base_uom=base))

		source = make_source(order=False, before_fetch=labels)
		views = purchase_status(source.name)["uom_previews"]
		piece, package, unclear, one, conflict = [views[r.name] for r in source.items]
		self.assertEqual((piece.source_unit, piece.issue), ("Nos", None))
		self.assertEqual(package.source_code, "XPP")
		self.assertNotIn("Nos", package.allowed_supplier_uoms)
		self.assertTrue(unclear.needs_confirmation)
		self.assertIsNone(unclear.source_unit)
		self.assertEqual((one.source_code, one.suggestion), ("C62", "Nos"))
		self.assertIn("different Source UOM", conflict.issue)
		source.items[2].supplier_uom = "Nos"
		source.items[4].supplier_uom = "Nos"
		source.save().reload()
		self.assertEqual(source.items[2].mapping_status, "Mapped")
		self.assertEqual(source.items[4].mapping_status, "Needs Review")

	def test_price_of_twelve_does_not_imply_twelve_per_box(self):
		source = make_source(order=False, qty=10, rate=1440, base_qty=12, before_fetch=box_setup)
		source.items[0].uom = "Nos"
		source.save()
		bill = draft(source, PI).insert()
		self.assertEqual((bill.items[0].qty, bill.items[0].rate, bill.net_total), (240, 5, 1200))
		bill.items[0].rate = 6
		self.assertRaisesRegex(frappe.ValidationError, "UOM conversion", bill.submit)

	def test_supplier_confirmation_cannot_override_a_new_code_match(self):
		def each(order, document):
			document.preparation["items"][0].update(source_uom="each", price_base_uom="EA")

		source = make_source(order=False, before_fetch=each)
		source.items[0].supplier_uom = "Nos"
		source.save().reload()
		self.assertEqual(source.items[0].mapping_status, "Mapped")
		frappe.db.set_value("UOM", "Unit", "uae_uncefact_code", "EA")
		item = frappe.get_doc("Item", source.items[0].item_code)
		item.append("uoms", {"uom": "Unit", "conversion_factor": 2})
		item.save()
		self.assertRaisesRegex(frappe.ValidationError, "Supplier Unit Equivalent", draft, source, PI)

	def test_conversion_is_rechecked_on_submission(self):
		source = make_source(order=False, qty=10, rate=120, before_fetch=box_setup)
		source.items[0].uom = "Nos"
		source.save()
		bill = draft(source, PI).insert()
		item = frappe.get_doc("Item", source.items[0].item_code)
		next(unit for unit in item.uoms if unit.uom == "Box").conversion_factor = 12
		item.save()
		self.assertRaisesRegex(frappe.ValidationError, "full quantity", bill.submit)

	def test_fractional_whole_unit(self):
		def fractional(order, document):
			box_setup(order, document)
			document.preparation["items"][0].update(source_uom="H87", price_base_uom="H87")
			frappe.db.set_value("UOM", "Box", "must_be_whole_number", 1)

		source = make_source(order=False, qty=25, rate=5, before_fetch=fractional)
		source.items[0].uom = "Box"
		source.save()
		self.assertRaisesRegex(frappe.ValidationError, "whole quantity", draft, source, PI)

	def test_explicit_zero_base_is_not_an_omitted_price_basis(self):
		def zero(order, document):
			document.preparation["items"][0]["price_base_qty"] = 0

		source = make_source(order=False, before_fetch=zero)
		self.assertRaisesRegex(frappe.ValidationError, "Price Base Qty", draft, source, PI)

	def test_converted_partial_receipt_without_order_checks_its_own_net(self):
		source = make_source(order=False, qty=10, rate=120, before_fetch=box_setup)
		source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": source.company, "is_group": 0, "disabled": 0}
		)
		source.items[0].uom = "Nos"
		source.save()
		receipt = draft(source, PR).insert()
		item = receipt.items[0]
		item.qty = item.received_qty = 96
		item.rate = 6
		self.assertRaisesRegex(frappe.ValidationError, "UOM conversion", receipt.save)
		item = receipt.reload().items[0]
		item.qty = item.received_qty = 96
		receipt.save().submit().reload()
		self.assertEqual((receipt.items[0].stock_qty, receipt.net_total), (96, 480))
		last = draft(source, PR).insert().submit().reload()
		self.assertEqual((last.items[0].stock_qty, last.net_total), (144, 720))

	def test_missing_microvista_basis_requires_original_even_without_conversion(self):
		source = make_source(order=False, qty=120, rate=100, base_qty=12, before_fetch=missing_base)
		line = source.items[0]
		self.assertTrue(line.price_base_qty_missing)
		self.assertFalse(line.confirmed_price_base_qty)
		view = purchase_status(source.name)["uom_previews"][line.name]
		self.assertEqual(view.suggested_price_base_qty, 12)
		self.assertIn("Confirmed Price Base Qty", view.issue)
		for doctype in (PI, PR):
			self.assertRaisesRegex(frappe.ValidationError, "Confirmed Price Base Qty", draft, source, doctype)

		args = (source.name, line.name, line.item_code, "Nos")
		self.assertIn("Net Amount", preview_uom(*args, confirmed_price_base_qty=1).issue)
		self.assertEqual(preview_uom(*args, confirmed_price_base_qty=12).net, 1000)
		source.items[0].confirmed_price_base_qty = 1
		source.save()
		self.assertRaisesRegex(frappe.ValidationError, "Net Amount", draft, source, PI)
		source.items[0].confirmed_price_base_qty = 12
		source.save().reload()
		self.assertFalse(source.items[0].price_base_qty)
		self.assertEqual(source.items[0].confirmed_price_base_qty, 12)
		self.assertEqual(purchase_status(source.name)["uom_previews"][line.name].net, 1000)
		item = frappe.get_doc("Item", line.item_code)
		item.append("uoms", {"uom": "Box", "conversion_factor": 24})
		item.save()
		source.items[0].uom = "Box"
		source.save()
		bill = draft(source, PI).insert().submit().reload()
		self.assertEqual((bill.items[0].qty, bill.items[0].rate, bill.net_total), (5, 200, 1000))

	def test_confirmed_price_is_checked_on_same_unit_receipt_and_bill(self):
		source = make_source(order=False, qty=120, rate=102, base_qty=12, before_fetch=missing_base)
		source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": source.company, "is_group": 0, "disabled": 0}
		)
		source.items[0].confirmed_price_base_qty = 12
		source.save()
		bill = draft(source, PI).insert()
		bill.items[0].rate = 8.49
		self.assertRaisesRegex(frappe.ValidationError, "price basis", bill.submit)
		bill.reload().submit().reload()
		self.assertEqual((bill.items[0].qty, bill.net_total), (120, 1020))
		receipt = draft(source, PR).insert().submit().reload()
		self.assertEqual((receipt.items[0].qty, receipt.net_total), (120, 1020))

	def test_missing_base_uses_line_adjustments_and_rounding(self):
		def adjusted(order, document):
			missing_base(order, document)
			document.preparation["items"][0].update(charge_amount=50, allowance_amount=30, net_amount=9110.91)

		source = make_source(order=False, qty=1, rate=100000, base_qty=11, before_fetch=adjusted)
		row = source.items[0]
		view = purchase_status(source.name)["uom_previews"][row.name]
		self.assertEqual(view.suggested_price_base_qty, 11)
		self.assertFalse(
			preview_uom(source.name, row.name, row.item_code, "Nos", confirmed_price_base_qty=11).issue
		)

	def test_zero_net_has_no_automatic_suggestion(self):
		source = make_source(order=False, rate=0, before_fetch=missing_base)
		view = purchase_status(source.name)["uom_previews"][source.items[0].name]
		self.assertIsNone(view.suggested_price_base_qty)
		self.assertIn("Confirmed Price Base Qty", view.issue)
		source.items[0].confirmed_price_base_qty = 1
		source.save()
		self.assertEqual(draft(source, PI).net_total, 0)

	def test_missing_original_basis_without_microvista_evidence_cannot_be_overridden(self):
		def original(order, document):
			document.preparation["items"][0].pop("price_base_qty")

		source = make_source(order=False, before_fetch=original)
		self.assertRaisesRegex(frappe.ValidationError, "Price Base Qty", draft, source, PI)
		source.items[0].price_base_qty_missing = 1
		self.assertRaisesRegex(frappe.ValidationError, "cannot be changed", source.save)

	def test_missing_basis_on_microvista_credit(self):
		source = make_source()
		purchase(source).insert().submit()
		credit = receive_credit(source, omit_base=True)
		self.assertRaisesRegex(frappe.ValidationError, "Confirmed Price Base Qty", debit, credit)
		credit.items[0].confirmed_price_base_qty = 1
		credit.save()
		note = debit(credit).insert().submit().reload()
		self.assertEqual(note.net_total, -450)

	def test_cannot_override_a_price_basis_received_from_supplier(self):
		source = make_source(order=False)
		source.items[0].confirmed_price_base_qty = 2
		self.assertRaisesRegex(frappe.ValidationError, "only confirm", source.save)
