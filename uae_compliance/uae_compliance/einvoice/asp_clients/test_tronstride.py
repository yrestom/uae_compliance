from unittest.mock import MagicMock, patch

import frappe
import requests
from lxml import etree

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.uae_compliance.constants.einvoice import (
	STATUS_CLEARED,
	STATUS_DELIVERED,
	STATUS_REJECTED,
	STATUS_SUBMITTED,
)
from uae_compliance.uae_compliance.einvoice.asp_client import OutgoingDocument, ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients import tronstride_mapping as mapping
from uae_compliance.uae_compliance.einvoice.asp_clients.tronstride import (
	PAGE_SIZE,
	TronstrideASP,
	unwrap_document,
)
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderEnvironmentError, ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.inbound import parse_document
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.registry import get_provider_class
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase, _text

REQUEST = "uae_compliance.uae_compliance.einvoice.asp_clients.tronstride.requests.request"


def reply(body=None, status=200, content=b"", content_type="application/xml"):
	response = MagicMock()
	response.status_code = status
	response.headers = {"Content-Type": content_type}
	response.json.return_value = body
	response.content = content
	return response


def listing(rows):
	return reply({"einvoiceEntryResponseDTOS": rows, "meta": {"totalCount": len(rows)}})


class FakeTronstride:
	"""Answers by method and path, and remembers the calls."""

	def __init__(self, answers, **draft_changes):
		self.draft_changes = draft_changes
		self.answers = {("GET", "/companies/20"): reply({"einvoiceDefaultEnv": "SANDBOX"}), **answers}
		self.calls = []

	def __call__(self, method, url, **kwargs):
		path = url.split("/v1", 1)[1]
		self.calls.append((method, path, kwargs))
		if (method, path) == ("POST", "/eInvoiceEntry/createFull"):
			sent = kwargs["json"]
			due = sent["totalIncludingTax"] - sent.get("prepaidAmount", 0) + sent["roundingAmount"]
			self.answers[("GET", "/eInvoiceEntry/7")] = reply(
				{
					"id": 7,
					"status": "DRAFT",
					"taxStatus": "NOT_INITIATED",
					"environment": "SANDBOX",
					"taxAmount": sent["taxAmount"],
					"totalIncludingTax": sent["totalIncludingTax"],
					"payableAmount": round(due, 2),
					**self.draft_changes,
				}
			)
		answer = self.answers[(method, path)]
		return answer.pop(0) if isinstance(answer, list) else answer

	def paths(self):
		return [f"{method} {path}" for method, path, _kwargs in self.calls]

	def sent(self, method, path):
		return next(kwargs for m, p, kwargs in self.calls if (m, p) == (method, path))


def fake_submission(answers=None, **draft_changes):
	return FakeTronstride(
		{
			("GET", "/eInvoiceEntry"): listing([]),
			("POST", "/eInvoiceEntry/createFull"): reply({"success": True, "entryId": 7}),
			("PUT", "/eInvoiceEntry/7"): reply({"id": 7, "status": "SUBMITTED"}),
			**(answers or {}),
		},
		**draft_changes,
	)


