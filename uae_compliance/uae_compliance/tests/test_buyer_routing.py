from unittest import TestCase
from unittest.mock import patch

import frappe
from lxml import etree

from uae_compliance.tests import enable_einvoicing, make_address
from uae_compliance.uae_compliance.einvoice import pipeline
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import to_payload
from uae_compliance.uae_compliance.einvoice.buyer import buyer_endpoint, buyer_issues
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase, _text
from uae_compliance.uae_compliance.einvoice.validators import validate_xml


class TestBuyerRouting(TestCase):
	def setUp(self):
		self.buyer = {
			"customer_type": "Company",
			"uae_compliance_peppol_registered": "No",
			"uae_compliance_einvoicing_status": "Required from date",
			"uae_compliance_mandatory_from": "2027-07-01",
			"uae_trn": "134567890123003",
		}

	def test_domestic_deadline_uses_posting_date(self):
		for day, expected in (
			("2027-06-30", "9900000098"),
			("2027-07-01", ""),
			("2027-07-02", ""),
		):
			with self.subTest(day=day):
				flags = dict(is_export=False, is_deemed=False, posting_date=day)
				self.assertEqual(buyer_endpoint(self.buyer, **flags), expected)
				issues = buyer_issues(self.buyer, **flags, is_commercial=False, is_microvista=False)
				self.assertEqual(
					[key for key, _ in issues], [] if expected else ["uae_compliance_peppol_registered"]
				)

	def test_specific_routes_on_the_mandatory_date(self):
		day = "2027-07-01"
		for export, deemed, expected in ((True, False, "9900000099"), (False, True, "9900000097")):
			self.assertEqual(
				buyer_endpoint(self.buyer, is_export=export, is_deemed=deemed, posting_date=day), expected
			)
		self.buyer.update(uae_compliance_peppol_registered="Yes", uae_tin="1987654321")
		self.assertEqual(
			buyer_endpoint(self.buyer, is_export=True, is_deemed=False, posting_date=day), "1987654321"
		)

	def test_missing_tin_and_unconfirmed_status_never_assign_98(self):
		flags = dict(is_export=False, is_deemed=False, posting_date="2027-01-01")
		self.buyer["uae_compliance_einvoicing_status"] = "Not subject"
		self.assertFalse(buyer_endpoint(self.buyer, **flags))
		self.buyer["uae_compliance_non_applicability_reason"] = "Confirmed outside the mandate"
		self.assertEqual(buyer_endpoint(self.buyer, **flags), "9900000098")
		self.buyer["uae_compliance_peppol_registered"] = ""
		self.assertFalse(buyer_endpoint(self.buyer, **flags))

	def test_microvista_requires_real_identity_separate_from_registration(self):
		self.buyer.update(uae_trn="", uae_legal_registration_id="TL-123")
		flags = dict(is_deemed=False, posting_date="2027-06-30")
		for microvista, export, commercial, expected in (
			(True, False, False, ["uae_trn"]),
			(True, None, False, []),
			(False, False, False, []),
			(True, True, False, []),
			(True, True, True, ["uae_legal_registration_id"]),
		):
			with self.subTest(microvista=microvista, export=export, commercial=commercial):
				customer = dict(self.buyer, uae_legal_registration_id="") if commercial else self.buyer
				issues = buyer_issues(
					customer, **flags, is_microvista=microvista, is_export=export, is_commercial=commercial
				)
				self.assertEqual([key for key, _ in issues], expected)

	def test_microvista_tin_for_domestic_off_network_480_only(self):
		self.buyer["uae_legal_registration_id"] = "TL-123"
		flags = dict(
			is_commercial=True,
			is_deemed=False,
			is_microvista=True,
			is_export=False,
			posting_date="2027-06-30",
		)
		self.assertEqual([key for key, _ in buyer_issues(self.buyer, **flags)], ["uae_tin"])
		for override in (
			{"is_microvista": False},
			{"is_export": True},
			{"is_export": None},
			{"is_commercial": False},
			{"is_credit_note": True},
		):
			with self.subTest(override=override):
				self.assertFalse(buyer_issues(self.buyer, **(flags | override)))
		self.buyer["uae_tin"] = "9900000098"
		self.assertIn("reporting address", buyer_issues(self.buyer, **flags)[0][1])

	def test_microvista_non_exports_need_a_trn_even_with_a_tin_and_licence(self):
		self.buyer.update(uae_tin="1987654321", uae_trn="", uae_legal_registration_id="TL-123")
		for peppol in ("No", "Yes"):
			self.buyer["uae_compliance_peppol_registered"] = peppol
			for commercial in (False, True):
				with self.subTest(peppol=peppol, commercial=commercial):
					flags = dict(is_commercial=commercial, is_deemed=False, posting_date="2027-06-30")
					issues = buyer_issues(self.buyer, **flags, is_microvista=True, is_export=False)
					self.assertEqual([key for key, _ in issues], ["uae_trn"])
					self.assertIn("contact Microvista", issues[0][1])
					self.assertFalse(buyer_issues(self.buyer, **flags, is_microvista=True, is_export=True))
					self.assertFalse(buyer_issues(self.buyer, **flags, is_microvista=False, is_export=False))

	def test_vat_no_means_a_retained_trn_cannot_identify_the_buyer(self):
		self.buyer["uae_compliance_uae_vat_registered"] = "No"
		issues = buyer_issues(
			self.buyer,
			is_export=False,
			is_deemed=False,
			is_commercial=False,
			is_microvista=True,
			posting_date="2027-06-30",
		)
		self.assertEqual([key for key, _ in issues], ["uae_trn"])
		self.assertIn("foreign identifier", issues[0][1])


