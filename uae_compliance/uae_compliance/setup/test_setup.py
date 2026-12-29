import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.patches import (
	enable_uom_code_search,
	fix_uae_form_positions,
	restore_v15_tax_sections,
	sales_invoice_details,
)
from uae_compliance.uae_compliance.constants.custom_fields import CUSTOM_FIELDS
from uae_compliance.uae_compliance.constants.erpnext_uae_fields import ERPNEXT_UAE_FIELDS
from uae_compliance.uae_compliance.einvoice.unit_codes import get_unit_code, get_unit_options
from uae_compliance.uae_compliance.setup import create_custom_fields, fill_unit_codes, hide_erpnext_uae_fields


class TestSetup(FrappeTestCase):
	def test_unit_suggestions_keep_codes_distinct_and_show_common_units_first(self):
		self.assertEqual(CUSTOM_FIELDS["UOM"][0]["fieldtype"], "Autocomplete")
		options = get_unit_options()
		self.assertEqual(
			next(o for o in options if "kilo" in o["description"]),
			{"value": "KGM", "description": "kilogram"},
		)
		self.assertIn({"value": "XBX", "description": "Box"}, options)
		self.assertEqual({o["value"] for o in options if o["description"].lower() == "piece"}, {"H87", "XPP"})

	def test_unit_search_upgrade_preserves_local_label_and_code(self):
		frappe.db.savepoint("unit_search")
		self.addCleanup(frappe.clear_cache, doctype="UOM")
		self.addCleanup(frappe.db.rollback, save_point="unit_search")
		field = {"dt": "UOM", "fieldname": "uae_uncefact_code"}
		frappe.db.set_value("Custom Field", field, {"fieldtype": "Data", "label": "My unit code"})
		frappe.db.set_value("UOM", "Box", "uae_uncefact_code", "LOCAL")

		enable_uom_code_search.execute()
		self.assertEqual(
			frappe.db.get_value("Custom Field", field, ["fieldtype", "label"]),
			("Autocomplete", "My unit code"),
		)
		self.assertEqual(frappe.db.get_value("UOM", "Box", "uae_uncefact_code"), "LOCAL")

	def test_setup_wizard_fills_only_blank_known_unit_codes(self):
		frappe.db.savepoint("before_unit_codes")
		self.addCleanup(frappe.db.rollback, save_point="before_unit_codes")
		frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", "")
		frappe.db.set_value("UOM", "Unit", "uae_uncefact_code", "XPA")
		frappe.db.set_value("UOM", "Inch", "uae_uncefact_code", "")

		for method in frappe.get_hooks("setup_wizard_complete", app_name="uae_compliance"):
			frappe.get_attr(method)({"country": "United Arab Emirates"})

		self.assertEqual(frappe.db.get_value("UOM", "Nos", "uae_uncefact_code"), "H87")
		fill_unit_codes()
		self.assertEqual(frappe.db.get_value("UOM", "Unit", "uae_uncefact_code"), "XPA")
		self.assertEqual(frappe.db.get_value("UOM", "Inch", "uae_uncefact_code"), "")

	def test_setup_seeds_box_and_outbound_preserves_custom_codes(self):
		frappe.db.savepoint("box_codes")
		self.addCleanup(frappe.clear_document_cache, "UOM", "Box")
		self.addCleanup(frappe.clear_document_cache, "UOM", "Nos")
		self.addCleanup(frappe.db.rollback, save_point="box_codes")
		frappe.db.set_value("UOM", "Box", "uae_uncefact_code", "")
		self.assertIsNone(get_unit_code("Box"))
		fill_unit_codes()
		self.assertEqual(frappe.db.get_value("UOM", "Box", "uae_uncefact_code"), "XBX")
		self.assertEqual(get_unit_code("Box"), "XBX")

		frappe.db.set_value("UOM", "Box", "uae_uncefact_code", "XPA")
		frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", "BX")
		fill_unit_codes()
		self.assertEqual(get_unit_code("Box"), "XPA")
		self.assertEqual(get_unit_code("Nos"), "BX")

	def test_custom_fields_exist_and_are_uae_prefixed(self):
		create_custom_fields()
		for doctypes, fields in CUSTOM_FIELDS.items():
			for doctype in [doctypes] if isinstance(doctypes, str) else doctypes:
				for field in fields:
					self.assertTrue(field["fieldname"].startswith("uae_"), field["fieldname"])
					self.assertTrue(
						frappe.db.exists("Custom Field", {"dt": doctype, "fieldname": field["fieldname"]}),
						f"{doctype}.{field['fieldname']}",
					)

	def test_vat_category_select_has_leading_blank(self):
		create_custom_fields()
		options = frappe.get_meta("Sales Invoice Item").get_field("uae_vat_category").options
		self.assertTrue(options.startswith("\n"))

	def test_hide_erpnext_uae_fields_is_idempotent(self):
		hide_erpnext_uae_fields()
		hide_erpnext_uae_fields()

		for doctype, fieldnames in ERPNEXT_UAE_FIELDS.items():
			for fieldname in fieldnames:
				if not frappe.db.exists("Custom Field", {"dt": doctype, "fieldname": fieldname}):
					continue

				count = frappe.db.count(
					"Property Setter",
					{"doc_type": doctype, "field_name": fieldname, "property": "hidden"},
				)
				self.assertEqual(count, 1, f"{doctype}.{fieldname}")

	def test_custom_fields_have_no_descriptions(self):
		for fields in CUSTOM_FIELDS.values():
			for field in fields:
				self.assertNotIn("description", field, field["fieldname"])

	def test_added_section_breaks_do_not_swallow_existing_fields(self):
		"""A Section Break takes every field after it into its own section, so the first non-UAE
		field following one of our sections must itself start a new section or tab."""
		create_custom_fields()
		checked = 0
		for doctypes, fields in CUSTOM_FIELDS.items():
			for doctype in [doctypes] if isinstance(doctypes, str) else doctypes:
				if not any(field["fieldtype"] == "Section Break" for field in fields):
					continue

				meta_fields = frappe.get_meta(doctype).fields
				first_section = next(f for f in fields if f["fieldtype"] == "Section Break")
				start = next(
					i for i, f in enumerate(meta_fields) if f.fieldname == first_section["fieldname"]
				)
				following = next((f for f in meta_fields[start:] if not f.fieldname.startswith("uae_")), None)
				if not following:
					# Our fields end the form, so there is nothing to swallow.
					continue

				self.assertIn(following.fieldtype, ("Section Break", "Tab Break"), doctype)
				checked += 1

		self.assertTrue(checked)

	def test_uae_form_sections(self):
		for doctype, before, after in (
			("Customer", "tax_tab", "taxation_section"),
			("Supplier", "tax_withholding_category", "contact_and_address_tab"),
			("Purchase Invoice", "base_tax_withholding_net_total", "taxes_section"),
		):
			fields = [f.fieldname for f in frappe.get_meta(doctype, cached=False).fields]
			expected = [f["fieldname"] for f in CUSTOM_FIELDS[doctype]]
			self.assertEqual(
				fields[fields.index(before) + 1 : fields.index(after)],
				expected[expected.index("uae_vat_section") :],
				doctype,
			)
			if doctype == "Customer":
				self.assertIn(
					"tax_withholding_category", fields[fields.index(after) : fields.index("accounting_tab")]
				)

		sales = frappe.get_meta("Sales Invoice", cached=False)
		fields = [f.fieldname for f in sales.fields]
		self.assertEqual(
			fields[fields.index("uae_einvoice_log") + 1 : fields.index("uae_type_section")],
			["uae_einvoice_applicable", "uae_einvoice_exclusion_reason"],
		)
		self.assertEqual(sales.get_field("uae_type_section").insert_after, "uae_einvoice_exclusion_reason")

		self.assertTrue(sales.get_field("uae_type_section").hidden)
		self.assertLess(fields.index("uae_invoice_type"), fields.index("accounting_dimensions_section"))
		self.assertLess(fields.index("uae_transaction_type"), fields.index("uae_supply_date"))
		self.assertLess(fields.index("uae_credit_note_section"), fields.index("items"))
		self.assertLess(fields.index("taxes_section"), fields.index("uae_emirate"))
		self.assertLess(fields.index("uae_rc_section"), fields.index("taxes"))
		self.assertIn("Others", sales.get_field("uae_billing_frequency").options.splitlines())

	def test_invoice_details_upgrade_preserves_custom_positions_and_labels(self):
		frappe.db.savepoint("before_invoice_layout")
		self.addCleanup(frappe.clear_cache, doctype="Sales Invoice")
		self.addCleanup(frappe.db.rollback, save_point="before_invoice_layout")
		supply = "Sales Invoice-uae_supply_date"
		principal = "Sales Invoice-uae_principal_trn"
		frappe.db.set_value("Custom Field", supply, {"label": "Local Supply", "insert_after": "uae_tab"})
		frappe.db.set_value("Custom Field", principal, "insert_after", "customer")

		sales_invoice_details.execute()
		self.assertEqual(frappe.db.get_value("Custom Field", supply, "insert_after"), "uae_cb_details_2")
		self.assertEqual(frappe.db.get_value("Custom Field", supply, "label"), "Local Supply")
		self.assertEqual(frappe.db.get_value("Custom Field", principal, "insert_after"), "customer")

	def test_uae_form_upgrade_preserves_site_edits(self):
		frappe.db.savepoint("before_form_upgrade")
		self.addCleanup(frappe.db.rollback, save_point="before_form_upgrade")
		positions = (
			("Customer-uae_vat_section", "tax_withholding_category", "tax_tab"),
			("Supplier-uae_vat_section", "tax_withholding_category", "tax_tab"),
			("Purchase Invoice-uae_vat_section", "base_tax_withholding_net_total", "net_total"),
			("Sales Invoice-uae_type_section", "uae_einvoice_log", "uae_einvoice_exclusion_reason"),
		)
		for name, old, _new in positions:
			frappe.db.set_value("Custom Field", name, "insert_after", old)
		frappe.db.set_value("Custom Field", "Customer-uae_vat_section", "label", "Local Registration")

		fix_uae_form_positions.execute()
		for name, _old, new in positions:
			self.assertEqual(frappe.db.get_value("Custom Field", name, "insert_after"), new, name)

		name = "Customer-uae_vat_section"
		frappe.db.set_value("Custom Field", name, "insert_after", "accounting_tab")
		fix_uae_form_positions.execute()
		self.assertEqual(frappe.db.get_value("Custom Field", name, "insert_after"), "accounting_tab")
		self.assertEqual(frappe.db.get_value("Custom Field", name, "label"), "Local Registration")

	def test_v15_tax_sections_restore_only_the_shipped_positions(self):
		frappe.db.savepoint("before_v15_tax_sections")
		self.addCleanup(frappe.db.rollback, save_point="before_v15_tax_sections")
		for name, old, new in (
			("Supplier-uae_vat_section", "tax_tab", "tax_withholding_category"),
			("Purchase Invoice-uae_vat_section", "net_total", "base_tax_withholding_net_total"),
		):
			frappe.db.set_value("Custom Field", name, "insert_after", old)
			restore_v15_tax_sections.execute()
			self.assertEqual(frappe.db.get_value("Custom Field", name, "insert_after"), new)
			frappe.db.set_value("Custom Field", name, "insert_after", "tax_id")
			restore_v15_tax_sections.execute()
			self.assertEqual(frappe.db.get_value("Custom Field", name, "insert_after"), "tax_id")

	def test_only_sales_invoice_allows_changing_the_vat_emirate(self):
		"""Keep the default address fetch locked on orders and deliveries."""
		for doctype in ("Sales Invoice", "Sales Order", "Delivery Note"):
			name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": "uae_emirate"})
			frappe.db.set_value("Custom Field", name, {"fetch_if_empty": 1, "read_only": 0})

		create_custom_fields()
		for doctype in ("Sales Invoice", "Sales Order", "Delivery Note"):
			values = frappe.db.get_value(
				"Custom Field",
				{"dt": doctype, "fieldname": "uae_emirate"},
				["fetch_if_empty", "read_only"],
			)
			self.assertEqual(tuple(values), (1, 0) if doctype == "Sales Invoice" else (0, 1), doctype)

	def test_no_doctype_name_clashes_with_other_apps(self):
		ours = frappe.get_all("DocType", filters={"module": "UAE Compliance"}, pluck="name")
		self.assertTrue(ours)
		for name in ours:
			self.assertEqual(frappe.db.get_value("DocType", name, "module"), "UAE Compliance")
			self.assertTrue(name.startswith("UAE "), name)
