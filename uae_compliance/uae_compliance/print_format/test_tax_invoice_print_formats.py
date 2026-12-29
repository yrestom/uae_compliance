from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, formatdate
from lxml import html as lxml_html

from uae_compliance.tests import (
	configure_vat_settings,
	create_submitted_sales_invoice,
	disable_einvoicing,
	enable_einvoicing,
	get_category_template,
	get_customer_address,
	get_uae_test_company,
	make_address,
	make_customer,
	make_item,
	make_sales_invoice,
	make_usd_party_account,
	set_company_address,
)
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase
from uae_compliance.uae_compliance.utils.print_data import (
	get_credit_note_values,
	get_tax_invoice_data,
)
from uae_compliance.uae_compliance.utils.qr_code import get_tax_invoice_qr_code


def _print(doc, print_format):
	return frappe.get_print("Sales Invoice", doc.name, print_format=print_format)


class TestDiscountedVAT(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("discounted_sale")
		self.addCleanup(frappe.db.rollback, save_point="discounted_sale")
		self.company = get_uae_test_company()
		configure_vat_settings(self.company)
		self.date = frappe.utils.get_year_start(frappe.utils.today())
		make_item("_Test Discount Item")

	def discounted_sale(self, **kwargs):
		# ERPNext caches each party's ledger currency across test savepoints.
		customer = make_customer(
			f"_Test Discount Customer {kwargs.get('currency', 'AED')}", "100987654321003"
		)
		doc = make_sales_invoice(
			[{"item_code": "_Test Discount Item", "rate": 1000}],
			posting_date=self.date,
			customer=customer.name,
			customer_address=get_customer_address(customer.name),
			uae_emirate="Dubai",
			**kwargs,
		).insert()
		self.assertEqual(get_tax_invoice_data(doc)["vat"], 50)
		doc.apply_discount_on = "Grand Total"
		doc.discount_amount = 105
		doc.save()
		doc.submit()
		doc.reload()
		self.assertEqual((doc.net_total, doc.grand_total), (900, 945))
		tax = doc.taxes[0]
		self.assertEqual((tax.tax_amount, tax.tax_amount_after_discount_amount), (50, 45))
		return doc

	def test_discount_and_its_credit_note(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		doc = self.discounted_sale()
		data = get_tax_invoice_data(doc)
		self.assertEqual((data["vat"], data["base_vat"]), (45, 45))
		html = _print(doc, "UAE Tax Invoice")
		self.assertNotIn("Less cash discount", html)
		self.assertIn("45.00", html.partition("Total VAT")[2].partition("</tr>")[0])

		credit = make_return_doc("Sales Invoice", doc.name)
		credit.posting_date = self.date
		credit.set_posting_time = 1
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.insert()
		credit.submit()
		credit.reload()
		self.assertEqual(get_tax_invoice_data(credit)["vat"], -45)
		self.assertEqual(get_credit_note_values(credit)["tax_on_difference"], -45)

	def test_foreign_currency_discount(self):
		doc = self.discounted_sale(
			currency="USD",
			conversion_rate=3.6725,
			debit_to=make_usd_party_account(self.company, "Receivable"),
		)
		data = get_tax_invoice_data(doc)
		self.assertEqual(data["vat"], 45)
		self.assertEqual(data["base_vat"], doc.taxes[0].base_tax_amount_after_discount_amount)
		self.assertAlmostEqual(data["base_vat"], 165.26, places=2)


class TestPrintedBuyerIdentity(EInvoiceTestCase):
	def test_deregistered_buyer_and_reprints_of_issued_documents(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		enable_einvoicing(self.company)
		registered_trn = "134567890123003"
		with patch("frappe.enqueue"):
			original = self.invoice(submit=True, uae_invoice_type="Tax Invoice")
		self.set_off_network_buyer(uae_compliance_uae_vat_registered="No")
		muscat = make_address("_Test Print Muscat", "Oman", customer=original.customer, state="Muscat")
		export = self.invoice(
			customer_address=muscat.name, shipping_address_name=muscat.name, uae_invoice_type="Tax Invoice"
		)
		self.assertNotIn(registered_trn, _print(export, "UAE Tax Invoice"))
		with patch("frappe.enqueue"):
			export.submit()
			credit = make_return_doc("Sales Invoice", export.name)
			credit.uae_invoice_type = "Tax Credit Note"
			credit.uae_emirate = "Dubai"
			credit.uae_credit_note_reason = "Returned"
			credit.uae_credit_note_reason_code = "DL8.61.1.D"
			credit.insert()
			credit.submit()

		self.assertIn(registered_trn, _print(original, "UAE Tax Invoice"))
		frappe.db.set_value("Customer", original.customer, "uae_compliance_uae_vat_registered", "Yes")
		self.assertNotIn(registered_trn, _print(export, "UAE Tax Invoice"))
		self.assertNotIn(registered_trn, _print(credit, "UAE Tax Credit Note"))


class TestTaxInvoicePrintFormats(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		configure_vat_settings(self.company)
		make_customer("_Test UAE Customer", "100987654321003")

	def test_full_layout_has_required_content(self):
		invoice = create_submitted_sales_invoice(customer="_Test UAE Customer")

		html = _print(invoice, "UAE Tax Invoice")

		self.assertIn("<h1>Tax Invoice</h1>", html)
		self.assertIn("100123456789003", html)  # supplier TRN
		self.assertIn("100987654321003", html)  # registered recipient TRN
		self.assertIn(invoice.name, html)
		self.assertIn("5%", html)
		self.assertIn("Total Including VAT", html)
		self.assertIn("الوصف", html)
		self.assertIn("الإجمالي قبل الضريبة", html)
		self.assertIn("إجمالي الضريبة", html)
		self.assertIn("الإجمالي شامل الضريبة", html)

	def test_missing_supplier_details_show_visible_warnings(self):
		frappe.db.set_value("Company", self.company, "uae_trn", "")
		invoice = create_submitted_sales_invoice(customer="_Test UAE Customer")
		# An invoice cannot be submitted without it, but an older one can lack it.
		frappe.db.set_value(
			"Sales Invoice",
			invoice.name,
			{
				"customer_address": None,
				"address_display": None,
				"company_address": None,
				"company_address_display": None,
			},
		)

		html = _print(invoice, "UAE Tax Invoice")

		self.assertIn("Supplier address missing", html)
		self.assertIn("Supplier TRN missing", html)
		self.assertIn("Customer address missing", html)

	def test_supplier_address_is_printed_when_set(self):
		address = set_company_address(self.company)
		invoice = create_submitted_sales_invoice(customer="_Test UAE Customer", company_address=address)

		html = _print(invoice, "UAE Tax Invoice")

		self.assertNotIn("Supplier address missing", html)
		self.assertIn("Sheikh Zayed Road", html)

	def test_unregistered_recipient_has_no_trn_line(self):
		make_customer("_Test Retail Customer")
		invoice = create_submitted_sales_invoice(customer="_Test Retail Customer")

		html = _print(invoice, "UAE Tax Invoice")

		self.assertEqual(html.count("الرقم الضريبي"), 1)  # supplier only

	def test_supply_date_printed_only_when_different(self):
		same = create_submitted_sales_invoice(customer="_Test UAE Customer")
		self.assertNotIn("Supply Date", _print(same, "UAE Tax Invoice"))

		later = create_submitted_sales_invoice(
			customer="_Test UAE Customer",
			uae_supply_date=frappe.utils.add_days(frappe.utils.today(), -3),
		)
		self.assertIn("Supply Date", _print(later, "UAE Tax Invoice"))

	def test_auto_switches_to_simplified_layout_for_flagged_invoice(self):
		make_customer("_Test Retail Customer")
		invoice = create_submitted_sales_invoice(customer="_Test Retail Customer")
		self.assertTrue(invoice.uae_is_simplified_tax_invoice)

		for print_format in ("UAE Tax Invoice", "UAE Simplified Tax Invoice"):
			html = _print(invoice, print_format)
			self.assertIn("<h1>Tax Invoice</h1>", html)
			self.assertIn("<strong>Simplified</strong>", html)
			self.assertIn("فاتورة ضريبية مبسطة", html)
			self.assertIn("100123456789003", html)
			self.assertIn("Gross amount", html)
			self.assertIn("Total VAT", html)
			self.assertNotIn(invoice.customer, html.partition('<div class="uae-ei"')[2])
			self.assertNotIn("Net amount", html)

	def test_specialized_shortcuts_cannot_relabel_a_full_invoice(self):
		invoice = create_submitted_sales_invoice(customer="_Test UAE Customer")
		self.assertFalse(invoice.uae_is_simplified_tax_invoice)

		for print_format in ("UAE Simplified Tax Invoice", "UAE Tax Credit Note"):
			html = _print(invoice, print_format)
			self.assertIn("<h1>Tax Invoice</h1>", html)
			self.assertNotIn("<strong>Simplified</strong>", html)
			self.assertIn("100987654321003", html)
			self.assertIn("Net amount", html)

	def test_zero_rated_line_shows_zero_percent_and_category(self):
		make_item("_Test Print Zero", "Zero Rated")
		invoice = create_submitted_sales_invoice(
			[{"item_code": "_Test Print Zero", "vat_rate": 0}], customer="_Test UAE Customer"
		)

		html = _print(invoice, "UAE Tax Invoice")

		self.assertIn("0%", html)
		self.assertIn("Zero Rated", html)

	def test_output_vat_account_not_configured_shows_warning_not_zero(self):
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.vat_accounts = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		doc = make_sales_invoice([{"item_code": "_Test Print Item"}], customer="_Test UAE Customer")
		make_item("_Test Print Item")
		doc.insert()

		html = _print(doc, "UAE Tax Invoice")

		self.assertIn("Output VAT Account not configured", html)


class TestForeignCurrency(FrappeTestCase):
	def test_data_has_aed_amounts_and_rate_disclosure(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		from uae_compliance.tests import get_customer_address
		from uae_compliance.uae_compliance.utils.vat_return import get_invoice_rows

		company = get_uae_test_company()
		configure_vat_settings(company)
		make_item("_Test FX Item")
		make_customer("_Test Registered FX Customer", "100987654321003")
		abbr = frappe.get_cached_value("Company", company, "abbr")
		debtors_usd = f"Debtors USD - {abbr}"
		if not frappe.db.exists("Account", debtors_usd):
			frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": "Debtors USD",
					"company": company,
					"parent_account": f"Accounts Receivable - {abbr}",
					"account_type": "Receivable",
					"account_currency": "USD",
				}
			).insert()
		doc = make_sales_invoice(
			[{"item_code": "_Test FX Item"}],
			customer="_Test Registered FX Customer",
			currency="USD",
			conversion_rate=3.6725,
			debit_to=debtors_usd,
		)
		doc.insert()

		data = get_tax_invoice_data(doc)

		self.assertTrue(data["is_foreign_currency"])
		self.assertEqual(data["company_currency"], "AED")
		self.assertAlmostEqual(data["vat"], 5.0, places=2)
		self.assertAlmostEqual(data["base_vat"], 18.36, places=2)

		html = frappe.get_print("Sales Invoice", doc.name, print_format="UAE Tax Invoice")
		self.assertIn("Exchange rate 1 USD = 3.6725 AED", html)

		# Each line also shows its unit price and total in AED (ER Art 59(1)(h)).
		self.assertIn("AED equivalents appear below each amount", html)
		self.assertIn("<small>367.25</small>", html)
		self.assertAlmostEqual(data["lines"][0]["base_total"], 100 * 3.6725 * 1.05, places=2)
		self.assertIn("385.61", html)

		doc.uae_emirate = "Dubai"
		doc.customer_address = get_customer_address(doc.customer)
		doc.submit()
		credit = make_return_doc("Sales Invoice", doc.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.insert()
		credit.submit()

		rows = get_invoice_rows("Sales Invoice", company, doc.posting_date, credit.posting_date)
		by_invoice = {row.invoice: row for row in rows}
		for invoice, sign in ((doc, 1), (credit, -1)):
			invoice.reload()
			line = get_tax_invoice_data(invoice)["lines"][0]
			self.assertEqual((line["vat_amount"], line["base_vat_amount"]), (5 * sign, 18.36 * sign))
			row = by_invoice[invoice.name]
			self.assertEqual((row.base_net_amount, row.output_vat_amount), (367.25 * sign, 18.36 * sign))

	def test_company_not_in_aed_gets_a_warning(self):
		company = get_uae_test_company()
		configure_vat_settings(company)
		make_item("_Test Warn Item")
		doc = make_sales_invoice([{"item_code": "_Test Warn Item"}])
		doc.insert()

		def set_company_currency(currency):
			frappe.db.set_value("Company", company, "default_currency", currency)
			frappe.clear_document_cache("Company", company)

		self.assertNotIn(
			"not AED", frappe.get_print("Sales Invoice", doc.name, print_format="UAE Tax Invoice")
		)

		set_company_currency("USD")
		self.addCleanup(set_company_currency, "AED")
		html = frappe.get_print("Sales Invoice", doc.name, print_format="UAE Tax Invoice")

		self.assertFalse(get_tax_invoice_data(doc)["is_aed_company"])
		self.assertIn("The company currency is USD, not AED", html)


class TestTaxCreditNote(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		configure_vat_settings(self.company)
		make_customer("_Test UAE Customer")
		self.original = create_submitted_sales_invoice(customer="_Test UAE Customer")

	def _return(self, qty=-1, reason="Goods returned"):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		doc = make_return_doc("Sales Invoice", self.original.name)
		doc.uae_emirate = "Dubai"
		doc.uae_credit_note_reason = reason
		doc.items[0].qty = qty
		doc.insert()
		return doc

	def test_reason_is_required_to_submit_a_return(self):
		doc = self._return(reason="")
		self.assertRaises(frappe.ValidationError, doc.submit)

	def test_a_blank_reason_does_not_count(self):
		doc = self._return(reason="   ")
		self.assertRaises(frappe.ValidationError, doc.submit)

	def test_credit_note_values(self):
		doc = self._return()
		doc.submit()

		values = get_credit_note_values(doc)

		self.assertEqual(values["original_value"], 100)
		self.assertEqual(values["difference"], -100)
		self.assertEqual(values["corrected_value"], 0)
		self.assertAlmostEqual(values["tax_on_difference"], -5.0, places=2)

	def test_second_credit_note_starts_from_the_value_left(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original = create_submitted_sales_invoice(
			[{"item_code": "_Test Print Item", "qty": 2}], customer="_Test UAE Customer"
		)

		def make_credit_note():
			doc = make_return_doc("Sales Invoice", original.name)
			doc.uae_emirate = "Dubai"
			doc.uae_credit_note_reason = "Goods returned"
			doc.items[0].qty = -1
			doc.insert()
			doc.submit()
			return doc

		first = get_credit_note_values(make_credit_note())
		self.assertEqual(
			(first["original_value"], first["difference"], first["corrected_value"]), (200, -100, 100)
		)

		second = get_credit_note_values(make_credit_note())
		self.assertEqual(
			(second["original_value"], second["difference"], second["corrected_value"]), (100, -100, 0)
		)

	def test_values_follow_the_order_of_submission_not_of_drafting(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original = create_submitted_sales_invoice(
			[{"item_code": "_Test Print Item", "qty": 3}], customer="_Test UAE Customer"
		)

		def make_draft():
			doc = make_return_doc("Sales Invoice", original.name)
			doc.uae_emirate = "Dubai"
			doc.uae_credit_note_reason = "Goods returned"
			doc.items[0].qty = -1
			doc.insert()
			return doc

		draft_a, draft_b = make_draft(), make_draft()
		draft_b.submit()
		draft_a.submit()

		b = get_credit_note_values(frappe.get_doc("Sales Invoice", draft_b.name))
		a = get_credit_note_values(frappe.get_doc("Sales Invoice", draft_a.name))

		# B was submitted first, so it starts from the full 300 and A from the 200 left.
		self.assertEqual((b["original_value"], b["corrected_value"]), (300, 200))
		self.assertEqual((a["original_value"], a["corrected_value"]), (200, 100))

	def test_return_prints_as_credit_note_in_all_formats(self):
		doc = self._return()
		doc.submit()

		for print_format in ("UAE Tax Invoice", "UAE Tax Credit Note", "UAE Simplified Tax Invoice"):
			html = _print(doc, print_format)
			self.assertIn("<h1>Tax Credit Note</h1>", html, print_format)
			self.assertIn(self.original.name, html, print_format)
			self.assertIn("Goods returned", html, print_format)
			self.assertIn("Corrected net", html, print_format)
			self.assertIn("إشعار دائن ضريبي", html, print_format)
			self.assertIn("الفاتورة الأصلية", html, print_format)
			self.assertIn("السبب", html, print_format)


class TestQRCode(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		configure_vat_settings(self.company)
		make_customer("_Test UAE Customer")
		self._set_show_qr_code(0)

	def _set_show_qr_code(self, value):
		frappe.db.set_single_value("UAE Compliance Settings", "show_qr_code", value)
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

	def _html(self, einvoicing=False):
		invoice = create_submitted_sales_invoice(customer="_Test UAE Customer")
		if einvoicing:
			# After the submit, which checks the invoice's e-invoice data once the company is enabled.
			previous = enable_einvoicing(self.company)
			self.addCleanup(disable_einvoicing, self.company, previous)

		return _print(invoice, "UAE Tax Invoice")

	def test_no_qr_code_by_default(self):
		self.assertNotIn("data:image/png;base64", self._html())

	def test_qr_code_when_enabled(self):
		self._set_show_qr_code(1)

		self.assertIn("data:image/png;base64", self._html())

	def test_no_qr_code_for_einvoicing_company(self):
		self._set_show_qr_code(1)

		self.assertNotIn("data:image/png;base64", self._html(einvoicing=True))

	def test_arabic_company_name_does_not_break_the_payload(self):
		self._set_show_qr_code(1)
		doc = frappe._dict(
			company=self.company, name="X", posting_date="2026-01-01", base_grand_total=105, taxes=[]
		)
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		self.assertTrue(get_tax_invoice_qr_code(doc).startswith("data:image/png;base64"))


class TestCreditNoteBackfill(FrappeTestCase):
	def test_backfills_in_order_of_issue(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		from uae_compliance.patches.v1.backfill_credit_note_original_value import execute

		company = get_uae_test_company()
		configure_vat_settings(company)
		make_customer("_Test UAE Customer")
		original = create_submitted_sales_invoice(
			[{"item_code": "_Test Print Item", "qty": 3}], customer="_Test UAE Customer"
		)

		notes = []
		for _ in range(2):
			doc = make_return_doc("Sales Invoice", original.name)
			doc.uae_emirate = "Dubai"
			doc.uae_credit_note_reason = "Goods returned"
			doc.items[0].qty = -1
			doc.insert()
			doc.submit()
			notes.append(doc.name)

		# Simulate credit notes submitted before the value was stored.
		for name in notes:
			frappe.db.set_value("Sales Invoice", name, "uae_credit_note_original_value", 0)

		execute()

		self.assertEqual(
			[frappe.db.get_value("Sales Invoice", name, "uae_credit_note_original_value") for name in notes],
			[300, 200],
		)


class TestIssuedInvoicePrint(EInvoiceTestCase):
	def test_commercial_document_shows_its_own_title(self):
		invoice = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 600, "vat_rate": 0}])
		html = _print(invoice, "UAE Tax Invoice")
		self.assertIn("<h1>Commercial Invoice</h1>", html)
		self.assertIn("فاتورة تجارية", html)

	def test_print_issued_invoice(self):
		previous = enable_einvoicing(self.company)
		self.addCleanup(disable_einvoicing, self.company, previous)
		with patch("frappe.enqueue"):
			doc = self.invoice(
				[{"item_code": "_Test EInv Service", "rate": 14.29}],
				uae_invoice_type="Tax Invoice",
				po_no="A&B",
				due_date=add_days(self.date, 7),
				submit=True,
			)
		doc.reload()
		html = frappe.get_print("Sales Invoice", doc.name, print_format="UAE Tax Invoice")
		self.assertIn("<h1>Tax Invoice</h1>", html)
		self.assertIn("A&amp;B", html)
		self.assertIn("فاتورة ضريبية", html)
		self.assertIn("Fifteen", html)
		self.assertIn(doc.uae_einvoice_uuid, html)
		self.assertIn(formatdate(doc.due_date, "dd MMM yyyy"), html)
		self.assertIn("14.29", html)
		self.assertIn("0.71", html)
		self.assertIn("15.00", html.partition("Total Payable")[2].partition("</tr>")[0])

	def test_cash_discount_is_separate_from_vat_and_freight(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "rate": 100}],
			apply_discount_on="Grand Total",
			is_cash_or_non_trade_discount=1,
			discount_amount=10,
		)
		html = _print(doc, "UAE Tax Invoice")
		self.assertNotIn("Other charges", html)
		self.assertNotIn("Discount / unit", html)
		self.assertIn(">100.00<", html.partition("Total excluding VAT")[2].partition("</tr>")[0])
		self.assertIn(">105.00<", html.partition("Total Including VAT")[2].partition("</tr>")[0])
		self.assertIn(">10.00<", html.partition("Less cash discount")[2].partition("</tr>")[0])
		self.assertIn(">95.00<", html.partition("Total Payable")[2].partition("</tr>")[0])

		doc.append(
			"taxes",
			{"charge_type": "Actual", "account_head": self.input, "description": "Freight", "tax_amount": 10},
		)
		doc.save()
		html = _print(doc, "UAE Tax Invoice")
		self.assertIn(">10.00<", html.partition("Other charges")[2].partition("</tr>")[0])
		self.assertIn(">115.00<", html.partition("Total Including VAT")[2].partition("</tr>")[0])
		self.assertIn(">10.00<", html.partition("Less cash discount")[2].partition("</tr>")[0])
		self.assertIn(">105.00<", html.partition("Total Payable")[2].partition("</tr>")[0])

	def test_fixed_vat_rates_on_items_and_breakdown(self):
		frappe.db.savepoint("print_fixed_vat")
		self.addCleanup(frappe.db.rollback, save_point="print_fixed_vat")
		template = frappe.get_doc("Item Tax Template", get_category_template("Zero Rated"))
		self.addCleanup(frappe.clear_document_cache, template.doctype, template.name)
		template.taxes[0].not_applicable = 1
		template.save()
		doc = self.invoice(
			[
				{"item_code": "_Test EInv Service"},
				{"item_code": "_Test EInv Zero", "item_tax_template": template.name},
			],
			taxes=[
				{"charge_type": "Actual", "account_head": self.output, "description": "VAT", "tax_amount": 5}
			],
			submit=True,
		)
		self.assertFalse(doc.uae_einvoice_log)
		html = lxml_html.fromstring(_print(doc, "UAE Tax Invoice"))
		for table in ("ei-items", "ei-breakdown"):
			rates = html.xpath(f'//table[@class="{table}"]//td[contains(text(), "%")]/text()')
			self.assertEqual(rates, ["5%", "0%"])
		self.assertEqual(html.xpath('//tr[@class="ei-payable"]/td[last()]/text()'), ["205.00"])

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
				html = frappe.get_print("Sales Invoice", doc.name, print_format="UAE Tax Invoice", doc=doc)
				self.assertIn(f">{paid}<", html.partition("Less paid")[2].partition("</tr>")[0])
				if write_off:
					self.assertIn(">10.00<", html.partition("Less write-off")[2].partition("</tr>")[0])
				else:
					self.assertNotIn("Less write-off", html)
				self.assertIn(">0.00<", html.partition("Total Payable")[2].partition("</tr>")[0])
