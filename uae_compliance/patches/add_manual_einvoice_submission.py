from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from uae_compliance.uae_compliance.constants.custom_fields import MANUAL_EINVOICE_SUBMISSION


def execute():
	create_custom_fields({"Company": [MANUAL_EINVOICE_SUBMISSION]}, update=False)
