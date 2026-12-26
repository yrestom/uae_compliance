import frappe


def execute():
	# Data and Autocomplete share the same column. Keep site labels, layout and stored codes.
	frappe.db.set_value(
		"Custom Field",
		{"dt": "UOM", "fieldname": "uae_uncefact_code", "fieldtype": "Data", "options": ["is", "not set"]},
		"fieldtype",
		"Autocomplete",
		update_modified=False,
	)
	frappe.clear_cache(doctype="UOM")
