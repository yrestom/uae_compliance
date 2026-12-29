import json

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.tests.utils import FrappeTestCase

from uae_compliance.patches import sales_invoice_details


class TestSalesInvoiceLayout(FrappeTestCase):
	def test_custom_form_keeps_its_order_except_for_shipped_uae_chains(self):
		frappe.db.savepoint("invoice_layout")
		self.addCleanup(frappe.clear_cache, doctype="Sales Invoice")
		self.addCleanup(frappe.db.rollback, save_point="invoice_layout")
		# A user moved the currency field. The old UAE tab remained intact.
		fields = [f.fieldname for f in frappe.get_meta("Sales Invoice").fields]
		standard = [f for f in fields if not f.startswith("uae_")]
		standard.remove("currency")
		standard.insert(standard.index("customer"), "currency")
		order = standard.copy()
		order[order.index("connections_tab") : order.index("connections_tab")] = [
			"uae_tab",
			"uae_supply_date",
			"uae_supply_date_is_default",
			"uae_emirate",
			"uae_cb_supply_1",
			"uae_einvoice_exclusion",
			"uae_einvoice_exclusion_from_items",
			"uae_einvoice_section",
			"uae_type_section",
			"uae_is_export",
			"uae_is_simplified_tax_invoice",
			"uae_is_margin_scheme",
			"uae_is_free_zone_supply",
			"uae_free_zone_beneficiary_id",
			"uae_is_agent_billing",
			"uae_principal_trn",
			"uae_period_section",
			"uae_invoice_period_start",
		]
		make_property_setter(
			"Sales Invoice",
			None,
			"field_order",
			json.dumps(order),
			"Data",
			for_doctype=True,
			validate_fields_for_doctype=False,
		)

		sales_invoice_details.execute()
		updated = [f.fieldname for f in frappe.get_meta("Sales Invoice", cached=False).fields]
		self.assertEqual([f for f in updated if not f.startswith("uae_")], standard)
		for field in (
			"uae_supply_date",
			"uae_free_zone_beneficiary_id",
			"uae_principal_trn",
			"uae_invoice_period_start",
		):
			self.assertLess(updated.index(field), updated.index("accounting_dimensions_section"))
		self.assertLess(updated.index("taxes_section"), updated.index("uae_emirate"))
		self.assertLess(updated.index("uae_emirate"), updated.index("taxes"))
