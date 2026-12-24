from unittest.mock import patch

import frappe
from frappe.utils import add_days, formatdate

from uae_compliance.tests import disable_einvoicing, enable_einvoicing
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase


class TestUAEElectronicTaxInvoice(EInvoiceTestCase):
	def test_print_issued_invoice(self):
		previous = enable_einvoicing(self.company)
		self.addCleanup(disable_einvoicing, self.company, previous)
		with patch("frappe.enqueue"):
			doc = self.invoice(
				[{"item_code": "_Test EInv Service", "rate": 14.29}],
				po_no="A&B",
				due_date=add_days(self.date, 7),
				submit=True,
			)
		doc.reload()
		html = frappe.get_print("Sales Invoice", doc.name, print_format="UAE Electronic Tax Invoice")
		self.assertIn("<h1>Tax Invoice</h1>", html)
		self.assertIn("A&amp;B", html)
		self.assertIn(doc.uae_einvoice_uuid, html)
		self.assertIn(formatdate(doc.due_date, "dd MMM yyyy"), html)
		self.assertIn("14.29", html)
		self.assertIn("0.71", html)
		self.assertIn("15.00", html.partition("Total payable")[2].partition("</tr>")[0])

	def test_unlogged_cash_sale_prints_payment_net_of_change_and_write_off(self):
		doc = self.invoice([{"item_code": "_Test EInv Zero", "rate": 100, "vat_rate": 0}], submit=True)
		self.assertFalse(doc.uae_einvoice_log)
		self.assertEqual(doc.grand_total, 100)
		# Supply the payment fields at issue without changing the saved invoice or its ledger.
		for tender, change, write_off, paid in ((110, 10, 0, "100.00"), (90, 0, 10, "90.00")):
			with self.subTest(tender=tender):
				doc.paid_amount = tender
				doc.change_amount = change
				doc.write_off_amount = write_off
				html = frappe.get_print(
					"Sales Invoice", doc.name, print_format="UAE Electronic Tax Invoice", doc=doc
				)
				self.assertIn(f">{paid}<", html.partition("Less paid")[2].partition("</tr>")[0])
				if write_off:
					self.assertIn(">10.00<", html.partition("Less write-off")[2].partition("</tr>")[0])
				else:
					self.assertNotIn("Less write-off", html)
				self.assertIn(">0.00<", html.partition("Total payable")[2].partition("</tr>")[0])
