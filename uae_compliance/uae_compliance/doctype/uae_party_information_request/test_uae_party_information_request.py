import inspect
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from uae_compliance.tests import make_address
from uae_compliance.uae_compliance.party_request import public_form, sender
from uae_compliance.uae_compliance.party_request.sender import (
	DOCTYPE,
	SCOPE_ALL,
	SCOPE_MISSING,
	RequestSender,
	eligible_customers,
)
from uae_compliance.uae_compliance.party_request.uploads import MAX_BYTES, UploadSaver
from uae_compliance.uae_compliance.tests.party_request import (
	FORM,
	PDF,
	daily_limit,
	make_customer,
	make_request,
	make_reviewer,
)

# We create our own customers and use the countries seeded by Frappe.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Customer", "Country"]

submit = inspect.unwrap(public_form.submit)


def only(customers):
	"""Limits the bulk query to these customers: the test site holds others, and the job commits."""
	real = sender.customer_rows

	def rows(scope, skip=(), limit=None, with_email=None):
		found = real(scope, skip=skip, with_email=with_email)
		return [row for row in found if row.name in customers][: limit or None]

	return patch.object(sender, "customer_rows", rows)


def fake_request(files):
	return SimpleNamespace(files=files, host="localhost", headers={})


def upload(name):
	return SimpleNamespace(filename=name, read=lambda size=-1: PDF)


