from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from uae_compliance.uae_compliance.constants.custom_fields import CUSTOMER_LEGAL_REGISTERED_NAME


def execute():
	create_custom_fields({"Customer": [CUSTOMER_LEGAL_REGISTERED_NAME]}, update=False)