class TestBuyerPayload(EInvoiceTestCase):
	def test_shipping_controls_route_and_each_country_controls_its_own_subdivision(self):
		muscat = make_address(
			"_Test Routing Muscat", "Oman", customer="_Test UAE Customer", state="Muscat", uae_emirate="Dubai"
		).name
		uae = self.addresses["customer_address"]
		self.set_off_network_buyer(customer_primary_address=muscat, uae_legal_registration_id="")
		for billing, delivery, expected in (
			(muscat, muscat, "9900000099"),
			(uae, muscat, "9900000099"),
			(muscat, uae, "9900000098"),
			(uae, uae, "9900000098"),
		):
			with self.subTest(billing=billing, delivery=delivery):
				doc = self.invoice(customer_address=billing, shipping_address_name=delivery)
				xml, _, model = build_document(doc)
				self.assertEqual(validate_xml(xml, customer=doc.customer), [])
				self.assertEqual(
					_text(etree.fromstring(xml), "cac:AccountingCustomerParty/cac:Party/cbc:EndpointID"),
					expected,
				)
				payload = to_payload(model)
				buyer = payload["buyer"]
				self.assertEqual(buyer["electronicAddress"], expected)
				self.assertEqual(buyer["vatIdentifier"], "134567890123003")
				for field in ("tin", "identifier", "buyerSchemeIdentifier"):
					self.assertNotIn(field, buyer)
				self.assertEqual(payload["seller"]["uaeStateCodes"], "DXB")
				self.assertNotIn("countrySubDivision", payload["seller"])
				if billing == muscat:
					self.assertEqual(buyer["countrySubdivision"], "Muscat")
					self.assertNotIn("uaeStateCodes", buyer)
				else:
					self.assertEqual(buyer["uaeStateCodes"], "AUH")
					self.assertNotIn("countrySubdivision", buyer)
				if delivery == muscat:
					self.assertEqual(payload["delivery"]["deliverToCountrySubdivision"], "Muscat")
					self.assertNotIn("uaeStateCodes", payload["delivery"])
				else:
					self.assertEqual(payload["delivery"], {})

	def test_foreign_primary_billed_in_uae_keeps_its_own_registration_rules(self):
		muscat = make_address("_Test Oman HQ", "Oman", customer="_Test UAE Customer", state="Muscat")
		self.set_off_network_buyer(
			customer_primary_address=muscat.name,
			uae_compliance_uae_vat_registered="No",
			uae_trn="",
			uae_legal_registration_id="",
		)
		doc = self.invoice(shipping_address_name=muscat.name)
		xml, _, model = build_document(doc)
		self.assertEqual(validate_xml(xml, customer=doc.customer), [])
		buyer = to_payload(model)["buyer"]
		self.assertEqual(buyer["electronicAddress"], "9900000099")
		self.assertNotIn("vatIdentifier", buyer)

	def test_off_network_tin_is_an_identifier_only(self):
		# Retain the old TRN on the master but never use it on the new document.
		self.set_off_network_buyer(uae_tin="1987654321", uae_compliance_uae_vat_registered="No")
		xml, _, model = build_document(self.invoice())
		self.assertEqual(
			_text(
				etree.fromstring(xml), "cac:AccountingCustomerParty/cac:Party/cac:PartyIdentification/cbc:ID"
			),
			"1987654321",
		)
		self.assertEqual(validate_xml(xml), [])
		self.assertIn("contact Microvista", " ".join(validate_xml(xml, provider="Microvista")))
		self.assertFalse(
			_text(
				etree.fromstring(xml),
				"cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID",
			)
		)
		buyer = to_payload(model)["buyer"]
		self.assertNotIn("vatIdentifier", buyer)
		self.assertEqual(buyer["electronicAddress"], "9900000098")
		self.assertEqual(
			(buyer["identifier"], buyer["tin"], buyer["buyerSchemeIdentifier"]),
			("1987654321", "1987654321", "0235"),
		)

	def test_pre_upgrade_payload_cannot_copy_a_reporting_address_into_the_identity(self):
		_, _, model = build_document(self.invoice())
		for endpoint in ("9900000097", "9900000098", "9900000099"):
			model["buyer"]["endpoint"] = endpoint
			model["buyer"].pop("tin", None)
			buyer = to_payload(model)["buyer"]
			self.assertEqual(buyer["electronicAddress"], endpoint)
			for field in ("tin", "identifier", "buyerSchemeIdentifier"):
				self.assertNotIn(field, buyer)


