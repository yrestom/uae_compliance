import frappe
from erpnext import get_company_currency
from erpnext.stock.get_item_details import NOT_APPLICABLE_TAX
from frappe import _
from frappe.utils import flt, fmt_money

from uae_compliance.uae_compliance.constants import NO_TAX_VAT_CATEGORIES, STANDARD_VAT_RATE
from uae_compliance.uae_compliance.utils.company import is_uae_company
from uae_compliance.uae_compliance.utils.tax_account import (
	get_input_vat_account,
	get_item_tax_details,
	get_item_wise_vat,
	get_output_vat_account,
)
from uae_compliance.uae_compliance.utils.vat_category import get_item_tax_template_category


def keep_item_tax_source(doc, method=None):
	"""Preserve automatic VAT rows on reload and when orders are mapped to invoices."""
	if not doc.taxes or not is_uae_company(doc.company):
		return

	# ERPNext 15 sets this flag in memory only. Keep it across saves so its zero-rate
	# placeholder stays distinct from an explicitly configured zero-rate VAT row.
	previous = doc.get_doc_before_save()
	accounts = {row.name: row.account_head for row in previous.taxes} if previous else {}
	for tax in doc.taxes:
		if (
			tax.charge_type != "On Net Total"
			or flt(tax.rate)
			or accounts.get(tax.name, tax.account_head) != tax.account_head
		):
			tax.uae_compliance_from_item_tax_template = 0
		elif tax.get("set_by_item_tax_template"):
			tax.uae_compliance_from_item_tax_template = 1


def validate_vat_category_tax_consistency(doc) -> dict:
	"""A Zero Rated / Exempt / Out of Scope row must not carry VAT, and a row's category must agree
	with its Item Tax Template. Standard Rated at a net 0% can be valid outside e-invoicing."""
	keep_item_tax_source(doc)
	vat = get_item_wise_vat(doc)
	purchase = doc.doctype == "Purchase Invoice"
	reverse_charge = purchase and doc.get("uae_is_reverse_charge")
	if doc.items and (reverse_charge or not vat):
		accounts = [get_input_vat_account(doc.company) if purchase else get_output_vat_account(doc.company)]
		if reverse_charge:
			accounts.append(get_output_vat_account(doc.company))
			_validate_reverse_charge_actual_vat(doc, accounts)
		_validate_actual_vat_without_applicable_items(doc, accounts)

	overridden = {row.item_code for row in doc.items if row.idx in vat and vat[row.idx].overrides_zero_rate}
	if overridden:
		frappe.throw(
			_(
				"The tax template charges 0% VAT, but the Item Tax Template of {0} raises it. Use a tax"
				" template that charges VAT, or remove the Item Tax Template from the item."
			).format(", ".join([frappe.bold(item_code) for item_code in sorted(overridden)])),
			title=_("VAT Charged Under a Zero Rate Template"),
		)

	for row in doc.get("items", []):
		category = row.get("uae_vat_category")

		template_category = get_item_tax_template_category(row.get("item_tax_template"))
		if template_category and template_category != category:
			frappe.throw(
				_(
					"Row #{0}: item {1} is marked {2} but its Item Tax Template ({3}) is set up for {4}."
				).format(
					row.idx, frappe.bold(row.item_code), category, row.item_tax_template, template_category
				),
				title=_("VAT Category Mismatch"),
			)

		detail = vat.get(row.idx)
		if category not in NO_TAX_VAT_CATEGORIES or not detail:
			continue

		if detail.actual_amount:
			frappe.throw(
				_(
					"Row #{0}: item {1} is {2} but the Actual VAT row allocated {3} to it."
					" Use On Net Total at {4}% with a 0% Item Tax Template for this item."
					" To keep Actual, tick Not Applicable for the {5} in the item's Item Tax Template."
				).format(
					row.idx,
					frappe.bold(row.item_code),
					_(category),
					fmt_money(detail.actual_amount, currency=get_company_currency(doc.company)),
					STANDARD_VAT_RATE,
					_("Input VAT Account") if purchase else _("Output VAT Account"),
				),
				title=_("VAT Category Mismatch"),
			)

		if detail.rate:
			frappe.throw(
				_("Row #{0}: item {1} is marked {2} but a {3}% VAT rate was applied to it.").format(
					row.idx, frappe.bold(row.item_code), category, detail.rate
				),
				title=_("VAT Category Mismatch"),
			)

	return vat


def _validate_reverse_charge_actual_vat(doc, accounts) -> None:
	# Add and Deduct can cancel on an untaxed item even though each allocation is wrong.
	for item, tax, _rate, amount in get_item_tax_details(doc, accounts):
		if tax.charge_type != "Actual" or not amount or item.uae_vat_category not in NO_TAX_VAT_CATEGORIES:
			continue

		frappe.throw(
			_(
				"Row #{0}: item {1} is {2} but the Actual VAT row for {3} allocated {4} to it."
				" In the item's Item Tax Template, under Tax Rates, tick Not Applicable for both"
				" the Input VAT Account and the Output VAT Account. Save the template and select it again."
			).format(
				item.idx,
				frappe.bold(item.item_code),
				_(item.uae_vat_category),
				frappe.bold(tax.account_head),
				fmt_money(amount, currency=get_company_currency(doc.company)),
			),
			title=_("VAT Category Mismatch"),
		)


def _validate_actual_vat_without_applicable_items(doc, accounts) -> None:
	# When every item excludes the account, ERPNext puts the entire Actual charge on the
	# last item without creating an item-wise tax detail, e.g. on a partial return.
	row = doc.items[-1]
	if row.uae_vat_category not in NO_TAX_VAT_CATEGORIES:
		return

	for tax in doc.taxes:
		if tax.charge_type != "Actual" or not tax.tax_amount or tax.account_head not in accounts:
			continue
		if all(
			frappe.parse_json(item.item_tax_rate or "{}").get(tax.account_head) == NOT_APPLICABLE_TAX
			for item in doc.items
		):
			frappe.throw(
				_(
					"Row #{0}: item {1} is {2} but receives the full Actual VAT of {3} because {4}"
					" is Not Applicable on every item. Remove tax row #{5} or set its Amount to zero."
				).format(
					row.idx,
					frappe.bold(row.item_code),
					_(row.uae_vat_category),
					fmt_money(tax.tax_amount, currency=doc.currency),
					frappe.bold(tax.account_head),
					tax.idx,
				),
				title=_("VAT Category Mismatch"),
			)


def validate_no_mixed_vat_category_per_item_code(doc) -> None:
	"""Keep a single VAT treatment per item code, including on ERPNext 15 where VAT is by code."""
	configs: dict[str, set] = {}
	for row in doc.get("items") or []:
		configs.setdefault(row.item_code, set()).add(
			(row.get("uae_vat_category"), row.get("item_tax_template"))
		)

	for item_code, item_configs in configs.items():
		if len(item_configs) > 1:
			categories = sorted({category or "" for category, _template in item_configs})
			frappe.throw(
				_(
					"Item {0} appears on more than one row with inconsistent VAT treatment (VAT Category"
					" and/or Item Tax Template differ: {1}). Use the same VAT Category and Item Tax"
					" Template throughout, or a distinct Item Code per combination."
				).format(frappe.bold(item_code), ", ".join(categories)),
				title=_("VAT Category Mismatch"),
			)
