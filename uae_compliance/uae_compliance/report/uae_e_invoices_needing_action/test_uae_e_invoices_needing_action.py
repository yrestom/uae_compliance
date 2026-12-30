from unittest.mock import patch

import frappe
from frappe import _
from frappe.desk import query_report
from frappe.modules.import_file import get_file_path, read_doc_from_file
from frappe.tests import IntegrationTestCase

from uae_compliance.patches import update_einvoice_action_card
from uae_compliance.tests import make_uae_company
from uae_compliance.uae_compliance.einvoice import pipeline
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase

CARD = "E-Invoices Needing Action"
REPORT = "UAE E-Invoices Needing Action"
LOG = "UAE E-Invoice Log"


def shipped_card():
	return read_doc_from_file(get_file_path("UAE Compliance", "Number Card", CARD))


class TestEInvoicesNeedingAction(PipelineTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_action_report")
		self.addCleanup(frappe.db.rollback, save_point="before_action_report")
		frappe.db.set_value("Company", self.company, "uae_compliance_manual_einvoice_submission", 0)
		self.card = frappe.get_doc(shipped_card())
		self.card.validate()
		self.user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"action-report-{frappe.generate_hash(length=10)}@example.com",
				"first_name": "Action Report",
				"send_welcome_email": 0,
				"roles": [{"role": "Accounts User"}],
			}
		).insert()

	def rows(self):
		with self.set_user(self.user.name):
			report = query_report.run(self.card.report_name, filters={}, ignore_prepared_report=True)
		self.assertFalse(report["add_total_row"])
		count = next(col for col in report["columns"] if col["fieldname"] == self.card.report_field)
		self.assertEqual((count["fieldtype"], count["hidden"]), ("Int", 1))
		return report["result"]

	def test_card_counts_the_logs_opened_by_the_accountant(self):
		self.assertEqual(
			(self.card.type, self.card.report_name, self.card.report_function), ("Report", REPORT, "Sum")
		)
		self.assertEqual((self.card.filters_json, self.card.dynamic_filters_json), ("{}", "{}"))
		existing = {row["log"] for row in self.rows()}
		old, _enqueue = self.submit()
		rejection = self.log_of(old)
		rejection.db_set(
			{
				"status": "Rejected",
				"action_required": None,
				"processing_details": None,
				"errors": "Missing buyer ID\nSecond error",
			}
		)
		modified = rejection.reload().modified
		cancelled, _enqueue = self.submit()
		self.log_of(cancelled).db_set({"status": "Rejected", "action_required": ""})
		cancelled.reload().cancel()
		waiting, _enqueue = self.submit()
		self.log_of(waiting).db_set(
			{
				"status": "Submitted",
				"action_required": "No",
				"processing_details": "Awaiting Buyer Provider and FTA Confirmation",
			}
		)
		frappe.get_doc(
			{
				"doctype": LOG,
				"company": self.company,
				"direction": "Inbound",
				"status": "Invalid",
			}
		).insert()
		frappe.db.set_value("Company", self.company, "uae_compliance_manual_einvoice_submission", 1)
		manual, _enqueue = self.submit()
		held = self.log_of(manual)
		self.assertEqual(held.action_required, "Yes")

		rows = [row for row in self.rows() if row["log"] not in existing]
		self.assertCountEqual([row["log"] for row in rows], [rejection.name, held.name])
		self.assertEqual(sum(row[self.card.report_field] for row in rows), 2)
		legacy = next(row for row in rows if row["log"] == rejection.name)
		self.assertEqual(legacy["invoice"], old.name)
		self.assertFalse(legacy["action_required"])
		self.assertEqual(legacy["detail"], _("No assessment. Included by status.") + " Missing buyer ID")
		current = next(row for row in rows if row["log"] == held.name)
		self.assertEqual(
			(current["action_required"], current["processing_details"]), ("Yes", "Pending Manual Submission")
		)

		with self.set_user(self.user.name), patch("frappe.enqueue"):
			pipeline.send_einvoice(manual.name)
		remaining = [row for row in self.rows() if row["log"] not in existing]
		self.assertEqual([row["log"] for row in remaining], [rejection.name])
		self.assertEqual(sum(row[self.card.report_field] for row in remaining), 1)
		self.assertEqual((rejection.reload().modified, rejection.action_required), (modified, None))

	def test_only_unevaluated_failures_fall_back_to_status(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		for status, action, included in (
			("Failed", "", True),
			("Invalid", None, True),
			("Rejected", "No", False),
			("Submitted", "", False),
			("Submitted", "Yes", True),
		):
			with self.subTest(status=status, action=action):
				log.db_set({"status": status, "action_required": action})
				self.assertEqual(log.name in {row["log"] for row in self.rows()}, included)

	def test_company_permission_leaves_an_empty_report_and_zero_count(self):
		doc, _enqueue = self.submit()
		self.log_of(doc).db_set({"status": "Rejected", "action_required": "Yes"})
		other = make_uae_company("_Test Action Report Company", "TARC")
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": self.user.name,
				"allow": "Company",
				"for_value": other,
				"apply_to_all_doctypes": 1,
			}
		).insert()
		rows = self.rows()
		self.assertEqual(rows, [])
		self.assertEqual(sum(row[self.card.report_field] for row in rows), 0)


class TestActionCardUpgrade(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_card_upgrade")
		self.addCleanup(frappe.db.rollback, save_point="before_card_upgrade")
		frappe.db.set_value(
			"Number Card",
			CARD,
			{
				"label": CARD,
				"is_public": 1,
				"is_standard": 1,
				"module": "UAE Compliance",
				"color": "#E24C4C",
				"background_color": None,
				"currency": None,
				"show_full_number": 0,
				"stats_time_interval": "Daily",
				"aggregate_function_based_on": None,
				"parent_document_type": None,
				"method": None,
				"filters_config": None,
				"type": "Document Type",
				"document_type": LOG,
				"function": "Count",
				"report_name": None,
				"report_field": None,
				"report_function": None,
				"filters_json": frappe.as_json(
					[
						[LOG, "direction", "=", "Outbound", False],
						[LOG, "status", "in", ["Invalid", "Failed", "Rejected"], False],
					],
					indent=None,
				),
				"dynamic_filters_json": "[]",
				"show_percentage_stats": 1,
			},
		)

	def test_standard_upgrade_matches_a_fresh_install(self):
		definition = shipped_card()
		self.assertEqual(definition["modified"], "2026-11-13 00:00:00.000000")
		before = frappe.get_doc("Number Card", CARD)
		update_einvoice_action_card.execute()
		card = frappe.get_doc("Number Card", CARD)
		card.validate()
		self.assertEqual(card.modified, before.modified)
		self.assertFalse(card.document_type)
		for field in (
			"type",
			"function",
			"filters_json",
			"dynamic_filters_json",
			"report_name",
			"report_field",
			"report_function",
			"show_percentage_stats",
		):
			self.assertEqual(card.get(field), definition[field], field)

	def test_local_edits_survive_the_patch(self):
		for field, value in (
			("label", "Follow up"),
			("filters_json", "[]"),
			("color", "#123456"),
			("is_public", 0),
		):
			with self.subTest(field=field):
				previous = frappe.db.get_value("Number Card", CARD, field)
				frappe.db.set_value("Number Card", CARD, field, value)
				before = frappe.get_doc("Number Card", CARD).as_dict()
				update_einvoice_action_card.execute()
				self.assertEqual(frappe.get_doc("Number Card", CARD).as_dict(), before)
				frappe.db.set_value("Number Card", CARD, field, previous)
