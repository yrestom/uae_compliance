import frappe
from frappe import _

from uae_compliance.uae_compliance.constants import NO_TAX_VAT_CATEGORIES
from uae_compliance.uae_compliance.utils.tax_account import get_item_wise_vat
from uae_compliance.uae_compliance.utils.vat_category import get_item_tax_template_category


def validate_vat_category_tax_consistency(doc) -> dict:
	"""A Zero Rated / Exempt / Out of Scope row must not carry VAT, and a row's category must agree
	with its Item Tax Template. Standard Rated at a net 0% can be valid outside e-invoicing."""
	vat = get_item_wise_vat(doc)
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

		if category not in NO_TAX_VAT_CATEGORIES:
			continue

		rate = vat[row.idx].rate if row.idx in vat else 0
		if rate:
			frappe.throw(
				_("Row #{0}: item {1} is marked {2} but a {3}% VAT rate was applied to it.").format(
					row.idx, frappe.bold(row.item_code), category, rate
				),
				title=_("VAT Category Mismatch"),
			)

	return vat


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
