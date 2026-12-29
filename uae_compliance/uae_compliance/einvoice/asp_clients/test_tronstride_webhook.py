import hashlib
import hmac
import time
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.uae_compliance.constants.einvoice import STATUS_FAILED
from uae_compliance.uae_compliance.einvoice import registry
from uae_compliance.uae_compliance.einvoice.asp_client import ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients import tronstride_webhook as webhook
from uae_compliance.uae_compliance.einvoice.asp_clients.tronstride import TronstrideASP
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError

SECRET = "whsec_test"
CHALLENGE = "SLF-odSEanyI_GeZkBHzKGWAXjaQl-2s"


def sign(body: bytes, timestamp: int, secret: str = SECRET) -> str:
	digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
	return f"t={timestamp},v1={digest}"


EVENT = (
	b'{"eventId": "e-1", "eventType": "invoice.status_updated", "companyId": 20, "entryId": 9,'
	b' "invoiceNumber": "SINV-1", "type": "OUTBOUND"}'
)


class TestSignature(FrappeTestCase):
	def test_a_signed_event_is_accepted(self):
		now = int(time.time())
		self.assertTrue(webhook.valid_signature(SECRET, sign(b"{}", now), b"{}"))

	def test_a_wrong_secret_or_a_changed_body_is_refused(self):
		now = int(time.time())
		self.assertFalse(webhook.valid_signature(SECRET, sign(b"{}", now, "other"), b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, sign(b"{}", now), b'{"a": 1}'))

	def test_an_old_or_unreadable_header_is_refused(self):
		old = int(time.time()) - 301
		self.assertFalse(webhook.valid_signature(SECRET, sign(b"{}", old), b"{}"))
		for header in ("t=soon,v1=x", "v1=abc", "garbage", "", None):
			self.assertFalse(webhook.valid_signature(SECRET, header, b"{}"), header)

	def test_the_signature_is_not_the_one_of_another_timestamp(self):
		now = int(time.time())
		digest = sign(b"{}", now).split("v1=")[1]
		self.assertFalse(webhook.valid_signature(SECRET, f"t={now + 1},v1={digest}", b"{}"))


class TestChallenge(FrappeTestCase):
	def answer(self, challenge=CHALLENGE, secret=SECRET):
		frappe.local.response = frappe._dict()
		return webhook._answer_challenge(secret, {"data": {"challenge": challenge}})

	def test_the_challenge_is_echoed_with_its_signature(self):
		expected = hmac.new(SECRET.encode(), CHALLENGE.encode(), hashlib.sha256).hexdigest()
		self.assertEqual(self.answer(), {"challenge": CHALLENGE, "signature": expected})

	def test_nothing_that_could_pass_for_a_signed_event_is_signed(self):
		# "<timestamp>.<body>" is what an event signature covers: signing it for a caller would forge one.
		for challenge in (
			f"{int(time.time())}.{EVENT.decode()}",
			"a.b" * 10,
			"short",
			"x" * 200,
			None,
			5,
			"",
		):
			self.assertEqual(self.answer(challenge), {"status": "refused"}, challenge)
			self.assertEqual(frappe.local.response["http_status_code"], 401)

	def test_without_a_secret_nothing_is_signed(self):
		self.assertEqual(self.answer(secret=None), {"status": "refused"})


