import frappe
from frappe.tests.utils import FrappeTestCase, change_settings

from uae_compliance.tests import (
	configure_vat_settings,
	get_rate_template,
	get_uae_test_company,
	get_vat_accounts,
	make_address,
	make_item,
)


class TestPurchaseInvoice(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		self.output, self.input = get_vat_accounts(self.company)
		self.item = make_item("_Test Purchase Item")
		if not frappe.db.exists("Supplier", "_Test UAE Supplier"):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": "_Test UAE Supplier"}).insert()

	def _invoice(self, rc_rows=(), **kwargs):
		taxes = [
			{
				"charge_type": "On Net Total",
				"account_head": row[0],
				"description": "VAT",
				"rate": row[1],
				"add_deduct_tax": row[2],
				"category": row[3] if len(row) > 3 else "Total",
			}
			for row in rc_rows
		]
		return frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": self.company,
				"supplier": "_Test UAE Supplier",
				"posting_date": frappe.utils.today(),
				"set_posting_time": 1,
				"bill_no": "B1",
				"items": [{"item_code": self.item.name, "qty": 1, "rate": 100}],
				"taxes": taxes,
				**kwargs,
			}
		)

	def test_default_category(self):
		doc = self._invoice()
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")

	def test_reverse_charge_needs_configured_accounts(self):
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.vat_accounts = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

		doc = self._invoice(uae_is_reverse_charge=1, uae_reverse_charge_type="Import of Services")
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_reverse_charge_needs_output_and_input_rows(self):
		configure_vat_settings(self.company)
		only_output = self._invoice(
			rc_rows=[(self.output, 5, "Deduct")],
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)
		self.assertRaises(frappe.ValidationError, only_output.insert)

		only_input = self._invoice(
			rc_rows=[(self.input, 5, "Add")],
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)
		self.assertRaises(frappe.ValidationError, only_input.insert)

	def test_reverse_charge_with_both_rows_is_accepted(self):
		configure_vat_settings(self.company)
		doc = self._invoice(
			rc_rows=[(self.output, 5, "Deduct"), (self.input, 5, "Add")],
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)
		doc.insert()

	def test_reverse_charge_rows_that_both_add_vat_are_rejected(self):
		configure_vat_settings(self.company)
		doc = self._invoice(
			rc_rows=[(self.output, 5, "Add"), (self.input, 5, "Add")],
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_valuation_only_row_does_not_offset_the_supplier_total(self):
		# ERPNext resets "Valuation" to "Total" on invoices with no stock item, so exercise the
		# check directly with rows as a stock invoice would carry them.
		from uae_compliance.uae_compliance.overrides.purchase_invoice import (
			validate_reverse_charge_nets_to_zero,
		)

		configure_vat_settings(self.company)

		def row(account, add_deduct, category):
			return frappe._dict(
				account_head=account, add_deduct_tax=add_deduct, category=category, tax_amount=5.0
			)

		balanced = frappe._dict(
			company=self.company, taxes=[row(self.output, "Deduct", "Total"), row(self.input, "Add", "Total")]
		)
		validate_reverse_charge_nets_to_zero(balanced)

		valuation_only = frappe._dict(
			company=self.company,
			taxes=[row(self.output, "Deduct", "Total"), row(self.input, "Add", "Valuation")],
		)
		self.assertRaises(frappe.ValidationError, validate_reverse_charge_nets_to_zero, valuation_only)

	def test_reverse_charge_rows_of_different_amounts_are_rejected(self):
		configure_vat_settings(self.company)
		doc = self._invoice(
			rc_rows=[(self.output, 5, "Deduct"), (self.input, 3, "Add")],
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_metal_scrap_needs_declaration(self):
		configure_vat_settings(self.company)
		rows = [(self.output, 5, "Deduct"), (self.input, 5, "Add")]
		without = self._invoice(rc_rows=rows, uae_is_reverse_charge=1, uae_reverse_charge_type="Metal Scrap")
		self.assertRaises(frappe.ValidationError, without.insert)

		with_declaration = self._invoice(
			rc_rows=rows,
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Metal Scrap",
			uae_rc_declaration=1,
		)
		with_declaration.insert()

	def test_gcc_supplier_flag(self):
		address = make_address("_Test Saudi Supplier", "Saudi Arabia", supplier="_Test UAE Supplier")
		doc = self._invoice(supplier_address=address.name)
		doc.insert()
		self.assertTrue(doc.uae_is_gcc_supplier)

	def test_non_gcc_supplier_flag(self):
		address = make_address("_Test Indian Supplier", "India", supplier="_Test UAE Supplier")
		doc = self._invoice(supplier_address=address.name)
		doc.insert()
		self.assertFalse(doc.uae_is_gcc_supplier)

	def test_import_of_goods_from_dispatch_address(self):
		address = make_address("_Test Dispatch India", "India", supplier="_Test UAE Supplier")
		doc = self._invoice(dispatch_address=address.name)
		doc.insert()
		self.assertTrue(doc.uae_is_import_of_goods)

	def test_import_of_services_is_not_an_import_of_goods(self):
		configure_vat_settings(self.company)
		address = make_address("_Test Service Dispatch", "India", supplier="_Test UAE Supplier")
		doc = self._invoice(
			rc_rows=[(self.output, 5, "Deduct"), (self.input, 5, "Add")],
			dispatch_address=address.name,
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
			uae_is_postponed_import_vat=1,
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

		doc.uae_is_postponed_import_vat = 0
		doc.insert()
		self.assertFalse(doc.uae_is_import_of_goods)

	def test_no_tax_purchase_row_charged_input_vat_is_rejected(self):
		configure_vat_settings(self.company)
		item = make_item("_Test Exempt Purchase", "Exempt")
		doc = self._invoice(rc_rows=[(self.input, 5, "Add")])
		doc.items[0].item_code = item.name
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_item_template_can_supply_the_input_vat_row(self):
		frappe.db.savepoint("item_input_vat")
		self.addCleanup(frappe.db.rollback, save_point="item_input_vat")
		configure_vat_settings(self.company)
		doc = self._invoice(bill_no="ITEM-VAT")
		doc.items[0].item_tax_template = get_rate_template(self.company, self.input, 5)
		doc.items[0].qty = 2
		with change_settings("Accounts Settings", {"add_taxes_from_item_tax_template": 1}):
			doc.insert()
		doc.reload()
		self.assertEqual(doc.grand_total, 210)
		doc.items[0].qty = 1
		doc.save()
		doc.submit()
		doc.reload()
		tax = doc.taxes[0]
		self.assertEqual((tax.account_head, tax.set_by_item_tax_template, tax.rate), (self.input, 1, 0))
		self.assertEqual((tax.tax_amount, doc.grand_total), (5, 105))

	def test_item_cannot_raise_zero_input_vat(self):
		configure_vat_settings(self.company)
		doc = self._invoice(rc_rows=[(self.input, 0, "Add")])
		doc.items[0].item_tax_template = get_rate_template(self.company, self.input, 5)
		with self.assertRaisesRegex(frappe.ValidationError, "charges 0% VAT"):
			doc.insert()

	def test_zero_rated_row_cannot_carry_input_vat(self):
		configure_vat_settings(self.company)
		doc = self._invoice(rc_rows=[(self.input, 5, "Add")])
		doc.items[0].uae_vat_category = "Zero Rated"
		with self.assertRaisesRegex(frappe.ValidationError, "Zero Rated.*5.*% VAT"):
			doc.insert()

	def test_postponed_import_vat_requires_import_of_goods(self):
		doc = self._invoice(uae_is_postponed_import_vat=1)
		self.assertRaises(frappe.ValidationError, doc.insert)
