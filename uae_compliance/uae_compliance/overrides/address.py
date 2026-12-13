import frappe
from erpnext.utilities.regional import temporary_flag
from frappe import _

from uae_compliance.uae_compliance.utils.company import UAE


class PrimaryAddressMixin:
	def create_primary_address(self):
		# ERPNext's make_address copies only standard fields from Customer and Supplier.
		with temporary_flag("uae_primary_address_emirate", self.get("uae_emirate")):
			return super().create_primary_address()


def set_primary_address_emirate(doc, method=None):
	if "uae_primary_address_emirate" not in frappe.flags:
		return

	# Frappe has already applied Address defaults before this hook.
	if doc.country != UAE:
		doc.uae_emirate = ""
	elif frappe.flags.uae_primary_address_emirate:
		doc.uae_emirate = frappe.flags.uae_primary_address_emirate


def validate(doc, method=None):
	"""The emirate goes into the e-invoice (IBT-054) and the VAT 201 return, so an address in the UAE
	cannot be saved without it. The form enforces this too; this covers imports and the API."""
	if doc.country == UAE and not doc.get("uae_emirate"):
		frappe.throw(_("Set the Emirate: the address is in the UAE."), title=_("Emirate Missing"))
