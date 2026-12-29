import itertools
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.tests import (
	configure_vat_settings,
	create_submitted_purchase_invoice,
	enable_einvoicing,
	get_uae_test_company,
	get_unique_test_date,
	make_item,
	make_purchase_invoice,
	make_usd_party_account,
)
from uae_compliance.uae_compliance.einvoice import reconciliation as recon
from uae_compliance.uae_compliance.report.uae_purchase_reconciliation import (
	uae_purchase_reconciliation as report,
)

_suppliers = itertools.count(1)


class TestComparing(FrappeTestCase):
	def test_bill_numbers_are_normalized(self):
		self.assertEqual(recon.normalize_bill_no(" inv/0012 "), "INV0012")
		self.assertEqual(recon.normalize_bill_no("0012"), "12")
		self.assertEqual(recon.normalize_bill_no("000"), "000")
		self.assertTrue(recon.bill_numbers_match("INV/0012", "inv-0012"))
		self.assertFalse(recon.bill_numbers_match("", ""))

	def test_close_bill_numbers(self):
		self.assertTrue(recon.bill_numbers_are_close("INV-12", "2026/INV-12"))
		self.assertTrue(recon.bill_numbers_are_close("INVOICE12345", "INVOICE12346"))
		self.assertFalse(recon.bill_numbers_are_close("A1", "B2"))
		self.assertFalse(recon.bill_numbers_are_close("12", "ABC12"))
		self.assertFalse(recon.bill_numbers_are_close(None, "12"))

	def test_amounts_are_compared_together(self):
		received = {"taxable": 1000, "tax": 50}
		self.assertTrue(recon.amounts_are_close(received, {"taxable": 1000.5, "tax": 50.5}))
		self.assertFalse(recon.amounts_are_close(received, {"taxable": 1000.6, "tax": 50.6}))
		self.assertTrue(recon.amounts_are_close({"taxable": -1000, "tax": -50}, {"taxable": 1000, "tax": 50}))

	def test_dates(self):
		self.assertTrue(recon.dates_are_close("2026-10-01", "2026-10-11"))
		self.assertFalse(recon.dates_are_close("2026-10-01", "2026-10-12"))
		self.assertFalse(recon.dates_are_close(None, "2026-10-12"))