class TestReceiver(FrappeTestCase):
	"""`receive` with the request, the settings row and the queue replaced: what matters is the answer
	and the job it queues."""

	def call(self, row="enabled", body=EVENT, handled=False, queue_error=None, signature=None, secret=SECRET):
		rows = {
			"enabled": frappe._dict(company="C", provider="Tronstride", enabled=1, client_id="20"),
			"disabled": frappe._dict(company="C", provider="Tronstride", enabled=0, client_id="20"),
			"other": frappe._dict(company="C", provider="ClearTax", enabled=1, client_id="20"),
			"none": None,
		}
		now = int(time.time())
		headers = {"X-Aigentrix-Signature": signature or sign(body, now)}
		cache = MagicMock()
		cache.get_value.return_value = handled
		frappe.local.response = frappe._dict()
		with (
			patch.object(webhook.frappe.db, "get_value", return_value=rows[row]),
			patch.object(webhook, "get_decrypted_password", return_value=secret),
			patch.object(webhook.frappe, "request", MagicMock(get_data=lambda: body), create=True),
			patch.object(webhook.frappe, "get_request_header", headers.get),
			patch.object(webhook.frappe, "cache", return_value=cache),
			patch.object(webhook.frappe, "enqueue", side_effect=queue_error) as enqueue,
		):
			self.queued = enqueue
			self.cache = cache
			self.answer = webhook.receive("ROW")

		return self.answer

	def test_a_status_event_queues_the_document_check(self):
		self.call()

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_called_once_with(
			webhook.handle_document, queue="short", company="C", entry_id=9, number="SINV-1"
		)

	def test_a_document_ready_event_queues_the_document_check_too(self):
		self.call(body=EVENT.replace(b"invoice.status_updated", b"invoice.document_ready"))
		self.assertEqual(self.queued.call_args.args[0], webhook.handle_document)

	def test_a_received_invoice_queues_the_inbound_fetch(self):
		self.call(
			body=b'{"eventId": "e-2", "eventType": "invoice.received", "companyId": 20, "type": "INBOUND"}'
		)
		self.queued.assert_called_once_with(webhook.handle_purchase_invoices, queue="short", company="C")

	def test_a_status_event_of_an_inbound_invoice_queues_the_inbound_fetch(self):
		self.call(body=EVENT.replace(b"OUTBOUND", b"INBOUND"))
		self.queued.assert_called_once_with(webhook.handle_purchase_invoices, queue="short", company="C")

	def test_the_test_event_is_answered_and_queues_nothing(self):
		self.call(body=b'{"eventId": "e-3", "eventType": "webhook.test", "data": {"entryId": 0}}')

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_not_called()

	def test_an_event_of_another_company_queues_nothing(self):
		self.call(body=EVENT.replace(b'"companyId": 20', b'"companyId": 99'))

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_not_called()

	def test_a_repeated_event_queues_nothing(self):
		self.call(handled=True)

		self.assertEqual(self.answer, {"status": "already handled"})
		self.queued.assert_not_called()

	def test_an_event_is_remembered_only_after_it_is_queued(self):
		self.call()
		self.cache.set_value.assert_called_once()

		with self.assertRaises(Exception):
			self.call(queue_error=Exception("down"))

		self.cache.set_value.assert_not_called()

	def test_a_body_that_is_not_json_queues_nothing(self):
		self.call(body=b"nope")

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_not_called()

	def test_a_bad_signature_or_no_secret_is_refused(self):
		now = int(time.time())
		for kwargs in ({"signature": sign(EVENT, now, "other")}, {"secret": None}):
			self.call(**kwargs)

			self.assertEqual(self.answer, {"status": "refused"})
			self.assertEqual(frappe.local.response["http_status_code"], 401)
			self.queued.assert_not_called()

	def test_a_verification_is_answered_without_a_signature(self):
		body = (
			b'{"eventId": "v", "eventType": "webhook.verification", "data": {"challenge": "'
			+ CHALLENGE.encode()
			+ b'"}}'
		)
		self.call(body=body, signature="none")

		self.assertEqual(self.answer["challenge"], CHALLENGE)
		self.assertEqual(len(self.answer["signature"]), 64)
		self.queued.assert_not_called()

	def test_a_row_that_is_disabled_gone_or_another_provider_answers_410(self):
		for row in ("disabled", "other", "none"):
			self.call(row=row)

			self.assertEqual(self.answer, {"status": "gone"}, row)
			self.assertEqual(frappe.local.response["http_status_code"], 410, row)
			self.queued.assert_not_called()


class TestDocumentNotice(FrappeTestCase):
	def run_notice(self, entry_id, number, logs, status):
		"""`logs` is what the two lookups find, in order: by provider reference, then by our number."""
		with (
			patch.object(webhook.frappe, "set_user"),
			patch.object(webhook.frappe.db, "commit"),
			patch.object(webhook.frappe.db, "get_value", side_effect=[*logs, status]),
			patch("uae_compliance.uae_compliance.einvoice.pipeline.poll_log") as poll,
			patch("uae_compliance.uae_compliance.einvoice.pipeline.retry_log") as retry,
		):
			webhook.handle_document("C", entry_id, number)

		return poll, retry

	def test_a_sent_log_is_checked(self):
		poll, retry = self.run_notice(9, "SINV-1", ["LOG"], "Submitted")

		poll.assert_called_once_with("LOG")
		retry.assert_not_called()

	def test_a_log_found_by_our_number_when_the_entry_is_not_kept(self):
		poll, _retry = self.run_notice(9, "SINV-1", [None, "LOG"], "Submitted")
		poll.assert_called_once_with("LOG")

	def test_a_log_that_never_got_an_answer_is_submitted_again(self):
		poll, retry = self.run_notice(9, "SINV-1", ["LOG"], STATUS_FAILED)

		retry.assert_called_once_with("LOG")
		poll.assert_not_called()

	def test_an_unknown_invoice_is_ignored(self):
		with (
			patch.object(webhook.frappe, "set_user"),
			patch.object(webhook.frappe.db, "get_value", return_value=None),
			patch("uae_compliance.uae_compliance.einvoice.pipeline.poll_log") as poll,
			patch("uae_compliance.uae_compliance.einvoice.pipeline.retry_log") as retry,
		):
			webhook.handle_document("C", 1, "SINV-9")

		poll.assert_not_called()
		retry.assert_not_called()