class TestTronstride(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		self.provider = TronstrideASP(
			ProviderConfig(
				company=self.company,
				environment="Sandbox",
				endpoint_url="https://tronstride.example/external/api/v1",
				client_id="20",
				client_secret="key",
			)
		)

	def document(self, **kwargs):
		doc = self.invoice(submit=True, **kwargs)
		xml, _summary, model = build_document(doc)
		return OutgoingDocument(number=doc.name, uuid="u-1", xml=xml, model=model)

	# ---------------------------------------------------------------- connection

	def test_the_key_goes_in_the_header(self):
		fake = fake_submission()
		with patch(REQUEST, fake):
			self.provider.validate_credentials()

		self.assertEqual(fake.sent("GET", "/companies/20")["headers"], {"X-API-KEY": "key"})

	def test_transient_failures_are_distinguished(self):
		for outcome, error in (
			(requests.Timeout(), GatewayTimeoutError),
			(requests.ConnectionError("down"), ServiceProviderError),
			(reply(status=429), ServiceProviderLimitExceededError),
			(reply({"errorKey": "Forwarding failed"}, status=500), ServiceProviderError),
			(reply({"errorKey": "Invalid API key"}, status=401), ServiceProviderError),
		):
			effect = outcome if isinstance(outcome, Exception) else None
			with patch(REQUEST, side_effect=effect, return_value=outcome):
				self.assertRaises(error, self.provider._request, "GET", "/companies/20")

	def test_a_refusal_is_final_and_carries_the_rule(self):
		body = {"success": False, "error": "[ibr-167-ae] vatExemptReasonCode is mandatory"}
		with patch(REQUEST, return_value=reply(body, status=400)):
			with self.assertRaisesRegex(ProviderRejectedError, "ibr-167-ae"):
				self.provider._request("POST", "/eInvoiceEntry/createFull")

	def test_a_refusal_that_is_not_an_object_still_raises_the_refusal(self):
		for body in (["bad"], "bad", None):
			with patch(REQUEST, return_value=reply(body, status=400)):
				with self.assertRaisesRegex(ProviderRejectedError, "HTTP 400"):
					self.provider._request("GET", "/eInvoiceEntry")

	def test_a_refusal_about_the_account_is_retried(self):
		for key in ("document.limit.exist", "document.plan.missing"):
			body = {"success": False, "errorKey": key}
			for answer in (reply(body), reply(body, status=400)):
				with patch(REQUEST, return_value=answer):
					self.assertRaises(
						ServiceProviderLimitExceededError,
						self.provider._request,
						"POST",
						"/eInvoiceEntry/createFull",
					)

	def test_a_json_answer_is_not_a_downloaded_file(self):
		answer = reply({"success": False, "errorKey": "Document not found"}, content_type="application/json")
		with patch(REQUEST, return_value=answer):
			self.assertRaises(ProviderRejectedError, self.provider._download, "/print/orgxml/1", {})

	def test_a_failure_in_a_200_answer_is_a_refusal(self):
		body = {"success": False, "errors": [{"rule": "ibr-134-ae", "message": "Seller VAT missing"}]}
		with patch(REQUEST, return_value=reply(body)):
			with self.assertRaisesRegex(ProviderRejectedError, "ibr-134-ae: Seller VAT missing"):
				self.provider._request("POST", "/eInvoiceEntry/peppol/create-from-xml")

	def test_the_client_id_must_be_the_company_number(self):
		self.provider.config.client_id = "ACME"
		self.assertRaises(ProviderEnvironmentError, self.provider.validate_credentials)

	# ---------------------------------------------------------------- submit

	def test_an_invoice_is_made_as_a_draft_checked_and_submitted(self):
		document = self.document()
		fake = fake_submission()
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.provider_reference, "7")
		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(result.processing_details, "Processing")
		self.assertEqual(
			fake.paths(),
			[
				"GET /eInvoiceEntry",
				"GET /companies/20",
				"POST /eInvoiceEntry/createFull",
				"GET /eInvoiceEntry/7",
				"PUT /eInvoiceEntry/7",
			],
		)
		sent = fake.sent("POST", "/eInvoiceEntry/createFull")["json"]
		self.assertEqual(sent["companyId"], 20)
		self.assertEqual(sent["documentId"], document.number)
		self.assertEqual(sent["environment"], "SANDBOX")
		self.assertEqual(sent["payableAmount"], document.model["totals"]["payable"])
		self.assertEqual(fake.sent("PUT", "/eInvoiceEntry/7")["json"], {"id": 7, "status": "SUBMITTED"})

	def submit_invoice(self, doc):
		xml, _, model = build_document(doc)
		document = OutgoingDocument(number=doc.name, uuid=doc.uae_einvoice_uuid, xml=xml, model=model)
		fake = fake_submission()
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")
		self.assertEqual(result.status, STATUS_SUBMITTED)
		return etree.fromstring(xml), fake.sent("POST", "/eInvoiceEntry/createFull")["json"]

	def test_advance_and_payable_match_xml_in_invoice_currency(self):
		aed = self.invoice([{"item_code": "_Test EInv Service", "rate": 7500}])
		usd = self.invoice([{"item_code": "_Test EInv Service", "rate": 99.50}])
		usd.currency = "USD"
		usd.conversion_rate = 3.6725
		usd.disable_rounded_total = 0
		usd.rounded_total = 104
		for doc, account_currency, allocated, total, prepaid, due in (
			(aed, "AED", 0, 7875, 0, 7875),
			(aed, "AED", 7875, 7875, 7875, 0),
			(usd, "AED", 36.73, 104.48, 10, 94),
			(usd, "USD", 104, 104.48, 104, 0),
		):
			with self.subTest(currency=doc.currency, allocated=allocated):
				doc.party_account_currency = account_currency
				doc.total_advance = allocated
				xml, sent = self.submit_invoice(doc)
				self.assertEqual(sent["documentCurrencyCode"], doc.currency)
				self.assertEqual(sent["totalIncludingTax"], total)
				self.assertEqual(sent["payableAmount"], due)
				self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount"), f"{total:.2f}")
				self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount"), f"{due:.2f}")
				if prepaid:
					self.assertEqual(sent["prepaidAmount"], prepaid)
					self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PrepaidAmount"), f"{prepaid:.2f}")
				else:
					self.assertNotIn("prepaidAmount", sent)
					self.assertIsNone(_text(xml, "cac:LegalMonetaryTotal/cbc:PrepaidAmount"))
				if doc.currency == "USD":
					self.assertEqual(sent["roundingAmount"], -0.48)
					self.assertEqual(_text(xml, "cac:LegalMonetaryTotal/cbc:PayableRoundingAmount"), "-0.48")

	def test_the_entries_of_the_invoice_date_are_listed(self):
		document = self.document()
		fake = fake_submission()
		with patch(REQUEST, fake):
			self.provider.submit(document, "LOG-1")

		params = fake.sent("GET", "/eInvoiceEntry")["params"]
		self.assertEqual(params["type"], "OUTBOUND")
		self.assertEqual(params["companyId"], 20)
		self.assertLessEqual(params["startDate"], document.model["issue_date"])
		self.assertGreaterEqual(params["endDate"], document.model["issue_date"])

	def test_production_accepts_a_live_company(self):
		document = self.document()
		self.provider.config.environment = "Production"
		fake = fake_submission(
			{("GET", "/companies/20"): reply({"einvoiceDefaultEnv": "LIVE"})}, environment="LIVE"
		)
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(fake.sent("POST", "/eInvoiceEntry/createFull")["json"]["environment"], "LIVE")

	def test_default_is_rechecked_before_creating_or_overwriting_a_draft(self):
		document = self.document()
		held = {"id": 7, "documentId": document.number, "status": "DRAFT"}
		for setting, expected, changed, rows in (
			("Sandbox", "SANDBOX", "LIVE", []),
			("Production", "LIVE", "SANDBOX", [held]),
		):
			self.provider.config.environment = setting
			fake = fake_submission(
				{
					("GET", "/eInvoiceEntry"): listing(rows),
					("GET", "/companies/20"): [
						reply({"einvoiceDefaultEnv": env}) for env in (expected, changed)
					],
				}
			)
			with self.subTest(setting=setting), patch(REQUEST, fake):
				self.provider.validate_credentials()
				with self.assertRaisesRegex(ProviderEnvironmentError, f"{changed}.*{expected}"):
					self.provider.submit(document, "LOG-1")
				self.assertEqual(
					fake.paths(), ["GET /companies/20", "GET /eInvoiceEntry", "GET /companies/20"]
				)

	def test_an_unverified_company_stops_the_write_without_rejecting_the_invoice(self):
		document = self.document()
		for answer in (
			reply({}),
			reply(None),
			reply({"einvoiceDefaultEnv": "private"}),
			reply({"error": "private"}, status=404),
		):
			fake = fake_submission({("GET", "/companies/20"): answer})
			with patch(REQUEST, fake), self.assertRaises(ProviderEnvironmentError) as caught:
				self.provider.submit(document, "LOG-1")

			self.assertNotIn("private", str(caught.exception))
			self.assertEqual(fake.paths(), ["GET /eInvoiceEntry", "GET /companies/20"])

	def test_differing_totals_stop_before_submitting(self):
		document = self.document()
		for field, message in (("taxAmount", "VAT"), ("payableAmount", "payable amount")):
			with self.subTest(field=field):
				fake = fake_submission(**{field: 1})
				with patch(REQUEST, fake), self.assertRaisesRegex(ProviderRejectedError, message):
					self.provider.submit(document, "LOG-1")
				self.assertNotIn("PUT /eInvoiceEntry/7", fake.paths())

	def test_an_entry_in_the_wrong_environment_is_not_submitted(self):
		document = self.document()
		fake = fake_submission(environment="LIVE")
		with patch(REQUEST, fake):
			with self.assertRaisesRegex(ProviderRejectedError, "different environment.*LIVE"):
				self.provider.submit(document, "LOG-1")

		self.assertNotIn("PUT /eInvoiceEntry/7", fake.paths())

	def test_a_retry_finds_the_submitted_entry_instead_of_making_another(self):
		document = self.document()
		held = {
			"id": 7,
			"documentId": document.number,
			"status": "DELIVERED",
			"taxStatus": "REPORTING_INITIATED",
		}
		fake = FakeTronstride({("GET", "/eInvoiceEntry"): listing([held])})
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.provider_reference, "7")
		self.assertEqual(result.status, STATUS_DELIVERED)
		self.assertEqual(result.processing_details, "Awaiting FTA Confirmation")
		self.assertEqual(fake.paths(), ["GET /eInvoiceEntry"])

	def test_a_failed_entry_is_overwritten(self):
		document = self.document()
		held = {"id": 7, "documentId": document.number, "status": "VALIDATION_FAILED"}
		fake = fake_submission({("GET", "/eInvoiceEntry"): listing([held])})
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertIn("POST /eInvoiceEntry/createFull", fake.paths())

	def test_another_document_that_matches_the_search_is_not_ours(self):
		document = self.document()
		other = {"id": 9, "documentId": document.number + "-2", "status": "DELIVERED"}
		fake = fake_submission({("GET", "/eInvoiceEntry"): listing([other])})
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.provider_reference, "7")

	def test_a_credit_note_names_its_invoice(self):
		model = self.document().model
		model.update(type_code="381", payment_means_code=None)
		model["credit_note"] = {
			"reason_code": "DL8.61.1.D",
			"preceding_number": "SINV-1",
			"preceding_date": "2026-01-05",
		}
		payload = mapping.invoice_payload(model, 20, "SANDBOX")

		self.assertEqual(payload["originalInvoiceReference"], "SINV-1")
		self.assertEqual(payload["originalInvoiceReferenceDate"], "2026-01-05")
		self.assertEqual(payload["creditNoteReasonCode"], "DL8.61.1.D")
		self.assertEqual(payload["invoiceTypeCode"], "381")
		self.assertNotIn("payments", payload)

	def test_foreign_currency_sends_the_rate_and_the_dirham_totals(self):
		model = self.document().model
		model.update(currency="USD", tax_currency="AED", exchange_rate=3.6725)
		model["totals"].update(tax_total_aed=18.36, tax_inclusive_aed=385.61)
		payload = mapping.invoice_payload(model, 20, "SANDBOX")

		self.assertEqual(payload["taxCurrencyCode"], "AED")
		self.assertEqual(payload["exchangeRate"], 3.6725)
		self.assertEqual(payload["vatInAccountingCurrency"], 18.36)
		self.assertEqual(payload["totalInLocalCurrency"], 385.61)

	def test_the_registration_type_is_sent_as_its_code(self):
		model = self.document().model
		model["seller"].update(legal_type="Trade License", authority="Dubai Economy")
		model["buyer"].update(legal_type="Passport", authority="ignored", passport_country="IN")
		payload = mapping.invoice_payload(model, 20, "SANDBOX")

		self.assertEqual(payload["sellerLegalRegistrationType"], "TL")
		self.assertEqual(payload["sellerLegalRegistrationAuthority"], "Dubai Economy")
		self.assertEqual(payload["buyerLegalRegistrationType"], "PAS")
		self.assertEqual(payload["buyerLegalRegistrationAuthority"], "IN")

	def test_tronstride_routes_deemed_supply_using_the_transaction_type(self):
		_, sale = self.submit_invoice(self.invoice())
		self.assertEqual(sale["buyerOtherId"], "1987654321")
		self.assertEqual(sale["customerParticipantId"], "0235:1987654321")

		for tin in ("1987654321", ""):
			with self.subTest(tin=tin):
				frappe.db.set_value("Customer", "_Test UAE Customer", "uae_tin", tin)
				xml, sent = self.submit_invoice(self.invoice(uae_is_deemed_supply=1))
				self.assertEqual(
					_text(xml, "cac:AccountingCustomerParty/cac:Party/cbc:EndpointID"), "9900000097"
				)
				self.assertEqual(sent["invoiceTransactionType"], "01000000")
				self.assertNotIn("customerParticipantId", sent)
				self.assertNotIn("9900000097", str(sent))
				if tin:
					self.assertEqual(sent["buyerOtherId"], tin)
				else:
					self.assertNotIn("buyerOtherId", sent)

	def test_a_buyer_without_a_tin_is_not_given_a_participant_id(self):
		model = self.document().model
		model["buyer"]["endpoint"] = "9900000098"
		payload = mapping.invoice_payload(model, 20, "SANDBOX")

		self.assertNotIn("customerParticipantId", payload)
		self.assertNotIn("buyerOtherId", payload)
		self.assertTrue(payload["supplierParticipantId"].startswith("0235:"))

	def test_exempt_lines_carry_a_reason_and_a_zero_tax_amount(self):
		invoice = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 100, "qty": 1}], submit=True)
		_xml, _summary, model = build_document(invoice)
		line = mapping.invoice_payload(model, 20, "SANDBOX")["lines"][0]

		self.assertEqual(line["taxCategory"], "E")
		self.assertTrue(line["vatExemptReasonCode"])
		self.assertEqual(line["lineTaxAmount"], 0)
		self.assertNotIn("taxRatePercent", line)

	# ---------------------------------------------------------------- status

	def test_reporting_and_delivery_have_independent_outcomes(self):
		for delivery, tax, expected, action in (
			("DELIVERED", "NOT_INITIATED", "Delivery Confirmed", None),
			("DELIVERED", "REPORTING_INITIATED", "Awaiting FTA Confirmation", None),
			("ACKNOWLEDGED", "REPORTING_CONFIRMED", "Report Received — Awaiting Final Confirmation", None),
			("SENDING", "ACKNOWLEDGED", "Tax Reporting Confirmed", None),
			("DELIVERED", "TDD_TRANSMISSION_FAILED", "Review Required", True),
			("TRANSMISSION_FAILED", "NOT_INITIATED", "Review Required", True),
			("VALIDATION_FAILED", "REPORTING_INITIATED", "Awaiting FTA Confirmation", True),
			("SUBMITTED", "WITHDRAW_INITIATED", "Review Required", True),
			("SUBMITTED", "TDD_VALIDATION_FAILED", "Correction Required", True),
		):
			entry = {"status": delivery, "taxStatus": tax}
			with (
				self.subTest(entry=entry),
				patch.object(self.provider, "validate_environment"),
				patch.object(self.provider, "_request", return_value=entry),
			):
				result = self.provider.get_status("7")
				self.assertEqual((result.processing_details, result.action_required), (expected, action))
				if action:
					self.assertTrue(result.detail)
					self.assertNotIn("is retrying", result.detail)

	def test_status_mapping(self):
		cases = (
			({"status": "DRAFT"}, STATUS_SUBMITTED),
			({"status": "SENDING", "taxStatus": "NOT_INITIATED"}, STATUS_SUBMITTED),
			({"status": "DELIVERED", "taxStatus": "REPORTING_INITIATED"}, STATUS_DELIVERED),
			({"status": "ACKNOWLEDGED", "taxStatus": "REPORTING_CONFIRMED"}, STATUS_DELIVERED),
			({"status": "ACKNOWLEDGED", "taxStatus": "ACKNOWLEDGED"}, STATUS_CLEARED),
			# A buyer that is not on Peppol is reported to the FTA and never acknowledges.
			({"status": "SENDING", "taxStatus": "ACKNOWLEDGED"}, STATUS_CLEARED),
			({"status": "VALIDATION_FAILED", "errorLog": "ibr-1"}, STATUS_REJECTED),
			({"status": "REJECTED"}, STATUS_REJECTED),
			({"status": "DELIVERED", "taxStatus": "REJECTED"}, STATUS_REJECTED),
			({"status": "TRANSMISSION_FAILED"}, STATUS_SUBMITTED),
		)
		for entry, expected in cases:
			self.assertEqual(mapping.map_status(entry)[0], expected, entry)

	def test_a_rejection_carries_its_reason(self):
		status, detail = mapping.map_status({"status": "REJECTED", "rejectionReason": "Buyer unknown"})
		self.assertEqual((status, detail), (STATUS_REJECTED, "Buyer unknown"))

	def test_environment_failure_stops_status_fetch_and_webhook_registration(self):
		for method, args in (
			(self.provider.get_status, ("7",)),
			(self.provider.fetch_inbound, ()),
			(self.provider.register_webhook, (self.URL,)),
		):
			for outcome in (reply({"einvoiceDefaultEnv": "LIVE"}), requests.Timeout()):
				with self.subTest(method=method.__name__), patch(REQUEST, side_effect=[outcome]) as request:
					self.assertRaises(ProviderEnvironmentError, method, *args)
					request.assert_called_once()
					self.assertEqual(request.call_args.args[0], "GET")
					self.assertTrue(request.call_args.args[1].endswith("/companies/20"))

	def test_get_status_reads_the_entry(self):
		fake = FakeTronstride(
			{
				("GET", "/eInvoiceEntry/7"): reply(
					{"id": 7, "status": "ACKNOWLEDGED", "taxStatus": "ACKNOWLEDGED"}
				)
			}
		)
		with patch(REQUEST, fake):
			result = self.provider.get_status("7")

		self.assertEqual(result.status, STATUS_CLEARED)

	# ---------------------------------------------------------------- webhooks

	URL = "https://site.example/api/method/x?setting=ROW"

	def subscription(self, **changes):
		return {
			"id": 5,
			"environment": "SANDBOX",
			"url": self.URL,
			"status": "PENDING_VERIFICATION",
			**changes,
		}

	def test_a_new_subscription_is_made_for_the_environment_with_the_events(self):
		fake = FakeTronstride(
			{
				("GET", "/webhookSubscriptions"): reply({"subscriptions": [], "success": True}),
				("POST", "/webhookSubscriptions"): reply(
					{**self.subscription(), "secret": "whsec_new", "success": True}
				),
			}
		)
		with patch(REQUEST, fake):
			secret, _tested = self.provider.register_webhook(self.URL)

		self.assertEqual(secret, "whsec_new")
		sent = fake.sent("POST", "/webhookSubscriptions")["json"]
		self.assertEqual((sent["companyId"], sent["environment"], sent["url"]), (20, "SANDBOX", self.URL))
		self.assertIn("invoice.received", sent["eventTypes"])
		self.assertEqual((self.provider.webhook_id, self.provider.webhook_active), (5, False))

	def test_the_subscription_for_the_address_gets_a_new_secret(self):
		fake = FakeTronstride(
			{
				("GET", "/webhookSubscriptions"): reply(
					{"subscriptions": [self.subscription(status="ACTIVE")]}
				),
				("POST", "/webhookSubscriptions/5/rotateSecret"): reply(
					{**self.subscription(status="ACTIVE"), "secret": "whsec_rotated", "success": True}
				),
			}
		)
		with patch(REQUEST, fake):
			secret, _tested = self.provider.register_webhook(self.URL)

		self.assertEqual(secret, "whsec_rotated")
		self.assertNotIn("POST /webhookSubscriptions", fake.paths())
		self.assertTrue(self.provider.webhook_active)

	def test_a_subscription_for_another_address_is_not_touched(self):
		other = self.subscription(url="https://elsewhere.example/hook")
		fake = FakeTronstride({("GET", "/webhookSubscriptions"): reply({"subscriptions": [other]})})
		with patch(REQUEST, fake), self.assertRaisesRegex(ProviderRejectedError, "elsewhere.example"):
			self.provider.register_webhook(self.URL)

		self.assertEqual(fake.paths(), ["GET /companies/20", "GET /webhookSubscriptions"])

	def test_a_subscription_of_the_other_environment_is_not_in_the_way(self):
		live = self.subscription(environment="LIVE", url="https://elsewhere.example/hook")
		fake = FakeTronstride(
			{
				("GET", "/webhookSubscriptions"): reply({"subscriptions": [live]}),
				("POST", "/webhookSubscriptions"): reply(
					{**self.subscription(), "secret": "s", "success": True}
				),
			}
		)
		with patch(REQUEST, fake):
			self.provider.register_webhook(self.URL)

		self.assertIn("POST /webhookSubscriptions", fake.paths())

	def test_a_pending_subscription_is_verified_and_tested(self):
		self.provider.webhook_id, self.provider.webhook_active = 5, False
		fake = FakeTronstride(
			{
				("POST", "/webhookSubscriptions/5/verify"): reply({"success": True}),
				("POST", "/webhookSubscriptions/5/test"): reply({"success": True, "httpStatus": 200}),
			}
		)
		with patch(REQUEST, fake):
			tested = self.provider.verify_webhook()

		self.assertEqual(
			fake.paths(), ["POST /webhookSubscriptions/5/verify", "POST /webhookSubscriptions/5/test"]
		)
		self.assertIn("200", tested)

	def test_an_active_subscription_is_only_tested(self):
		self.provider.webhook_id, self.provider.webhook_active = 5, True
		fake = FakeTronstride({("POST", "/webhookSubscriptions/5/test"): reply({"success": True})})
		with patch(REQUEST, fake):
			self.provider.verify_webhook()

		self.assertEqual(fake.paths(), ["POST /webhookSubscriptions/5/test"])

	def test_a_failed_verification_carries_tronstrides_reason(self):
		self.provider.webhook_id, self.provider.webhook_active = 5, False
		body = {"success": False, "errorKey": "endpoint.returned.405", "httpStatus": 405}
		with patch(REQUEST, return_value=reply(body)):
			with self.assertRaisesRegex(ProviderRejectedError, "endpoint.returned.405"):
				self.provider.verify_webhook()

	# ---------------------------------------------------------------- inbound

	def test_inbound_skips_known_entries_and_fetches_the_document(self):
		fake = FakeTronstride(
			{
				("GET", "/eInvoiceEntry"): listing([{"id": 1}, {"id": 2}]),
				("GET", "/print/orgxml/2"): reply(content=b"<Invoice/>"),
			}
		)
		with patch(REQUEST, fake):
			documents = self.provider.fetch_inbound({"1"})

		self.assertEqual([d.provider_reference for d in documents], ["2"])
		self.assertEqual(documents[0].xml, b"<Invoice/>")
		self.assertEqual(fake.sent("GET", "/eInvoiceEntry")["params"]["type"], "INBOUND")
		self.assertEqual(fake.sent("GET", "/print/orgxml/2")["params"], {"fileName": "inbound_receive"})

	def test_a_document_in_a_peppol_envelope_is_unwrapped(self):
		document = self.document()
		wrapped = (
			b'<StandardBusinessDocument xmlns="http://www.unece.org/cefact/namespaces/StandardBusinessDocumentHeader">'
			b"<StandardBusinessDocumentHeader/>"
			+ document.xml.split(b"?>", 1)[1]
			+ b"</StandardBusinessDocument>"
		)
		unwrapped = unwrap_document(wrapped)

		self.assertEqual(parse_document(unwrapped)["number"], document.number)
		self.assertEqual(unwrap_document(document.xml), document.xml)
		self.assertEqual(unwrap_document(b"not xml"), b"not xml")

	def test_an_entry_whose_document_is_not_ready_is_left_for_the_next_poll(self):
		fake = FakeTronstride(
			{
				("GET", "/eInvoiceEntry"): [listing([{"id": 3}]), listing([])],
				("GET", "/print/orgxml/3"): reply({"errorKey": "Document not found"}, status=404),
			}
		)
		with patch(REQUEST, fake):
			self.assertEqual(self.provider.fetch_inbound(), [])
			self.assertEqual(self.provider.inbound_failures, 1)
			self.assertEqual(self.provider.fetch_inbound(), [])
			self.assertEqual(self.provider.inbound_failures, 0)

	def test_listings_are_read_page_by_page(self):
		pages = [
			reply({"einvoiceEntryResponseDTOS": [{"id": 1}], "meta": {"totalCount": PAGE_SIZE + 1}}),
			reply({"einvoiceEntryResponseDTOS": [{"id": 2}], "meta": {"totalCount": PAGE_SIZE + 1}}),
		]
		with patch(REQUEST, side_effect=pages) as request:
			rows = list(self.provider._entries({}, ("2026-01-01", "2026-01-02")))

		self.assertEqual([row["id"] for row in rows], [1, 2])
		self.assertEqual(request.call_args.kwargs["params"]["page"], 1)

	def test_the_provider_is_registered(self):
		self.assertIs(get_provider_class("Tronstride"), TronstrideASP)
