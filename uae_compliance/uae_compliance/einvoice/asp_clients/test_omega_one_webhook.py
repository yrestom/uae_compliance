import hashlib
import hmac
import time
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.uae_compliance.constants.einvoice import STATUS_FAILED
from uae_compliance.uae_compliance.einvoice.asp_client import ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients import omega_one_webhook as webhook
from uae_compliance.uae_compliance.einvoice.asp_clients.omega_one import OmegaOneASP
from uae_compliance.uae_compliance.einvoice.asp_clients.test_omega_one import REQUEST, FakeOmega, reply
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError

SECRET = "whsec_test"
URL = "https://site.example/api/method/x?setting=ROW"


def sign(body: bytes, timestamp: int, secret: str = SECRET) -> str:
	digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
	return f"sha256={digest}"


class TestSignature(FrappeTestCase):
	def test_a_signed_notice_is_accepted(self):
		now = int(time.time())
		self.assertTrue(webhook.valid_signature(SECRET, str(now), sign(b"{}", now), b"{}"))

	def test_a_wrong_secret_or_a_changed_body_is_refused(self):
		now = int(time.time())
		self.assertFalse(webhook.valid_signature(SECRET, str(now), sign(b"{}", now, "other"), b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, str(now), sign(b"{}", now), b'{"a": 1}'))

	def test_an_old_or_unreadable_timestamp_is_refused(self):
		old = int(time.time()) - 301
		self.assertFalse(webhook.valid_signature(SECRET, str(old), sign(b"{}", old), b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, "soon", "sha256=x", b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, None, None, b"{}"))


class TestRegistration(FrappeTestCase):
	def setUp(self):
		self.provider = OmegaOneASP(
			ProviderConfig(
				company="C",
				environment="Sandbox",
				endpoint_url="https://omega.example/api/v1",
				client_secret="omega-test-key",
			)
		)
		self.test_call = reply({"result": "ok", "message": "Answered 200"})

	def test_a_new_webhook_is_made_and_tested(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([]),
				("POST", "/webhooks"): reply({"id": 5, "signingSecret": "whsec_new"}),
				("POST", "/webhooks/5/test"): self.test_call,
			}
		)
		with patch(REQUEST, fake):
			secret, tested = self.provider.register_webhook(URL)

		self.assertEqual(secret, "whsec_new")
		self.assertEqual(tested, "ok: Answered 200")
		sent = fake.calls[1][2]["json"]
		self.assertEqual(sent["url"], URL)
		self.assertIn("document.sent", sent["events"])

	def test_a_webhook_for_the_address_is_reused_with_a_new_secret(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([{"id": 5, "url": URL}]),
				("PUT", "/webhooks/5"): reply({"id": 5}),
				("POST", "/webhooks/5/rotate-secret"): reply({"id": 5, "signingSecret": "whsec_new"}),
				("POST", "/webhooks/5/test"): self.test_call,
			}
		)
		with patch(REQUEST, fake):
			secret, _tested = self.provider.register_webhook(URL)

		self.assertEqual(secret, "whsec_new")
		self.assertNotIn("POST /webhooks", fake.paths())

	def test_the_secret_is_returned_when_the_test_call_fails(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([]),
				("POST", "/webhooks"): reply({"id": 5, "signingSecret": "whsec_new"}),
				("POST", "/webhooks/5/test"): reply(
					status=400, error={"message": "Failed with omega-test-key whsec_new"}
				),
			}
		)
		with patch(REQUEST, fake):
			secret, tested = self.provider.register_webhook(URL)

		self.assertEqual(secret, "whsec_new")
		self.assertIn("could not be made", tested)
		self.assertNotRegex(tested, "omega-test-key|whsec_new")

	def test_a_host_omega_has_not_opened_says_so(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([]),
				("POST", "/webhooks"): reply(status=422, error={"code": "HOST_NOT_OPEN", "message": "no"}),
			}
		)
		with patch(REQUEST, fake), self.assertRaisesRegex(ProviderRejectedError, "open its host"):
			self.provider.register_webhook(URL)