class TestRegistration(FrappeTestCase):
	"""`register_webhook` with the settings row, the client and the password store replaced."""

	def test_a_different_or_disabled_saved_provider_cannot_register(self):
		for provider, enabled in (("Microvista", 1), ("Tronstride", 0)):
			row = frappe._dict(provider=provider, enabled=enabled)
			with (
				self.subTest(provider=provider),
				patch.object(webhook.frappe, "only_for"),
				patch.object(webhook.frappe, "get_doc", return_value=row),
				patch.object(registry, "build_client") as build,
			):
				with self.assertRaisesRegex(frappe.ValidationError, "Save UAE Compliance Settings"):
					webhook.register_webhook("ROW")
				build.assert_not_called()

	def test_an_environment_error_is_shown_before_registering_or_changing_the_secret(self):
		client = TronstrideASP(
			ProviderConfig(
				company="C",
				environment="Sandbox",
				client_id="20",
				extra={"webhook_base_url": "https://site.example"},
			)
		)
		for response, reason in (
			({"einvoiceDefaultEnv": "LIVE"}, "LIVE. UAE Compliance Settings requires SANDBOX"),
			(
				ProviderRejectedError("private provider details"),
				"Could not verify the Tronstride company environment",
			),
		):
			with (
				self.subTest(reason=reason),
				patch.object(webhook.frappe, "only_for"),
				patch.object(webhook, "get_webhook_client", return_value=client),
				patch.object(client, "_request", side_effect=[response]) as request,
				patch.object(webhook, "set_encrypted_password") as store,
			):
				frappe.clear_messages()
				with self.assertRaises(frappe.ValidationError):
					webhook.register_webhook("ROW")
				message = frappe.get_message_log()[-1]
				self.assertEqual(message["indicator"], "red")
				self.assertIn(reason, message["message"])
				self.assertNotIn("private provider details", message["message"])
				request.assert_called_once_with("GET", "/companies/20")
				store.assert_not_called()

	def run_registration(self, verify=None):
		row = frappe._dict(company="C", provider="Tronstride", enabled=1)
		order = []
		client = MagicMock()
		client.config.extra = {"webhook_base_url": "https://site.example"}
		client.register_webhook.return_value = ("whsec_new", "")
		client.verify_webhook.side_effect = verify or (lambda: order.append("verified") or "HTTP 200")
		with (
			patch.object(webhook.frappe, "only_for"),
			patch.object(webhook.frappe, "get_doc", return_value=row),
			patch.object(registry, "build_client", return_value=client) as build,
			patch.object(webhook, "set_encrypted_password", side_effect=lambda *a: order.append("stored")),
			patch.object(webhook.frappe.db, "commit", side_effect=lambda: order.append("committed")),
		):
			message = webhook.register_webhook("ROW")
			build.assert_called_once_with(row)

		return message, order, client

	def test_the_secret_is_kept_and_committed_before_the_address_is_verified(self):
		message, order, client = self.run_registration()

		self.assertEqual(order, ["stored", "committed", "verified"])
		self.assertIn("HTTP 200", message)
		client.register_webhook.assert_called_once_with(
			f"https://site.example/api/method/{webhook.METHOD}?setting=ROW"
		)

	def test_a_failed_verification_says_the_secret_is_kept(self):
		def refuse():
			raise ProviderRejectedError("endpoint.returned.405")

		with self.assertRaisesRegex(frappe.ValidationError, "secret is kept.*endpoint.returned.405"):
			self.run_registration(verify=refuse)
