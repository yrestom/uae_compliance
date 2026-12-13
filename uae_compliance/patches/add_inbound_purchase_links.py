import frappe

from uae_compliance.uae_compliance.setup import create_inbound_purchase_fields


def execute():
	create_inbound_purchase_fields()
	# Apply the normal order suggestions and readiness checks once to earlier receipts.
	for name in frappe.get_all(
		"UAE Inbound Invoice", filters={"invoice_status": ("is", "not set")}, pluck="name"
	):
		frappe.get_doc("UAE Inbound Invoice", name).save()
