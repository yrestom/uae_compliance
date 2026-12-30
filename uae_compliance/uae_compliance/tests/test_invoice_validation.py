import json
from itertools import product
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from uae_compliance.tests import enable_einvoicing, make_address, make_einvoice_item
from uae_compliance.uae_compliance.einvoice import pipeline
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase
from uae_compliance.uae_compliance.overrides.sales_invoice import preview


class TestInvoiceValidation(PipelineTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("invoice_fields")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="invoice_fields")
		self.doc = self.invoice()
		self.enable_microvista()

	def enable_microvista(self, environment="Sandbox"):
		enable_einvoicing(
			self.company,
			provider="Microvista",
			environment=environment,
			endpoint_url="https://asp.example/",
			client_id="test",
			client_secret="test",
		)

	def test_microvista_buyer_city_warns_on_draft_and_blocks_only_submit(self):
		doc = self.doc
		address = make_address(
			"_Test Billing City",
			"United Arab Emirates",
			customer=doc.customer,
			uae_emirate="Dubai",
			city="A" * 65,
		)
		doc.customer_address = address.name
		doc.save().reload()
		self.assertNotEqual(doc.shipping_address_name, address.name)
		for environment in ("Sandbox", "Production"):
			self.enable_microvista(environment)
			address.db_set("city", "A" * 65)
			result = preview(doc.as_json(), details=1)
			self.assertFalse(result["errors"])
			with self.assertRaises(EInvoiceError) as exc:
				doc.submit()
			for message in (result["warnings"], str(exc.exception)):
				for text in ("City/Town", "64", "Customer Address", address.name):
					self.assertIn(text, message)
				self.assertNotIn(environment, message)
			self.assertEqual(doc.reload().docstatus, 0)
			self.assertEqual(address.reload().city, "A" * 65)
			self.assertIsNone(pipeline.get_log(doc.name))
			self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": doc.name}))
			address.db_set("city", "A" * 64)
			self.assertFalse(preview(doc.as_json(), details=1)["warnings"])

		with patch("frappe.enqueue"):
			doc.submit()
		self.assertEqual(json.loads(pipeline.get_log(doc.name).payload)["buyer"]["address"]["city"], "A" * 64)

	def test_microvista_city_limit_ignores_shipping_and_other_providers(self):
		doc = self.doc
		long_city = make_address(
			"_Test Shipping City",
			"United Arab Emirates",
			customer=doc.customer,
			uae_emirate="Dubai",
			city="B" * 73,
		)
		doc.shipping_address_name = long_city.name
		self.assertFalse(preview(doc.as_json(), details=1)["warnings"])
		enable_einvoicing(self.company)
		doc.customer_address = long_city.name
		self.assertFalse(preview(doc.as_json(), details=1)["warnings"])

	def test_delivery_change_and_mandatory_date_rechecked_before_issue(self):
		doc = self.doc
		oman = make_address("_Test Muscat", "Oman", customer=doc.customer, state="Muscat")
		dubai = make_address(
			"_Test Dubai", "United Arab Emirates", customer=doc.customer, uae_emirate="Dubai"
		)
		frappe.db.set_value(
			"Customer",
			doc.customer,
			{
				"customer_primary_address": oman.name,
				"uae_compliance_peppol_registered": "No",
				"uae_compliance_uae_vat_registered": "No",
				"uae_compliance_einvoicing_status": "Required from date",
				"uae_compliance_mandatory_from": add_days(doc.posting_date, 1),
				"uae_tin": "",
				"uae_trn": "",
				"uae_legal_registration_id": "",
			},
		)
		doc.customer_address = doc.shipping_address_name = oman.name
		with patch("frappe.enqueue") as enqueue:
			self.assertFalse(preview(doc.as_json()))
			doc.save().reload()
			self.assertTrue(doc.uae_is_export)
			self.assertFalse(doc.uae_einvoice_uuid)
			self.assertIsNone(pipeline.get_log(doc.name))
			doc.shipping_address_name = dubai.name
			self.assertIn("TRN", preview(doc.as_json()))
			with self.assertRaisesRegex(EInvoiceError, "TRN"):
				doc.save()
			doc.reload()
			doc.shipping_address_name = dubai.name
			frappe.db.set_value(
				"Customer",
				doc.customer,
				{"uae_compliance_uae_vat_registered": "Yes", "uae_trn": "134567890123003"},
			)
			self.assertFalse(preview(doc.as_json()))
			doc.save().reload()
			self.assertFalse(doc.uae_is_export)
			self.assertEqual(doc.grand_total, 2100)
			frappe.db.set_value("Customer", doc.customer, "uae_compliance_mandatory_from", doc.posting_date)
			self.assertIn("Peppol", preview(doc.as_json()))
			with self.assertRaisesRegex(EInvoiceError, "Peppol"):
				doc.submit()
			enqueue.assert_not_called()
			frappe.db.set_value(
				"Customer",
				doc.customer,
				{
					"uae_compliance_peppol_registered": "Yes",
					"uae_tin": "1987654321",
				},
			)
			doc.reload()
			doc.submit()
			doc.reload()
			self.assertEqual(doc.docstatus, 1)
			self.assertEqual(doc.shipping_address_name, dubai.name)
			self.assertEqual(
				json.loads(pipeline.get_log(doc.name).payload)["buyer"]["endpoint"], "1987654321"
			)
			self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])

	def test_microvista_blocks_domestic_tin_only_buyer_even_on_peppol(self):
		doc = self.doc
		frappe.db.set_value("Customer", doc.customer, "uae_compliance_uae_vat_registered", "No")
		for peppol in ("Yes", "No"):
			with self.subTest(peppol=peppol):
				frappe.db.set_value(
					"Customer",
					doc.customer,
					{
						"uae_compliance_peppol_registered": peppol,
						"uae_compliance_einvoicing_status": "Not subject",
						"uae_compliance_non_applicability_reason": "Confirmed outside the mandate",
						"uae_tin": "1987654321",
					},
				)
				self.assertIn("contact Microvista", preview(doc.as_json()))
				with self.assertRaisesRegex(EInvoiceError, "contact Microvista"):
					doc.save()
				doc.reload()
		self.assertIsNone(pipeline.get_log(doc.name))

	def test_aggregate_warning_and_save_link_to_the_right_records(self):
		doc = self.doc
		frappe.db.set_value("Customer", doc.customer, "uae_trn", "")
		frappe.db.set_value("Address", doc.shipping_address_name, "uae_emirate", "")
		doc.uae_is_reverse_charge = 1
		doc.uae_is_free_zone_supply = 1
		doc.uae_is_summary_invoice = 1
		doc.uae_is_agent_billing = 1
		doc.flags.in_import = True
		warning = preview(doc.as_json())
		with self.assertRaises(EInvoiceError) as error:
			doc.save()
		for message in (warning, str(error.exception)):
			for text in (
				"/app/customer/",
				'#uae_trn"',
				"/app/address/",
				'#uae_emirate"',
				"/app/item/",
				'target="_blank"',
				"TRN",
				"Emirate",
				"Row 1",
				"GTIN",
				"Reverse Charge Type",
				"Recipient Declarations Held",
				"Free Zone Beneficiary ID",
				"Principal TRN",
				"Invoice Period Start",
				"Invoice Period End",
				"Frequency of Billing",
				'data-field="uae_rc_declaration"',
			):
				self.assertIn(text, message)

	def test_preview_refreshes_vat_emirate_after_company_address_correction(self):
		doc = self.doc
		doc.uae_emirate = ""
		frappe.db.set_value("Address", doc.company_address, "uae_emirate", "")
		self.assertIn("VAT Emirate", preview(doc.as_json()))
		frappe.db.set_value("Address", doc.company_address, "uae_emirate", "Dubai")
		self.assertFalse(preview(doc.as_json()))
		doc.save().reload()
		self.assertEqual(doc.uae_emirate, "Dubai")

	def test_preview_and_draft_respect_exclusions_and_address_changes(self):
		doc = self.doc
		oman = make_address("_Test Foreign Delivery", "Oman", customer=doc.customer)
		doc.shipping_address_name = oman.name
		self.assertIn("State/Province", preview(doc.as_json()))
		with self.assertRaisesRegex(EInvoiceError, "State/Province"):
			doc.save()
		doc.reload()
		doc.shipping_address_name = oman.name
		doc.uae_einvoice_exclusion = "Sovereign Activity"
		self.assertFalse(preview(doc.as_json()))
		doc.save().reload()
		self.assertEqual(doc.uae_einvoice_exclusion, "Sovereign Activity")
		doc.uae_einvoice_exclusion = ""
		doc.shipping_address_name = ""
		doc.company_address = ""
		message = preview(doc.as_json())
		self.assertIn("Shipping Address Name", message)
		self.assertIn("Company Address Name", message)
		frappe.db.set_value("Customer", doc.customer, "uae_buyer_category", "B2C")
		self.assertFalse(preview(doc.as_json()))

	def test_microvista_continuous_period_is_empty_or_complete(self):
		doc = self.doc
		fields = ("uae_invoice_period_start", "uae_invoice_period_end", "uae_billing_frequency")
		for period in product((None, "2026-09-01"), (None, "2026-09-30"), (None, "Monthly")):
			with self.subTest(period=period):
				doc.reload()
				doc.uae_is_continuous_supply = 1
				doc.update(dict(zip(fields, period, strict=True)))
				message = preview(doc.as_json())
				if not any(period) or all(period):
					self.assertFalse(message)
					doc.save()
					continue
				with self.assertRaises(EInvoiceError) as error:
					doc.save()
				for field, value in zip(fields, period, strict=True):
					for text in (message, str(error.exception)):
						self.assertEqual(f'data-field="{field}"' in text, not value)

	def test_other_providers_do_not_require_continuous_frequency(self):
		enable_einvoicing(self.company)
		doc = self.doc
		doc.uae_is_continuous_supply = 1
		doc.uae_invoice_period_start = doc.uae_invoice_period_end = doc.posting_date
		self.assertFalse(preview(doc.as_json()))
		doc.save()

	def test_correct_rejected_continuous_period_on_amendment(self):
		# Reproduce an invoice sent before Microvista's frequency requirement was checked.
		doc = self.doc
		doc.uae_is_continuous_supply = 1
		with patch("frappe.enqueue"):
			doc.submit()
		doc.reload()
		self.assertTrue(doc.uae_einvoice_applicable, doc.uae_einvoice_exclusion_reason)
		frappe.db.set_value(
			"Sales Invoice",
			doc.name,
			{"uae_invoice_period_start": "2026-09-01", "uae_invoice_period_end": "2026-09-30"},
		)
		log = self.log_of(doc)
		frappe.db.set_value("UAE E-Invoice Log", log.name, "status", "Rejected")
		frappe.db.set_value("Sales Invoice", doc.name, "uae_einvoice_status", "Rejected")
		doc.reload()
		doc.cancel()
		doc.reload()
		amended = frappe.copy_doc(doc)
		amended.amended_from = doc.name
		amended.docstatus = 0
		self.assertIn("Frequency of Billing", preview(amended.as_json()))
		amended.uae_billing_frequency = "Monthly"
		amended.insert()
		with patch("frappe.enqueue"):
			amended.submit()
		amended.reload()
		self.assertNotEqual(amended.name, doc.name)
		self.assertEqual(amended.amended_from, doc.name)
		self.assertEqual(amended.uae_billing_frequency, "Monthly")
		self.assertEqual(json.loads(self.log_of(amended).payload)["invoice_period"]["frequency"], "MTH")

	def test_conditional_invoice_fields_and_credit_exception(self):
		doc = self.doc
		doc.uae_is_continuous_supply = 1
		doc.uae_invoice_period_start = doc.posting_date
		doc.uae_is_margin_scheme = 1
		doc.currency = "EUR"
		doc.conversion_rate = 0
		doc.due_date = None
		message = preview(doc.as_json())
		for text in (
			"Invoice Period End",
			"Margin Scheme Purchase Price",
			"Exchange Rate",
			"Payment Due Date",
		):
			self.assertIn(text, message)
		doc.is_return = 1
		message = preview(doc.as_json())
		for text in (
			"Credit Note Reason Code",
			"Reason for Credit Note",
			"Create → Return / Credit Note",
			'/app/sales-invoice" target="_blank"',
		):
			self.assertIn(text, message)
		self.assertNotIn('data-field="return_against"', message)
		self.assertNotIn("Payment Due Date", message)
		self.assertNotIn("Margin Scheme Purchase Price", message)
		doc.uae_credit_note_reason_code = "VD"
		self.assertNotIn("Create → Return / Credit Note", preview(doc.as_json()))

	def test_named_service_without_item_checks_required_data_only(self):
		doc = self.doc
		row = doc.items[0]
		row.item_code = row.item_tax_template = None
		row.item_name = "Consulting"
		frappe.db.set_single_value("UAE Compliance Settings", "require_hsn_sac_code", 0)
		self.assertFalse(preview(doc.as_json()))
		frappe.db.set_single_value("UAE Compliance Settings", "require_hsn_sac_code", 1)
		message = preview(doc.as_json())
		self.assertIn('data-field="item_code" data-row="1"', message)
		self.assertIn("HSN/SAC Code", message)
		with self.assertRaisesRegex(EInvoiceError, "HSN/SAC Code"):
			doc.save()

	def test_named_service_does_not_inherit_another_items_exclusion(self):
		doc = self.doc
		ticket = make_einvoice_item("_Test Service Ticket", uae_einvoice_exclusion="Airline E-Ticket")
		doc.items[0].item_code = ticket.name
		self.assertFalse(preview(doc.as_json()))
		doc.append("items", {"item_name": "Consulting", "uae_vat_category": "Exempt", "uom": ""})
		message = preview(doc.as_json())
		self.assertIn('data-field="uom" data-row="2"', message)
		self.assertIn("VAT Exemption Reason", message)
		self.assertIn('data-field="item_tax_template" data-row="2"', message)

	def test_reverse_charge_requires_registration_even_with_previous_trn(self):
		doc = self.doc
		frappe.db.set_value("Customer", doc.customer, "uae_compliance_uae_vat_registered", "No")
		doc.uae_is_reverse_charge = 1
		doc.items[0].item_code = None
		doc.items[0].item_name = "Goods"
		message = preview(doc.as_json())
		self.assertIn("UAE VAT Registered", message)
		self.assertIn("contact Microvista", message)
		self.assertIn("GTIN", message)
		self.assertIn('data-field="item_code" data-row="1"', message)
		enable_einvoicing(self.company)
		self.assertIn("TRN for the reverse charge recipient", preview(doc.as_json()))

	def test_domestic_commercial_invoice_needs_off_network_tin_but_its_credit_does_not(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		make_einvoice_item("_Test EInv OOS", "Out of Scope")
		doc = self.invoice(
			[
				{"item_code": "_Test EInv OOS", "rate": 200, "vat_rate": 0},
				{"item_code": "_Test EInv Exempt", "rate": 600, "vat_rate": 0},
			],
			uae_invoice_type="Commercial Invoice",
		)
		self.enable_microvista()
		self.set_off_network_buyer()
		warning = preview(doc.as_json())
		with self.assertRaises(EInvoiceError) as error:
			doc.save()
		for message in (warning, str(error.exception)):
			self.assertIn("TIN (Peppol)", message)
			self.assertIn('uae_tin" target="_blank"', message)

		self.set_off_network_buyer(uae_tin="1987654321")
		self.assertFalse(preview(doc.as_json()))
		doc.reload()
		doc.save().reload()
		with patch("frappe.enqueue"):
			doc.submit()
			self.assertEqual(json.loads(self.log_of(doc).payload)["type_code"], "480")
			self.set_off_network_buyer()
			credit = make_return_doc("Sales Invoice", doc.name)
			credit.uae_invoice_type = "Commercial Credit Note"
			credit.uae_credit_note_reason = "Returned"
			credit.uae_credit_note_reason_code = "DL8.61.1.D"
			credit.insert().submit()
			self.assertEqual(json.loads(self.log_of(credit).payload)["type_code"], "81")

	def test_commercial_documents_check_legal_id_and_incompatible_flags(self):
		doc = self.doc
		oman = make_address("_Test Oman Buyer", "Oman", customer=doc.customer, state="Muscat")
		frappe.db.set_value(
			"Customer",
			doc.customer,
			{
				"customer_primary_address": oman.name,
				"uae_legal_registration_id": "",
			},
		)
		doc.customer_address = doc.shipping_address_name = oman.name
		doc.items[0].item_tax_template = None
		doc.items[0].uae_vat_category = "Out of Scope"
		doc.uae_is_deemed_supply = doc.uae_is_margin_scheme = doc.uae_is_summary_invoice = 1
		for is_return in (0, 1):
			doc.is_return = is_return
			message = preview(doc.as_json())
			for text in ("Legal Registration ID", "Deemed Supply", "Profit Margin Scheme", "Summary Invoice"):
				self.assertIn(text, message)
