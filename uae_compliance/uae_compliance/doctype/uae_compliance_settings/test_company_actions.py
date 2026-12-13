from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from uae_compliance.exceptions import ServiceProviderError
from uae_compliance.tests import make_uae_company
from uae_compliance.uae_compliance.doctype.uae_compliance_settings import uae_compliance_settings as actions
from uae_compliance.uae_compliance.einvoice import inbound
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument, StatusResult
from uae_compliance.uae_compliance.einvoice.asp_clients import microvista
from uae_compliance.uae_compliance.einvoice.asp_clients.mock import MockASP
from uae_compliance.uae_compliance.einvoice.registry import get_client

SETTINGS = "UAE Compliance Settings"
LOG = "UAE E-Invoice Log"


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
		return lambda: job(**kwargs)

	def microvista(self, code):
		self.row.update(
			{
				"provider": "Microvista",
				"client_id": "test-id",
				"client_secret": "test-secret",
				"endpoint_url": "https://asp.example",
				"extra_config": frappe.as_json({"client_code": code}),
			}
		)
		self.settings.save()
		self.args["provider"] = "Microvista"
		self.addCleanup(frappe.cache.delete_value, get_client(self.company)._token_key())

	def test_connection_checks_the_saved_microvista_account_without_importing(self):
		self.microvista("C123")
		token = {"success": True, "data": {"access_token": "example"}}
		empty = {"success": True, "data": {"paginationData": []}}
		replies = [Mock(status_code=200, json=Mock(return_value=body)) for body in (token, empty)]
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
		self.assertIn("Failed checks: 2", frappe.publish_realtime.call_args.kwargs["message"]["message"])
		self.assertEqual(frappe.publish_realtime.call_args.kwargs["message"]["indicator"], "orange")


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