class TestReceiver(FrappeTestCase):
	"""`receive` with the request, the settings row and the queue replaced: what matters is the answer
	and the job it queues."""

	def call(
		self,
		row="enabled",
		event="document.sent",
		body=b'{"data": {}}',
		delivery="7",
		handled=False,
		queue_error=None,
	):
		rows = {
			"enabled": frappe._dict(company="C", provider="Omega One", enabled=1),
			"disabled": frappe._dict(company="C", provider="Omega One", enabled=0),
			"other": frappe._dict(company="C", provider="ClearTax", enabled=1),
			"none": None,
		}
		now = int(time.time())
		headers = {
			"X-Omega-Event": event,
			"X-Omega-Delivery": delivery,
			"X-Omega-Timestamp": str(now),
			"X-Omega-Signature": sign(body, now),
		}
		cache = MagicMock()
		cache.get_value.return_value = handled
		frappe.local.response = frappe._dict()
		with (
			patch.object(webhook.frappe.db, "get_value", return_value=rows[row]),
			patch.object(webhook, "get_decrypted_password", return_value=SECRET),
			patch.object(webhook.frappe, "request", MagicMock(get_data=lambda: body), create=True),
			patch.object(webhook.frappe, "get_request_header", headers.get),
			patch.object(webhook.frappe, "cache", return_value=cache),
			patch.object(webhook.frappe, "enqueue", side_effect=queue_error) as enqueue,
		):
			self.queued = enqueue
			self.cache = cache
			self.answer = webhook.receive("ROW")

		return self.answer

	def test_a_document_notice_queues_the_document_check(self):
		body = b'{"data": {"id": 9, "type": "sales_invoice", "reference": "SINV-1"}}'
		self.call(body=body)

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_called_once_with(
			webhook.handle_document,
			queue="short",
			company="C",
			data={"id": 9, "type": "sales_invoice", "reference": "SINV-1"},
		)

	def test_an_einvoice_notice_queues_the_document_check_too(self):
		self.call(event="document.einvoice")
		self.assertEqual(self.queued.call_args.args[0], webhook.handle_document)

	def test_a_purchase_invoice_notice_queues_the_inbound_fetch(self):
		self.call(event="purchase_invoice.received")
		self.queued.assert_called_once_with(webhook.handle_purchase_invoices, queue="short", company="C")

	def test_a_test_call_is_answered_and_queues_nothing(self):
		self.call(event="webhook.test")

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_not_called()

	def test_a_repeated_delivery_queues_nothing(self):
		self.call(handled=True)

		self.assertEqual(self.answer, {"status": "already handled"})
		self.queued.assert_not_called()

	def test_a_delivery_is_remembered_only_after_it_is_queued(self):
		self.call()
		self.cache.set_value.assert_called_once()

		with self.assertRaises(Exception):
			self.call(queue_error=Exception("down"))

		self.cache.set_value.assert_not_called()

	def test_a_body_that_is_not_json_queues_a_check_with_no_data(self):
		self.call(body=b"nope")

		self.assertEqual(self.answer, {"status": "ok"})
		self.assertEqual(self.queued.call_args.kwargs["data"], {})

	def test_a_bad_signature_is_refused(self):
		now = int(time.time())
		headers = {"X-Omega-Timestamp": str(now), "X-Omega-Signature": sign(b"{}", now, "other")}
		frappe.local.response = frappe._dict()
		with (
			patch.object(
				webhook.frappe.db,
				"get_value",
				return_value=frappe._dict(company="C", provider="Omega One", enabled=1),
			),
			patch.object(webhook, "get_decrypted_password", return_value=SECRET),
			patch.object(webhook.frappe, "request", MagicMock(get_data=lambda: b"{}"), create=True),
			patch.object(webhook.frappe, "get_request_header", headers.get),
			patch.object(webhook.frappe, "enqueue") as enqueue,
		):
			answer = webhook.receive("ROW")

		self.assertEqual(answer, {"status": "refused"})
		self.assertEqual(frappe.local.response["http_status_code"], 401)
		enqueue.assert_not_called()

	def test_a_row_that_is_disabled_gone_or_another_provider_answers_410(self):
		for row in ("disabled", "other", "none"):
			self.call(row=row)

			self.assertEqual(self.answer, {"status": "gone"}, row)
			self.assertEqual(frappe.local.response["http_status_code"], 410, row)
			self.queued.assert_not_called()


class TestDocumentNotice(FrappeTestCase):
	def run_notice(self, data, logs, status):
		"""`logs` is what the two lookups find, in order: by provider reference, then by our reference."""
		with (
			patch.object(webhook.frappe, "set_user"),
			patch.object(webhook.frappe.db, "commit"),
			patch.object(webhook.frappe.db, "get_value", side_effect=[*logs, status]),
			patch("uae_compliance.uae_compliance.einvoice.pipeline.poll_log") as poll,
			patch("uae_compliance.uae_compliance.einvoice.pipeline.retry_log") as retry,
		):
			webhook.handle_document("C", data)

		return poll, retry

	def test_a_sent_log_is_checked(self):
		poll, retry = self.run_notice({"id": 9, "type": "sales_invoice"}, ["LOG"], "Submitted")

		poll.assert_called_once_with("LOG")
		retry.assert_not_called()

	def test_a_log_found_by_our_reference_when_the_provider_reference_is_not_kept(self):
		poll, _retry = self.run_notice({"id": 9, "reference": "SINV-1"}, [None, "LOG"], "Submitted")
		poll.assert_called_once_with("LOG")

	def test_a_log_that_never_got_an_answer_is_submitted_again(self):
		poll, retry = self.run_notice({"id": 9, "type": "credit_note"}, ["LOG"], STATUS_FAILED)

		retry.assert_called_once_with("LOG")
		poll.assert_not_called()

	def test_an_unknown_document_is_ignored(self):
		with (
			patch.object(webhook.frappe, "set_user"),
			patch.object(webhook.frappe.db, "get_value", return_value=None),
			patch("uae_compliance.uae_compliance.einvoice.pipeline.poll_log") as poll,
			patch("uae_compliance.uae_compliance.einvoice.pipeline.retry_log") as retry,
		):
			webhook.handle_document("C", {"id": 1, "type": "sales_invoice"})

		poll.assert_not_called()
		retry.assert_not_called()
