import frappe
from frappe.tests import IntegrationTestCase

from uae_compliance.tests import get_vat_accounts
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import (
	preview_uom,
	purchase_status,
)
from uae_compliance.uae_compliance.tests.test_inbound_debit_note import debit, purchase, receive_credit
from uae_compliance.uae_compliance.tests.test_inbound_purchase import PI, PR, draft, make_source


def box_setup(order, document):
	row = document.preparation["items"][0]
	frappe.db.set_value("UOM", "Box", "uae_uncefact_code", "BX")
	item = frappe.get_doc("Item", row["buyer_item_code"])
	item.append("uoms", {"uom": "Box", "conversion_factor": 24})
	item.save()
	row.update(source_uom="XBX", price_base_uom="XBX")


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