class ReconciliationTestCase(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		self.output, self.input = configure_vat_settings(self.company)
		self.supplier = f"_Test Recon Supplier {next(_suppliers)}"
		self.today = frappe.utils.today()

	def invoice(self, bill_no="INV/0012", rate=1000, vat=True, **kwargs):
		taxes = [(self.input, 5, "Add")] if vat else []
		return create_submitted_purchase_invoice(
			[{"rate": rate}],
			taxes=taxes,
			supplier=self.supplier,
			bill_no=bill_no,
			bill_date=kwargs.pop("bill_date", self.today),
			posting_date=kwargs.pop("posting_date", self.today),
			**kwargs,
		)

	def received(self, number="INV-0012", taxable=1000, tax=50, date=None, kind="Invoice", **kwargs):
		return frappe.get_doc(
			{
				"doctype": recon.LOG,
				"company": self.company,
				"direction": "Inbound",
				"status": "Delivered",
				"document_number": number,
				"document_type": kind,
				"document_date": date or self.today,
				"party_name": self.supplier,
				"supplier": self.supplier,
				"currency": "AED",
				"taxable_amount": taxable,
				"tax_amount": tax,
				"total_amount": taxable + tax,
				**kwargs,
			}
		).insert(ignore_permissions=True)

	def run_matching(self):
		return recon.run_matching(self.company, frappe.utils.add_days(self.today, -5), self.today)

	def rows(self):
		filters = frappe._dict(
			company=self.company, from_date=frappe.utils.add_days(self.today, -5), to_date=self.today
		)
		return [r for r in report.get_data(filters) if self.supplier in (r.get("supplier") or "")]

	def log_of(self, log):
		return frappe.get_doc(recon.LOG, log.name)


class TestDiscountedVAT(ReconciliationTestCase):
	def setUp(self):
		frappe.db.savepoint("discounted_purchase")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="discounted_purchase")
		super().setUp()
		self.today = frappe.utils.get_year_start(self.today, as_str=True)

	def test_match_uses_vat_after_discount(self):
		from frappe.client import get
		from frappe.desk.query_report import run

		from uae_compliance.uae_compliance.einvoice import inbound
		from uae_compliance.uae_compliance.einvoice.asp_clients.test_microvista import POST, TOKEN, reply
		from uae_compliance.uae_compliance.einvoice.registry import get_client

		frappe.get_doc(doctype="Supplier", supplier_name=self.supplier, uae_tin="1555555555").insert()
		doc = make_purchase_invoice(
			[{"rate": 1000}],
			taxes=[(self.input, 5, "Add")],
			supplier=self.supplier,
			bill_no="DISC-1",
			bill_date=self.today,
			posting_date=self.today,
		).insert()
		self.assertEqual(doc.taxes[0].tax_amount_after_discount_amount, 50)
		doc.apply_discount_on = "Grand Total"
		doc.discount_amount = 105
		doc.save()
		doc.submit()
		doc.reload()
		self.assertEqual((doc.net_total, doc.grand_total), (900, 945))
		tax = doc.taxes[0]
		self.assertEqual((tax.tax_amount, tax.tax_amount_after_discount_amount), (50, 45))

		frappe.db.set_value("Company", self.company, "uae_tin", "1234567890")
		enable_einvoicing(
			self.company,
			provider="Microvista",
			endpoint_url="https://sandbox-api-ae.microvistatech.com",
			client_id="test-id",
			client_secret="test-secret",
			extra_config=frappe.as_json({"client_code": "C123"}),
		)
		token_key = get_client(self.company)._token_key()
		frappe.cache.delete_value(token_key)
		self.addCleanup(frappe.cache.delete_value, token_key)
		header = {
			"invoiceMasterId": "discount-1",
			"invoiceNumber": doc.bill_no,
			"invoiceType": "380",
			"invoiceDate": frappe.utils.getdate(doc.bill_date).strftime("%d-%m-%Y"),
			"uuid": "discount",
			"sellerName": self.supplier,
			"sellerElectronicID": "1555555555",
			"buyerElectronicID": "0235:1234567890",
			"totalAmount": 900,
			"taxAmount": 45,
		}
		listing = reply({"data": {"paginationData": [header]}})
		detail = {
			"Invoice": {"InvoiceCurrencyCode": "UAE Dirham"},
			"InvoiceDetail": {
				"InvoiceTotalAmountWithoutTax": 900,
				"InvoiceTotalTaxAmount": 45,
				"InvoiceTotalAmountWithTax": 945,
				"AmountDueForPayment": 945,
			},
			"Items": [{}],
		}
		with patch(POST, side_effect=[reply(TOKEN), listing, reply({"data": detail}), listing]) as post:
			self.assertEqual(inbound.receive(self.company), 1)
			self.assertEqual(post.call_count, 3)
			self.assertEqual(inbound.receive(self.company), 0)
			self.assertEqual(post.call_count, 4)

		received = frappe.get_doc(recon.LOG, {"company": self.company, "provider_reference": "discount-1"})
		self.assertEqual(
			(received.taxable_amount, received.tax_amount, received.total_amount), (900, 45, 945)
		)
		self.assertEqual((received.provider, received.currency), ("Microvista", "AED"))
		period = (self.company, self.today, self.today)
		self.assertEqual(recon.get_unreconciled_input_vat(*period), (1, 45))
		recon.run_matching(*period)
		self.assertEqual(recon.get_unreconciled_input_vat(*period), (0, 0))

		filters = {"company": self.company, "from_date": self.today, "to_date": self.today}
		(row,) = run("UAE Purchase Reconciliation", filters)["result"]
		self.assertEqual((row["book_taxable"], row["book_tax"], row["differences"]), (900, 45, ""))
		log = get(recon.LOG, row["received"])
		self.assertEqual((log["match_status"], log["link_name"]), ("Exact Match", doc.name))
		self.assertEqual(get(recon.INVOICE, row["invoice"])["uae_reconciliation_status"], "Match Found")

	def test_foreign_purchase_and_return_keep_signed_invoice_currency_vat(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		enable_einvoicing(self.company)
		doc = self.invoice(
			currency="USD",
			conversion_rate=3.6725,
			credit_to=make_usd_party_account(self.company, "Payable"),
			apply_discount_on="Grand Total",
			discount_amount=105,
		)
		period = (self.company, self.today, self.today)
		count, amount = recon.get_unreconciled_input_vat(*period)
		self.assertEqual(count, 1)
		self.assertAlmostEqual(amount, 45 * 3.6725)

		credit = make_return_doc("Purchase Invoice", doc.name)
		credit.posting_date = self.today
		credit.set_posting_time = 1
		credit.insert()
		credit.submit()
		books = {b["name"]: b["tax"] for b in recon.get_books(*period)}
		self.assertEqual((books[doc.name], books[credit.name]), (45, -45))

	def test_only_tax_in_the_total_counts_with_its_sign(self):
		item = make_item("_Test Discount Stock Item")
		item.is_stock_item = 1
		item.save()
		for category, direction, discount, expected in (
			("Total", "Deduct", 95, -45),
			("Valuation", "Add", 100, 0),
			("Valuation and Total", "Add", 105, 45),
		):
			with self.subTest(category=category):
				doc = make_purchase_invoice(
					[{"item_code": item.name, "rate": 1000}],
					taxes=[(self.input, 5, direction)],
					supplier=self.supplier,
					posting_date=self.today,
					apply_discount_on="Grand Total",
					discount_amount=discount,
				)
				doc.taxes[0].category = category
				doc.insert()
				doc.submit()
				doc.reload()
				self.assertEqual(doc.taxes[0].category, category)
				books = recon.get_books(self.company, self.today, self.today)
				self.assertEqual(next(b["tax"] for b in books if b["name"] == doc.name), expected)


class TestMatching(ReconciliationTestCase):
	def test_an_exact_match_is_linked(self):
		book, log = self.invoice(), self.received()
		self.run_matching()

		log = self.log_of(log)
		self.assertEqual((log.match_status, log.link_name), ("Exact Match", book.name))
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", book.name, "uae_reconciliation_status"), "Match Found"
		)

	def test_a_different_way_of_writing_the_number_is_a_suggestion(self):
		self.invoice(bill_no="2026/INV-0012")
		log = self.received(number="INV-0012")
		self.run_matching()

		self.assertEqual(self.log_of(log).match_status, "Suggested Match")

	def test_a_date_far_apart_with_the_same_number_is_a_suggestion(self):
		book = self.invoice(bill_date=frappe.utils.add_days(self.today, -3))
		log = self.received(number="INV/0012", date=self.today)
		self.run_matching()

		log = self.log_of(log)
		self.assertEqual((log.match_status, log.link_name), ("Suggested Match", book.name))

	def test_amounts_beyond_the_tolerance_are_not_stored_as_a_match(self):
		self.invoice()
		log = self.received(taxable=1002, tax=50.1)
		self.run_matching()

		self.assertFalse(self.log_of(log).link_name)
		self.assertIn("Mismatch", [r["status"] for r in self.rows()])

	def test_small_differences_together_are_beyond_the_tolerance(self):
		self.invoice()
		log = self.received(taxable=1000.6, tax=50.6)
		self.run_matching()

		self.assertFalse(self.log_of(log).link_name)

	def test_a_credit_note_does_not_match_an_invoice(self):
		self.invoice()
		log = self.received(kind="Credit Note")
		self.run_matching()

		self.assertFalse(self.log_of(log).link_name)

	def test_each_document_is_claimed_once(self):
		self.invoice()
		first, second = self.received(), self.received()
		self.run_matching()

		linked = [self.log_of(first).link_name, self.log_of(second).link_name]
		self.assertEqual(len([name for name in linked if name]), 1)

	def test_an_invalid_e_invoice_is_not_matched_by_itself(self):
		self.invoice()
		log = self.received(status="Invalid", errors="Not addressed to this company")
		self.run_matching()

		self.assertFalse(self.log_of(log).link_name)

	def test_another_supplier_is_not_matched(self):
		self.invoice()
		other = frappe.get_doc({"doctype": "Supplier", "supplier_name": f"{self.supplier} Other"}).insert()
		log = self.received(supplier=other.name)
		self.run_matching()

		self.assertFalse(self.log_of(log).link_name)

	def test_a_reverse_charge_purchase_is_not_expected_to_have_an_e_invoice(self):
		book = self.invoice()
		frappe.db.set_value("Purchase Invoice", book.name, "uae_is_reverse_charge", 1)
		self.assertNotIn(
			book.name, [b["name"] for b in recon.get_books(self.company, self.today, self.today)]
		)