class TestMicrovistaBuyerRetry(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("buyer_retry")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="buyer_retry")
		self.set_off_network_buyer()

	def submit_to_queue(self, rows=None, invoice_type="Tax Invoice"):
		doc = self.invoice(rows=rows, uae_invoice_type=invoice_type)
		enable_einvoicing(
			self.company,
			provider="Microvista",
			endpoint_url="https://asp.example/",
			client_id="test",
			client_secret="test",
		)
		with patch("frappe.enqueue"):
			doc.submit()
		log = pipeline.get_log(doc.name)
		self.assertEqual(log.provider, "Microvista")
		self.assertEqual(log.status, "Generated")
		return doc, log

	def test_manual_rebuild_rechecks_buyer_vat_status(self):
		self.set_off_network_buyer(uae_tin="1987654321")
		doc, log = self.submit_to_queue()
		frappe.db.set_value("Customer", doc.customer, "uae_compliance_uae_vat_registered", "No")
		with patch.object(pipeline, "submit_log") as send:
			with self.assertRaisesRegex(EInvoiceError, "verified UAE TRN"):
				pipeline.retry_log(log.name)
			send.assert_not_called()
		self.assertEqual(frappe.db.get_value("Customer", doc.customer, "uae_trn"), "134567890123003")
		self.assertNotIn("134567890123003", log.reload().xml)

	def test_manual_rebuild_rechecks_off_network_tin(self):
		self.set_off_network_buyer(uae_tin="1987654321")
		doc, log = self.submit_to_queue(
			rows=[{"item_code": "_Test EInv Exempt", "rate": 600, "vat_rate": 0}],
			invoice_type="Commercial Invoice",
		)
		self.set_off_network_buyer()
		with patch.object(pipeline, "submit_log") as send:
			with self.assertRaisesRegex(EInvoiceError, "TIN .*480"):
				pipeline.retry_log(log.name)
			send.assert_not_called()

	def test_manual_rebuild_rechecks_commercial_legal_id(self):
		self.set_off_network_buyer(uae_tin="1987654321")
		doc, log = self.submit_to_queue(
			rows=[{"item_code": "_Test EInv Exempt", "rate": 600, "vat_rate": 0}],
			invoice_type="Commercial Invoice",
		)
		frappe.db.set_value("Customer", doc.customer, "uae_legal_registration_id", "")
		with patch.object(pipeline, "submit_log") as send:
			with self.assertRaisesRegex(EInvoiceError, "Legal Registration ID"):
				pipeline.retry_log(log.name)
			send.assert_not_called()
