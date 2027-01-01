import json
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, add_years, getdate, now_datetime
from lxml import etree

from uae_compliance.tests import (
	enable_einvoicing,
	make_customer,
	make_einvoice_item,
	make_sales_invoice,
	make_uae_company,
)
from uae_compliance.uae_compliance.einvoice import pipeline, scope
from uae_compliance.uae_compliance.einvoice.asp_client import StatusResult, SubmitResult
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import MicrovistaASP
from uae_compliance.uae_compliance.einvoice.exceptions import (
	EInvoiceError,
	ProviderEnvironmentError,
	ProviderRejectedError,
)
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase, _text


class PipelineTestCase(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		enable_einvoicing(self.company)

	def invoice(self, *args, **kwargs):
		kwargs.setdefault("uae_invoice_type", "Tax Invoice")
		return super().invoice(*args, **kwargs)

	def submit(self, **kwargs):
		"""A submitted invoice, with the background job it queues captured instead of run."""
		with patch("frappe.enqueue") as enqueue:
			doc = self.invoice(submit=True, **kwargs)

		return doc, enqueue

	def log_of(self, doc):
		return pipeline.get_log(doc.name)

	def join_tax_group(self):
		member = make_uae_company("_Test UAE Group Member B", "TGB")
		customer = frappe.get_doc("Customer", "_Test UAE Customer")
		customer.is_internal_customer = 1
		customer.represents_company = member
		customer.append("companies", {"company": self.company})
		customer.save()
		return frappe.get_doc(
			{
				"doctype": "UAE Tax Group",
				"group_name": "_Test Scope Group",
				"representative_member": self.company,
				"members": [{"company": self.company}, {"company": member}],
			}
		).insert()

	def set_intra_group_exclusion(self, switch, end):
		frappe.db.set_single_value(
			"UAE Compliance Settings", {"exclude_intra_vat_group": switch, "intra_group_grace_end": end}
		)
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

	def cancel_and_amend(self, doc):
		doc.reload()
		doc.cancel()
		doc.reload()
		amended = frappe.copy_doc(doc)
		amended.amended_from = doc.name
		amended.docstatus = 0
		amended.insert()
		return amended.reload()

	def settle(self, log, polls=2):
		pipeline.submit_log(log.name)
		for _ in range(polls):
			pipeline.poll_log(log.name)

		return frappe.get_doc("UAE E-Invoice Log", log.name)


class TestScope(PipelineTestCase):
	def test_nothing_happens_when_the_company_has_not_enabled_it(self):
		frappe.get_doc("UAE Compliance Settings").companies = []
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

		doc, enqueue = self.submit()

		self.assertIsNone(self.log_of(doc))
		enqueue.assert_not_called()

	def test_sales_to_individuals_are_out_of_scope(self):
		frappe.db.set_value("Customer", "_Test UAE Customer", "customer_type", "Individual")
		doc, enqueue = self.submit()

		self.assertIsNone(self.log_of(doc))
		enqueue.assert_not_called()

	def test_a_b2c_buyer_is_out_of_scope_and_the_invoice_says_why(self):
		# Tests share one database until the class ends, so the category is put back after this one.
		self.addCleanup(frappe.db.set_value, "Customer", "_Test UAE Customer", "uae_buyer_category", "B2B")
		frappe.db.set_value("Customer", "_Test UAE Customer", "uae_buyer_category", "B2C")
		doc, enqueue = self.submit()

		self.assertIsNone(self.log_of(doc))
		enqueue.assert_not_called()
		self.assertEqual(doc.uae_einvoice_applicable, 0)
		self.assertIn("B2C", doc.uae_einvoice_exclusion_reason)

	def test_an_invoice_that_is_sent_is_marked_applicable(self):
		doc, _enqueue = self.submit()

		self.assertEqual(doc.uae_einvoice_applicable, 1)
		self.assertFalse(doc.uae_einvoice_exclusion_reason)

	def test_sales_within_the_vat_group_are_left_out_until_the_end_date(self):
		frappe.db.savepoint("group_scope")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="group_scope")
		member = self.join_tax_group().members[1].company
		other = make_uae_company("_Test Outside Group", "TOG")
		self.set_intra_group_exclusion(1, add_to_date(self.date, days=10))
		doc = frappe._dict(company=self.company, posting_date=self.date)

		self.assertTrue(scope.is_intra_group_sale(doc, member))
		self.assertFalse(scope.is_intra_group_sale(doc, None))
		self.assertFalse(scope.is_intra_group_sale(doc, other))

		doc.posting_date = add_to_date(self.date, days=11)
		self.assertFalse(scope.is_intra_group_sale(doc, member))

		self.set_intra_group_exclusion(0, None)
		doc.posting_date = self.date
		self.assertFalse(scope.is_intra_group_sale(doc, member))

	def test_an_item_with_an_exclusion_keeps_its_invoices_out(self):
		item = make_einvoice_item("_Test EInv Ticket")
		frappe.db.set_value("Item", item.name, "uae_einvoice_exclusion", "Airline E-Ticket")
		doc, enqueue = self.submit(rows=[{"item_code": item.name, "rate": 500, "qty": 1}])

		self.assertEqual(doc.uae_einvoice_exclusion, "Airline E-Ticket")
		self.assertIsNone(self.log_of(doc))
		enqueue.assert_not_called()

	def test_an_exclusion_chosen_on_the_invoice_is_kept(self):
		doc, enqueue = self.submit(uae_einvoice_exclusion="Sovereign Activity")

		self.assertIsNone(self.log_of(doc))
		enqueue.assert_not_called()
		self.assertTrue(doc.uae_einvoice_exclusion_reason)

		amended = self.cancel_and_amend(doc)
		self.assertEqual(amended.uae_einvoice_exclusion, "Sovereign Activity")
		self.assertFalse(amended.uae_einvoice_exclusion_reason)

	def test_an_exclusion_copied_from_items_follows_the_rows(self):
		item = make_einvoice_item("_Test EInv Ticket 3")
		frappe.db.set_value("Item", item.name, "uae_einvoice_exclusion", "Airline E-Ticket")
		doc = self.invoice(rows=[{"item_code": item.name, "rate": 500, "qty": 1}])
		self.assertEqual(doc.uae_einvoice_exclusion, "Airline E-Ticket")

		doc.append("items", {"item_code": "_Test EInv Service", "qty": 1, "rate": 100})
		doc.save()
		self.assertFalse(doc.uae_einvoice_exclusion)

		doc.items = doc.items[:1]
		doc.save()
		self.assertEqual(doc.uae_einvoice_exclusion, "Airline E-Ticket")

	def test_a_reason_chosen_over_a_copied_one_is_kept(self):
		item = make_einvoice_item("_Test EInv Ticket 4")
		frappe.db.set_value("Item", item.name, "uae_einvoice_exclusion", "Airline E-Ticket")
		doc = self.invoice(rows=[{"item_code": item.name, "rate": 500, "qty": 1}])

		doc.uae_einvoice_exclusion = "Sovereign Activity"
		doc.append("items", {"item_code": "_Test EInv Service", "qty": 1, "rate": 100})
		doc.save()
		self.assertEqual(doc.uae_einvoice_exclusion, "Sovereign Activity")

	def test_the_frequency_can_be_filled_in_once_after_submission(self):
		doc, _enqueue = self.submit(
			uae_is_summary_invoice=1,
			uae_invoice_period_start="2026-09-01",
			uae_invoice_period_end="2026-09-30",
			uae_billing_frequency="Monthly",
		)
		frappe.db.set_value(
			"Sales Invoice", doc.name, {"uae_billing_frequency": "", "uae_einvoice_status": "Invalid"}
		)
		doc.reload()

		doc.uae_billing_frequency = "Quarterly"
		doc.save()
		self.assertEqual(doc.uae_billing_frequency, "Quarterly")

		doc.reload()
		doc.uae_billing_frequency = "Daily"
		self.assertRaises(frappe.ValidationError, doc.save)

		# One that was rejected (its number is not reused), is waiting to be sent, cleared or failed (which
		# the provider may hold) cannot.
		for status, allowed in (
			("Rejected", False),
			("Generated", False),
			("Cleared", False),
			("Failed", False),
		):
			frappe.db.set_value(
				"Sales Invoice", doc.name, {"uae_billing_frequency": "", "uae_einvoice_status": status}
			)
			doc.reload()
			doc.uae_billing_frequency = "Daily"
			if allowed:
				doc.save()
			else:
				self.assertRaises(frappe.ValidationError, doc.save)

	def test_a_mix_of_excluded_and_other_items_is_sent(self):
		item = make_einvoice_item("_Test EInv Ticket 2")
		frappe.db.set_value("Item", item.name, "uae_einvoice_exclusion", "Airline E-Ticket")
		rows = [
			{"item_code": item.name, "rate": 500, "qty": 1},
			{"item_code": "_Test EInv Service", "rate": 100, "qty": 1},
		]
		doc, _enqueue = self.submit(rows=rows)

		self.assertFalse(doc.uae_einvoice_exclusion)
		self.assertIsNotNone(self.log_of(doc))

	def test_invoices_before_the_start_date_are_left_alone(self):
		enable_einvoicing(self.company, mandatory_from=frappe.utils.add_days(self.date, 10))
		doc, _enqueue = self.submit()

		self.assertIsNone(self.log_of(doc))

	def test_invoices_from_the_start_date_are_sent(self):
		enable_einvoicing(self.company, mandatory_from=self.date)
		doc, _enqueue = self.submit()

		self.assertIsNotNone(self.log_of(doc))


