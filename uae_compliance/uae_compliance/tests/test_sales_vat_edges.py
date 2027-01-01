"""UAE sales checks at the boundaries of ordinary tax calculation and electronic submission."""

from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests.utils import change_settings

from uae_compliance.tests import disable_einvoicing, enable_einvoicing, make_customer, make_einvoice_item
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase
from uae_compliance.uae_compliance.overrides.sales_invoice import preview


class TestSalesVATBoundaries(PipelineTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("sales_boundaries")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="sales_boundaries")

	def test_opening_tool_carries_the_outstanding_amount_without_a_second_vat_charge(self):
		customer = make_customer("_Test Opening Balance")
		tool = frappe.new_doc("Opening Invoice Creation Tool")
		tool.company = self.company
		tool.invoice_type = "Sales"
		tool.append(
			"invoices",
			{
				"party": customer.name,
				"outstanding_amount": 525,
				"qty": 1,
				"currency": "AED",
				"posting_date": self.date,
				"due_date": self.date,
			},
		)
		doc = frappe.get_doc(tool.get_invoices()[0])
		doc.flags.dont_auto_add_taxes = True
		doc.insert().submit().reload()
		self.assertEqual(doc.outstanding_amount, 525)
		self.assertEqual(doc.items[0].uae_vat_category, "Out of Scope")
		self.assertIsNone(self.log_of(doc))

		ordinary = self.invoice(taxes=[], uae_einvoice_exclusion="Sovereign Activity")
		ordinary.is_opening = "Yes"
		self.assertIn("Expected Output VAT", preview(ordinary.as_json(), details=1)["tax_warning"])

	def test_row_rounding_residue_is_allowed_except_when_it_changes_the_einvoice_total(self):
		rows = [{"item_code": "_Test EInv Service", "rate": 100.11} for _ in range(10)]
		with change_settings("Accounts Settings", {"round_row_wise_tax": 1}):
			excluded = self.invoice(rows, uae_einvoice_exclusion="Sovereign Activity")
			self.assertEqual(excluded.total_taxes_and_charges, 50.10)
			excluded.submit().reload()
			self.assertEqual(excluded.docstatus, 1)
			scoped = self.invoice(rows)
			with self.assertRaisesRegex(EInvoiceError, "differs from its item rows"):
				scoped.submit()
			self.assertFalse(
				frappe.db.exists("GL Entry", {"voucher_type": "Sales Invoice", "voucher_no": scoped.name})
			)
			self.assertIsNone(self.log_of(scoped))

	def test_tin_alone_cannot_post_a_tax_invoice_with_missing_vat(self):
		doc = self.invoice([{"item_code": "_Test EInv Service", "rate": 500}], taxes=[])
		commercial = self.invoice(
			[{"item_code": "_Test EInv Exempt", "rate": 500}], uae_invoice_type="Commercial Invoice"
		)
		enable_einvoicing(
			self.company,
			provider="Microvista",
			endpoint_url="https://asp.example/",
			client_id="test",
			client_secret="test",
		)
		frappe.db.set_value("Company", self.company, "uae_trn", "")
		with self.assertRaisesRegex(EInvoiceError, "seller.*TRN"):
			doc.submit()
		self.assertIsNone(self.log_of(doc))
		with patch("frappe.enqueue"):
			commercial.submit().reload()
		self.assertEqual(commercial.docstatus, 1)
		self.assertEqual(commercial.grand_total, 500)

	def test_group_sale_requires_a_template_even_when_excluded(self):
		self.join_tax_group()
		self.set_intra_group_exclusion(1, self.date)
		doc = self.invoice(taxes=[], uae_invoice_type="")
		doc.items[0].uae_vat_category = "Out of Scope"
		doc.save().reload()
		self.assertIn("Out of Scope", preview(doc.as_json(), details=1)["tax_warning"])
		with self.assertRaisesRegex(EInvoiceError, "same VAT group"):
			doc.submit()
		self.assertIsNone(self.log_of(doc))
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_type": doc.doctype, "voucher_no": doc.name}))

	def test_credit_after_joining_reverses_the_original_standard_sale(self):
		disable_einvoicing(self.company)
		rows = [
			{"item_code": "_Test EInv Service", "rate": 400},
			{"item_code": make_einvoice_item("_Test Other Service").name, "rate": 600},
		]
		full, partial = self.invoice(rows, submit=True), self.invoice(rows, submit=True)
		self.join_tax_group()
		for original, count, vat in ((full, 2, -50), (partial, 1, -20)):
			self.assertEqual(original.grand_total, 1050)
			self.assertEqual(
				frappe.db.get_value(
					"GL Entry", {"voucher_no": original.name, "account": self.output}, "credit"
				),
				50,
			)
			credit = self.return_rows(original, count)
			credit.set("taxes", [])
			self.assertIn("Output VAT", preview(credit.as_json(), details=1)["tax_warning"])
			with self.assertRaisesRegex(EInvoiceError, "Output VAT"):
				credit.submit()
			credit.reload().submit().reload()
			self.assertEqual(credit.total_taxes_and_charges, vat)
			self.assertEqual([row.uae_vat_category for row in credit.items], ["Standard Rated"] * count)
			self.assertEqual(original.reload().total_taxes_and_charges, 50)

	def test_credit_after_leaving_keeps_original_out_of_scope(self):
		disable_einvoicing(self.company)
		group = self.join_tax_group()
		doc = self.invoice([{"item_code": "_Test EInv Service", "rate": rate} for rate in (400, 600)])
		for row, template in zip(
			doc.items, preview(doc.as_json(), details=1)["out_of_scope_templates"], strict=True
		):
			row.item_tax_template = template
		doc.save().submit().reload()
		group.delete()
		credit = self.return_rows(doc, 2)
		credit.submit().reload()
		self.assertEqual(credit.grand_total, -1000)
		self.assertEqual(credit.total_taxes_and_charges, 0)
		self.assertEqual([row.uae_vat_category for row in credit.items], ["Out of Scope"] * 2)

	def return_rows(self, original, count):
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items = credit.items[:count]
		credit.set_posting_time = 1
		credit.posting_date = self.date
		credit.posting_time = original.posting_time
		credit.insert().reload()
		details = preview(credit.as_json(), details=1)
		self.assertFalse(details["intra_group"])
		self.assertNotIn("out_of_scope_templates", details)
		self.assertFalse(details["tax_warning"])
		return credit

	def test_margin_credit_can_resolve_a_unique_original_but_must_reverse_the_vat(self):
		vat = {"charge_type": "Actual", "account_head": self.output, "description": "VAT", "tax_amount": 20}
		original, _enqueue = self.submit(
			rows=[{"item_code": "_Test EInv Service", "rate": 1000, "uae_margin_purchase_price": 600}],
			uae_is_margin_scheme=1,
			taxes=[vat],
		)
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_invoice_type = "Tax Credit Note"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items[0].sales_invoice_item = None
		credit.set("taxes", [])
		credit.insert().reload()
		with self.assertRaisesRegex(EInvoiceError, "credited share"):
			credit.submit()
		self.assertIsNone(self.log_of(credit))
		credit.reload()
		credit.append("taxes", {**vat, "tax_amount": -20})
		with patch("frappe.enqueue"):
			credit.save().submit().reload()
		self.assertEqual(credit.items[0].sales_invoice_item, original.items[0].name)
		self.assertEqual(credit.grand_total, -1020)
		self.assertIn("1020.00", self.log_of(credit).xml)
