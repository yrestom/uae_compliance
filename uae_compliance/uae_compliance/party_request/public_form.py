"""The guest side of the information form: the magic link check, the pre-filled values and the submit."""

import hmac

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import get_datetime, now_datetime

from uae_compliance.uae_compliance.party_request.sender import DOCTYPE, recipient_is_current
from uae_compliance.uae_compliance.party_request.submission import CHECK_FIELDS, TEXT_FIELDS
from uae_compliance.uae_compliance.party_request.uploads import UploadSaver

# One message for every reason, so a guest learns nothing about which requests exist.
INVALID_LINK = "This link is invalid or has expired. Please ask for a new one."


def get_open_request(request: str | None, token: str | None, *, for_update: bool = False):
	"""The request a magic link points to. Throws when the token is wrong, used or expired."""
	if not (isinstance(request, str) and request and isinstance(token, str) and token):
		frappe.throw(_(INVALID_LINK), frappe.PermissionError)

	try:
		doc = frappe.get_doc(DOCTYPE, request, for_update=for_update)
	except frappe.DoesNotExistError:
		frappe.clear_last_message()
		frappe.throw(_(INVALID_LINK), frappe.PermissionError)
	stored = doc.get_password("token", raise_exception=False)
	valid = (
		stored
		and hmac.compare_digest(stored.encode(), token.encode())
		and doc.status == "Sent"
		and doc.expires_on
		and get_datetime(doc.expires_on) > now_datetime()
		and recipient_is_current(doc)
	)
	if not valid:
		frappe.throw(_(INVALID_LINK), frappe.PermissionError)

	return doc


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def submit(request: str, token: str) -> None:
	doc = get_open_request(request, token, for_update=True)
	form = frappe.form_dict
	for fieldname in TEXT_FIELDS:
		value = form.get(fieldname, "")
		if not isinstance(value, str):
			frappe.throw(_("Expected a text value for {0}.").format(fieldname))
		doc.set(fieldname, value.strip())

	for fieldname in CHECK_FIELDS:
		value = form.get(fieldname, "0")
		if value not in ("1", "on", "true", "0", "off", "false"):
			frappe.throw(_("Invalid checkbox value."))
		doc.set(fieldname, int(value in ("1", "on", "true")))

	doc.validate_submission()
	for fieldname, url in UploadSaver(doc, frappe.request.files).save_all().items():
		doc.set(fieldname, url)

	doc.status = "Submitted"
	doc.submitted_on = now_datetime()
	doc.flags.from_public_form = True
	doc.save(ignore_permissions=True)


class FormValues:
	"""What the form starts with: the customer's current master data."""

	def __init__(self, customer: str):
		self.customer = frappe.get_doc("Customer", customer)

	def get(self) -> dict:
		values = {
			"legal_name": self.customer.customer_name,
			"customer_type": self.customer.customer_type,
			"trn": self.customer.uae_trn,
			"tin": self.customer.uae_tin,
			"peppol_registered": 1 if self.customer.uae_tin else 0,
			"legal_registration_type": self.customer.uae_legal_registration_type,
			"legal_registration_id": self.customer.uae_legal_registration_id,
			"licence_authority": self.customer.uae_licence_authority,
			"passport_country": self.customer.uae_passport_country,
		}
		values.update(self.address_values())
		values.update(self.contact_values())
		return {key: value for key, value in values.items() if value}

	def address_values(self) -> dict:
		name = self.customer.customer_primary_address
		if not name:
			return {}

		address = frappe.db.get_value(
			"Address",
			name,
			["address_line1", "city", "country", "uae_emirate", "pincode"],
			as_dict=True,
		)
		if not address:
			return {}
		address["emirate"] = address.pop("uae_emirate")
		return address

	def contact_values(self) -> dict:
		name = self.customer.customer_primary_contact
		if not name:
			return {}

		contact = frappe.get_doc("Contact", name)
		return {
			"contact_person": contact.full_name,
			"phone": contact.phone,
			"mobile_no": contact.mobile_no,
			"email_ids": contact.email_id,
		}
