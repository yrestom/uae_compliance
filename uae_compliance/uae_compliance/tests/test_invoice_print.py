import json
from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from lxml import html as lxml_html

from uae_compliance.tests import disable_einvoicing, enable_einvoicing, setup_einvoice_masters
from uae_compliance.uae_compliance.einvoice.test_pint_ae_margin import MarginTestCase
from uae_compliance.uae_compliance.invoice_print import uae_invoice_print


class TestInvoicePrint(MarginTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_invoice_print")
		self.addCleanup(frappe.db.rollback, save_point="before_invoice_print")

	def enable(self):
		previous = enable_einvoicing(self.company)
		self.addCleanup(disable_einvoicing, self.company, previous)

	def test_print_keeps_the_branch_when_the_electronic_buyer_has_a_legal_name(self):
		branch = "Acme LLC - Dubai"
		addresses = setup_einvoice_masters(self.company, branch)

		def sale_and_return():
			doc = self.invoice(
				[{"item_code": "_Test EInv Service", "rate": 12000}],
				customer=branch,
				submit=True,
				uae_invoice_type="Tax Invoice",
				**addresses,
			)
			credit = make_return_doc("Sales Invoice", doc.name)
			credit.uae_invoice_type = "Tax Credit Note"
			credit.uae_credit_note_reason = "Returned"
			credit.uae_credit_note_reason_code = "DL8.61.1.D"
			credit.insert().submit()
			return doc.reload(), credit.reload()

		paper = sale_and_return()
		frappe.db.set_value("Customer", branch, "uae_compliance_legal_registered_name", "Acme LLC")
		self.enable()
		with patch("frappe.enqueue"):
			electronic = sale_and_return()

		def check_print(doc):
			html = frappe.get_print("Sales Invoice", doc.name, print_format="UAE Tax Invoice")
			names = lxml_html.fromstring(html).xpath('//div[@class="ei-name"]/text()')
			self.assertIn(branch, [name.strip() for name in names])

		for doc in paper:
			self.assertFalse(doc.uae_einvoice_log)
			check_print(doc)

		for doc in electronic:
			log = frappe.get_doc("UAE E-Invoice Log", doc.uae_einvoice_log)
			issued = (log.payload, log.xml)
			self.assertEqual(json.loads(log.payload)["buyer"]["legal_name"], "Acme LLC")
			check_print(doc)
			log.reload()
			self.assertEqual((log.payload, log.xml), issued)

	def test_reprint_uses_the_issued_invoice_without_resending(self):
		self.enable()
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "rate": 14.29}], uae_invoice_type="Tax Invoice"
		)
		self.assertFalse(uae_invoice_print(doc)["issued"])
		self.assertFalse(doc.uae_einvoice_uuid)
		with patch("frappe.enqueue"):
			doc.submit()
		doc.reload()
		self.set_off_network_buyer(uae_compliance_uae_vat_registered="No")
		frappe.db.set_value("Company", doc.company, "uae_legal_registration_id", "Replacement")
		with patch("frappe.enqueue") as enqueue:
			data = uae_invoice_print(doc)
			enqueue.assert_not_called()
		self.assertTrue(data["issued"])
		self.assertEqual(data["uuid"], doc.uae_einvoice_uuid)
		self.assertEqual(data["type_code"], "380")
		self.assertEqual(data["due_date"], str(doc.due_date))
		self.assertEqual(data["buyer"]["trn"], "134567890123003")
		self.assertEqual(data["seller"]["legal_id"], "112345678900003")
		line = data["lines"][0]
		self.assertEqual((line["net_amount"], line["vat_amount"], line["total"]), (14.29, 0.71, 15))
		self.assertEqual(data["totals"]["payable"], 15)

	def test_credit_reprint_uses_vat_at_issue_and_payable_in_words(self):
		self.enable()
		with patch("frappe.enqueue"):
			doc = self.invoice(
				[{"item_code": "_Test EInv Service", "rate": 418}],
				submit=True,
				uae_invoice_type="Tax Invoice",
			)
			credit = make_return_doc("Sales Invoice", doc.name)
			credit.uae_invoice_type = "Tax Credit Note"
			credit.uae_credit_note_reason = "Returned"
			credit.uae_credit_note_reason_code = "DL8.61.1.D"
			credit.insert().submit()

		settings = frappe.get_doc("UAE Compliance Settings")
		settings.vat_accounts = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		reprint = uae_invoice_print(credit.reload())
		self.assertTrue(reprint["issued"])
		self.assertFalse(reprint["is_simplified"])
		self.assertEqual(reprint["credit_values"]["tax_on_difference"], -20.9)
		self.assertEqual(reprint["in_words"], frappe.utils.money_in_words(439, "AED"))

	def test_margin_credit_disclosure_depends_on_electronic_record(self):
		original = self.margin_invoice(submit=True)
		credit = self.credit_note_of(original, 20)
		credit.submit()
		self.assertEqual(uae_invoice_print(credit.reload())["credit_values"]["tax_on_difference"], -20)
		self.enable()
		with patch("frappe.enqueue"):
			original = self.margin_invoice(submit=True)
			credit = self.credit_note_of(original, 20)
			credit.submit()
		data = uae_invoice_print(credit.reload())
		self.assertTrue(data["issued"])
		self.assertFalse(data["credit_values"])
		self.assertEqual(data["totals"]["payable"], 1020)

	def test_unlogged_sale_uses_saved_allocations(self):
		doc = self.invoice(
			[
				{
					"item_code": "_Test EInv Service",
					"rate": 90,
					"price_list_rate": 100,
					"discount_percentage": 10,
				},
				{"item_code": "_Test EInv Zero", "rate": 50, "vat_rate": 0},
			],
			submit=True,
		)
		data = uae_invoice_print(doc.reload())
		self.assertFalse(data["issued"])
		self.assertFalse(doc.uae_einvoice_uuid)
		self.assertEqual(data["lines"][0]["discount"], 10)
		self.assertEqual(data["totals"]["tax_inclusive"], 144.5)
		self.assertEqual(data["totals"]["payable"], doc.rounded_total or doc.grand_total)
		self.assertEqual({r["code"]: r["taxable"] for r in data["breakdown"]}, {"S": 90, "Z": 50})
		doc.paid_amount = 100
		data = uae_invoice_print(doc)
		self.assertEqual(data["in_words"], frappe.utils.money_in_words(data["totals"]["payable"], "AED"))

	def test_commercial_invoice_and_linked_credit(self):
		self.enable()
		with patch("frappe.enqueue"):
			doc = self.invoice(
				[{"item_code": "_Test EInv Exempt", "rate": 600, "vat_rate": 0}],
				submit=True,
				uae_invoice_type="Commercial Invoice",
			)
			credit = make_return_doc("Sales Invoice", doc.name)
			credit.uae_invoice_type = "Commercial Credit Note"
			credit.uae_credit_note_reason = "Returned"
			credit.uae_credit_note_reason_code = "DL8.61.1.D"
			credit.insert().submit()
		self.assertEqual(uae_invoice_print(doc.reload())["title"], "Commercial Invoice")
		reprint = uae_invoice_print(credit.reload())
		self.assertEqual(reprint["title"], "Commercial Credit Note")
		self.assertEqual(reprint["totals"]["tax_inclusive"], 600)
		self.assertFalse(reprint["due_date"])

	def test_fixed_vat_inconsistent_with_standard_rate_is_left_unlabelled(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "rate": 100}],
			taxes=[
				{"charge_type": "Actual", "account_head": self.output, "description": "VAT", "tax_amount": 4}
			],
		)
		data = uae_invoice_print(doc.reload())
		self.assertIsNone(data["lines"][0]["rate"])
		self.assertIsNone(data["breakdown"][0]["rate"])
		self.assertEqual(data["totals"]["tax_total"], 4)

	def test_foreign_cash_discount_uses_posted_base_amount_and_keeps_advance(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "rate": 100}],
			currency="USD",
			conversion_rate=3.6725,
			apply_discount_on="Grand Total",
			is_cash_or_non_trade_discount=1,
			discount_amount=10,
		)
		doc.reload()
		doc.total_advance = 5
		doc.party_account_currency = doc.currency
		totals = uae_invoice_print(doc)["totals"]
		self.assertEqual(totals["cash_discount_aed"], doc.base_discount_amount)
		self.assertAlmostEqual(totals["tax_inclusive_aed"], doc.base_grand_total + doc.base_discount_amount)
		self.assertAlmostEqual(totals["tax_exclusive_aed"], doc.base_net_total)
		self.assertEqual((totals["prepaid"], totals["payable"]), (5, 90))

	def test_foreign_currency_and_document_discount(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "rate": 100, "qty": 2}],
			currency="USD",
			conversion_rate=3.6725,
			apply_discount_on="Net Total",
			discount_amount=20,
		)
		data = uae_invoice_print(doc.reload())
		self.assertTrue(data["has_discount"])
		self.assertEqual(data["lines"][0]["discount"], 10)
		self.assertEqual(data["lines"][0]["net_amount_aed"], doc.items[0].base_net_amount)
		self.assertEqual(data["totals"]["tax_inclusive_aed"], doc.base_grand_total)
		self.assertEqual(data["totals"]["tax_total"], 9)

	def test_tax_inclusive_discount_is_shown_before_vat(self):
		doc = self.invoice(
			[
				{
					"item_code": "_Test EInv Service",
					"rate": 945,
					"price_list_rate": 1050,
					"discount_percentage": 10,
				}
			],
			taxes=[
				{
					"account_head": self.output,
					"charge_type": "On Net Total",
					"rate": 5,
					"description": "VAT",
					"included_in_print_rate": 1,
				}
			],
		)
		line = uae_invoice_print(doc.reload())["lines"][0]
		self.assertEqual((line["gross_price"], line["discount"], line["net_amount"]), (1000, 100, 900))
		self.assertEqual(line["total"], 945)
