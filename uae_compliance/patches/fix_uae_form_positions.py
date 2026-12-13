import frappe


def execute():
	"""Move only sections that still use the original placement."""
	for doctype, fieldname, old, new in (
		("Customer", "uae_vat_section", "tax_withholding_category", "tax_tab"),
		("Supplier", "uae_vat_section", "tax_withholding_category", "tax_tab"),
		("Purchase Invoice", "uae_vat_section", "base_tax_withholding_net_total", "net_total"),
		("Sales Invoice", "uae_type_section", "uae_einvoice_log", "uae_einvoice_exclusion_reason"),
	):
		frappe.db.set_value(
			"Custom Field",
			{"dt": doctype, "fieldname": fieldname, "insert_after": old},
			"insert_after",
			new,
			update_modified=False,
		)
		frappe.clear_cache(doctype=doctype)