class TestActions(ReconciliationTestCase):
	def test_manual_link_releases_what_was_linked(self):
		first, second = self.invoice(), self.invoice(bill_no="OTHER")
		log = self.received()
		self.run_matching()
		self.assertEqual(self.log_of(log).link_name, first.name)

		recon.link_documents(log.name, second.name)
		self.assertEqual(
			(self.log_of(log).link_name, self.log_of(log).match_status), (second.name, "Manual Match")
		)
		self.assertFalse(frappe.db.get_value("Purchase Invoice", first.name, "uae_reconciliation_status"))

	def test_unlink_makes_both_unmatched(self):
		book, log = self.invoice(), self.received()
		self.run_matching()
		recon.unlink_documents([log.name])

		self.assertFalse(self.log_of(log).link_name)
		self.assertFalse(frappe.db.get_value("Purchase Invoice", book.name, "uae_reconciliation_status"))

	def test_ignoring_and_restoring(self):
		book, log = self.invoice(), self.received(number="XYZ", taxable=5000, tax=250)
		recon.ignore_documents([log.name], [book.name])
		self.assertEqual(self.log_of(log).recon_action, "Ignore")
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", book.name, "uae_reconciliation_status"), "Ignored"
		)
		self.assertEqual({r["status"] for r in self.rows()}, set())

		recon.restore_documents([log.name], [book.name])
		self.assertFalse(self.log_of(log).recon_action)
		self.assertEqual({r["status"] for r in self.rows()}, {"Only Received", "Only in Books"})

	def test_a_linked_document_cannot_be_ignored(self):
		book, log = self.invoice(), self.received()
		self.run_matching()

		self.assertRaises(frappe.ValidationError, recon.ignore_documents, [log.name], [])
		self.assertRaises(frappe.ValidationError, recon.ignore_documents, [], [book.name])

	def test_cancelling_the_invoice_releases_the_e_invoice(self):
		book, log = self.invoice(), self.received()
		self.run_matching()
		book.cancel()

		self.assertFalse(self.log_of(log).link_name)
		self.assertFalse(frappe.db.get_value("Purchase Invoice", book.name, "uae_reconciliation_status"))

	def test_an_ignored_e_invoice_is_not_matched(self):
		self.invoice()
		log = self.received()
		recon.ignore_documents([log.name], [])
		self.run_matching()

		self.assertFalse(self.log_of(log).link_name)

	def test_a_non_uae_company_is_refused(self):
		india = frappe.db.get_value("Company", {"country": "India"})
		self.assertRaises(frappe.ValidationError, recon.run_matching, india, self.today, self.today)


