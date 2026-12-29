from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import background_jobs

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.tests import make_uae_company
from uae_compliance.uae_compliance.doctype.uae_compliance_settings import uae_compliance_settings as actions
from uae_compliance.uae_compliance.einvoice import inbound, pipeline
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument, StatusResult
from uae_compliance.uae_compliance.einvoice.asp_clients import microvista
from uae_compliance.uae_compliance.einvoice.asp_clients.mock import MockASP
from uae_compliance.uae_compliance.einvoice.asp_clients.test_microvista import TOKEN
from uae_compliance.uae_compliance.einvoice.asp_clients.test_microvista import reply as microvista_reply
from uae_compliance.uae_compliance.einvoice.asp_clients.test_tronstride import (
	REQUEST,
)
from uae_compliance.uae_compliance.einvoice.asp_clients.test_tronstride import (
	reply as tronstride_reply,
)
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderEnvironmentError
from uae_compliance.uae_compliance.einvoice.registry import get_client

SETTINGS = "UAE Compliance Settings"
LOG = "UAE E-Invoice Log"


def action_messages():
	return [call.kwargs for call in frappe.publish_realtime.call_args_list if call.args == ("msgprint",)]


def make_manager():
	return (
		frappe.get_doc(
			{
				"doctype": "User",
				"email": f"actions-{frappe.generate_hash(length=10)}@example.com",
				"first_name": "Settings Manager",
				"send_welcome_email": 0,
				"roles": [{"role": "System Manager"}],
			}
		)
		.insert()
		.name
	)


