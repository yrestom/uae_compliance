import frappe


def execute():
	"""Keep ERPNext 15's withholding fields outside the UAE sections."""
	for doctype, old, new in (
		("Supplier", "tax_tab", "tax_withholding_category"),
		("Purchase Invoice", "net_total", "base_tax_withholding_net_total"),
	):
		frappe.db.set_value(
			"Custom Field",
			{"dt": doctype, "fieldname": "uae_vat_section", "insert_after": old},
			"insert_after",
			new,
			update_modified=False,
		)
		frappe.clear_cache(doctype=doctype)
