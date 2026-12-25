from unittest.mock import patch

import frappe
from frappe.client import save
from frappe.tests import IntegrationTestCase

from uae_compliance.tests import get_customer_group
from uae_compliance.uae_compliance.utils.company import UAE


class TestAddressQuickEntry(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		with cls.set_user("Administrator"):
			user = frappe.new_doc(
				"User",
				email=f"quick-entry-{frappe.generate_hash(length=10)}@example.com",
				first_name="Quick Entry",
				send_welcome_email=0,
			)
			user.append_roles("Sales User", "Purchase Master Manager")
			cls.user = user.insert().name

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_quick_entry")
		self.addCleanup(frappe.db.rollback, save_point="before_quick_entry")
		self.enterContext(self.set_user(self.user))

	def test_address_quick_entry_offers_a_blank_emirate(self):
		field = frappe.get_meta("Address").get_field("uae_emirate")
		self.assertTrue(field.allow_in_quick_entry)
		self.assertTrue(field.options.startswith("\n"))

	def save_party(self, doctype, **address):
		key = doctype.lower()
		doc = {"doctype": doctype, f"{key}_name": f"_Test Quick Entry {doctype}", **address}
		if doctype == "Customer":
			doc["customer_group"] = get_customer_group()
			doc.setdefault("uae_buyer_category", "B2C")
		party = frappe.get_doc(doctype, save(doc)["name"])
		return party, party.get(f"{key}_primary_address")

	def set_address_default(self):
		template = frappe.new_doc("Address", as_dict=True)
		template["uae_emirate"] = "Abu Dhabi"
		self.enterContext(patch.dict(frappe.local.new_doc_templates, {"Address": template}))

	def test_selected_emirate_overrides_the_linked_address_default(self):
		self.set_address_default()
		for doctype in ("Customer", "Supplier"):
			with self.subTest(doctype=doctype):
				party, primary = self.save_party(
					doctype,
					address_line1="1 Test Street",
					city="Dubai",
					country=UAE,
					state="Dubai Province",
					uae_emirate="Dubai",
				)
				address = frappe.get_doc("Address", primary)
				self.assertEqual(address.uae_emirate, "Dubai")
				self.assertEqual(address.state, "Dubai Province")
				self.assertTrue(address.has_link(doctype, party.name))

	def test_customer_passes_required_address_fields_separately_from_contact(self):
		meta = frappe.get_meta("Address")
		for name in ("emirate", "pincode", "email_id", "phone"):
			self.enterContext(patch.object(meta.get_field(name), "reqd", 1))

		party, primary = self.save_party(
			"Customer",
			customer_type="Company",
			uae_buyer_category="B2B",
			uae_compliance_uae_vat_registered="Yes",
			uae_trn="100123456789003",
			uae_compliance_peppol_registered="No",
			uae_compliance_einvoicing_status="Required from date",
			uae_compliance_mandatory_from="2027-01-01",
			email_id="contact@example.com",
			address_line1="1 Test Street",
			city="Dubai",
			country=UAE,
			uae_emirate="Dubai",
			pincode="12345",
			uae_compliance_address_email_id="office@example.com",
			uae_compliance_address_phone="+97141234567",
		)
		address = frappe.get_doc("Address", primary)
		self.assertTrue(address.has_link("Customer", party.name))
		self.assertEqual(address.uae_emirate, "Dubai")
		self.assertEqual(address.emirate, "Dubai")
		self.assertEqual(address.pincode, "12345")
		self.assertEqual(address.email_id, "office@example.com")
		self.assertEqual(address.phone, "+97141234567")
		self.assertEqual(party.email_id, "contact@example.com")

	def test_uae_address_keeps_its_default_without_a_selection(self):
		self.set_address_default()
		_, primary = self.save_party("Customer", address_line1="1 Test Street", city="Abu Dhabi", country=UAE)
		self.assertEqual(frappe.get_doc("Address", primary).uae_emirate, "Abu Dhabi")

	def test_state_cannot_replace_emirate(self):
		for doctype in ("Customer", "Supplier"):
			with (
				self.subTest(doctype=doctype),
				self.assertRaisesRegex(frappe.ValidationError, "Set the Emirate"),
			):
				self.save_party(
					doctype, address_line1="1 Test Street", city="Dubai", country=UAE, state="Dubai"
				)

	def test_switching_country_clears_the_linked_address_default(self):
		self.set_address_default()
		for doctype in ("Customer", "Supplier"):
			with self.subTest(doctype=doctype):
				party, primary = self.save_party(
					doctype,
					address_line1="1 Test Street",
					city="Muscat",
					country="Oman",
					state="Muscat",
					uae_emirate="Dubai",
				)
				address = frappe.get_doc("Address", primary)
				self.assertFalse(address.uae_emirate)
				self.assertEqual(address.state, "Muscat")
				self.assertTrue(address.has_link(doctype, party.name))

	def test_direct_address_save_keeps_the_emirate_sent_by_quick_entry(self):
		self.set_address_default()
		customer, _ = self.save_party("Customer")
		for country, state, emirate in ((UAE, "Dubai Province", "Dubai"), ("Oman", "Muscat", "")):
			with self.subTest(country=country):
				saved = save(
					{
						"doctype": "Address",
						"address_title": f"_Test Quick Entry {country}",
						"address_type": "Billing",
						"address_line1": "1 Test Street",
						"city": emirate or state,
						"country": country,
						"state": state,
						"uae_emirate": emirate,
						"links": [{"link_doctype": "Customer", "link_name": customer.name}],
					}
				)
				address = frappe.get_doc("Address", saved["name"])
				self.assertEqual(address.uae_emirate, emirate)
				self.assertEqual(address.state, state)
				self.assertTrue(address.has_link("Customer", customer.name))

	def test_party_without_address_needs_no_emirate(self):
		for doctype in ("Customer", "Supplier"):
			with self.subTest(doctype=doctype):
				_, primary = self.save_party(doctype)
				self.assertFalse(primary)

	def test_company_cannot_save_without_classification(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Buyer Category"):
			self.save_party("Customer", customer_type="Company", uae_buyer_category="")

	def test_business_buyer_needs_a_linked_address_on_insert_and_on_edit(self):
		business = {
			"customer_type": "Company",
			"uae_buyer_category": "B2B",
			"uae_compliance_uae_vat_registered": "No",
			"uae_compliance_peppol_registered": "No",
			"uae_compliance_einvoicing_status": "Not subject",
			"uae_compliance_non_applicability_reason": "Foreign buyer",
		}
		with self.assertRaisesRegex(frappe.ValidationError, "Customer Primary Address"):
			self.save_party("Customer", **business)
		party, primary = self.save_party(
			"Customer",
			**business,
			address_line1="1 Test Street",
			city="Muscat",
			country="Oman",
			state="Muscat",
		)
		self.assertTrue(frappe.get_doc("Address", primary).has_link("Customer", party.name))
		party.customer_primary_address = ""
		with self.assertRaisesRegex(frappe.ValidationError, "Customer Primary Address"):
			party.save()
		self.assertEqual(party.reload().customer_primary_address, primary)

	def test_inline_uae_address_determines_legal_registration_requirement(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Legal Registration ID"):
			self.save_party(
				"Customer",
				customer_type="Company",
				uae_buyer_category="B2G",
				uae_compliance_uae_vat_registered="No",
				uae_compliance_peppol_registered="No",
				uae_compliance_einvoicing_status="Required from date",
				uae_compliance_mandatory_from="2027-01-01",
				address_line1="1 Test Street",
				city="Dubai",
				country=UAE,
				uae_emirate="Dubai",
			)

	def test_customer_answers_are_explicit_and_tax_id_does_not_replace_trn(self):
		party, _ = self.save_party(
			"Customer",
			customer_type="Company",
			address_line1="1 Test Street",
			city="Dubai",
			country=UAE,
			uae_emirate="Dubai",
		)
		party.uae_buyer_category = "B2B"
		with self.assertRaisesRegex(frappe.ValidationError, "UAE VAT Registered.*Peppol Registered"):
			party.save()
		answers = {
			"uae_buyer_category": "B2B",
			"uae_compliance_uae_vat_registered": "Yes",
			"uae_compliance_peppol_registered": "No",
			"uae_compliance_einvoicing_status": "Required from date",
			"uae_compliance_mandatory_from": "2026-01-01",
			"tax_id": "100123456789003",
		}
		party.reload().update(answers)
		with self.assertRaisesRegex(frappe.ValidationError, "Enter TRN"):
			party.save()
		party.reload().update(answers)
		party.uae_trn = party.tax_id
		party.save()
		self.assertEqual(party.reload().uae_trn, "100123456789003")
