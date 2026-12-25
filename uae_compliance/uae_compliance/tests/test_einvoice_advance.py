import json
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from lxml import etree

from uae_compliance.tests import disable_einvoicing, enable_einvoicing
from uae_compliance.uae_compliance.einvoice import pipeline
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import to_payload
from uae_compliance.uae_compliance.einvoice.asp_clients.test_tronstride import REQUEST, fake_submission, reply
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase, _find, _text
from uae_compliance.uae_compliance.einvoice.validators import validate_xml


class TestEInvoiceAdvance(EInvoiceTestCase):
	def test_retry_keeps_the_allocated_advance_after_a_later_payment(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "qty": 10, "rate": 750}], uae_invoice_type="Tax Invoice"
		)
		previous = enable_einvoicing(
			self.company,
			provider="Tronstride",
			endpoint_url="https://tronstride.example/external/api/v1",
			client_id="20",
			client_secret="key",
		)
		self.addCleanup(disable_einvoicing, self.company, previous)
		cash = frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Cash", "is_group": 0}
		)
		advance = get_payment_entry(doc.doctype, doc.name, bank_account=cash)
		advance.set("references", [])
		advance.posting_date = self.date
		advance.paid_amount = advance.received_amount = 300
		advance.insert().submit()

		doc.set_advances()
		for row in doc.advances:
			row.allocated_amount = 300 if row.reference_name == advance.name else 0
		doc.save()
		with patch("frappe.enqueue"):
			doc.submit()
		doc.reload()
		self.assertEqual((doc.grand_total, doc.total_advance, doc.outstanding_amount), (7875, 300, 7575))

		log = pipeline.get_log(doc.name)
		self.assertEqual((log.status, log.total_amount, log.tax_amount), ("Generated", 7875, 375))
		detail = to_payload(json.loads(log.payload))["invoiceDetail"]
		self.assertEqual(detail["invoiceTotalAmountWithTax"], 7875)
		self.assertEqual((detail["paidAmount"], detail["amountDueForPayment"]), (300, 7575))
		xml = etree.fromstring(log.xml.encode())
		self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount"), "7875.00")
		self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PrepaidAmount"), "300.00")
		self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount"), "7575.00")
		_find(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount")[0].text = "7875.00"
		self.assertIn("amount payable", " ".join(validate_xml(etree.tostring(xml))))

		first = fake_submission({("PUT", "/eInvoiceEntry/7"): reply(status=503)})
		with patch(REQUEST, first):
			pipeline.submit_log(log.name)
		self.assertEqual(log.reload().status, "Generated")
		self.assertIn("HTTP 503", log.errors)
		sent = first.sent("POST", "/eInvoiceEntry/createFull")["json"]
		self.assertEqual(
			(sent["totalIncludingTax"], sent["prepaidAmount"], sent["payableAmount"]), (7875, 300, 7575)
		)

		payment = get_payment_entry(doc.doctype, doc.name, bank_account=cash)
		payment.posting_date = self.date
		payment.insert().submit()
		self.assertEqual(doc.reload().outstanding_amount, 0)
		# Cancelling the original payment also changes total_advance on the posted invoice.
		advance.reload().cancel()
		self.assertEqual(doc.reload().total_advance, 0)
		retry = fake_submission()
		with patch(REQUEST, retry):
			pipeline.retry_log(log.name)
		self.assertEqual(log.reload().status, "Submitted")
		self.assertEqual(retry.sent("POST", "/eInvoiceEntry/createFull")["json"], sent)
		xml = etree.fromstring(log.xml.encode())
		self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount"), "7875.00")
		self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PrepaidAmount"), "300.00")
		self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount"), "7575.00")
		self.assertEqual(to_payload(json.loads(log.payload))["invoiceDetail"], detail)

	def test_advance_uses_invoice_currency_and_includes_rounding(self):
		doc = self.invoice([{"item_code": "_Test EInv Service", "rate": 99.50}])
		doc.currency = "USD"
		doc.conversion_rate = 3.6725
		doc.disable_rounded_total = 0
		doc.rounded_total = 104
		for currency, advance, expected, due in (
			("AED", 0, 0, 104),
			("AED", 36.73, 10, 94),
			("USD", 104, 104, 0),
		):
			with self.subTest(currency=currency, advance=advance):
				doc.party_account_currency = currency
				doc.total_advance = advance
				xml, summary, model = build_document(doc)
				self.assertEqual(validate_xml(xml), [])
				self.assertEqual(summary["payable"], due)
				detail = to_payload(model)["invoiceDetail"]
				self.assertEqual(detail["amountDueForPayment"], due)
				if expected:
					self.assertEqual(detail["paidAmount"], expected)
					paid = _find(etree.fromstring(xml), "cac:LegalMonetaryTotal/cbc:PrepaidAmount")[0]
					self.assertEqual((paid.text, paid.get("currencyID")), (f"{expected:.2f}", "USD"))
				else:
					self.assertNotIn("paidAmount", detail)
					self.assertNotIn(b"PrepaidAmount", xml)
