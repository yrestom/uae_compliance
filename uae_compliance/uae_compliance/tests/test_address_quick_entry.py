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
		party = frappe.get_doc(doctype, save(doc)["name"])
		return party, party.get(f"{key}_primary_address")

	def test_emirate_and_state_are_saved_on_the_linked_address(self):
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
				self.assertTrue(address.get("links", {"link_doctype": doctype, "link_name": party.name}))

	def test_state_cannot_replace_emirate(self):
		for doctype in ("Customer", "Supplier"):
			with (
				self.subTest(doctype=doctype),
				self.assertRaisesRegex(frappe.ValidationError, "Set the Emirate"),
			):
				self.save_party(
					doctype, address_line1="1 Test Street", city="Dubai", country=UAE, state="Dubai"
				)

	def test_switching_country_does_not_copy_the_emirate(self):
		for doctype in ("Customer", "Supplier"):
			with self.subTest(doctype=doctype):
				_, primary = self.save_party(
					doctype, address_line1="1 Test Street", city="Muscat", country="Oman", uae_emirate="Dubai"
				)
				self.assertFalse(frappe.get_doc("Address", primary).uae_emirate)

	def test_party_without_address_needs_no_emirate(self):
		for doctype in ("Customer", "Supplier"):
			with self.subTest(doctype=doctype):
				_, primary = self.save_party(doctype)
				self.assertFalse(primary)
