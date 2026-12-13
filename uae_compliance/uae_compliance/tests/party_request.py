from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.utils import add_days, now_datetime
from pypdf import PdfWriter

from uae_compliance.tests import get_customer_group
from uae_compliance.uae_compliance.party_request import sender
from uae_compliance.uae_compliance.party_request.sender import DOCTYPE

FORM = {
	"customer_type": "Company",
	"legal_name": "_Test PIR Legal Name",
	"address_line1": "Office 1, Street 2",
	"city": "Dubai",
	"country": "United Arab Emirates",
	"emirate": "Dubai",
	"contact_person": "Sara Ali",
	"mobile_no": "+971501234567",
	"email_ids": "a@example.com; b@example.com",
	"trn": "100123456789003",
	"tin": "1234567890",
	"peppol_registered": "1",
	"digital_location_number": "DLN-1",
	"legal_registration_type": "Trade License",
	"legal_registration_id": "TL-123",
	"licence_authority": "DED",
}


def make_pdf():
	writer = PdfWriter()
	writer.add_blank_page(width=100, height=100)
	buffer = BytesIO()
	writer.write(buffer)
	return buffer.getvalue()


PDF = make_pdf()


def make_customer(name="_Test PIR Customer", email="owner@example.com"):
	if not frappe.db.exists("Customer", name):
		frappe.get_doc(
			{"doctype": "Customer", "customer_name": name, "customer_group": get_customer_group()}
		).insert()

	if email and not frappe.db.get_value("Customer", name, "customer_primary_contact"):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Owner",
				"email_ids": [{"email_id": email, "is_primary": 1}],
				"links": [{"link_doctype": "Customer", "link_name": name}],
			}
		).insert()
		frappe.db.set_value("Customer", name, "customer_primary_contact", contact.name)
		frappe.db.set_value("Customer", name, "email_id", email)

	return name


def make_request(customer, **values):
	token = "tok-" + frappe.generate_hash(length=10)
	doc = frappe.get_doc(
		{"doctype": DOCTYPE, "customer": customer, "token": token, "expires_on": add_days(now_datetime(), 5)}
	)
	doc.recipient_email = frappe.db.get_value("Customer", customer, "email_id")
	doc.sent_on = now_datetime()
	doc.update(values)
	doc.flags.from_request_sender = True
	return doc.insert(), token


def daily_limit(limit):
	"""The daily email limit, without a write to the settings that the jobs' commits would keep."""
	real = sender.get_setting
	return patch.object(
		sender, "get_setting", lambda name: limit if name == "info_request_daily_limit" else real(name)
	)


def make_reviewer(*, can_update_customer=True):
	"""Use the normal request manager role. Customer edits also require Sales User."""
	roles = ["Accounts Manager"]
	if can_update_customer:
		roles.append("Sales User")
	return (
		frappe.get_doc(
			{
				"doctype": "User",
				"email": f"pir-{frappe.generate_hash(length=10)}@example.com",
				"first_name": "Request Reviewer",
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		)
		.insert()
		.name
	)