class TestSubmission(PipelineTestCase):
	def test_submitting_an_invoice_logs_and_queues_it(self):
		doc, enqueue = self.submit()
		log = self.log_of(doc)

		self.assertEqual(log.status, "Generated")
		self.assertEqual(log.direction, "Outbound")
		self.assertEqual((log.processing_details, log.action_required), ("Processing", "No"))
		self.assertEqual(log.provider, "Mock")
		self.assertTrue(log.xml.startswith("<?xml"))
		model = json.loads(log.payload)
		self.assertEqual((model["number"], model["type_code"]), (doc.name, "380"))
		self.assertEqual(model["totals"]["payable"], 2100)
		self.assertEqual(
			(log.total_amount, log.taxable_amount, log.tax_amount),
			(model["totals"]["payable"], model["totals"]["tax_exclusive"], model["totals"]["tax_total"]),
		)
		self.assertTrue(log.uuid)
		self.assertEqual(log.uuid, frappe.db.get_value("Sales Invoice", doc.name, "uae_einvoice_uuid"))
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "uae_einvoice_status"), "Generated")
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "uae_einvoice_log"), log.name)
		self.assertEqual(enqueue.call_args.kwargs["log"], log.name)
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])

	def test_an_invoice_that_would_be_invalid_is_not_issued(self):
		frappe.db.set_value("Company", self.company, "uae_legal_registration_id", "")
		with patch("frappe.enqueue"):
			with self.assertRaises(EInvoiceError) as ctx:
				self.invoice(submit=True)

		self.assertIn("legal registration identifier", str(ctx.exception))

	def test_a_trade_license_without_an_authority_is_not_issued(self):
		frappe.db.set_value("Company", self.company, "uae_licence_authority", "")
		with patch("frappe.enqueue"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				self.invoice(submit=True)

		self.assertIn("Licence Issuing Authority", str(ctx.exception))

	def test_an_exempt_line_takes_the_reason_of_its_item(self):
		doc = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 100}])
		self.assertEqual(doc.items[0].uae_exemption_reason_code, "DL8.46.1")

	def test_a_changed_template_reason_reaches_the_line_on_the_next_save(self):
		doc = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 100}])
		self.assertEqual(doc.items[0].uae_exemption_reason_code, "DL8.46.1")

		template = doc.items[0].item_tax_template
		self.addCleanup(self.set_template_reason, template, "DL8.46.1")
		self.set_template_reason(template, "DL8.46.2")
		doc.save()

		self.assertEqual(doc.items[0].uae_exemption_reason_code, "DL8.46.2")

	def test_an_exempt_line_without_a_reason_is_not_issued(self):
		item = make_einvoice_item("_Test EInv Exempt No Reason", "Exempt")
		template = item.taxes[0].item_tax_template
		self.addCleanup(self.set_template_reason, template, "DL8.46.1")
		self.set_template_reason(template, "")
		with patch("frappe.enqueue"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				self.invoice([{"item_code": "_Test EInv Exempt No Reason", "rate": 100}], submit=True)

		self.assertIn("VAT Exemption Reason", str(ctx.exception))

	def set_nos_unit_code(self, code):
		"""Tests share one database until the class ends, so the code is put back after each test."""
		self.addCleanup(self.set_nos_unit_code_now, "H87")
		self.set_nos_unit_code_now(code)

	def set_nos_unit_code_now(self, code):
		frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", code)
		frappe.clear_document_cache("UOM", "Nos")

	def test_a_unit_without_a_code_is_not_issued(self):
		self.set_nos_unit_code("")
		with patch("frappe.enqueue"):
			with self.assertRaises(EInvoiceError) as ctx:
				self.invoice(submit=True)

		self.assertIn("UN/ECE Code", str(ctx.exception))

	def test_the_unit_code_of_the_uom_goes_into_the_document(self):
		self.set_nos_unit_code("XPA")
		doc = self.invoice()
		xml, _bytes, _summary = self.build(doc)

		self.assertEqual(xml.xpath("//@unitCode")[0], "XPA")

	def test_a_charge_in_the_taxes_table_is_not_issued(self):
		doc = self.invoice()
		doc.append(
			"taxes",
			{"charge_type": "Actual", "account_head": self.input, "description": "Freight", "tax_amount": 50},
		)
		doc.save()
		with patch("frappe.enqueue"):
			with self.assertRaises(EInvoiceError) as ctx:
				doc.submit()

		self.assertIn("Enter it as an item row", str(ctx.exception))

	def set_template_reason(self, template, reason):
		frappe.db.set_value("Item Tax Template", template, "uae_exemption_reason_code", reason)
		frappe.clear_document_cache("Item Tax Template", template)

	def test_a_company_without_a_registration_type_is_not_issued(self):
		frappe.db.set_value("Company", self.company, "uae_legal_registration_type", "")
		with patch("frappe.enqueue"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				self.invoice(submit=True)

		self.assertIn("Legal Registration Type", str(ctx.exception))

	def test_saving_an_einvoicing_company_without_a_registration_type_is_blocked(self):
		company = frappe.get_doc("Company", self.company)
		company.uae_legal_registration_type = ""
		with self.assertRaises(frappe.ValidationError):
			company.save()

	def test_saving_an_einvoicing_company_with_a_trade_license_needs_its_authority(self):
		company = frappe.get_doc("Company", self.company)
		company.uae_licence_authority = ""
		with self.assertRaises(frappe.ValidationError):
			company.save()

	def test_a_company_that_does_not_send_e_invoices_can_be_saved_without_them(self):
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

		company = frappe.get_doc("Company", self.company)
		company.uae_legal_registration_type = ""
		company.save()

	def test_an_unsupported_invoice_is_issued_and_logged_as_invalid(self):
		# Metal scrap under the reverse charge has no type of goods in the specification.
		item = make_einvoice_item("_Test EInv Scrap").reload()
		item.append("barcodes", {"barcode": "4006381333931"})
		item.save()
		doc = self.invoice(
			[{"item_code": item.name, "rate": 500}],
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Metal Scrap",
			uae_rc_declaration=1,
			taxes=[],
		)
		with patch("frappe.enqueue") as enqueue:
			doc.submit()
		doc.reload()
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.uae_reverse_charge_type, "Metal Scrap")
		log = self.log_of(doc)
		self.assertEqual(log.status, "Invalid")
		self.assertIn("metal scrap", log.errors.lower())
		enqueue.assert_not_called()
		self.assertEqual((log.processing_details, log.action_required), ("Correction Required", "Yes"))
		error = log.errors
		doc.cancel()
		log.reload()
		self.assertEqual((log.status, log.errors, log.action_required), ("Invalid", error, "No"))
		self.assertFalse(log.processing_details)

	def test_retention_runs_five_years_from_the_invoice_date(self):
		doc, _enqueue = self.submit()
		self.assertEqual(self.log_of(doc).retain_until, add_years(getdate(doc.posting_date), 5))

	def test_real_estate_is_kept_seven_years(self):
		item = make_einvoice_item("_Test EInv Property")
		frappe.db.set_value("Item", item.name, "uae_is_real_estate", 1)
		doc, _enqueue = self.submit(rows=[{"item_code": item.name, "rate": 1000, "qty": 1}])
		log = self.log_of(doc)
		self.assertEqual(log.retain_until, add_years(getdate(doc.posting_date), 7))

		result = SubmitResult(provider_reference="R2", status="Cleared", detail="")
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit", return_value=result
		):
			pipeline.submit_log(log.name)

		log.reload()
		self.assertGreaterEqual(log.retain_until, add_years(getdate(log.cleared_on), 7))

	def test_the_period_chosen_at_issue_is_kept_at_clearance(self):
		item = make_einvoice_item("_Test EInv Property 2")
		frappe.db.set_value("Item", item.name, "uae_is_real_estate", 1)
		doc, _enqueue = self.submit(rows=[{"item_code": item.name, "rate": 1000, "qty": 1}])
		log = self.log_of(doc)
		self.assertEqual(log.retention_years, 7)

		frappe.db.set_value("Item", item.name, "uae_is_real_estate", 0)
		result = SubmitResult(provider_reference="R3", status="Cleared", detail="")
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit", return_value=result
		):
			pipeline.submit_log(log.name)

		log.reload()
		self.assertGreaterEqual(log.retain_until, add_years(getdate(log.cleared_on), 7))

	def test_ticking_real_estate_extends_existing_logs(self):
		item = make_einvoice_item("_Test EInv Property 3")
		doc, _enqueue = self.submit(rows=[{"item_code": item.name, "rate": 1000, "qty": 1}])
		self.assertEqual(self.log_of(doc).retain_until, add_years(getdate(doc.posting_date), 5))

		item.reload()
		self.log_of(doc).db_set({"processing_details": None, "action_required": None})
		item.uae_is_real_estate = 1
		item.save()

		log = self.log_of(doc)
		self.assertEqual(log.retention_years, 7)
		self.assertEqual(log.retain_until, add_years(getdate(doc.posting_date), 7))
		self.assertFalse(log.processing_details)
		self.assertFalse(log.action_required)


