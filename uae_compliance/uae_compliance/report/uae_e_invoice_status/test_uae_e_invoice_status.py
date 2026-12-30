import frappe
from frappe.desk.form.load import run_onload

from uae_compliance.tests import enable_einvoicing
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase
from uae_compliance.uae_compliance.report.uae_e_invoice_status import uae_e_invoice_status


class TestEInvoiceStatus(PipelineTestCase):
	def rows_of(self, doc, **filters):
		filters = {
			"company": self.company,
			"from_date": doc.posting_date,
			"to_date": doc.posting_date,
			**filters,
		}
		_columns, data = uae_e_invoice_status.execute(filters)
		return [row for row in data if row["invoice"] == doc.name]

	def test_a_submitted_invoice_is_listed_with_its_log_status(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)

		(row,) = self.rows_of(doc)

		self.assertEqual((row["status"], row["log"]), (log.status, log.name))

	def test_the_status_filter_keeps_only_that_status(self):
		doc, _enqueue = self.submit()

		self.assertEqual(len(self.rows_of(doc, status=self.log_of(doc).status)), 1)
		self.assertEqual(self.rows_of(doc, status="Cleared"), [])

	def test_an_invoice_without_a_log_is_not_sent(self):
		doc, _enqueue = self.submit()
		# A direct delete: the log's own delete is refused during the retention period.
		frappe.db.delete("UAE E-Invoice Log", {"reference_name": doc.name})

		(row,) = self.rows_of(doc, status="Not Sent")

		self.assertEqual(row["status"], "Not Sent")
		self.assertIsNone(row["log"])
		self.assertIsNone(row["action_required"])
		self.assertEqual(self.rows_of(doc, action_required="Yes"), [])
		self.assertEqual(self.rows_of(doc, action_required="No"), [])
		run_onload(doc.reload())
		self.assertIsNone(doc.get_onload().get("uae_einvoice_summary"))

	def test_changing_the_start_date_does_not_reclassify_prior_invoices(self):
		enable_einvoicing(self.company, mandatory_from=frappe.utils.add_days(self.date, 1))
		before, _enqueue = self.submit()
		enable_einvoicing(self.company, mandatory_from=self.date)
		self.assertEqual(self.rows_of(before), [])
		self.assertEqual(self.rows_of(before, status="Not Sent"), [])

		current, _enqueue = self.submit()
		log = self.log_of(current)
		log.db_set({"processing_details": None, "action_required": None})
		row_modified = log.reload().modified
		enable_einvoicing(self.company, mandatory_from=frappe.utils.add_days(self.date, 1))
		(row,) = self.rows_of(current)
		self.assertEqual(row["log"], log.name)
		self.assertFalse(row["processing_details"])
		self.assertEqual(self.rows_of(current, action_required="No"), [])
		run_onload(current.reload())
		self.assertEqual(current.get_onload("uae_einvoice_summary").name, log.name)
		self.assertEqual(log.reload().modified, row_modified)

	def test_report_and_invoice_show_the_saved_stage_and_independent_action(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		buyer = "Awaiting Buyer Provider Confirmation"
		fta = "Awaiting FTA Confirmation"
		both = "Awaiting Buyer Provider and FTA Confirmation"
		receipt = "Report Received — Awaiting Final Confirmation"
		for stage, action, matches in (
			(both, "No", (buyer, fta, both)),
			(fta, "Yes", (fta,)),
			(buyer, "No", (buyer,)),
			(receipt, "No", (fta, receipt)),
			("Delivery Confirmed", "No", ()),
		):
			with self.subTest(stage=stage):
				log.db_set({"processing_details": stage, "action_required": action})
				run_onload(doc.reload())
				summary = doc.get_onload("uae_einvoice_summary")
				self.assertEqual(
					(summary.name, summary.processing_details, summary.action_required),
					(log.name, stage, action),
				)
				(row,) = self.rows_of(doc, processing_details=stage, action_required=action)
				self.assertEqual((row["processing_details"], row["action_required"]), (stage, action))
				self.assertEqual(self.rows_of(doc, action_required="No" if action == "Yes" else "Yes"), [])
				for selection in (buyer, fta, both, receipt):
					self.assertEqual(
						len(self.rows_of(doc, processing_details=selection)), int(selection in matches)
					)