class TestReport(ReconciliationTestCase):
	def test_rows_by_status(self):
		matched_book, matched_log = self.invoice(), self.received()
		self.run_matching()

		self.received(number="ONLYREC-1", taxable=7000, tax=350)
		self.invoice(bill_no="ONLYBOOK-1", rate=3000)

		by_status = {}
		for row in self.rows():
			by_status.setdefault(row["status"], []).append(row)

		self.assertEqual(by_status["Exact Match"][0]["invoice"], matched_book.name)
		self.assertEqual(by_status["Exact Match"][0]["received"], matched_log.name)
		self.assertEqual(len(by_status["Only Received"]), 1)
		self.assertEqual(len(by_status["Only in Books"]), 1)

	def test_differences_are_named(self):
		self.invoice()
		self.received(taxable=1000, tax=50.5, date=frappe.utils.add_days(self.today, -2))
		self.run_matching()

		row = next(r for r in self.rows() if r["status"] == "Suggested Match")
		self.assertIn("Date", row["differences"])
		self.assertIn("VAT", row["differences"])


class TestVATReturnWarning(ReconciliationTestCase):
	def setUp(self):
		super().setUp()
		# A day of its own: test methods share one transaction, so a wider period would see the
		# invoices of the others.
		self.today = str(get_unique_test_date())

	def vat_return(self):
		return frappe.get_doc(
			{
				"doctype": "UAE VAT Return",
				"company": self.company,
				"from_date": self.today,
				"to_date": self.today,
			}
		)

	def unreconciled(self):
		return recon.get_unreconciled_input_vat(self.company, self.today, self.today)

	def test_no_warning_while_the_company_does_not_receive_e_invoices(self):
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		self.invoice()
		self.assertEqual(self.unreconciled(), (0, 0.0))

	def test_unmatched_input_vat_is_counted(self):
		enable_einvoicing(self.company)
		self.invoice()
		self.invoice(bill_no="NOVAT", vat=False)
		self.assertEqual(self.unreconciled(), (1, 50.0))

	def test_matched_and_ignored_invoices_are_not_counted(self):
		enable_einvoicing(self.company)
		matched, ignored = self.invoice(), self.invoice(bill_no="IGN-1")
		self.assertEqual(self.unreconciled(), (2, 100.0))
		self.received()
		recon.ignore_documents([], [ignored.name])
		self.run_matching()

		self.assertEqual(self.unreconciled(), (0, 0.0))
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", matched.name, "uae_reconciliation_status"), "Match Found"
		)

	def test_the_return_warns(self):
		enable_einvoicing(self.company)
		self.invoice()
		with patch("frappe.msgprint") as msgprint:
			self.vat_return().warn_if_input_vat_is_unreconciled()

		msgprint.assert_called_once()
		self.assertIn("no matching received e-invoice", msgprint.call_args.args[0])

	def test_the_return_does_not_warn_without_unmatched_invoices(self):
		enable_einvoicing(self.company)
		with patch("frappe.msgprint") as msgprint:
			self.vat_return().warn_if_input_vat_is_unreconciled()

		msgprint.assert_not_called()