class TestCompanyActions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = make_uae_company("_Test Action Company", "TAC1")
		cls.other = make_uae_company("_Test Other Action Company", "TAC2")
		frappe.db.set_value("Company", cls.company, "uae_tin", "1234567890")
		cls.manager = make_manager()

		for reference, overrides in (
			("sent", {}),
			("delivered", {"status": "Delivered"}),
			("other", {"company": cls.other}),
			("other-provider", {"provider": "Microvista"}),
			("live", {"environment": "Production"}),
			("received", {"direction": "Inbound", "status": "Delivered"}),
			("unsent", {"status": "Generated"}),
			("final", {"status": "Cleared"}),
			("", {}),
		):
			frappe.get_doc(
				{
					"doctype": LOG,
					"company": cls.company,
					"direction": "Outbound",
					"provider": "Mock",
					"environment": "Sandbox",
					"status": "Submitted",
					"provider_reference": reference,
					**overrides,
				}
			).insert()

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_company_action")
		self.addCleanup(frappe.clear_document_cache, SETTINGS, SETTINGS)
		self.addCleanup(frappe.db.rollback, save_point="before_company_action")
		self.enterContext(self.set_user(self.manager))
		self.settings = frappe.get_doc(SETTINGS)
		self.settings.set("companies", [])
		for company in (self.other, self.company):
			self.row = self.settings.append(
				"companies", {"company": company, "provider": "Mock", "environment": "Sandbox", "enabled": 1}
			)
		self.settings.save()
		self.args = dict(setting=self.row.name, company=self.company, provider="Mock", environment="Sandbox")
		# The manual jobs normally commit work just like scheduled jobs.
		self.enterContext(patch.object(frappe.local.db, "commit"))
		self.enterContext(patch.object(frappe, "publish_realtime"))

	def queue(self, action):
		with patch.object(frappe, "enqueue") as enqueue:
			message = action(**self.args)
		self.assertIn(self.company, message)
		enqueue.assert_called_once()
		job, kwargs = enqueue.call_args.args[0], enqueue.call_args.kwargs
		self.assertEqual(kwargs.pop("queue"), "long")
		kwargs.pop("job_id")
		self.assertTrue(kwargs.pop("deduplicate"))
		self.assertFalse(kwargs.pop("enqueue_after_commit"))
		return lambda: job(**kwargs)

	def microvista(self, code):
		self.row.update(
			{
				"provider": "Microvista",
				"client_id": "test-id",
				"client_secret": "test-secret",
				"endpoint_url": "https://sandbox-api-ae.microvistatech.com",
				"extra_config": frappe.as_json({"client_code": code}),
			}
		)
		self.settings.save()
		self.args["provider"] = "Microvista"
		self.addCleanup(frappe.cache.delete_value, get_client(self.company)._token_key())

	def test_tronstride_connection_shows_the_environment_without_exposing_provider_errors(self):
		self.row.update(
			{
				"provider": "Tronstride",
				"client_id": "163",
				"client_secret": "test-secret",
				"endpoint_url": "https://asp.example",
			}
		)
		self.settings.save()
		self.args["provider"] = "Tronstride"
		with patch(REQUEST, return_value=tronstride_reply({"einvoiceDefaultEnv": "SANDBOX"})):
			self.assertIn("Connected to Tronstride", actions.test_connection(**self.args))
		for reply, message in (
			(tronstride_reply({"einvoiceDefaultEnv": "LIVE"}), "LIVE.*SANDBOX"),
			(tronstride_reply({"einvoiceDefaultEnv": "test-secret"}), "did not confirm"),
			(tronstride_reply({"error": "test-secret"}, status=400), "Could not verify"),
		):
			with (
				patch(REQUEST, return_value=reply),
				self.assertRaisesRegex(frappe.ValidationError, message) as caught,
			):
				actions.test_connection(**self.args)
			self.assertNotIn("test-secret", str(caught.exception))
			self.assertIsNone(caught.exception.__context__)

	def test_omega_one_warns_only_after_a_successful_ping(self):
		self.row.update(
			{"provider": "Omega One", "client_secret": "test-secret", "endpoint_url": "https://omega.example"}
		)
		self.settings.save()
		self.args["provider"] = "Omega One"
		with patch("requests.request", return_value=tronstride_reply({"data": {}})) as request:
			result = actions.test_connection(**self.args)
			request.assert_called_once()
			self.assertEqual(request.call_args.args, ("GET", "https://omega.example/ping"))
		self.assertEqual(result["indicator"], "orange")
		self.assertIn("API Key", result["message"])
		self.assertIn("could not be verified", result["message"])
		with patch("requests.request", return_value=tronstride_reply({"error": "test-secret"}, status=401)):
			with self.assertRaisesRegex(frappe.ValidationError, "Could not connect") as caught:
				actions.test_connection(**self.args)
			self.assertNotIn("test-secret", str(caught.exception))

	def test_wrong_cleartax_address_blocks_only_the_affected_company(self):
		self.row.update(
			{
				"provider": "ClearTax",
				"client_secret": "test-secret",
				"endpoint_url": "https://api.mea.cleartax.com",
			}
		)
		self.settings.save()
		self.args["provider"] = "ClearTax"
		with patch("requests.request") as request:
			with self.assertRaisesRegex(frappe.ValidationError, "Production.*Sandbox"):
				actions.test_connection(**self.args)
			other = self.settings.companies[0]
			self.assertIn(
				"Mock", actions.test_connection(other.name, other.company, other.provider, other.environment)
			)
			request.assert_not_called()

	def test_connection_checks_the_saved_microvista_account_without_importing(self):
		self.microvista("C123")
		empty = {"success": True, "data": {"paginationData": []}}
		replies = [microvista_reply(TOKEN), microvista_reply(empty)]
		with patch.object(microvista.requests, "post", side_effect=replies) as post:
			result = actions.test_connection(**self.args)
		self.assertIn(self.company, result)
		self.assertNotIn("test-secret", result)
		auth, listing = post.call_args_list
		self.assertTrue(auth.args[0].endswith("/generate-authtoken"))
		self.assertEqual(
			auth.kwargs["json"], {"apiSecret": "test-id", "secretKey": "test-secret", "tin": "1234567890"}
		)
		self.assertTrue(listing.args[0].endswith("/get-purchase-invoice-details"))
		self.assertEqual(listing.kwargs["headers"]["x-clientCode"], "C123")
		self.assertEqual(listing.kwargs["json"]["pageSize"], 1)
		self.assertFalse(
			frappe.db.exists(LOG, {"company": self.company, "provider": "Microvista", "direction": "Inbound"})
		)

	def test_connection_rejects_http_errors_and_malformed_microvista_lists(self):
		self.microvista("C123")
		for status, body in (
			(400, {"message": "Bad request", "data": {}}),
			(400, {"data": {"paginationData": []}}),
			(200, {"data": {}}),
			(200, {"data": {"paginationData": {}}}),
			(200, {"data": {"paginationData": [{}]}}),
		):
			replies = [microvista_reply(TOKEN), microvista_reply(body, status)]
			with (
				self.subTest(status=status, body=body),
				patch.object(microvista.requests, "post", side_effect=replies) as post,
				self.assertRaisesRegex(frappe.ValidationError, "Could not connect to Microvista"),
			):
				actions.test_connection(**self.args)
			self.assertEqual(post.call_count, 2)
		self.assertFalse(
			frappe.db.exists(LOG, {"company": self.company, "provider": "Microvista", "direction": "Inbound"})
		)

	def test_connection_accepts_a_populated_microvista_list_after_token_renewal(self):
		self.microvista("C123")
		replies = [
			microvista_reply(TOKEN),
			microvista_reply({}, 401),
			microvista_reply({"success": True, "data": {"access_token": "new"}}),
			microvista_reply({"data": {"paginationData": [{"invoiceMasterId": "R1"}]}}),
		]
		with patch.object(microvista.requests, "post", side_effect=replies) as post:
			self.assertIn("Connected to Microvista", actions.test_connection(**self.args))
		self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer new")
		self.assertFalse(frappe.db.exists(LOG, {"company": self.company, "provider_reference": "R1"}))

	def test_connection_does_not_accept_a_failed_authenticated_read_or_echo_credentials(self):
		self.microvista("wrong")
		with (
			patch.object(microvista.MicrovistaASP, "_token", return_value="fake"),
			patch.object(
				microvista.MicrovistaASP, "_call", return_value={"success": False, "message": "test-secret"}
			),
			self.assertRaises(frappe.ValidationError) as caught,
		):
			actions.test_connection(**self.args)
		self.assertNotIn("test-secret", str(caught.exception))
		self.assertIsNone(caught.exception.__context__)

	def test_connection_rejects_the_microvista_placeholder_before_authentication(self):
		self.microvista("CLIENT_CODE")
		with patch.object(microvista.requests, "post") as post:
			self.assertRaises(frappe.ValidationError, actions.test_connection, **self.args)
			post.assert_not_called()

	def test_mock_does_not_claim_a_remote_connection(self):
		self.assertIn("Mock", actions.test_connection(**self.args))

	def test_cannot_use_another_company_with_the_selected_row(self):
		self.args["company"] = self.other
		with patch.object(frappe, "enqueue") as enqueue:
			self.assertRaises(frappe.ValidationError, actions.fetch_purchase_invoices, **self.args)
			enqueue.assert_not_called()

	def test_disabled_rows_cannot_start_an_action(self):
		self.row.enabled = 0
		self.settings.save()
		with patch.object(frappe, "enqueue") as enqueue, patch.object(actions, "get_client") as client:
			for action in (
				actions.test_connection,
				actions.fetch_purchase_invoices,
				actions.sync_invoice_status,
			):
				self.assertRaises(frappe.ValidationError, action, **self.args)
			enqueue.assert_not_called()
			client.assert_not_called()

	def test_pending_work_cannot_switch_to_production(self):
		fetch = self.queue(actions.fetch_purchase_invoices)
		sync = self.queue(actions.sync_invoice_status)
		self.row.environment = "Production"
		self.settings.save()
		with (
			patch.object(MockASP, "fetch_inbound") as fetch_inbound,
			patch.object(MockASP, "get_status") as get_status,
		):
			for job in (fetch, sync):
				self.assertRaises(frappe.ValidationError, job)
			fetch_inbound.assert_not_called()
			get_status.assert_not_called()
		failure = frappe.publish_realtime.call_args.kwargs
		self.assertEqual(failure["user"], self.manager)
		self.assertEqual(failure["message"]["indicator"], "red")
		self.assertFalse(failure["after_commit"])

	def test_failed_fetch_shows_the_setting_to_correct_only_to_the_requester(self):
		self.microvista("C123")
		self.row.endpoint_url += "/wrong-path"
		self.settings.save()
		job = self.queue(actions.fetch_purchase_invoices)
		with patch.object(microvista.requests, "post") as request:
			self.assertRaises(ProviderEnvironmentError, job)
			request.assert_not_called()
		(failure,) = action_messages()
		self.assertEqual(failure["user"], self.manager)
		self.assertFalse(failure["after_commit"])
		self.assertEqual(failure["message"]["title"], "Fetch Purchase Invoices")
		self.assertEqual(failure["message"]["indicator"], "red")
		self.assertIn(self.company, failure["message"]["message"])
		self.assertIn("approved Sandbox API address", failure["message"]["message"])

	def test_failed_fetch_hides_raw_errors_and_scheduled_fetch_stays_silent(self):
		job = self.queue(actions.fetch_purchase_invoices)
		with patch.object(MockASP, "fetch_inbound", side_effect=ServiceProviderError("test-secret")):
			self.assertRaises(ServiceProviderError, job)
			with self.assertRaises(ServiceProviderError):
				actions._run_action("fetch", **self.args, scheduled=True)
		(failure,) = action_messages()
		self.assertIn("Test Connection", failure["message"]["message"])
		self.assertNotIn("test-secret", failure["message"]["message"])

	def test_fetch_logs_new_documents_only_for_selected_company(self):
		job = self.queue(actions.fetch_purchase_invoices)
		document = InboundDocument(provider_reference="new", xml=b"<malformed>")
		with patch.object(MockASP, "fetch_inbound", autospec=True, return_value=[document]) as fetch:
			job()
			self.assert_fetch_result("green", 1)
			job()
			self.assert_fetch_result("green", 0)
		self.assertEqual(fetch.call_args.args[0].config.company, self.company)
		self.assertEqual(fetch.call_args.args[1], {"received", "new"})
		logs = frappe.get_all(
			LOG, filters={"provider_reference": "new"}, fields=["company", "direction", "status"]
		)
		self.assertEqual(logs, [{"company": self.company, "direction": "Inbound", "status": "Invalid"}])
		self.assertFalse(frappe.db.exists("Purchase Invoice", {"company": self.company}))

	def assert_fetch_result(self, indicator, logged, failed=0):
		result = frappe.publish_realtime.call_args.kwargs
		self.assertEqual(result["user"], self.manager)
		self.assertTrue(result["after_commit"])
		self.assertEqual(result["message"]["indicator"], indicator)
		message = f"New inbound documents logged for {self.company}: {logged}."
		if failed:
			message += f" Documents that could not be fetched: {failed}. Check Error Log."
		self.assertEqual(result["message"]["message"], message)

	def test_partial_fetch_keeps_successes_and_retries_only_failed_details(self):
		self.microvista("C123")
		job = self.queue(actions.fetch_purchase_invoices)
		references = [f"R{i}" for i in range(10)]
		rows = [{"invoiceMasterId": ref, "invoiceDate": "05-10-2026"} for ref in references]
		listing = {"data": {"paginationData": rows}}
		detail = {"success": True, "data": {"Invoice": {"invoiceCurrencyCode": "AED"}}}
		answers = [listing, *[{"success": False}] * 3, *[detail] * 7]
		filters = {"company": self.company, "provider": "Microvista", "direction": "Inbound"}
		errors = frappe.db.count("Error Log")
		with patch.object(microvista.MicrovistaASP, "_call", side_effect=answers):
			job()
		self.assert_fetch_result("orange", 7, 3)
		self.assertEqual(frappe.db.count("Error Log"), errors + 3)
		self.assertCountEqual(
			frappe.get_all(LOG, filters=filters, pluck="provider_reference"), references[3:]
		)

		with patch.object(
			microvista.MicrovistaASP, "_call", side_effect=[listing, detail, detail, detail]
		) as call:
			job()
		self.assert_fetch_result("green", 3)
		self.assertEqual([c.kwargs["params"]["invoiceId"] for c in call.call_args_list[1:]], references[:3])
		self.assertCountEqual(frappe.get_all(LOG, filters=filters, pluck="provider_reference"), references)

	def test_failed_details_are_red_and_an_empty_listing_is_green(self):
		self.microvista("C123")
		job = self.queue(actions.fetch_purchase_invoices)
		listing = {"data": {"paginationData": [{"invoiceMasterId": "R1"}]}}
		empty = {"data": {"paginationData": []}}
		with patch.object(
			microvista.MicrovistaASP, "_call", side_effect=[listing, {"success": False}, empty]
		):
			job()
			self.assert_fetch_result("red", 0, 1)
			job()
			self.assert_fetch_result("green", 0)
		self.assertFalse(frappe.db.exists(LOG, {"company": self.company, "provider_reference": "R1"}))

	def test_scheduled_microvista_fetch_uses_the_long_queue_and_stays_silent(self):
		self.microvista("C123")
		with patch.object(frappe, "enqueue") as enqueue:
			pipeline._receive_pending(self.company)
		enqueue.assert_called_once()
		job, kwargs = enqueue.call_args.args[0], enqueue.call_args.kwargs
		self.assertEqual(kwargs.pop("queue"), "long")
		self.assertEqual(kwargs.pop("job_id"), f"uae-einvoice-fetch-{self.row.name}")
		self.assertTrue(kwargs.pop("deduplicate"))
		self.assertFalse(kwargs.pop("enqueue_after_commit"))
		with patch.object(microvista.MicrovistaASP, "_purchase_rows", return_value=[]):
			job(**kwargs)
		self.assertEqual(action_messages(), [])

	def test_button_and_scheduler_skip_an_active_continuation(self):
		self.microvista("C123")
		with (
			patch.object(actions, "is_job_enqueued", return_value=True) as active,
			patch.object(frappe, "enqueue") as enqueue,
		):
			self.assertIn("already queued", actions.fetch_purchase_invoices(**self.args))
			pipeline._receive_pending(self.company)
			enqueue.assert_not_called()
			active.assert_called_with(f"uae-einvoice-fetch-{self.row.name}-next")

	def test_sync_only_polls_sent_documents_in_the_selected_account(self):
		job = self.queue(actions.sync_invoice_status)
		with (
			patch.object(MockASP, "get_status", return_value=StatusResult("Cleared")) as poll,
			patch.object(MockASP, "submit") as submit,
		):
			job()
		self.assertCountEqual([call.args[0] for call in poll.call_args_list], ["sent", "delivered"])
		submit.assert_not_called()
		self.assertEqual(frappe.publish_realtime.call_args.kwargs["user"], self.manager)
		self.assertTrue(frappe.publish_realtime.call_args.kwargs["after_commit"])
		self.assertEqual(frappe.db.count(LOG, {"company": self.company, "status": "Cleared"}), 3)

	def test_manual_status_check_preserves_the_log_and_only_shows_safe_advice(self):
		log = frappe.get_doc(LOG, {"company": self.company, "provider_reference": "sent"})
		self.addCleanup(frappe.clear_messages)
		unreachable = ServiceProviderError("test-secret")
		unreachable.__cause__ = requests.ConnectionError("test-secret")
		for error, advice in (
			(ProviderEnvironmentError("Check Environment."), "Check Environment."),
			(GatewayTimeoutError("test-secret"), "did not respond"),
			(ServiceProviderLimitExceededError("test-secret"), "limited requests"),
			(unreachable, "Could not reach the provider. Check the connection and try again."),
			(requests.ConnectTimeout("test-secret"), "did not respond"),
			(ServiceProviderError("test-secret"), "Test Connection"),
		):
			frappe.clear_messages()
			with (
				self.subTest(error=type(error).__name__),
				patch.object(MockASP, "get_status", side_effect=error),
				patch.object(frappe, "log_error") as log_error,
			):
				log.check_status()
				log_error.assert_called_once()
				(message,) = frappe.get_message_log()
				self.assertEqual(message["title"], "Status Check Failed")
				self.assertEqual(message["indicator"], "red")
				self.assertIn(advice, message["message"])
				self.assertNotIn("test-secret", message["message"])
				log.reload()
				self.assertEqual(log.status, "Submitted")
				self.assertEqual(log.provider_reference, "sent")
				self.assertTrue(log.last_attempt_on)

		frappe.clear_messages()
		with patch.object(MockASP, "get_status", return_value=StatusResult("Cleared")):
			log.check_status()
		self.assertFalse(frappe.get_message_log())
		log.reload()
		self.assertEqual(log.status, "Cleared")

	def test_mixed_sync_summarizes_the_failure_once_and_preserves_success(self):
		job = self.queue(actions.sync_invoice_status)
		with (
			patch.object(
				MockASP,
				"get_status",
				side_effect=[ProviderEnvironmentError("Check Environment."), StatusResult("Cleared")],
			),
			patch.object(frappe, "log_error"),
		):
			job()
		(notice,) = action_messages()
		self.assertEqual(notice["user"], self.manager)
		self.assertEqual(notice["message"]["indicator"], "orange")
		self.assertIn("1. Failed checks: 1. Check Environment.", notice["message"]["message"])
		self.assertEqual(frappe.db.count(LOG, {"company": self.company, "status": "Cleared"}), 2)

	def test_failed_poll_leaves_status_and_reports_failure(self):
		job = self.queue(actions.sync_invoice_status)
		with (
			patch.object(MockASP, "get_status", side_effect=ServiceProviderError("offline")),
			patch.object(frappe, "log_error"),
		):
			job()
		self.assertEqual(
			frappe.db.get_value(LOG, {"company": self.company, "provider_reference": "sent"}, "status"),
			"Submitted",
		)
		(notice,) = action_messages()
		self.assertIn("Failed checks: 2", notice["message"]["message"])
		self.assertIn("Test Connection", notice["message"]["message"])
		self.assertNotIn("offline", notice["message"]["message"])
		self.assertEqual(notice["message"]["indicator"], "red")


