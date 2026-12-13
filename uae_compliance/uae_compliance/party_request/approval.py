"""Applies a reviewed request to the customer, its primary address and its primary contact."""

import frappe
from frappe import _

from uae_compliance.uae_compliance.party_request.submission import DOCUMENT_FIELDS, split_emails


class RequestApproval:
	def __init__(self, request):
		self.request = request
		self.customer = frappe.get_doc("Customer", request.customer, for_update=True)

	def run(self) -> None:
		# Check both links before writing either record.
		address = self.customer.customer_primary_address
		contact = self.customer.customer_primary_contact
		address = self.get_dedicated_record("Address", address) if address else self.new_address()
		contact = self.get_dedicated_record("Contact", contact) if contact else self.new_contact()
		self.customer.customer_primary_address = self.apply_address(address)
		self.customer.customer_primary_contact = self.apply_contact(contact)
		self.apply_customer()
		self.customer.save()
		if self.request.attach_documents_to_customer:
			self.attach_documents()

	def apply_customer(self) -> None:
		request, customer = self.request, self.customer
		if request.update_customer_name and request.legal_name:
			customer.customer_name = request.legal_name

		customer.customer_type = request.customer_type
		customer.uae_trn = request.trn
		customer.uae_tin = request.tin
		customer.uae_legal_registration_type = request.legal_registration_type
		customer.uae_legal_registration_id = request.legal_registration_id
		# The customer form shows these two only for their registration type.
		is_licence = request.legal_registration_type == "Trade License"
		customer.uae_licence_authority = request.licence_authority if is_licence else None
		is_passport = request.legal_registration_type == "Passport"
		customer.uae_passport_country = request.passport_country if is_passport else None

	def get_dedicated_record(self, doctype, name):
		record = frappe.get_doc(doctype, name, for_update=True)
		links = {(link.link_doctype, link.link_name) for link in record.links}
		if links != {("Customer", self.customer.name)}:
			frappe.throw(
				_("Set a primary {0} linked only to this customer before approval.").format(_(doctype))
			)
		return record

	def apply_address(self, address) -> str:
		request = self.request
		address.update(
			{
				"address_line1": request.address_line1,
				"city": request.city,
				"country": request.country,
				"uae_emirate": request.emirate,
				"pincode": request.pincode,
			}
		)
		address.save()
		return address.name

	def new_address(self):
		return frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": self.customer.name,
				"address_type": "Billing",
				"is_primary_address": 1,
				"links": [{"link_doctype": "Customer", "link_name": self.customer.name}],
			}
		)

	def apply_contact(self, contact) -> str:
		request = self.request
		if contact.full_name != request.contact_person:
			contact.first_name = request.contact_person
			contact.middle_name = None
			contact.last_name = None

		self.update_emails(contact)
		self.update_phones(contact)
		contact.save()
		return contact.name

	def update_emails(self, contact):
		# The form shows the primary email only. Preserve secondary rows and their order.
		emails = split_emails(self.request.email_ids)
		primary = emails[0].casefold()
		requested = {email.casefold() for email in emails}
		seen = set()
		for row in list(contact.email_ids):
			key = row.email_id.casefold()
			if row.is_primary and key not in requested:
				contact.remove(row)
				continue
			row.is_primary = int(key == primary and key not in seen)
			seen.add(key)

		for email in emails:
			key = email.casefold()
			if key not in seen:
				contact.append("email_ids", {"email_id": email, "is_primary": int(key == primary)})
				seen.add(key)

	def update_phones(self, contact):
		# A single row may be both the main phone and the main mobile.
		numbers = {number for number in (self.request.phone, self.request.mobile_no) if number}
		by_number = {}
		for row in list(contact.phone_nos):
			if (row.is_primary_phone or row.is_primary_mobile_no) and row.phone not in numbers:
				contact.remove(row)
				continue
			row.is_primary_phone = row.is_primary_mobile_no = 0
			by_number.setdefault(row.phone, row)
		for field in ("phone", "mobile_no"):
			number = self.request.get(field)
			if number:
				if number not in by_number:
					by_number[number] = contact.append("phone_nos", {"phone": number})
				by_number[number].set(f"is_primary_{field}", 1)

	def new_contact(self):
		return frappe.get_doc(
			{
				"doctype": "Contact",
				"links": [{"link_doctype": "Customer", "link_name": self.customer.name}],
			}
		)

	def attach_documents(self) -> None:
		"""Files the documents on the customer too, so they stay with it after the request is closed."""
		for fieldname in DOCUMENT_FIELDS:
			url = self.request.get(fieldname)
			if url:
				frappe.get_doc(
					{
						"doctype": "File",
						"file_url": url,
						"is_private": 1,
						"attached_to_doctype": "Customer",
						"attached_to_name": self.customer.name,
					}
				).insert()
