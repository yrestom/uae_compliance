import frappe


def execute():
	frappe.db.set_value(
		"Custom Field",
		{"dt": "Address", "fieldname": "uae_emirate"},
		"allow_in_quick_entry",
		1,
		update_modified=False,
	)
	frappe.clear_cache(doctype="Address")
