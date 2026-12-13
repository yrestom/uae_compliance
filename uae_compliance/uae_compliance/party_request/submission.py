"""What a customer may submit, and the checks on it. The public form and the reviewer's save share them."""

import re

import frappe
from frappe import _
from frappe.utils import validate_email_address

from uae_compliance.uae_compliance.constants.emirates import EMIRATES
from uae_compliance.uae_compliance.utils.company import UAE
from uae_compliance.uae_compliance.utils.trn import validate_tin, validate_trn

CUSTOMER_TYPES = ("Company", "Individual", "Partnership")
REGISTRATION_TYPES = ("Trade License", "Emirates ID", "Passport", "Cabinet Decision")
OPEN_STATUSES = ("Sent", "Submitted")

# The form's text fields, in the order of the customer information form.
TEXT_FIELDS = (
	"customer_type",
	"legal_name",
	"digital_location_number",
	"address_line1",
	"city",
	"country",
	"emirate",
	"pincode",
	"contact_person",
	"phone",
	"mobile_no",
	"email_ids",
	"trn",
	"tin",
	"bank_account_no",
	"legal_registration_type",
	"legal_registration_id",
	"licence_authority",
	"passport_country",
)
CHECK_FIELDS = ("peppol_registered",)
DOCUMENT_FIELDS = ("trade_licence", "vat_certificate", "address_proof")

REQUIRED_FIELDS = {
	"customer_type": "Customer Type",
	"legal_name": "Customer Name as per Legal Documents",
	"address_line1": "Street Name",
	"city": "City",
	"country": "Country",
	"contact_person": "Contact Person",
	"email_ids": "Email",
	"legal_registration_type": "Legal Registration Type",
	"legal_registration_id": "Legal Registration ID",
}


def split_emails(value: str | None) -> list[str]:
	"""The form takes several emails separated by a semicolon."""
	return [email.strip() for email in re.split(r"[;,]", value or "") if email.strip()]


class SubmissionValidator:
	"""Checks the values of a request and normalises TRN, TIN and emails in place."""

	def __init__(self, doc):
		self.doc = doc

	def run(self) -> None:
		for field in TEXT_FIELDS:
			value = self.doc.get(field)
			if value is not None:
				if not isinstance(value, str):
					frappe.throw(_("Expected a text value for {0}.").format(field))
				self.doc.set(field, value.strip())

		self.check_required()
		self.check_conditional()
		self.check_emails()
		self.doc.trn = validate_trn(self.doc.trn, label=_("TRN"))
		self.doc.tin = validate_tin(self.doc.tin, label=_("TIN"))

	def check_required(self) -> None:
		for fieldname, label in REQUIRED_FIELDS.items():
			self.require(fieldname, label)

	def check_conditional(self) -> None:
		doc = self.doc
		if doc.customer_type not in CUSTOMER_TYPES:
			frappe.throw(_("Invalid customer type."))
		if doc.legal_registration_type not in REGISTRATION_TYPES:
			frappe.throw(_("Invalid legal registration type."))
		if doc.emirate and doc.emirate not in EMIRATES:
			frappe.throw(_("Invalid emirate."))

		if doc.country == UAE:
			self.require("emirate", "Emirate / State")

		if not (doc.phone or doc.mobile_no):
			frappe.throw(_("Enter a phone number or a mobile number."), title=_("Contact"))

		if doc.peppol_registered:
			self.require("tin", "TIN (Peppol ID)")

		if doc.legal_registration_type == "Trade License":
			self.require("licence_authority", "Issuing Authority")

		if doc.legal_registration_type == "Passport":
			self.require("passport_country", "Passport Issuing Country")

	def check_emails(self) -> None:
		emails = split_emails(self.doc.email_ids)
		if not emails:
			frappe.throw(_("Enter at least one email address."))

		for email in emails:
			if validate_email_address(email) != email:
				frappe.throw(_("Enter valid email addresses separated by semicolons."))

		self.doc.email_ids = "; ".join(emails)

	def require(self, fieldname: str, label: str) -> None:
		if not self.doc.get(fieldname):
			frappe.throw(_("{0} is required.").format(_(label)), title=_("Missing Information"))
