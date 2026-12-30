import copy
from unittest.mock import MagicMock, patch

import frappe
import requests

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
from uae_compliance.uae_compliance.einvoice.asp_clients import omega_one_mapping as mapping
from uae_compliance.uae_compliance.einvoice.asp_clients.omega_one import OmegaOneASP
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase

REQUEST = "uae_compliance.uae_compliance.einvoice.asp_clients.omega_one.requests.request"


def reply(data=None, status=200, **body):
	response = MagicMock()
	response.status_code = status
	response.json.return_value = {"data": data, **body} if data is not None else body
	return response


def page(rows):
	return reply(rows, paging={"hasMore": False})


class FakeOmega:
	"""Answers by method and path, and remembers the calls."""

	def __init__(self, answers):
		self.answers = answers
		self.calls = []

	def __call__(self, method, url, **kwargs):
		path = url.split("/api/v1", 1)[1]
		self.calls.append((method, path, kwargs))
		answer = self.answers[(method, path)]
		return answer.pop(0) if isinstance(answer, list) else answer

	def paths(self):
		return [f"{method} {path}" for method, path, _kwargs in self.calls]


class TestOmegaOne(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		self.provider = OmegaOneASP(
			ProviderConfig(
				company=self.company,
				environment="Sandbox",
				endpoint_url="https://omega.example/api/v1",
				client_secret="mzk_key",
			)
		)

	def document(self):
		doc = self.invoice(submit=True)
		xml, _summary, model = build_document(doc)
		return OutgoingDocument(number=doc.name, uuid="u-1", xml=xml, model=model)

	def draft(self, document, **changes):
		totals = document.model["totals"]
		return {
			"id": 7,
			"status": "draft",
			"tallyStatus": "draft",
			"netAmount": totals["line_total"],
			"vatAmount": totals["tax_total"],
			"totalAmount": totals["tax_inclusive"],
			**changes,
		}

	def known_masters(self, document):
		buyer = document.model["buyer"]
		customer = {"id": 3, "name": buyer["legal_name"], "trn": buyer["trn"]}
		items = [{"id": i, "name": line["name"]} for i, line in enumerate(document.model["lines"])]
		return {
			("GET", "/customers"): page([customer]),
			("GET", "/items"): page(items),
		}

	# ---------------------------------------------------------------- connection

	def test_the_key_goes_in_the_header_and_the_idempotency_key_is_a_uuid(self):
		fake = FakeOmega({("POST", "/x"): reply({})})
		with patch(REQUEST, fake):
			self.provider._request("POST", "/x", key="LOG-1")

		headers = fake.calls[0][2]["headers"]
		self.assertEqual(headers["X-Omega-Key"], "mzk_key")
		self.assertEqual(len(headers["Idempotency-Key"]), 36)

	def test_transient_failures_are_distinguished(self):
		for outcome, error in (
			(requests.Timeout(), GatewayTimeoutError),
			(requests.ConnectionError("down"), ServiceProviderError),
			(reply(status=429), ServiceProviderLimitExceededError),
			(reply(status=503), ServiceProviderError),
			(reply(status=401), ServiceProviderError),
		):
			effect = outcome if isinstance(outcome, Exception) else None
			with patch(REQUEST, side_effect=effect, return_value=outcome):
				self.assertRaises(error, self.provider._request, "GET", "/ping")

	def test_a_refusal_is_final_and_carries_the_failed_checks(self):
		error = {
			"error": {
				"status": 422,
				"code": "CHECKS_FAILED",
				"message": "Checks failed",
				"details": [{"rule": "TRN", "message": "Buyer TRN missing"}],
			}
		}
		with patch(REQUEST, return_value=reply(status=422, **error)):
			with self.assertRaisesRegex(ProviderRejectedError, "TRN: Buyer TRN missing"):
				self.provider._request("POST", "/sales-invoices")

	def test_lists_are_read_page_by_page(self):
		pages = [reply([{"id": 1}], paging={"hasMore": True}), page([{"id": 2}])]
		with patch(REQUEST, side_effect=pages) as request:
			rows = list(self.provider._pages("/customers", {}))

		self.assertEqual([row["id"] for row in rows], [1, 2])
		self.assertEqual(request.call_args.kwargs["params"]["offset"], 50)

	# ---------------------------------------------------------------- submit

	def test_an_invoice_is_made_as_a_draft_checked_and_posted(self):
		document = self.document()
		fake = FakeOmega(
			{
				**self.known_masters(document),
				("GET", "/sales-invoices"): page([]),
				("POST", "/sales-invoices"): reply(self.draft(document), status=201),
				("POST", "/sales-invoices/7/post"): reply({"id": 7, "number": "INV-1"}),
			}
		)
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.provider_reference, "sales-invoices/7")
		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(result.processing_details, "Processing")
		sent = fake.calls[fake.paths().index("POST /sales-invoices")][2]["json"]
		self.assertEqual(sent["customerId"], 3)
		self.assertEqual(sent["reference"], document.number)
		self.assertFalse(sent["post"])
		self.assertEqual(fake.paths()[-1], "POST /sales-invoices/7/post")

	def test_records_are_looked_up_with_search(self):
		# Omega One's text search is `search`; `q` is refused.
		document = self.document()
		fake = FakeOmega(
			{
				**self.known_masters(document),
				("GET", "/sales-invoices"): page([]),
				("POST", "/sales-invoices"): reply(self.draft(document), status=201),
				("POST", "/sales-invoices/7/post"): reply({"id": 7}),
			}
		)
		with patch(REQUEST, fake):
			self.provider.submit(document, "LOG-1")

		searches = {path: kwargs["params"] for method, path, kwargs in fake.calls if method == "GET"}
		self.assertTrue(all("q" not in params for params in searches.values()))
		self.assertEqual(searches["/sales-invoices"]["search"], document.number)
		self.assertEqual(searches["/customers"]["search"], document.model["buyer"]["trn"])
		self.assertEqual(searches["/items"]["search"], document.model["lines"][0]["name"])

	def test_missing_masters_are_made(self):
		document = self.document()
		fake = FakeOmega(
			{
				("GET", "/customers"): page([]),
				("GET", "/items"): page([]),
				("GET", "/sales-invoices"): page([]),
				("POST", "/customers"): reply({"id": 3}, status=201),
				("POST", "/items"): reply({"id": 4}, status=201),
				("POST", "/sales-invoices"): reply(self.draft(document), status=201),
				("POST", "/sales-invoices/7/post"): reply({"id": 7}),
			}
		)
		with patch(REQUEST, fake):
			self.provider.submit(document, "LOG-1")

		made = {path: kwargs["json"] for method, path, kwargs in fake.calls if "json" in kwargs}
		self.assertEqual(made["/customers"]["name"], document.model["buyer"]["legal_name"])
		self.assertEqual(made["/items"]["taxCategory"], document.model["lines"][0]["category_code"])

	def test_differing_totals_stop_before_posting(self):
		document = self.document()
		fake = FakeOmega(
			{
				**self.known_masters(document),
				("GET", "/sales-invoices"): page([]),
				("POST", "/sales-invoices"): reply(self.draft(document, vatAmount=999), status=201),
			}
		)
		with patch(REQUEST, fake):
			with self.assertRaisesRegex(ProviderRejectedError, "VAT"):
				self.provider.submit(document, "LOG-1")

		self.assertNotIn("POST /sales-invoices/7/post", fake.paths())

	def test_a_retry_finds_the_posted_invoice_instead_of_making_another(self):
		document = self.document()
		held = self.draft(
			document,
			status="posted",
			tallyStatus="sent",
			einvoiceStatus="reported",
			reference=document.number,
		)
		fake = FakeOmega({("GET", "/sales-invoices"): page([held])})
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-2")

		self.assertEqual(result.provider_reference, "sales-invoices/7")
		self.assertEqual(result.status, STATUS_CLEARED)
		self.assertEqual(result.processing_details, "Tax Reporting Confirmed")
		self.assertEqual(fake.paths(), ["GET /sales-invoices"])

	def test_another_systems_document_with_our_number_is_not_ours(self):
		document = self.document()
		other = self.draft(document, id=9, status="posted", number=document.number, reference="OTHER-1")
		fake = FakeOmega(
			{
				**self.known_masters(document),
				("GET", "/sales-invoices"): page([other]),
				("POST", "/sales-invoices"): reply(self.draft(document), status=201),
				("POST", "/sales-invoices/7/post"): reply({"id": 7}),
			}
		)
		with patch(REQUEST, fake):
			result = self.provider.submit(document, "LOG-1")

		self.assertEqual(result.provider_reference, "sales-invoices/7")
		self.assertIn("POST /sales-invoices", fake.paths())

	def test_a_customer_of_the_same_name_with_another_trn_is_refused(self):
		document = self.document()
		buyer = document.model["buyer"]
		namesake = {"id": 3, "name": buyer["legal_name"], "trn": "999999999999999"}
		fake = FakeOmega({("GET", "/sales-invoices"): page([]), ("GET", "/customers"): page([namesake])})
		with patch(REQUEST, fake), self.assertRaisesRegex(ProviderRejectedError, "another TRN"):
			self.provider.submit(document, "LOG-1")

		self.assertNotIn("POST /sales-invoices", fake.paths())

	def test_a_retry_posts_a_draft_that_was_left_unposted(self):
		document = self.document()
		held = self.draft(document, reference=document.number)
		fake = FakeOmega(
			{
				("GET", "/sales-invoices"): page([held]),
				("POST", "/sales-invoices/7/post"): reply({"id": 7}),
			}
		)
		with patch(REQUEST, fake):
			self.provider.submit(document, "LOG-2")

		self.assertEqual(fake.paths(), ["GET /sales-invoices", "POST /sales-invoices/7/post"])

	def test_a_credit_note_is_made_from_its_invoice(self):
		document = self.document()
		model = copy.deepcopy(document.model)
		model["credit_note"] = {"reason_code": "DL8.61.1.D", "preceding_number": "SINV-1"}
		model["number"] = "SINV-2"
		credit = OutgoingDocument(number="SINV-2", uuid="u-2", xml=b"", model=model)
		original = {"id": 5, "reference": "SINV-1", "customer": {"id": 3}}
		lines = [
			{"lineNo": 10 * (i + 1), "item": line["name"], "quantity": line["quantity"]}
			for i, line in enumerate(model["lines"])
		]
		fake = FakeOmega(
			{
				("GET", "/sales-invoices"): page([original]),
				("GET", "/credit-notes"): page([]),
				("GET", "/sales-invoices/5"): reply({**original, "lines": lines}),
				("POST", "/sales-invoices/5/credit-note"): reply(self.draft(credit, id=8), status=201),
				("POST", "/credit-notes/8/post"): reply({"id": 8}),
			}
		)
		with patch(REQUEST, fake):
			result = self.provider.submit(credit, "LOG-3")

		self.assertEqual(result.provider_reference, "credit-notes/8")
		sent = fake.calls[fake.paths().index("POST /sales-invoices/5/credit-note")][2]["json"]
		self.assertEqual(sent["reference"], "SINV-2")
		self.assertNotIn("lines", sent)

	def test_volume_discount_never_searches_for_a_blank_invoice_reference(self):
		document = self.document()
		document.model["credit_note"] = {"reason_code": "VD", "preceding_number": None}
		fake = FakeOmega({("GET", "/credit-notes"): page([])})
		with patch(REQUEST, fake), self.assertRaisesRegex(ProviderRejectedError, "original invoice"):
			self.provider.submit(document, "LOG-3")
		self.assertEqual(fake.paths(), ["GET /credit-notes"])

	def test_a_credit_note_for_an_unknown_invoice_is_refused(self):
		document = self.document()
		model = {**document.model, "credit_note": {"preceding_number": "SINV-9"}}
		credit = OutgoingDocument(number="SINV-2", uuid="u", xml=b"", model=model)
		answers = {("GET", "/sales-invoices"): page([]), ("GET", "/credit-notes"): page([])}
		with patch(REQUEST, FakeOmega(answers)):
			self.assertRaises(ProviderRejectedError, self.provider.submit, credit, "LOG-3")

	def test_a_credit_note_waits_for_an_invoice_that_is_not_sent_yet(self):
		document = self.document()
		model = {**document.model, "credit_note": {"preceding_number": "SINV-9"}}
		credit = OutgoingDocument(number="SINV-2", uuid="u", xml=b"", model=model)
		answers = {("GET", "/sales-invoices"): page([]), ("GET", "/credit-notes"): page([])}
		with (
			patch(REQUEST, FakeOmega(answers)),
			patch.object(OmegaOneASP, "_awaits_sending", return_value=True),
		):
			self.assertRaises(ServiceProviderError, self.provider.submit, credit, "LOG-3")

	def test_a_return_of_the_later_line_of_a_repeated_item_credits_that_line(self):
		from uae_compliance.uae_compliance.einvoice.asp_clients import omega_one_mapping as mapping

		original = {
			"lines": [
				{"lineNo": 10, "item": "Chair", "quantity": 2, "netUnitPrice": 100},
				{"lineNo": 20, "item": "Chair", "quantity": 2, "netUnitPrice": 150},
			]
		}
		model = {"lines": [{"name": "Chair", "quantity": 1, "net_price": 150}]}

		self.assertEqual(mapping.credit_lines(model, original), [{"lineNo": 20, "quantity": 1}])

	# ---------------------------------------------------------------- status

	def test_tally_correction_stays_submitted_and_preserves_instructions(self):
		for tally, invoice, expected, action in (
			("queued", None, "Processing", None),
			("failed", None, "Correction Required", True),
			("sent", "waiting", "Awaiting Confirmation", None),
			("sent", "accepted", "Delivery Confirmed", None),
			("sent", "reported", "Tax Reporting Confirmed", None),
		):
			data = {"tallyStatus": tally, "einvoiceStatus": invoice, "tallyMessage": "No TRN"}
			with (
				self.subTest(data=data),
				patch.object(self.provider, "_request", return_value={"data": data}),
			):
				result = self.provider.get_status("sales-invoices/5")
				self.assertEqual((result.processing_details, result.action_required), (expected, action))
				if action:
					self.assertEqual(result.status, STATUS_SUBMITTED)
					self.assertIn("Correct it in Omega One", result.detail)

	def test_status_mapping(self):
		for document, status in (
			({"tallyStatus": "draft"}, STATUS_SUBMITTED),
			({"tallyStatus": "queued"}, STATUS_SUBMITTED),
			({"tallyStatus": "sent"}, STATUS_SUBMITTED),
			({"tallyStatus": "sent", "einvoiceStatus": "waiting"}, STATUS_SUBMITTED),
			({"tallyStatus": "sent", "einvoiceStatus": "accepted"}, STATUS_DELIVERED),
			({"tallyStatus": "sent", "einvoiceStatus": "reported"}, STATUS_CLEARED),
			({"tallyStatus": "failed", "tallyMessage": "No TRN"}, STATUS_SUBMITTED),
			({"tallyStatus": "cancelled"}, STATUS_REJECTED),
			(
				{"tallyStatus": "sent", "einvoiceStatus": "rejected", "einvoiceMessage": "VAL1186"},
				STATUS_REJECTED,
			),
		):
			self.assertEqual(mapping.map_status(document)[0], status, document)

		self.assertIn("No TRN", mapping.map_status({"tallyStatus": "failed", "tallyMessage": "No TRN"})[1])
		self.assertIn("Correct it in Omega One", mapping.map_status({"tallyStatus": "failed"})[1])
		rejected = {"tallyStatus": "sent", "einvoiceStatus": "rejected", "einvoiceMessage": "VAL1186"}
		self.assertEqual(mapping.map_status(rejected)[1], "VAL1186")

	def test_get_status_reads_the_document(self):
		fake = FakeOmega(
			{("GET", "/credit-notes/8"): reply({"tallyStatus": "sent", "einvoiceStatus": "reported"})}
		)
		with patch(REQUEST, fake):
			self.assertEqual(self.provider.get_status("credit-notes/8").status, STATUS_CLEARED)

	# ---------------------------------------------------------------- inbound

	def test_inbound_skips_known_invoices_and_counts_lines(self):
		row = {
			"id": 21,
			"number": "P-1",
			"guid": "g-1",
			"issueDate": "2026-11-03",
			"invoiceTypeCode": "380",
			"currency": "AED",
			"seller": {"name": "Seller LLC", "trn": "100123456700003"},
			"netAmount": 100,
			"vatAmount": 5,
			"totalAmount": 105,
		}
		fake = FakeOmega(
			{
				("GET", "/purchase-invoices"): page([row, {**row, "id": 22}]),
				("GET", "/purchase-invoices/21"): reply({**row, "lines": [{"lineId": "1"}, {"lineId": "2"}]}),
			}
		)
		with patch(REQUEST, fake):
			documents = self.provider.fetch_inbound({"22"})

		self.assertEqual([d.provider_reference for d in documents], ["21"])
		model = documents[0].model
		self.assertEqual((model["kind"], model["lines"], model["payable"]), ("Invoice", 2, 105))
		self.assertEqual(model["seller_trn"], "100123456700003")

	def test_a_credit_note_is_received_as_one(self):
		self.assertEqual(mapping.inbound_model({"invoiceTypeCode": "381"}, 0)["kind"], "CreditNote")

	def test_the_provider_is_registered(self):
		from uae_compliance.uae_compliance.einvoice.registry import get_provider_class

		self.assertIs(get_provider_class("Omega One"), OmegaOneASP)
		self.assertTrue(frappe.get_meta("UAE E-Invoice Company Setting").get_field("provider").options)
