import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from uae_compliance.uae_compliance.constants.custom_fields import BUYER_REGISTRATION_FIELDS


def execute():
	create_custom_fields({"Customer": BUYER_REGISTRATION_FIELDS}, update=False)
	# Keep the new questions beside Buyer Category unless the site moved its column break.
	frappe.db.set_value(
		"Custom Field",
		{"dt": "Customer", "fieldname": "uae_cb_vat", "insert_after": "uae_buyer_category"},
		"insert_after",
		BUYER_REGISTRATION_FIELDS[-1]["fieldname"],
		update_modified=False,
	)
	frappe.clear_cache(doctype="Customer")
