import frappe
from frappe.core.doctype.user.test_user import test_user
from frappe.utils import add_months

from uae_compliance.tests import (
	create_submitted_purchase_invoice,
	create_submitted_sales_invoice,
	make_item,
	make_sales_invoice,
)
from uae_compliance.uae_compliance.doctype.uae_vat_return.test_uae_vat_return import (
	VATReturnTestCase,
	_boxes,
)

# Test records for Sales and Purchase Invoice pull in every linked doctype recursively, including
# ones that are not installed; these tests build the invoices they need themselves.
test_ignore = ["Sales Invoice", "Purchase Invoice"]


class TestUAEVATAdjustment(VATReturnTestCase):
	def _relief(self, invoice, **kwargs):
		return frappe.get_doc(
			{
				"doctype": "UAE VAT Adjustment",
				"company": self.company,
				"adjustment_type": "Bad Debt Relief",
				"sales_invoice": invoice.name,
				"emirate": "Dubai",
				"posting_date": add_months(self.date, 7),
				"write_off_date": add_months(self.date, 7),
				"customer_notified": 1,
				"notification_date": add_months(self.date, 7),
				"vat_amount": -20,
				**kwargs,
			}
		)

	def _return_for(self, posting_date):
		return frappe.get_doc(
			{
				"doctype": "UAE VAT Return",
				"company": self.company,
				"from_date": posting_date,
				"to_date": posting_date,
			}
		).insert()

	def test_bad_debt_relief_is_accepted_after_six_months(self):
		invoice = self.sale(rate=1000)
		self._relief(invoice).insert()

	def test_relief_too_early_is_rejected(self):
		invoice = self.sale(rate=1000)
		doc = self._relief(invoice, posting_date=add_months(self.date, 5))
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_relief_needs_the_customer_to_be_notified(self):
		invoice = self.sale(rate=1000)
		doc = self._relief(invoice, customer_notified=0)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_write_off_and_notice_cannot_be_after_the_adjustment(self):
		invoice = self.sale(rate=1000)
		late = add_months(self.date, 8)
		self.assertRaises(frappe.ValidationError, self._relief(invoice, write_off_date=late).insert)
		self.assertRaises(frappe.ValidationError, self._relief(invoice, notification_date=late).insert)

	def test_emirate_must_match_the_invoice(self):
		invoice = self.sale(rate=1000, emirate="Dubai")
		self.assertRaises(frappe.ValidationError, self._relief(invoice, emirate="Sharjah").insert)

	def test_relief_needs_an_emirate_from_somewhere(self):
		invoice = self.sale(rate=1000, emirate="Dubai")
		frappe.db.set_value("Sales Invoice", invoice.name, "uae_emirate", "")

		self.assertRaises(frappe.ValidationError, self._relief(invoice, emirate="").insert)

	def test_emirate_is_taken_from_the_invoice_when_blank(self):
		invoice = self.sale(rate=1000, emirate="Sharjah")
		relief = self._relief(invoice, emirate="").insert()
		self.assertEqual(relief.emirate, "Sharjah")

	def test_two_drafts_cannot_both_be_submitted_over_the_limit(self):
		invoice = self.sale(rate=1000)
		first = self._relief(invoice, vat_amount=-30).insert()
		second = self._relief(invoice, vat_amount=-30).insert()  # each is within the limit alone
		first.submit()

		self.assertRaises(frappe.ValidationError, second.submit)

	def test_an_adjustment_in_a_filed_period_is_refused(self):
		invoice = self.sale(rate=1000)
		date = add_months(self.date, 7)
		doc = self._return_for(date)
		doc.generate_return()
		doc.mark_as_filed()

		relief = self._relief(invoice).insert()
		self.assertRaises(frappe.ValidationError, relief.submit)

	def test_relief_must_be_negative(self):
		invoice = self.sale(rate=1000)
		doc = self._relief(invoice, vat_amount=20)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_relief_cannot_exceed_the_vat_charged(self):
		invoice = self.sale(rate=1000)
		doc = self._relief(invoice, vat_amount=-51)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_earlier_reliefs_count_towards_the_limit(self):
		invoice = self.sale(rate=1000)
		first = self._relief(invoice, vat_amount=-30).insert()
		first.submit()

		second = self._relief(invoice, vat_amount=-30)
		self.assertRaises(frappe.ValidationError, second.insert)

		self._relief(invoice, vat_amount=-20).insert()

	def test_only_submitted_reliefs_use_the_invoice_vat_limit(self):
		frappe.db.savepoint("before_bad_debt_relief")
		self.addCleanup(frappe.db.rollback, save_point="before_bad_debt_relief")
		invoice = self.sale(rate=1000)
		self.assertEqual(invoice.base_total_taxes_and_charges, 50)

		with self.set_user("Administrator"):
			manager = self.enterContext(test_user(roles=["Accounts Manager"]))
		self.enterContext(self.set_user(manager.name))

		first = self._relief(invoice, vat_amount=-20).insert()
		first.submit()
		cancelled = self._relief(invoice, vat_amount=-10).insert()
		cancelled.submit()
		cancelled.cancel()
		draft = self._relief(invoice, vat_amount=-1).insert()
		last = self._relief(invoice, vat_amount=-30).insert()
		last.submit()

		with self.assertRaisesRegex(frappe.ValidationError, "already relieved exceeds"):
			draft.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "already relieved exceeds"):
			self._relief(invoice, vat_amount=-1).insert()

		for relief, status, amount in ((first, 1, -20), (cancelled, 2, -10), (draft, 0, -1), (last, 1, -30)):
			relief.reload()
			self.assertEqual(relief.sales_invoice, invoice.name)
			self.assertEqual((relief.docstatus, relief.vat_amount), (status, amount))

	def test_relief_must_be_for_a_submitted_invoice_of_the_company(self):
		make_item("_Test Print Item")
		draft = make_sales_invoice(
			[{"item_code": "_Test Print Item"}],
			customer="_Test UAE Customer",
			posting_date=self.date,
		).insert()
		self.assertEqual(draft.docstatus, 0)
		doc = self._relief(draft)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_relief_reduces_output_vat_in_the_adjustment_column(self):
		invoice = self.sale(rate=1000)
		relief = self._relief(invoice, vat_amount=-20).insert()
		relief.submit()

		doc = self._return_for(add_months(self.date, 7))
		doc.generate_return()
		boxes = _boxes(doc)

		self.assertEqual(boxes["1b"].adjustment, -20)
		self.assertEqual(boxes["8"].adjustment, -20)
		self.assertEqual(doc.total_due_tax, -20)

	def test_draft_and_cancelled_adjustments_are_ignored(self):
		invoice = self.sale(rate=1000)
		self._relief(invoice).insert()

		doc = self._return_for(add_months(self.date, 7))
		doc.generate_return()

		self.assertEqual(_boxes(doc)["1b"].adjustment, 0)

	def test_bad_debt_repayment_reduces_recoverable_vat(self):
		purchase = create_submitted_purchase_invoice(
			[{"rate": 500}], taxes=[(self.input, 5, "Add")], posting_date=self.date
		)
		repayment = frappe.get_doc(
			{
				"doctype": "UAE VAT Adjustment",
				"company": self.company,
				"adjustment_type": "Bad Debt Repayment",
				"purchase_invoice": purchase.name,
				"posting_date": add_months(self.date, 8),
				"notification_date": add_months(self.date, 1),
				"vat_amount": -10,
			}
		).insert()
		repayment.submit()

		doc = self._return_for(add_months(self.date, 8))
		doc.generate_return()

		self.assertEqual(_boxes(doc)["9"].adjustment, -10)
		self.assertEqual(doc.total_recoverable_tax, -10)

	def test_repayment_too_soon_after_the_notice_is_rejected(self):
		purchase = create_submitted_purchase_invoice(
			[{"rate": 500}], taxes=[(self.input, 5, "Add")], posting_date=self.date
		)
		doc = frappe.get_doc(
			{
				"doctype": "UAE VAT Adjustment",
				"company": self.company,
				"adjustment_type": "Bad Debt Repayment",
				"purchase_invoice": purchase.name,
				"posting_date": add_months(self.date, 3),
				"notification_date": add_months(self.date, 1),
				"vat_amount": -10,
			}
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_import_adjustment_goes_to_box_7(self):
		date = add_months(self.date, 9)
		adjustment = frappe.get_doc(
			{
				"doctype": "UAE VAT Adjustment",
				"company": self.company,
				"adjustment_type": "Import Adjustment",
				"posting_date": date,
				"amount": 1000,
				"vat_amount": 50,
			}
		).insert()
		adjustment.submit()

		doc = self._return_for(date)
		doc.generate_return()
		boxes = _boxes(doc)

		self.assertEqual((boxes["7"].amount, boxes["7"].vat_amount), (1000, 50))
		self.assertEqual((boxes["8"].amount, boxes["8"].vat_amount), (1000, 50))
		self.assertEqual(doc.total_due_tax, 50)

	def _import_adjustment(self, date, **kwargs):
		adjustment = frappe.get_doc(
			{
				"doctype": "UAE VAT Adjustment",
				"company": self.company,
				"adjustment_type": "Import Adjustment",
				"posting_date": date,
				"amount": 1000,
				"vat_amount": 50,
				**kwargs,
			}
		).insert()
		adjustment.submit()
		return adjustment

	def test_import_adjustment_vat_is_recovered_in_box_10(self):
		date = add_months(self.date, 10)
		self._import_adjustment(date)

		doc = self._return_for(date)
		doc.generate_return()
		boxes = _boxes(doc)

		self.assertEqual((boxes["10"].amount, boxes["10"].vat_amount), (1000, 50))
		self.assertEqual(doc.total_due_tax, 50)
		self.assertEqual(doc.total_recoverable_tax, 50)

	def test_exempt_attributed_import_adjustment_recovers_nothing(self):
		date = add_months(self.date, 11)
		self._import_adjustment(date, input_tax_attribution="Exempt Supplies")

		doc = self._return_for(date)
		doc.generate_return()
		box = _boxes(doc)["10"]

		self.assertEqual((box.amount, box.vat_amount), (0, 0))
		self.assertEqual(_boxes(doc)["7"].vat_amount, 50)

	def test_residual_import_adjustment_recovers_at_the_ratio_and_joins_the_annual_figures(self):
		date = add_months(self.date, 12)
		# Sales in the period: 600 taxable, 400 exempt -> 60%.
		self.sale_on(date, rate=600)
		self.sale_on(date, item="_Test Exempt Item", rate=400, vat_rate=0)
		self._import_adjustment(date, input_tax_attribution="Residual", vat_amount=100, amount=2000)

		doc = self._return_for(date)
		doc.generate_return()
		box = _boxes(doc)["10"]

		self.assertEqual(doc.recovery_ratio, 60)
		self.assertEqual((box.amount, box.vat_amount), (1200, 60))
		self.assertEqual((doc.residual_input_vat, doc.residual_recoverable_vat), (100, 60))

	def sale_on(self, date, item="_Test Print Item", rate=1000, vat_rate=None):
		row = {"item_code": item, "rate": rate}
		if vat_rate is not None:
			row["vat_rate"] = vat_rate

		return create_submitted_sales_invoice(
			[row], emirate="Dubai", posting_date=date, customer="_Test UAE Customer"
		)

	def test_cannot_submit_an_empty_adjustment(self):
		doc = frappe.get_doc(
			{
				"doctype": "UAE VAT Adjustment",
				"company": self.company,
				"adjustment_type": "Capital Assets Scheme",
				"posting_date": self.date,
				"vat_amount": 0,
			}
		).insert()
		self.assertRaises(frappe.ValidationError, doc.submit)