class TestPartyRequest(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.db.rollback)
		self.fixture_user = frappe.session.user
		self.enterContext(self.set_user(make_reviewer()))
		self.customer = make_customer()
		self.sendmail = self.enterContext(patch.object(frappe, "sendmail"))
		self.enterContext(patch.object(sender, "daily_series", return_value="TEST-PIR-DAILY"))
		# Keep the jobs' commits within the test transaction.
		self.enterContext(patch.object(frappe.local.db, "commit"))

	def test_only_sender_can_issue_links_and_link_details_cannot_be_changed(self):
		doc = frappe.get_doc({"doctype": DOCTYPE, "customer": self.customer})
		self.assertRaises(frappe.ValidationError, doc.insert)
		request, token = make_request(self.customer)
		for field, value in (
			("recipient_email", "other@example.com"),
			("token", "changed"),
			("expires_on", now_datetime()),
			("status", "Submitted"),
		):
			with self.subTest(field=field):
				request.reload()
				request.set(field, value)
				self.assertRaises(frappe.ValidationError, request.save)

	def test_recipient_change_invalidates_the_link_even_if_customer_email_is_stale(self):
		name = RequestSender().send(self.customer)
		doc = frappe.get_doc(DOCTYPE, name)
		token = doc.get_password("token")
		contact = frappe.get_doc(
			"Contact", frappe.db.get_value("Customer", self.customer, "customer_primary_contact")
		)
		contact.email_ids[0].email_id = "new@example.com"
		contact.save()
		self.assertRaises(frappe.PermissionError, public_form.get_open_request, name, token)
		self.assertIn(self.customer, eligible_customers(SCOPE_ALL))
		RequestSender().remind(doc)
		self.assertEqual(doc.reload().status, "Expired")
		self.sendmail.assert_called_once()
		RequestSender().send(self.customer)
		self.assertEqual(self.sendmail.call_args.kwargs["recipients"], ["new@example.com"])

	def test_token_must_match_and_be_open(self):
		request, token = make_request(self.customer)
		self.assertEqual(public_form.get_open_request(request.name, token).name, request.name)
		for bad in ("wrong", "", None, ["token"], {"token": "bad"}):
			self.assertRaises(frappe.PermissionError, public_form.get_open_request, request.name, bad)

		for bad in ("UAE-PIR-99999", "", None, ["request"], {"name": request.name}):
			self.assertRaises(frappe.PermissionError, public_form.get_open_request, bad, token)
		request.db_set("expires_on", add_days(now_datetime(), -1))
		self.assertRaises(frappe.PermissionError, public_form.get_open_request, request.name, token)

	def test_the_page_shows_the_form_for_a_good_link_and_one_message_for_a_bad_one(self):
		from frappe.website.serve import get_response

		request, token = make_request(self.customer)
		frappe.db.set_value("Customer", self.customer, "customer_name", 'Acme "North" Ltd')
		for link_token, expected in ((token, 'name="customer_type"'), ("bad", "invalid or has expired")):
			frappe.local.form_dict = frappe._dict({"request": request.name, "token": link_token})
			response = get_response("/party-info")
			self.assertEqual(response.status_code, 200)
			html = response.get_data(as_text=True)
			self.assertIn(expected, html)
			if link_token == token:
				from bs4 import BeautifulSoup

				self.assertEqual(
					BeautifulSoup(html, "html.parser").find(id="legal_name")["value"], 'Acme "North" Ltd'
				)

	def test_send_emails_the_primary_contact_and_blocks_a_second_request(self):
		name = RequestSender().send(self.customer)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "recipient_email"), "owner@example.com")
		args = self.sendmail.call_args.kwargs
		self.assertEqual(args["recipients"], ["owner@example.com"])
		self.assertIn(f"/party-info?request={name}&token=", args["args"]["link"])
		self.assertRaises(frappe.ValidationError, RequestSender().send, self.customer)

	def test_send_needs_an_email(self):
		customer = make_customer("_Test PIR No Email", email=None)
		self.assertRaises(frappe.ValidationError, RequestSender().send, customer)

	def test_bulk_scope(self):
		self.assertIn(self.customer, eligible_customers(SCOPE_ALL))
		self.assertIn(self.customer, eligible_customers(SCOPE_MISSING))
		frappe.db.set_value(
			"Customer", self.customer, {"uae_trn": "100123456789003", "uae_tin": "1234567890"}
		)
		self.assertNotIn(self.customer, eligible_customers(SCOPE_MISSING))
		RequestSender().send(self.customer)
		self.assertNotIn(self.customer, eligible_customers(SCOPE_ALL))

	def test_bulk_runs_in_chunks_and_stops_at_the_daily_limit(self):
		customers = [make_customer(f"_Test PIR Bulk {i}", f"bulk{i}@example.com") for i in range(5)]
		jobs = []
		with (
			only(customers),
			patch.object(sender, "CHUNK_SIZE", 2),
			patch.object(frappe, "enqueue", lambda fn, queue, **kw: jobs.append(kw)),
		):
			sender.run_bulk(SCOPE_ALL, frappe.session.user, 5)
			self.assertEqual(len(jobs), 1)  # 2 sent, the next chunk is queued
			self.assertEqual(frappe.db.count(DOCTYPE, {"customer": ["in", customers]}), 2)

			with daily_limit(3):
				sender.run_bulk(**jobs.pop())
				# The limit leaves room for one more, then the run ends with customers still to send.
				self.assertEqual(
					(len(jobs), frappe.db.count(DOCTYPE, {"customer": ["in", customers]})), (0, 3)
				)
				self.assertEqual(len(eligible_customers(SCOPE_ALL)), 2)

	def test_a_failing_customer_is_not_retried_by_the_next_chunk(self):
		customers = [make_customer(f"_Test PIR Fail {i}", f"fail{i}@example.com") for i in range(2)]
		jobs = []
		real_send = RequestSender.send
		# A failed job rolls back its own transaction. Retain the test fixtures it would have inherited.
		frappe.db.savepoint("before_send")
		rollback = frappe.db.rollback

		def send(sender_self, customer):
			if customer == customers[0]:
				frappe.throw("boom")
			return real_send(sender_self, customer)

		with (
			only(customers),
			patch.object(sender, "CHUNK_SIZE", 1),
			patch.object(frappe, "enqueue", lambda fn, queue, **kw: jobs.append(kw)),
			patch.object(RequestSender, "send", send),
			patch.object(frappe.local.db, "rollback", side_effect=lambda: rollback(save_point="before_send")),
		):
			sender.run_bulk(SCOPE_ALL, frappe.session.user, 2)
			while jobs:
				sender.run_bulk(**jobs.pop())

		self.assertEqual(frappe.db.get_value(DOCTYPE, {"customer": customers[1]}, "status"), "Sent")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"customer": customers[0]}))

	def test_reminders_stop_at_the_daily_limit(self):
		customers = [make_customer(f"_Test PIR Remind {i}", f"remind{i}@example.com") for i in range(3)]
		due = []
		for customer in customers:
			request, _token = make_request(customer)
			request.db_set("last_sent_on", add_days(now_datetime(), -8))
			due.append(request.name)

		with daily_limit(2), patch.object(sender, "due_requests", side_effect=[due, []]):
			sender.process_daily()
		self.assertEqual(self.sendmail.call_count, 2)

	def test_daily_job_expires_links_and_reminds_once_due(self):
		request, _token = make_request(self.customer)
		self.enterContext(patch.object(sender, "due_requests", side_effect=[[request.name], [], []]))
		request.db_set(
			{"last_sent_on": add_days(now_datetime(), -8), "expires_on": add_days(now_datetime(), 3)}
		)
		sender.process_daily()
		request.reload()
		self.assertEqual((request.status, request.reminders_sent), ("Sent", 1))

		request.db_set("expires_on", add_days(now_datetime(), -1))
		sender.process_daily()
		self.assertEqual(frappe.db.get_value(DOCTYPE, request.name, "status"), "Expired")

	def submit_form(self, **values):
		request, token = make_request(self.customer)
		files = {
			"trade_licence": upload("tl.pdf"),
			"vat_certificate": upload("vat.pdf"),
			"address_proof": upload("proof.pdf"),
		}
		with self.set_user("Guest"), patch.object(frappe.local, "request", fake_request(files), create=True):
			frappe.local.form_dict = frappe._dict({"request": request.name, "token": token, **FORM, **values})
			submit(request.name, token)

		request.reload()
		self.assertEqual(request.status, "Submitted")
		self.assertTrue(request.address_proof.startswith("/private/files/"))
		# The link works once.
		self.assertRaises(frappe.PermissionError, public_form.get_open_request, request.name, token)
		return request

	def test_submit_then_approve_updates_the_customer(self):
		request = self.submit_form()
		request.attach_documents_to_customer = 1
		request.approve()
		customer = frappe.get_doc("Customer", self.customer)
		self.assertEqual((customer.uae_trn, customer.uae_tin), ("100123456789003", "1234567890"))
		self.assertEqual(customer.uae_licence_authority, "DED")
		self.assertEqual(
			frappe.db.get_value("Address", customer.customer_primary_address, "uae_emirate"), "Dubai"
		)
		emails = frappe.get_doc("Contact", customer.customer_primary_contact).email_ids
		self.assertEqual([row.email_id for row in emails], ["a@example.com", "b@example.com"])
		self.assertEqual(customer.customer_name, "_Test PIR Customer")  # the name change was not accepted
		self.assertEqual(
			frappe.db.count("File", {"attached_to_doctype": "Customer", "attached_to_name": customer.name}), 3
		)

	def test_approval_saves_reviewed_values_and_checks_stored_status(self):
		request = self.submit_form(customer_type="Partnership")
		stale = frappe.get_doc(DOCTYPE, request.name)
		stale.customer = make_customer("_Test PIR Wrong Customer")
		self.assertRaises(frappe.ValidationError, stale.approve)
		self.assertRaises(frappe.ValidationError, stale.reject, "Wrong customer")
		stale.reload()
		request.city = "Abu Dhabi"
		request.email_ids = "reviewed@example.com"
		request.approve()
		request.reload()
		self.assertEqual(request.status, "Approved")
		self.assertEqual(request.email_ids, "reviewed@example.com")
		customer = frappe.get_doc("Customer", self.customer)
		self.assertEqual(customer.customer_type, "Partnership")
		self.assertEqual(request.city, "Abu Dhabi")
		self.assertEqual(
			frappe.db.get_value("Address", customer.customer_primary_address, "city"), request.city
		)
		self.assertFalse(
			frappe.db.exists("File", {"attached_to_doctype": "Customer", "attached_to_name": customer.name})
		)
		self.assertEqual(
			frappe.db.get_value("Contact", customer.customer_primary_contact, "email_id"), request.email_ids
		)
		self.assertRaises(frappe.ValidationError, stale.approve)
		self.assertRaises(frappe.ValidationError, stale.reject, "Too late")
		self.assertEqual(frappe.db.get_value(DOCTYPE, request.name, "status"), "Approved")

	def test_review_requires_customer_write_and_a_reason_to_reject(self):
		request = self.submit_form()
		with self.set_user("Guest"):
			self.assertRaises(frappe.PermissionError, request.approve)
			self.assertRaises(frappe.PermissionError, request.reject, "Declined")

		with self.set_user(self.fixture_user):
			accounts_manager = make_reviewer(can_update_customer=False)
		frappe.db.savepoint("before_approval")
		with self.set_user(accounts_manager):
			self.assertRaises(frappe.PermissionError, request.approve)
		frappe.db.rollback(save_point="before_approval")
		request.reload()
		self.assertEqual(request.status, "Submitted")

		self.assertRaises(frappe.ValidationError, request.reject, "   ")
		request.reject("  Incomplete  ")
		request.reload()
		self.assertEqual((request.status, request.rejection_reason), ("Rejected", "Incomplete"))

	def test_review_revalidates_values_and_required_private_documents(self):
		request = self.submit_form()
		for field, value in (
			("email_ids", " ; ; "),
			("contact_person", "   "),
			("address_proof", ""),
			("trade_licence", ""),
			("vat_certificate", "/private/files/other.pdf"),
		):
			with self.subTest(field=field):
				request.reload()
				request.set(field, value)
				self.assertRaises(frappe.ValidationError, request.approve)

		self.assertEqual(frappe.db.get_value(DOCTYPE, request.name, "status"), "Submitted")

	def test_unchanged_contact_preserves_secondary_rows_and_primary_email(self):
		contact = frappe.get_doc(
			"Contact", frappe.db.get_value("Customer", self.customer, "customer_primary_contact")
		)
		contact.middle_name = "Maryam"
		contact.last_name = "Ali"
		contact.email_ids[0].is_primary = 0
		contact.append("email_ids", {"email_id": "main@example.com", "is_primary": 1})
		contact.append("phone_nos", {"phone": "+971501111111"})
		contact.append("phone_nos", {"phone": FORM["mobile_no"], "is_primary_mobile_no": 1})
		contact.save()

		frappe.db.set_value("Customer", self.customer, "email_id", contact.email_id)
		values = public_form.FormValues(self.customer).contact_values()
		self.assertEqual(values["email_ids"], "main@example.com")
		request = self.submit_form(**{field: value for field, value in values.items() if value})
		request.approve()
		contact.reload()
		self.assertEqual(contact.full_name, "Owner Maryam Ali")
		self.assertEqual(contact.email_id, "main@example.com")
		self.assertEqual(
			[row.email_id for row in contact.email_ids], ["owner@example.com", "main@example.com"]
		)
		self.assertEqual([row.phone for row in contact.phone_nos], ["+971501111111", FORM["mobile_no"]])

	def test_approval_refuses_a_shared_contact_or_address(self):
		other = make_customer("_Test PIR Other", email=None)
		contact = frappe.get_doc(
			"Contact", frappe.db.get_value("Customer", self.customer, "customer_primary_contact")
		)
		contact.append("links", {"link_doctype": "Customer", "link_name": other})
		contact.save()
		request = self.submit_form()
		self.assertRaises(frappe.ValidationError, request.approve)
		self.assertEqual(contact.reload().email_id, "owner@example.com")

		contact.remove(contact.links[-1])
		contact.save()
		address = make_address(
			"_Test PIR Shared", FORM["country"], customer=self.customer, uae_emirate="Dubai"
		)
		address.append("links", {"link_doctype": "Customer", "link_name": other})
		address.save()
		frappe.db.set_value("Customer", self.customer, "customer_primary_address", address.name)
		request.reload()
		self.assertRaises(frappe.ValidationError, request.approve)
		self.assertEqual(address.reload().city, "Test City")

	def test_unsupported_extension_and_oversized_upload_are_refused(self):
		saver = UploadSaver(None, {})
		for filename, content in (("x.bin", bytes(4)), ("x.pdf", b"MZ"), ("x.pdf", PDF + bytes(MAX_BYTES))):
			self.assertRaises(frappe.ValidationError, saver.check, "trade_licence", filename, content)

	def assertRefused(self, request, token, files):
		with patch.object(frappe.local, "request", fake_request(files), create=True):
			self.assertRaises(frappe.ValidationError, submit, request.name, token)

	def test_invalid_values_and_files_are_refused(self):
		request, token = make_request(self.customer)
		frappe.local.form_dict = frappe._dict({"request": request.name, "token": token, **FORM, "tin": "12"})
		self.assertRefused(request, token, {})

		frappe.local.form_dict = frappe._dict({"request": request.name, "token": token, **FORM})
		bad = SimpleNamespace(filename="x.pdf", read=lambda size=-1: b"MZ not a pdf")
		self.assertRefused(request, token, {"trade_licence": bad})
		with patch.object(UploadSaver, "insert_file") as insert:
			self.assertRefused(request, token, {"address_proof": upload("p.pdf")})
			insert.assert_not_called()
		self.assertEqual(frappe.db.get_value(DOCTYPE, request.name, "status"), "Sent")
