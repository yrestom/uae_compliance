from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from uae_compliance.uae_compliance.constants.custom_fields import CUSTOM_FIELDS


def execute():
	tables = ("Sales Taxes and Charges", "Purchase Taxes and Charges")
	create_custom_fields({tables: CUSTOM_FIELDS[tables]}, update=False)
