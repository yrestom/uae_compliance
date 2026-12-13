from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime
from frappe.utils.jinja import get_email_from_template

from uae_compliance.uae_compliance.party_request import sender
from uae_compliance.uae_compliance.tests.party_request import (
	daily_limit,
	make_customer,
	make_request,
	make_reviewer,
)


class TestInformationEmails(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.db.rollback)
		self.enterContext(self.set_user(make_reviewer()))
		self.customer = make_customer("_Test UAE Request Sender")
		self.email = self.enterContext(patch.object(frappe, "sendmail"))
		self.enterContext(patch.object(sender, "daily_series", return_value="Test UAE mail quota"))

	def test_single_and_reminder_share_quota_and_rollback_returns_capacity(self):
		with daily_limit(2):
			name = sender.send_to_customer(self.customer)
			request = frappe.get_doc(sender.DOCTYPE, name)
			self.assertEqual(sender.remaining_today(), 1)
			frappe.db.savepoint("before_reminder")
			sender.RequestSender().remind(request)
			self.assertEqual(sender.remaining_today(), 0)
			other = make_customer("_Test UAE Over Limit")
			self.assertRaises(sender.DailyLimitReached, sender.send_to_customer, other)
			self.assertEqual(self.email.call_count, 2)
			self.assertFalse(frappe.db.exists(sender.DOCTYPE, {"customer": other}))
			frappe.db.rollback(save_point="before_reminder")
			self.assertEqual(sender.remaining_today(), 1)

	def test_unlimited_and_template(self):
		with daily_limit(0):
			self.assertIsNone(sender.remaining_today())
			sender.send_to_customer(self.customer)
		args = self.email.call_args.kwargs
		self.assertTrue(args["redact_message_after_send"])
		html, _ = get_email_from_template(args["template"], args["args"])
		self.assertIn("/party-info?request=", html)
		self.assertIn("&amp;token=", html)

	def test_failed_reminder_does_not_block_next_customer_or_consume_quota(self):
		other = make_customer("_Test UAE Next Reminder", "second@example.com")
		first, _ = make_request(self.customer, recipient_email="owner@example.com")
		second, _ = make_request(other, recipient_email="second@example.com")
		for doc in (first, second):
			doc.db_set("last_sent_on", add_days(now_datetime(), -10))

		self.email.side_effect = [frappe.ValidationError("Mail queue unavailable"), True]
		frappe.db.savepoint("before_requests")
		rollback = frappe.db.rollback
		with (
			daily_limit(1),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback", side_effect=lambda: rollback(save_point="before_requests")),
			patch.object(frappe, "log_error") as log_error,
			patch.object(sender, "due_requests", side_effect=[[first.name, second.name], []]),
		):
			sender.send_due_reminders()
			log_error.assert_called_once()
			self.assertEqual(sender.remaining_today(), 0)
		self.assertEqual(first.reload().reminders_sent, 0)
		self.assertEqual(second.reload().reminders_sent, 1)

	def test_disabled_customers_are_excluded_from_counts_and_single_sends(self):
		before = sender.get_bulk_counts(sender.SCOPE_ALL)
		frappe.db.set_value("Customer", self.customer, "disabled", 1)
		after = sender.get_bulk_counts(sender.SCOPE_ALL)
		self.assertEqual(before["to_send"], after["to_send"] + 1)
		self.assertRaises(frappe.ValidationError, sender.send_to_customer, self.customer)
		self.email.assert_not_called()

	def test_link_and_reminder_intervals_must_be_positive(self):
		for field in ("info_request_validity_days", "info_request_reminder_days"):
			settings = frappe.get_doc("UAE Compliance Settings")
			settings.set(field, 0)
			self.assertRaises(frappe.ValidationError, settings.validate_request_settings)

	def test_defaults_are_idempotent_and_preserve_explicit_zeros(self):
		from uae_compliance.uae_compliance.setup import set_information_request_defaults

		settings = "UAE Compliance Settings"
		frappe.db.set_single_value(settings, "info_request_daily_limit", 0)
		frappe.db.delete("Singles", {"doctype": settings, "field": "info_request_validity_days"})
		set_information_request_defaults()
		set_information_request_defaults()
		values = frappe.db.get_singles_dict(settings, cast=True)
		self.assertEqual(values.info_request_daily_limit, 0)
		self.assertEqual(values.info_request_validity_days, 30)

	def test_unmailed_request_is_not_due_for_a_reminder(self):
		doc, _ = make_request(self.customer)
		self.assertNotIn(doc.name, sender.due_requests({"last_sent_on": ["<=", now_datetime()]}))
