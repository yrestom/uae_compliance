import datetime
from unittest import TestCase

import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.uae_compliance.utils.print_data import get_issue_order, get_value_before_credit_note


class TestCreditNoteValue(FrappeTestCase):
	def test_backfill_sums_only_earlier_submitted_credit_notes(self):
		# Exercise the real SELECT so Frappe validates the fields and returns the aliased amounts.
		original = "_Test Original Invoice"
		frappe.db.bulk_insert(
			"Sales Invoice",
			fields=["name", "return_against", "is_return", "docstatus", "base_net_total", "posting_date"],
			values=[
				(original, None, 0, 1, 500, "2026-03-01"),
				("_Test First", original, 1, 1, -100, "2026-03-02"),
				("_Test Draft", original, 1, 0, -50, "2026-03-03"),
				("_Test Second", original, 1, 1, -25, "2026-03-04"),
				("_Test Current", original, 1, 1, -75, "2026-03-05"),
				("_Test Later", original, 1, 1, -10, "2026-03-06"),
			],
		)
		note = frappe._dict(name="_Test Current", return_against=original, posting_date="2026-03-05")

		self.assertEqual(get_value_before_credit_note(note, issued_before=get_issue_order(note)), 375)
		self.assertEqual(get_value_before_credit_note(note), 365)


class TestIssueOrder(TestCase):
	def test_times_are_compared_as_times_not_strings(self):
		"""'9:00:00' sorts after '10:00:00' as text, which is what a database timedelta prints as."""
		nine = frappe._dict(
			posting_date="2026-03-01",
			posting_time=datetime.timedelta(hours=9),
			creation="2026-03-01 08:00:00",
		)
		ten = frappe._dict(posting_date="2026-03-01", posting_time="10:00:00", creation="2026-03-01 08:00:00")

		self.assertLess(get_issue_order(nine), get_issue_order(ten))

	def test_date_dominates_time(self):
		earlier = frappe._dict(
			posting_date="2026-03-01", posting_time="23:00:00", creation="2026-03-01 08:00:00"
		)
		later = frappe._dict(
			posting_date="2026-03-02", posting_time="01:00:00", creation="2026-03-01 08:00:00"
		)

		self.assertLess(get_issue_order(earlier), get_issue_order(later))

	def test_creation_breaks_ties(self):
		first = frappe._dict(
			posting_date="2026-03-01", posting_time="10:00:00", creation="2026-03-01 08:00:00"
		)
		second = frappe._dict(
			posting_date="2026-03-01", posting_time="10:00:00", creation="2026-03-01 08:00:01"
		)

		self.assertLess(get_issue_order(first), get_issue_order(second))