class TestSendingAndPolling(PipelineTestCase):
	def test_waiting_and_corrective_work_are_independent(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		result = SubmitResult(
			"REF",
			"Submitted",
			"Correct buyer data",
			processing_details="Awaiting FTA Confirmation",
			action_required=True,
		)
		with patch.object(pipeline, "_client_for") as client:
			client.return_value.submit.return_value = result
			pipeline.submit_log(log.name)
			log.reload()
			self.assertEqual((log.status, log.status_detail), ("Submitted", result.detail))
			self.assertEqual(
				(log.processing_details, log.action_required), (result.processing_details, "Yes")
			)
			client.return_value.get_status.return_value = StatusResult(
				"Cleared", "Acknowledged", processing_details="Tax Reporting Confirmed"
			)
			pipeline.poll_log(log.name)
		log.reload()
		self.assertEqual((log.processing_details, log.action_required), ("Tax Reporting Confirmed", "No"))
		self.assertEqual((log.status, log.provider_reference), ("Cleared", "REF"))

	def test_a_document_goes_through_to_cleared(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)

		pipeline.submit_log(log.name)
		log.reload()
		self.assertEqual(log.status, "Submitted")
		self.assertEqual(log.provider_reference, f"MOCK-{log.idempotency_key}")
		self.assertEqual(log.attempts, 1)

		pipeline.poll_log(log.name)
		log.reload()
		self.assertEqual(log.status, "Delivered")

		pipeline.poll_log(log.name)
		log.reload()
		self.assertEqual(log.status, "Cleared")
		self.assertTrue(log.cleared_on)
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "uae_einvoice_status"), "Cleared")
		self.assertGreaterEqual(getdate(log.retain_until), add_years(getdate(), 5))

	def test_the_provider_receives_both_the_xml_and_the_model(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)

		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			return_value=SubmitResult("REF", "Submitted"),
		) as submit:
			pipeline.submit_log(log.name)

		document, key = submit.call_args.args
		self.assertEqual((document.number, document.uuid), (doc.name, log.uuid))
		self.assertTrue(document.xml.startswith(b"<?xml"))
		self.assertEqual(document.model["seller"]["trn"], "100123456789003")
		self.assertEqual(document.model["lines"][0]["net_amount"], 2000)
		self.assertEqual(key, log.idempotency_key)

	def test_sending_twice_does_not_send_twice(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		pipeline.submit_log(log.name)

		with patch("uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit") as submit:
			pipeline.submit_log(log.name)

		submit.assert_not_called()

	def test_a_rejected_document_ends_as_rejected(self):
		enable_einvoicing(self.company, behavior="reject")
		doc, _enqueue = self.submit()
		log = self.settle(self.log_of(doc), polls=1)

		self.assertEqual(log.status, "Rejected")

	def test_a_refusal_when_sending_is_final(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)

		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderRejectedError("Buyer unknown"),
		):
			pipeline.submit_log(log.name)

		log.reload()
		self.assertEqual(log.status, "Rejected")
		self.assertIn("Buyer unknown", log.errors)
		self.assertEqual((log.processing_details, log.action_required), ("Review Required", "Yes"))

	def test_a_rejected_document_is_not_sent_again(self):
		"""The provider blocks the number of a rejected document, so the invoice is cancelled and amended."""
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderRejectedError("Buyer unknown"),
		):
			pipeline.submit_log(log.name)

		with patch("uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit") as submit:
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be sent again"):
				pipeline.retry_log(log.name)

		submit.assert_not_called()
		log.reload()
		self.assertEqual(log.status, "Rejected")

	def test_a_rejected_invoice_can_be_cancelled_and_amended_with_a_new_number(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderRejectedError("Buyer unknown"),
		):
			pipeline.submit_log(log.name)

		amended = self.cancel_and_amend(doc)
		self.assertNotEqual(amended.name, doc.name)
		self.assertFalse(amended.uae_einvoice_uuid)
		self.assertFalse(amended.uae_einvoice_status)
		self.assertFalse(amended.uae_einvoice_log)
		self.assertEqual(amended.uae_einvoice_applicable, 0)
		self.assertIsNone(self.log_of(amended))
		log.reload()
		self.assertEqual(log.status, "Rejected")
		self.assertEqual(log.errors, "Buyer unknown")
		self.assertEqual(log.status_detail, "Rejected by the provider")
		self.assertFalse(log.next_attempt_on)

		amended.remarks = "Corrected buyer details"
		amended.save()
		amended.reload()
		self.assertFalse(amended.uae_einvoice_uuid)
		with patch("frappe.enqueue"):
			amended.submit()

		amended.reload()
		new_log = self.log_of(amended)
		self.assertNotEqual(new_log.name, log.name)
		self.assertEqual(amended.amended_from, doc.name)
		self.assertEqual(amended.uae_einvoice_log, new_log.name)
		self.assertEqual(amended.uae_einvoice_applicable, 1)
		uuid = amended.uae_einvoice_uuid
		self.assertTrue(uuid)
		self.assertNotEqual(uuid, log.uuid)
		self.assertEqual(new_log.uuid, uuid)

		enable_einvoicing(self.company, behavior="timeout")
		for _ in range(3):
			pipeline.submit_log(new_log.name)
		new_log.reload()
		self.assertEqual(new_log.status, "Failed")
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			return_value=SubmitResult(provider_reference="R2", status="Submitted", detail=""),
		) as submit:
			pipeline.retry_log(new_log.name)

		outgoing = submit.call_args.args[0]
		self.assertEqual((outgoing.number, outgoing.uuid), (amended.name, uuid))
		self.assertEqual(outgoing.model["uuid"], uuid)
		self.assertEqual(_text(etree.fromstring(outgoing.xml), "cbc:UUID"), uuid)
		new_log.reload()
		self.assertEqual(new_log.status, "Submitted")
		doc.reload()
		log.reload()
		self.assertEqual(log.status, "Rejected")
		self.assertEqual(doc.uae_einvoice_status, log.status)
		self.assertEqual(doc.uae_einvoice_log, log.name)
		self.assertEqual(doc.uae_einvoice_uuid, log.uuid)

	def test_the_setting_blocks_cancelling_a_rejected_invoice(self):
		self.addCleanup(self.set_block_cancellation, 0)
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderRejectedError("Buyer unknown"),
		):
			pipeline.submit_log(log.name)

		doc.reload()
		self.set_block_cancellation(1)
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.cancel()

		self.assertIn("credit note", str(ctx.exception))
		self.assertEqual(log.reload().action_required, "Yes")

	def test_the_setting_leaves_an_invoice_that_was_never_sent_cancellable(self):
		self.addCleanup(self.set_block_cancellation, 0)
		doc, _enqueue = self.submit()
		self.set_block_cancellation(1)

		doc.cancel()

		self.assertEqual(doc.docstatus, 2)

	def set_block_cancellation(self, value):
		frappe.db.set_single_value("UAE Compliance Settings", "block_cancellation_after_attempt", value)

	def test_a_timeout_is_retried_with_backoff_and_then_fails(self):
		enable_einvoicing(self.company, behavior="timeout")
		doc, _enqueue = self.submit()
		log = self.log_of(doc)

		pipeline.submit_log(log.name)
		log.reload()
		self.assertEqual((log.status, log.attempts), ("Generated", 1))
		self.assertEqual((log.processing_details, log.action_required), ("Automatic Retry Scheduled", "No"))
		self.assertGreater(log.next_attempt_on, now_datetime())

		pipeline.submit_log(log.name)
		log.reload()
		self.assertEqual((log.status, log.attempts), ("Generated", 2))

		pipeline.submit_log(log.name)  # the third and last attempt (the limit is 3)
		log.reload()
		self.assertEqual((log.status, log.attempts), ("Failed", 3))
		self.assertEqual((log.processing_details, log.action_required), ("Review Required", "Yes"))
		self.assertFalse(log.next_attempt_on)
		self.assertIn("timed out", log.errors)

	def test_retry_after_a_failure_sends_again(self):
		enable_einvoicing(self.company, behavior="timeout")
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		for _ in range(3):
			pipeline.submit_log(log.name)

		enable_einvoicing(self.company, behavior="clear")
		pipeline.retry_log(log.name)

		log.reload()
		self.assertEqual(log.status, "Submitted")
		self.assertEqual(log.attempts, 1)

	def test_retry_rebuilds_the_xml_after_the_data_is_fixed(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		frappe.db.set_value("Company", self.company, "uae_legal_registration_id", "")
		pipeline.prepare(log)
		log.reload()
		self.assertEqual(log.status, "Invalid")

		frappe.db.set_value("Company", self.company, "uae_legal_registration_id", "112345678900003")
		pipeline.retry_log(log.name)

		log.reload()
		self.assertEqual(log.status, "Submitted")
		self.assertEqual(log.errors, "")
		self.assertEqual(log.action_required, "No")

	def test_retry_after_a_timeout_keeps_the_idempotency_key(self):
		enable_einvoicing(self.company, behavior="timeout")
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		pipeline.submit_log(log.name)
		log.reload()
		key = log.idempotency_key

		pipeline.prepare(log)
		log.reload()
		self.assertEqual(log.idempotency_key, key)

	def test_a_definite_refusal_gets_a_new_key_on_retry(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderRejectedError("no"),
		):
			pipeline.submit_log(log.name)

		log.reload()
		key = log.idempotency_key
		pipeline.prepare(log)
		log.reload()
		self.assertNotEqual(log.idempotency_key, key)

	def test_a_new_log_is_due_at_once_so_the_scheduler_finds_it(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		self.assertTrue(log.next_attempt_on)
		self.assertLessEqual(log.next_attempt_on, now_datetime())

	def test_immediate_clearance_sets_the_clearance_date_and_retention(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		result = SubmitResult(provider_reference="R1", status="Cleared", detail="")
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit", return_value=result
		):
			pipeline.submit_log(log.name)

		log.reload()
		self.assertTrue(log.cleared_on)
		self.assertGreaterEqual(log.retain_until, add_years(getdate(log.cleared_on), 5))

	def test_a_cancelled_invoice_is_not_sent(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		frappe.db.set_value("Sales Invoice", doc.name, "docstatus", 2)

		pipeline.submit_log(log.name)

		log.reload()
		self.assertEqual(log.status, "Invalid")
		self.assertFalse(log.provider_reference)
		self.assertEqual(log.action_required, "No")
		self.assertFalse(log.processing_details)
		self.assertRaises(frappe.ValidationError, pipeline.retry_log, log.name)

	def test_changed_provider_settings_do_not_strand_a_sent_log(self):
		doc, _enqueue = self.submit()
		log = self.settle(self.log_of(doc), polls=0)
		frappe.db.set_value("UAE E-Invoice Log", log.name, "environment", "Production")

		with patch("frappe.log_error"):
			pipeline.poll_log(log.name)

		self.assertEqual(frappe.db.get_value("UAE E-Invoice Log", log.name, "status"), "Submitted")

	def test_a_send_refused_for_changed_settings_leaves_the_invoice_cancellable(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		frappe.db.set_value("UAE E-Invoice Log", log.name, "environment", "Production")

		pipeline.submit_log(log.name)

		doc.reload()
		doc.cancel()
		self.assertEqual(doc.docstatus, 2)

	def test_a_sent_document_cannot_be_retried(self):
		doc, _enqueue = self.submit()
		log = self.settle(self.log_of(doc), polls=1)

		self.assertRaises(frappe.ValidationError, pipeline.retry_log, log.name)


class TestMicrovistaTimeout(PipelineTestCase):
	timeout = "Timed out waiting for MLS from C3"

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_c3")
		self.addCleanup(frappe.db.rollback, save_point="before_c3")
		self.enterContext(patch.object(frappe.db, "commit"))
		self.enterContext(patch.object(pipeline, "_receive_pending"))
		self.invoice_doc, _enqueue = self.submit()
		self.log = self.settle(self.log_of(self.invoice_doc), polls=0)
		enable_einvoicing(
			self.company,
			provider="Microvista",
			client_id="test",
			client_secret="test",
			endpoint_url="https://sandbox-api-ae.microvistatech.com",
		)
		self.log.db_set({"provider": "Microvista", "provider_reference": "inv-1"})
		self.call = self.enterContext(patch.object(MicrovistaASP, "_call"))
		self.call.return_value = {
			"success": True,
			"data": {
				"invoiceid": "inv-1",
				"invoicestatuscode": 4,
				"invoiceErrors": [{"errorText": self.timeout}] * 5,
			},
		}
		pipeline.poll_log(self.log.name)
		self.log.reload()
		self.assertEqual(self.log.status, "Rejected")
		self.call.reset_mock()
		self.assertEqual(
			(self.log.processing_details, self.log.action_required),
			("Buyer Provider Confirmation Timed Out", "Yes"),
		)

	def test_one_reference_goes_from_both_waits_to_fta_to_delivery(self):
		for code, text, status, details in (
			(-100, "Waiting for C3 MLS and C5", "Submitted", "Awaiting Buyer Provider and FTA Confirmation"),
			(2, "Waiting for C5 MLS", "Submitted", "Awaiting FTA Confirmation"),
			(200, "Delivered Successfully", "Cleared", "Delivery Confirmed"),
		):
			self.call.return_value = {
				"success": True,
				"data": {
					"invoiceid": "inv-1",
					"invoicestatuscode": code,
					"invoicestatus": text,
					"buyerstatus": text,
					"ftastatus": text,
				},
			}
			self.assertTrue(pipeline.poll_log(self.log.name))
			self.log.reload()
			self.invoice_doc.reload()
			self.assertEqual((self.log.status, self.invoice_doc.uae_einvoice_status), (status, status))
			self.assertEqual((self.log.processing_details, self.log.action_required), (details, "No"))
			self.assertEqual((self.log.provider_reference, self.log.attempts), ("inv-1", 1))

	def test_a_mixed_rejection_is_not_a_timeout(self):
		self.call.return_value["data"]["invoiceErrors"].append({"errorText": "Buyer unknown"})
		self.assertTrue(pipeline.poll_log(self.log.name))
		self.log.reload()
		self.assertEqual((self.log.processing_details, self.log.action_required), ("Review Required", "Yes"))
		self.assertFalse(pipeline.can_recheck_timeout(self.log))

	def test_manual_check_of_legacy_timeout_clears_original_invoice_without_resending(self):
		self.log.db_set(
			{
				"status_detail": "; ".join([self.timeout] * 5),
				"last_attempt_on": None,
				"processing_details": None,
				"action_required": None,
			}
		)
		self.log.onload()
		self.assertFalse(self.log.processing_details)
		self.assertFalse(self.log.action_required)
		self.assertTrue(self.log.get_onload().get("can_recheck_timeout"))
		self.assertTrue(self.log.get_onload("manual_timeout_check"))
		self.assertFalse(self.log.get_onload().get("can_retry"))
		self.assertRaises(frappe.ValidationError, pipeline.retry_log, self.log.name)
		pipeline.process_pending()
		self.call.assert_not_called()
		self.call.return_value = {
			"success": True,
			"data": {"invoiceid": "inv-1", "invoicestatuscode": 200, "ftastatus": "Delivered"},
		}
		self.log.check_status()
		self.call.assert_called_once_with("get-invoice-status", params={"invoiceId": "inv-1"}, json={})
		self.log.reload()
		self.invoice_doc.reload()
		self.assertEqual(self.log.status, "Cleared")
		self.assertEqual(self.invoice_doc.uae_einvoice_status, "Cleared")
		self.assertEqual(self.log.action_required, "No")
		self.assertTrue(self.log.cleared_on)
		self.assertEqual(self.log.attempts, 1)
		self.assertEqual(self.log.provider_reference, "inv-1")

	def test_another_invoices_confirmation_cannot_clear_a_timeout(self):
		self.log.db_set("response", '{"data":{}}')  # The documented status omits the code.
		self.call.return_value = {
			"success": True,
			"data": {"invoiceid": "other", "invoicestatuscode": 200, "ftastatus": "Delivered"},
		}
		with patch("frappe.log_error"):
			self.assertIs(pipeline.poll_log(self.log.name), False)
		self.call.assert_called_once()
		self.log.reload()
		self.invoice_doc.reload()
		self.assertEqual(self.log.status, "Rejected")
		self.assertEqual(self.invoice_doc.uae_einvoice_status, "Rejected")

	def test_scheduler_spaces_checks_and_does_not_extend_the_window_after_an_error(self):
		now = now_datetime().replace(microsecond=0)
		self.enterContext(patch.object(pipeline, "now_datetime", return_value=now))
		self.enterContext(patch("frappe.log_error"))
		self.call.side_effect = TimeoutError()
		sent = add_to_date(now, hours=-72, seconds=1)
		for age, expected in ((3599, 0), (3600, 1)):
			frappe.db.set_value(
				pipeline.LOG, self.log.name, "last_attempt_on", sent, modified=add_to_date(now, seconds=-age)
			)
			pipeline.process_pending()
			self.assertEqual(self.call.call_count, expected)
		self.log.reload()
		self.assertEqual(self.log.last_attempt_on, sent)
		self.assertEqual(self.log.status, "Rejected")
		self.assertEqual(
			(self.log.processing_details, self.log.action_required),
			("Buyer Provider Confirmation Timed Out", "Yes"),
		)
		pipeline.process_pending()
		self.assertEqual(self.call.call_count, 1)
		frappe.db.set_value(
			pipeline.LOG,
			self.log.name,
			"last_attempt_on",
			add_to_date(now, hours=-72),
			modified=add_to_date(now, hours=-2),
		)
		pipeline.process_pending()
		self.assertEqual(self.call.call_count, 1)
		self.call.side_effect = None
		self.assertEqual(pipeline.poll_company(self.company, "Microvista", "Sandbox"), (1, 0, None))
		self.assertEqual(self.call.call_count, 2)

	def test_real_refusal_changed_account_and_cancelled_invoice_are_not_checked(self):
		for changes in (
			{"status_detail": self.timeout + "; ibr-001-ae: Invalid data"},
			{"status_detail": "Failed - Error from C3"},
			{"response": '{"data":{"invoicestatuscode":6}}'},
			{"environment": "Production"},
			{"provider": "Mock"},
			{"provider_reference": ""},
		):
			with self.subTest(changes=changes):
				original = {key: self.log.get(key) for key in changes}
				self.log.db_set(changes)
				self.log.onload()
				self.assertFalse(self.log.get_onload().get("can_recheck_timeout"))
				self.assertIsNone(pipeline.poll_log(self.log.name))
				self.log.db_set(original)
		self.invoice_doc.reload()
		self.invoice_doc.cancel()
		self.log.onload()
		self.assertFalse(self.log.get_onload().get("can_recheck_timeout"))
		self.assertIsNone(pipeline.poll_log(self.log.name))
		self.call.assert_not_called()


class TestScheduler(PipelineTestCase):
	def setUp(self):
		super().setUp()
		# process_pending commits between documents and rolls back a failed one. Keep the test's data
		# in its own transaction instead of writing it to the site.
		for target in ("commit", "rollback"):
			patcher = patch.object(frappe.db, target)
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_due_documents_are_sent_and_sent_ones_polled(self):
		first, _e1 = self.submit()
		log = self.log_of(first)
		frappe.db.set_value(
			"UAE E-Invoice Log", log.name, "next_attempt_on", add_to_date(now_datetime(), minutes=-1)
		)

		# One run sends it and then checks it, so it is already Delivered; the next run clears it.
		pipeline.process_pending()
		self.assertEqual(frappe.db.get_value("UAE E-Invoice Log", log.name, "status"), "Delivered")

		pipeline.process_pending()
		self.assertEqual(frappe.db.get_value("UAE E-Invoice Log", log.name, "status"), "Cleared")

	def test_polling_starts_with_the_log_checked_longest_ago(self):
		docs = [self.submit()[0] for _ in range(2)]
		names = [self.log_of(d).name for d in docs]
		for name in names:
			frappe.db.set_value("UAE E-Invoice Log", name, "status", "Submitted")
			frappe.db.set_value("UAE E-Invoice Log", name, "provider_reference", f"R-{name}")

		frappe.db.set_value("UAE E-Invoice Log", names[0], "modified", add_to_date(now_datetime(), hours=1))
		order = []
		with patch.object(pipeline, "poll_log", side_effect=lambda name, scheduled: order.append(name)):
			pipeline.process_pending()

		self.assertEqual([n for n in order if n in names], [names[1], names[0]])

	def test_a_retry_that_is_not_due_yet_waits(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		frappe.db.set_value(
			"UAE E-Invoice Log", log.name, "next_attempt_on", add_to_date(now_datetime(), minutes=30)
		)

		pipeline.process_pending()

		self.assertEqual(frappe.db.get_value("UAE E-Invoice Log", log.name, "status"), "Generated")

	def test_one_failing_document_does_not_stop_the_others(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		frappe.db.set_value(
			"UAE E-Invoice Log", log.name, "next_attempt_on", add_to_date(now_datetime(), minutes=-1)
		)

		# The job rolls its own work back and commits between documents; keep the test's data.
		with (
			patch.object(pipeline, "submit_log", side_effect=RuntimeError("boom")),
			patch("frappe.log_error") as log_error,
		):
			pipeline.process_pending()  # must not raise

		frappe.db.rollback.assert_called_once()
		self.assertIn(log.name, str(log_error.call_args))


class TestCancellation(PipelineTestCase):
	def cancellation_manager(self):
		frappe.db.savepoint("before_cancellation")
		self.addCleanup(frappe.db.rollback, save_point="before_cancellation")
		manager = frappe.new_doc(
			"User",
			email=f"cancel-{frappe.generate_hash(length=10)}@example.com",
			first_name="Cancellation Manager",
			send_welcome_email=0,
		)
		manager.append_roles("Accounts Manager")
		manager.insert()
		return manager.name

	def test_an_environment_check_does_not_count_as_a_send(self):
		manager = self.cancellation_manager()
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderEnvironmentError("Expected SANDBOX"),
		):
			pipeline.submit_log(log.name)
		log.reload()
		self.assertEqual(log.status, "Generated")
		self.assertEqual(log.errors, "Expected SANDBOX")
		self.assertTrue(log.next_attempt_on)
		self.assertFalse(log.last_attempt_on)

		self.enterContext(self.set_user(manager))
		doc.reload()
		doc.cancel()
		doc.reload()
		self.assertEqual(doc.docstatus, 2)

	def test_an_environment_check_does_not_erase_an_earlier_timeout(self):
		manager = self.cancellation_manager()
		enable_einvoicing(self.company, behavior="timeout")
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		pipeline.submit_log(log.name)
		log.reload()
		previous = log.last_attempt_on
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit",
			side_effect=ProviderEnvironmentError("Expected SANDBOX"),
		):
			pipeline.submit_log(log.name)
		log.reload()
		self.assertEqual(log.last_attempt_on, previous)

		self.enterContext(self.set_user(manager))
		doc.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "outcome is not known"):
			doc.cancel()

	def test_cancelling_after_a_status_check_keeps_the_rejection(self):
		manager = self.cancellation_manager()
		doc, _enqueue = self.submit()
		log = self.settle(self.log_of(doc), polls=0)
		result = StatusResult("Rejected", "Unknown participant", '{"status": "Rejected"}')
		with patch(
			"uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.get_status", return_value=result
		):
			pipeline.poll_log(log.name)

		self.enterContext(self.set_user(manager))
		self.assertEqual(log.reload().action_required, "Yes")
		doc.reload()
		doc.cancel()
		doc.reload()
		log.reload()
		self.assertEqual(doc.docstatus, 2)
		self.assertEqual(doc.uae_einvoice_status, "Rejected")
		self.assertEqual(log.status, "Rejected")
		self.assertEqual(log.status_detail, result.detail)
		self.assertEqual(log.response, result.raw_response)
		self.assertEqual(log.action_required, "No")
		self.assertFalse(log.processing_details)
		self.assertEqual(log.provider_reference, f"MOCK-{log.idempotency_key}")
		self.assertEqual(log.attempts, 1)
		self.assertFalse(log.next_attempt_on)
		log.onload()
		self.assertFalse(log.get_onload().get("can_retry"))
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be sent again"):
			log.retry()

	def test_cancelling_an_unsent_invoice_closes_its_log(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		log.onload()
		self.assertTrue(log.get_onload().get("can_retry"))
		doc.reload()
		doc.cancel()

		log = self.log_of(doc)
		self.assertEqual(log.status, "Invalid")
		log.onload()
		self.assertFalse(log.get_onload().get("can_retry"))
		with patch("uae_compliance.uae_compliance.einvoice.asp_clients.mock.MockASP.submit") as submit:
			pipeline.submit_log(log.name)
		submit.assert_not_called()

	def test_an_invoice_whose_send_outcome_is_unknown_cannot_be_cancelled(self):
		enable_einvoicing(self.company, behavior="timeout")
		doc, _enqueue = self.submit()
		pipeline.submit_log(self.log_of(doc).name)

		doc.reload()
		self.assertRaises(frappe.ValidationError, doc.cancel)

	def test_a_sent_invoice_cannot_be_cancelled(self):
		doc, _enqueue = self.submit()
		self.settle(self.log_of(doc), polls=0)

		doc.reload()
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.cancel()
		self.assertIn("credit note", str(ctx.exception))

	def test_an_invoice_that_was_never_sent_can_be_cancelled(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		log.db_set({"processing_details": None, "action_required": None})
		doc.reload()
		doc.cancel()

		self.assertEqual(doc.docstatus, 2)
		self.assertFalse(log.reload().action_required)
		self.assertFalse(log.processing_details)


class TestRetention(PipelineTestCase):
	def test_a_log_cannot_be_deleted_during_retention(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)

		self.assertRaises(frappe.ValidationError, log.delete)

	def test_a_log_can_be_deleted_after_retention(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		frappe.db.set_value(
			"UAE E-Invoice Log", log.name, "retain_until", frappe.utils.add_days(getdate(), -1)
		)
		log.reload()

		log.delete()
		self.assertFalse(frappe.db.exists("UAE E-Invoice Log", log.name))


class TestCreditNote(PipelineTestCase):
	def test_a_credit_note_is_sent(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original, _enqueue = self.submit()
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_invoice_type = "Tax Credit Note"
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items[0].qty = -1
		credit.insert()
		with patch("frappe.enqueue"):
			credit.submit()

		log = self.log_of(credit)
		self.assertEqual(log.status, "Generated")
		self.assertIn("CreditNote", log.xml)

		amended = self.cancel_and_amend(credit)
		with patch("frappe.enqueue"):
			amended.submit()
		amended.reload()
		self.assertEqual(amended.amended_from, credit.name)
		self.assertEqual(amended.return_against, original.name)
		self.assertNotEqual(amended.uae_einvoice_uuid, log.uuid)
		xml = etree.fromstring(self.log_of(amended).xml.encode())
		self.assertEqual(
			_text(xml, "cac:BillingReference/cac:InvoiceDocumentReference/cbc:ID"), original.name
		)

	def test_a_credit_note_without_a_reason_code_is_not_issued(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original, _enqueue = self.submit()
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_invoice_type = "Tax Credit Note"
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.items[0].qty = -1
		with (
			patch("frappe.enqueue") as enqueue,
			self.assertRaisesRegex(EInvoiceError, "Credit Note Reason Code"),
		):
			credit.insert()
		enqueue.assert_not_called()


class TestSimplifiedFlag(PipelineTestCase):
	def test_an_einvoicing_company_never_flags_a_simplified_invoice(self):
		make_customer("_Test Retail Customer")
		make_einvoice_item("_Test Small Item")
		doc = make_sales_invoice(
			[{"item_code": "_Test Small Item", "rate": 10}],
			customer="_Test Retail Customer",
			posting_date=self.date,
		)
		doc.insert()
		self.assertFalse(doc.uae_is_simplified_tax_invoice)
