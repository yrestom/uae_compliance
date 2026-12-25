import frappe
from frappe import _

from uae_compliance.uae_compliance.constants import DEFAULT_VAT_CATEGORY
from uae_compliance.uae_compliance.constants.custom_fields import get_value_fieldnames
from uae_compliance.uae_compliance.utils.company import is_uae_company
from uae_compliance.uae_compliance.utils.tax_account import get_output_vat_account
from uae_compliance.uae_compliance.utils.vat_category import (
	get_designated_zone,
	get_item_tax_template_category,
)


def clear_uae_fields(doc) -> None:
	"""The UAE tab is hidden for a company outside the UAE, so nothing entered before the company
	changed should linger on it."""
	for fieldname in get_value_fieldnames(doc.doctype):
		doc.set(fieldname, None)


def validate_uae_fields(doc, method=None):
	"""Sales Order and Delivery Note: their only UAE header field is the VAT Emirate."""
	if not is_uae_company(doc.get("company")):
		clear_uae_fields(doc)


def is_vat_applied(doc) -> bool:
	"""Whether the document charges any VAT. Unknown (so true) when the company's Output VAT account
	is not configured, as no row can then be told apart from a freight or discount charge. A reverse
	charge supply carries no VAT row, and a margin scheme supply can owe none, but both are still
	standard rated. Judged by the VAT calculated, as an Item Tax Template can bring a 5% row to nothing."""
	if doc.get("uae_is_reverse_charge") or doc.get("uae_is_margin_scheme"):
		return True

	output_account = get_output_vat_account(doc.get("company"))
	if not output_account:
		return True

	return any(
		row.get("account_head") == output_account and row.get("tax_amount") for row in doc.get("taxes") or []
	)


def set_vat_category_defaults(doc, method=None):
	"""Shared by Sales Order, Quotation, Delivery Note and Sales Invoice. A row's category is the one
	declared by its Item Tax Template, re-read on every save so that changing the template changes
	the category. A Sales Invoice never derives Zero Rated from a missing tax amount.
	Other documents retain the default based on whether VAT is charged. Only a blank, Standard Rated or
	Zero Rated category is re-derived; Exempt and Out of Scope are kept, as they can't be told from
	the VAT charged.

	A designated zone address never zero-rates a row automatically: goods supplied within a zone are
	inside the UAE by default and are outside only with evidence (ER Art 51(5)), so this only warns."""
	if not is_uae_company(doc.get("company")):
		return

	set_item_vat_categories(doc)
	warn_designated_zone(doc)


def is_opening_balance(doc) -> bool:
	"""ERPNext's opening tool carries forward a debt against a temporary account, not a new sale."""
	if (
		doc.get("doctype") != "Sales Invoice"
		or doc.get("is_opening") != "Yes"
		or doc.get("is_return")
		or doc.get("update_stock")
		or doc.get("taxes")
		or len(doc.get("items") or []) != 1
	):
		return False

	row = doc.get("items")[0]
	account = row.get("income_account")
	return bool(
		account
		and not row.get("item_code")
		and not row.get("item_tax_template")
		and frappe.get_cached_value("Account", account, "account_type") == "Temporary"
	)


def set_item_vat_categories(doc):
	"""Apply the same row defaults during a read-only preview, without emitting form messages."""
	if is_opening_balance(doc):
		row = doc.get("items")[0]
		row.uae_vat_category = "Out of Scope"
		set_exemption_reason(row)
		return

	standard = doc.get("doctype") == "Sales Invoice" or is_vat_applied(doc)
	default = DEFAULT_VAT_CATEGORY if standard else "Zero Rated"
	for row in doc.get("items", []):
		template_category = get_item_tax_template_category(row.get("item_tax_template"))
		if template_category:
			row.uae_vat_category = template_category
		elif row.get("uae_vat_category") in ("", None, DEFAULT_VAT_CATEGORY, "Zero Rated"):
			row.uae_vat_category = default

		set_exemption_reason(row)


def set_exemption_reason(row) -> None:
	"""An Exempt row takes the reason of its Item Tax Template, else of its Item, and any other row
	has none. It is read again on every save, so that a changed template or item changes the reason."""
	if row.get("uae_vat_category") != "Exempt":
		row.uae_exemption_reason_code = None
		return

	row.uae_exemption_reason_code = get_default_exemption_reason(
		row.get("item_tax_template"), row.get("item_code")
	)


def get_default_exemption_reason(item_tax_template, item_code) -> str | None:
	template_reason = item_tax_template and frappe.get_cached_value(
		"Item Tax Template", item_tax_template, "uae_exemption_reason_code"
	)
	item_reason = item_code and frappe.get_cached_value("Item", item_code, "uae_exemption_reason_code")
	return template_reason or item_reason or None


def warn_designated_zone(doc) -> None:
	zone = None
	for address in (
		doc.get("customer_address"),
		doc.get("shipping_address_name"),
		doc.get("dispatch_address_name"),
		doc.get("supplier_address"),
		doc.get("dispatch_address"),
	):
		zone = get_designated_zone(address)
		if zone:
			break

	if not zone:
		return

	frappe.msgprint(
		_(
			"An address on this document is in the designated zone {0}. Goods supplied within a"
			" designated zone are inside the UAE for VAT unless the conditions of Executive Regulation"
			" Art 51 are met. Review the VAT Category of each row."
		).format(frappe.bold(zone)),
		indicator="orange",
		alert=True,
	)
