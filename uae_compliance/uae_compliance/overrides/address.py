import frappe
from erpnext.buying.doctype.supplier.supplier import Supplier
from erpnext.selling.doctype.customer.customer import Customer
from erpnext.utilities.regional import temporary_flag
from frappe import _

from uae_compliance.uae_compliance.overrides.party import is_business_buyer
from uae_compliance.uae_compliance.utils.company import UAE


class PrimaryAddressMixin:
	def create_primary_address(self):
		# ERPNext's make_address copies only standard fields from Customer and Supplier.
		with temporary_flag("uae_primary_address_party", self):
			super().create_primary_address()
		if self.doctype == "Customer" and is_business_buyer(self) and not self.customer_primary_address:
			frappe.throw(_("Set Customer Primary Address for a B2B or B2G customer."))


class UAECustomer(PrimaryAddressMixin, Customer):
	pass


class UAESupplier(PrimaryAddressMixin, Supplier):
	pass


def set_primary_address_fields(doc, method=None):
	party = frappe.flags.get("uae_primary_address_party")
	if not party:
		return

	# Frappe has already applied Address defaults before this hook.
	if doc.country != UAE:
		doc.uae_emirate = ""
	elif party.get("uae_emirate"):
		doc.uae_emirate = party.uae_emirate

	if party.doctype == "Customer":
		for name in ("email_id", "phone"):
			if value := party.get(f"uae_compliance_address_{name}"):
				doc.set(name, value)

		# The hidden ERPNext field can still be mandatory on customized sites.
		legacy = doc.meta.get_field("emirate")
		if legacy and legacy.reqd and doc.get("uae_emirate"):
			doc.emirate = doc.uae_emirate


def validate(doc, method=None):
	"""The emirate goes into the e-invoice (IBT-054) and the VAT 201 return, so an address in the UAE
	cannot be saved without it. The form enforces this too; this covers imports and the API."""
	if doc.country == UAE and not doc.get("uae_emirate"):
		frappe.throw(_("Set the Emirate: the address is in the UAE."), title=_("Emirate Missing"))