class TestConcurrentFetch(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		suffix = frappe.generate_hash(length=4)
		self.manager = make_manager()
		self.companies = [make_uae_company(f"_Test Fetch {c} {suffix}", c + suffix) for c in "AB"]
		self.company = self.companies[1]
		settings = frappe.get_doc(SETTINGS)
		# Insert only our child rows so no existing settings or credentials are rewritten.
		for company in self.companies:
			self.row = settings.append(
				"companies",
				{
					"company": company,
					"provider": "Mock",
					"environment": "Sandbox",
					"enabled": 1,
					"extra_config": frappe.as_json({"inbound": {"R1": "<invalid>"}}),
				},
			).insert()
		self.addCleanup(self.remove_fixtures)
		frappe.db.commit()  # nosemgrep
		self.enterContext(self.set_user(self.manager))
		self.enterContext(patch.object(frappe, "publish_realtime"))

	def remove_fixtures(self):
		frappe.db.rollback()
		for company in self.companies:
			frappe.db.delete(LOG, {"company": company})
			frappe.db.delete(self.row.doctype, {"company": company})
			frappe.delete_doc("Company", company, delete_permanently=True)
		frappe.delete_doc("User", self.manager, delete_permanently=True)
		frappe.db.commit()  # nosemgrep
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def manual_fetch(self, site, sites_path):
		frappe.init(site, sites_path=sites_path)
		try:
			frappe.connect()
			frappe.flags.in_test = True
			frappe.set_user(self.manager)
			# Establish the waiting job's snapshot before the first job commits.
			frappe.get_doc(SETTINGS)
			actions._run_action("fetch", self.row.name, self.company, "Mock", "Sandbox")
		finally:
			frappe.destroy()

	def start_waiting_fetch(self):
		waiting = Event()
		filelock = inbound.filelock

		def wait_for_lock(*args, **kwargs):
			waiting.set()
			return filelock(*args, **kwargs)

		pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
		with patch.object(inbound, "filelock", wait_for_lock):
			job = pool.submit(self.manual_fetch, frappe.local.site, frappe.local.sites_path)
			self.assertTrue(waiting.wait(10))
		return job

	def microvista_job(self):
		self.row.db_set("provider", "Microvista")
		self.references = [f"R{i}" for i in range(12)]
		rows = [{"invoiceMasterId": ref, "invoiceDate": "05-10-2026"} for ref in self.references]
		self.listing = {"data": {"paginationData": rows}}
		self.detail = {"data": {"Invoice": {"invoiceCurrencyCode": "AED"}}}
		return lambda: actions._run_action("fetch", self.row.name, self.company, "Microvista", "Sandbox")

	def test_continuation_counts_the_whole_fetch_and_never_retries_failures_in_the_same_run(self):
		fetch = self.microvista_job()
		first = [self.listing, *[{"success": False}] * 3, *[self.detail] * 7]
		with (
			patch.object(frappe, "log_error"),
			patch.object(background_jobs, "get_queue", return_value=Mock(count=0)) as queue,
			patch.object(actions, "monotonic", return_value=0),
			patch.object(microvista, "monotonic", side_effect=[0] * 11 + [1300]),
			patch.object(microvista.MicrovistaASP, "_call", side_effect=first),
		):
			fetch()

		frappe.db.rollback()
		filters = {"company": self.company, "direction": "Inbound"}
		self.assertEqual(frappe.db.count(LOG, filters), 7)
		self.assertEqual(action_messages(), [])
		queue.assert_called_once_with("long", is_async=True)
		queue.return_value.enqueue_call.assert_called_once()
		queued = queue.return_value.enqueue_call.call_args.kwargs
		self.assertTrue(queued["job_id"].endswith(f"uae-einvoice-fetch-{self.row.name}-next"))
		self.assertEqual(queued["kwargs"]["user"], self.manager)
		job, kwargs = queued["kwargs"]["method"], queued["kwargs"]["kwargs"]
		self.assertEqual(kwargs["progress"]["references"], self.references[10:])
		self.assertEqual(set(kwargs["progress"]), {"period", "references", "received", "failed"})
		with patch.object(
			microvista.MicrovistaASP, "_call", side_effect=[self.listing, self.detail, self.detail]
		) as call:
			job(**kwargs)
		self.assertEqual(
			[c.kwargs["params"]["invoiceId"] for c in call.call_args_list[1:]], self.references[10:]
		)
		(result,) = action_messages()
		self.assertEqual(result["user"], self.manager)
		self.assertEqual(result["message"]["indicator"], "orange")
		self.assertIn(f"{self.company}: 9.", result["message"]["message"])
		self.assertIn("could not be fetched: 3.", result["message"]["message"])

		with patch.object(
			microvista.MicrovistaASP, "_call", side_effect=[self.listing, *[self.detail] * 3]
		) as call:
			fetch()
		self.assertEqual(
			[c.kwargs["params"]["invoiceId"] for c in call.call_args_list[1:]], self.references[:3]
		)
		self.assertCountEqual(
			frappe.get_all(LOG, filters=filters, pluck="provider_reference"), self.references
		)

	def test_fetch_writes_between_batches_and_saves_a_partial_batch_before_continuing(self):
		fetch = self.microvista_job()
		filters = {"company": self.company, "direction": "Inbound"}
		logged_at_request = []

		def reply(path, **kwargs):
			if "params" not in kwargs:
				return self.listing
			logged_at_request.append(frappe.db.count(LOG, filters))
			return self.detail

		with (
			patch.object(actions, "monotonic", return_value=0),
			patch.object(microvista, "monotonic", side_effect=[0] * 12 + [1300]),
			patch.object(microvista.MicrovistaASP, "_call", side_effect=reply),
			patch.object(frappe, "enqueue") as enqueue,
		):
			fetch()

		self.assertEqual(logged_at_request, [0] * 10 + [10])
		frappe.db.rollback()
		self.assertCountEqual(
			frappe.get_all(LOG, filters=filters, pluck="provider_reference"), self.references[:11]
		)
		progress = enqueue.call_args.kwargs["progress"]
		self.assertEqual(progress["references"], self.references[11:])
		self.assertEqual(progress["received"], 11)
		self.assertEqual(action_messages(), [])

	def test_changed_selection_stops_the_next_batch_and_keeps_committed_logs(self):
		fetch = self.microvista_job()

		def reply(path, **kwargs):
			if "params" not in kwargs:
				return self.listing
			if kwargs["params"]["invoiceId"] == "R9":
				self.row.db_set("environment", "Production")
			return self.detail

		with patch.object(microvista.MicrovistaASP, "_call", side_effect=reply):
			self.assertRaises(frappe.ValidationError, fetch)
		frappe.db.rollback()
		filters = {"company": self.company, "environment": "Sandbox"}
		self.assertEqual(frappe.db.count(LOG, filters), 10)
		self.row.db_set("environment", "Sandbox")
		with patch.object(
			microvista.MicrovistaASP, "_call", side_effect=[self.listing, self.detail, self.detail]
		) as call:
			fetch()
		self.assertEqual(
			[c.kwargs["params"]["invoiceId"] for c in call.call_args_list[1:]], self.references[10:]
		)
		self.assertCountEqual(
			frappe.get_all(LOG, filters=filters, pluck="provider_reference"), self.references
		)

	def test_manual_fetch_sees_the_reference_committed_while_waiting(self):
		with inbound.receive_lock(self.company):
			job = self.start_waiting_fetch()
			self.assertEqual(inbound.receive(self.company), 1)
		job.result(timeout=10)
		frappe.db.rollback()
		filters = {"company": ("in", self.companies)}
		self.assertEqual(
			frappe.get_all(LOG, filters=filters, fields=["company", "direction", "provider_reference"]),
			[{"company": self.company, "direction": "Inbound", "provider_reference": "R1"}],
		)
		self.assertFalse(frappe.db.exists("Purchase Invoice", filters))
		result = frappe.publish_realtime.call_args.kwargs
		self.assertEqual(result["user"], self.manager)
		self.assertIn(f"{self.company}: 0.", result["message"]["message"])

	def test_manual_fetch_rechecks_the_environment_after_waiting(self):
		with patch.object(MockASP, "fetch_inbound") as fetch:
			with inbound.receive_lock(self.company):
				job = self.start_waiting_fetch()
				self.row.db_set("environment", "Production")
			self.assertRaises(frappe.ValidationError, job.result, timeout=10)
			fetch.assert_not_called()
