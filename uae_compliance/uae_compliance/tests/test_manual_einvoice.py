import json
from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from lxml import etree

from uae_compliance.tests import setup_einvoice_masters
from uae_compliance.uae_compliance.einvoice import pipeline
from uae_compliance.uae_compliance.einvoice.asp_client import ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients import (
	cleartax,
	microvista,
	omega_one_mapping,
	tronstride_mapping,
)
from uae_compliance.uae_compliance.einvoice.asp_clients.omega_one import OmegaOneASP
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import _text
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase

MANUAL = "uae_compliance_manual_einvoice_submission"


class TestManualEInvoice(PipelineTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_manual_submission")
		self.addCleanup(frappe.db.rollback, save_point="before_manual_submission")
		frappe.db.set_value("Company", self.company, MANUAL, 1)

	def test_blank_legal_name_keeps_the_invoice_name_then_customer_name_fallback(self):
		doc = self.invoice()
		frappe.db.set_value("Customer", doc.customer, "uae_compliance_legal_registered_name", "   ")
		doc.customer_name = "Acme LLC - Dubai"
		_, _, model = build_document(doc)
		self.assertEqual(model["buyer"]["legal_name"], "Acme LLC - Dubai")
		doc.customer_name = ""
		_, _, model = build_document(doc)
		self.assertEqual(model["buyer"]["legal_name"], "_Test UAE Customer")

	def test_branches_share_a_legal_name_and_keep_their_own_trading_names(self):
		for branch in ("Acme LLC - Dubai", "Acme LLC - Sharjah"):
			with self.subTest(branch=branch):
				addresses = setup_einvoice_masters(self.company, branch)
				frappe.db.set_value("Customer", branch, "uae_compliance_legal_registered_name", " Acme LLC ")
				doc, _enqueue = self.submit(customer=branch, **addresses)
				self.assertEqual(doc.reload().customer_name, branch)

				# A change to the master after issue must leave the pending document intact.
				frappe.db.set_value("Customer", branch, "uae_compliance_legal_registered_name", "")
				log = self.log_of(doc)
				xml = etree.fromstring(log.xml.encode())
				buyer = "cac:AccountingCustomerParty/cac:Party"
				self.assertEqual(_text(xml, f"{buyer}/cac:PartyName/cbc:Name"), branch)
				self.assertEqual(_text(xml, f"{buyer}/cac:PartyLegalEntity/cbc:RegistrationName"), "Acme LLC")

				model = json.loads(log.payload)
				tron = tronstride_mapping.invoice_payload(model, 1, "SANDBOX")
				self.assertEqual((tron["buyerRegisteredName"], tron["buyerName"]), ("Acme LLC", branch))
				mv = microvista.to_payload(model)["buyer"]
				self.assertEqual((mv["buyerName"], mv["tradingName"]), ("Acme LLC", branch))
				party = cleartax.to_payload(model)["accountingCustomerParty"]["party"]
				self.assertEqual(party["partyLegalEntity"]["registrationName"], "Acme LLC")
				self.assertEqual(omega_one_mapping.party_payload(model["buyer"])["name"], "Acme LLC")

	def test_submit_posts_but_only_send_releases_the_issued_document(self):
		doc = self.invoice()
		self.assertRaises(frappe.ValidationError, pipeline.send_einvoice, doc.name)
		doc.items[0].qty = 3
		doc.save()
		with patch("frappe.enqueue") as enqueue:
			doc.submit()
			enqueue.assert_not_called()

		log = self.log_of(doc)
		self.assertEqual((doc.uae_einvoice_status, doc.uae_einvoice_log), ("Pending Submission", log.name))
		self.assertEqual(doc.reload().uae_einvoice_status, "Pending Submission")
		self.assertTrue(frappe.db.exists("GL Entry", {"voucher_type": doc.doctype, "voucher_no": doc.name}))
		self.assertEqual(log.total_amount, 3150)
		self.assertEqual((log.processing_details, log.action_required), ("Pending Manual Submission", "Yes"))
		self.assertIsNone(log.next_attempt_on)
		self.assertIsNone(log.last_attempt_on)
		issued = (log.payload, log.xml, log.idempotency_key)

		# Switching the company back affects future submissions only. No other path can release this one.
		frappe.db.set_value("Company", self.company, MANUAL, 0)
		with patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback"):
			pipeline.process_pending()
		pipeline.submit_log(log.name)
		self.assertRaisesRegex(frappe.ValidationError, "Send E-Invoice", pipeline.retry_log, log.name)
		self.assertEqual((log.reload().status, log.attempts), ("Pending Submission", 0))
		self.assertIsNone(log.provider_reference)

		with patch("frappe.enqueue") as enqueue:
			pipeline.send_einvoice(doc.name)
			# The worker may already hold the log while it waits for the provider.
			with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
				self.assertRaises(frappe.ValidationError, pipeline.send_einvoice, doc.name)
			for query in sql.call_args_list:
				self.assertNotIn("tabUAE E-Invoice Log", str(query))
			enqueue.assert_called_once_with(
				"uae_compliance.uae_compliance.einvoice.pipeline.submit_log",
				log=log.name,
				queue="short",
				enqueue_after_commit=True,
			)

		self.assertEqual(doc.reload().uae_einvoice_status, "Generated")
		self.assertIsNotNone(log.reload().next_attempt_on)
		self.assertEqual((log.processing_details, log.action_required), ("Processing", "No"))
		self.assertEqual((log.payload, log.xml, log.idempotency_key), issued)
		self.settle(log)
		self.assertEqual((doc.reload().uae_einvoice_status, log.reload().attempts), ("Cleared", 1))
		self.assertRaises(frappe.ValidationError, pipeline.send_einvoice, doc.name)
		self.assertRaises(frappe.ValidationError, doc.cancel)

	def test_cancelling_an_unsent_invoice_closes_the_log_and_amendment_starts_again(self):
		doc, _enqueue = self.submit()
		log = self.log_of(doc)
		amended = self.cancel_and_amend(doc)
		self.assertRaises(frappe.ValidationError, pipeline.send_einvoice, doc.name)
		pipeline.submit_log(log.name)
		self.assertEqual((log.reload().status, log.attempts), ("Invalid", 0))
		self.assertEqual(log.action_required, "No")
		self.assertFalse(log.processing_details)
		self.assertFalse(amended.uae_einvoice_status)
		with patch("frappe.enqueue") as enqueue:
			amended.submit()
			enqueue.assert_not_called()
		self.assertEqual(amended.reload().uae_einvoice_status, "Pending Submission")
		self.assertNotEqual(amended.uae_einvoice_log, log.name)
		self.assertEqual(self.log_of(amended).action_required, "Yes")

	def test_a_credit_note_has_its_own_send_action(self):
		original, _enqueue = self.submit()
		omega = OmegaOneASP(ProviderConfig(company=self.company, environment="Sandbox"))
		self.assertTrue(omega._awaits_sending(original.name))
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_invoice_type = "Tax Credit Note"
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items[0].qty = -1
		credit.insert()
		with patch("frappe.enqueue") as enqueue:
			credit.submit()
			enqueue.assert_not_called()
			self.assertEqual(credit.reload().uae_einvoice_status, "Pending Submission")
			self.assertEqual(self.log_of(credit).action_required, "Yes")
			pipeline.send_einvoice(original.name)
			self.settle(self.log_of(original))
			pipeline.send_einvoice(credit.name)
		log = self.settle(self.log_of(credit))
		self.assertEqual((log.status, log.attempts), ("Cleared", 1))
		self.assertIn("CreditNote", log.xml)

	def test_manual_mode_preserves_exclusions_and_submit_checks(self):
		excluded, enqueue = self.submit(uae_einvoice_exclusion="Airline E-Ticket")
		enqueue.assert_not_called()
		self.assertIsNone(self.log_of(excluded))
		self.assertRaises(frappe.ValidationError, pipeline.send_einvoice, excluded.name)
		frappe.db.set_value("Company", self.company, "uae_legal_registration_id", "")
		with self.assertRaises(EInvoiceError):
			self.submit()
