"""Sales VAT registration and electronic invoicing are independent choices."""

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests.utils import FrappeTestCase

from uae_compliance.tests import (
	configure_vat_settings,
	disable_einvoicing,
	enable_einvoicing,
	get_customer_address,
	get_uae_test_company,
	make_customer,
	make_item,
	make_sales_invoice,
	make_uae_company,
)
from uae_compliance.uae_compliance.overrides.sales_invoice import preview


class TestSalesValidationScope(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("sales_scope")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="sales_scope")
		self.company = get_uae_test_company()
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)
		disable_einvoicing(self.company)
		frappe.db.set_value("Company", self.company, {"uae_trn": "", "uae_tax_group": None})
		self.customer = make_customer("_Test Scope Buyer", trn="134567890123003").name
		self.item = make_item("_Test Scope Service").name

	def invoice(self, **kwargs):
		return make_sales_invoice(
			[{"item_code": self.item, "rate": 500}], customer=self.customer, company=self.company, **kwargs
		)

	def test_no_registration_or_einvoice_setting_on_sale_and_return(self):
		doc = self.invoice(taxes=[]).insert()
		doc.items[0].qty = 2
		doc.save().reload()
		self.assertEqual(doc.grand_total, 1000)
		doc.items[0].qty = 1
		doc.save().submit().reload()
		self.assertFalse(doc.customer_address)
		self.assertFalse(doc.uae_emirate)
		self.assertEqual((doc.total_taxes_and_charges, doc.grand_total), (0, 500))
		credit = make_return_doc("Sales Invoice", doc.name)
		credit.insert().submit().reload()
		self.assertFalse(credit.uae_credit_note_reason)
		self.assertEqual(credit.return_against, doc.name)
		self.assertEqual((credit.uae_credit_note_original_value, credit.grand_total), (500, -500))
		for posted in (doc, credit):
			self.assertTrue(frappe.db.exists("GL Entry", {"voucher_no": posted.name}))
			self.assertFalse(frappe.db.exists("UAE E-Invoice Log", {"reference_name": posted.name}))

	def test_mapped_vat_does_not_establish_registration_when_einvoicing_is_disabled(self):
		configure_vat_settings(self.company)
		enable_einvoicing(self.company, enabled=0)
		doc = self.invoice(rate=3).insert()
		preview_data = preview(doc.as_json(), details=1)
		self.assertFalse(preview_data["vat_registered"])
		self.assertFalse(preview_data["warnings"])
		doc.submit().reload()
		self.assertEqual((doc.total_taxes_and_charges, doc.grand_total), (15, 515))

	def test_no_vat_validation_of_special_options_or_entered_categories(self):
		configure_vat_settings(self.company)
		doc = self.invoice()
		doc.items[0].uae_vat_category = "Exempt"
		doc.insert().submit().reload()
		self.assertEqual((doc.total_taxes_and_charges, doc.grand_total), (25, 525))
		for flag in ("uae_is_reverse_charge", "uae_is_margin_scheme", "uae_tourist_refund"):
			with self.subTest(flag=flag):
				self.invoice(taxes=[], **{flag: 1}).insert().submit()

	def test_group_member_without_own_trn_still_checks_external_sales(self):
		configure_vat_settings(self.company)
		other = make_uae_company("_Test Scope Group Member", "TSGM")
		frappe.get_doc(
			doctype="UAE Tax Group",
			group_name="_Test Scope Group",
			representative_member=other,
			members=[{"company": other}, {"company": self.company}],
		).insert()
		self.assertTrue(preview(frappe.as_json({"company": self.company}), details=1)["vat_registered"])
		doc = self.invoice(taxes=[]).insert()
		self.assertIn("Expected Output VAT", preview(doc.as_json(), details=1)["tax_warning"])
		with self.assertRaisesRegex(frappe.ValidationError, "Expected Output VAT.*25"):
			doc.submit()
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": doc.name}))
		self.assertFalse(frappe.db.exists("UAE E-Invoice Log", {"reference_name": doc.name}))
		sale = self.invoice().insert()
		with self.assertRaisesRegex(frappe.ValidationError, "Customer Address"):
			sale.submit()
		sale.reload()
		sale.customer_address = get_customer_address(self.customer)
		sale.uae_emirate = "Dubai"
		sale.save().submit().reload()
		self.assertEqual((sale.total_taxes_and_charges, sale.grand_total), (25, 525))

	def test_excluded_sale_skips_electronic_fields_but_eligible_sale_still_needs_them(self):
		enable_einvoicing(self.company)
		frappe.db.set_value("Customer", self.customer, "uae_buyer_category", "B2B")
		doc = self.invoice(taxes=[], uae_is_summary_invoice=1, uae_is_agent_billing=1)
		details = preview(doc.as_json(), details=1)
		self.assertTrue(details["applicable"])
		self.assertFalse(details["vat_registered"])
		self.assertIn("Invoice Period Start", details["errors"])
		self.assertIn("Principal TRN", details["errors"])
		self.assertIn("seller has no VAT registration number", details["warnings"])
		with self.assertRaisesRegex(frappe.ValidationError, "Customer Address"):
			doc.insert()
		doc = self.invoice(
			taxes=[],
			uae_is_summary_invoice=1,
			uae_is_agent_billing=1,
			uae_einvoice_exclusion="Sovereign Activity",
		)
		doc.insert().submit().reload()
		self.assertFalse(doc.uae_einvoice_applicable)
		self.assertIn("Sovereign Activity", doc.uae_einvoice_exclusion_reason)
		self.assertFalse(frappe.db.exists("UAE E-Invoice Log", {"reference_name": doc.name}))
