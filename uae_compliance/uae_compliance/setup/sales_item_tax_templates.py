import frappe

from uae_compliance.uae_compliance.constants import STANDARD_VAT_RATE, VAT_CATEGORIES
from uae_compliance.uae_compliance.utils.company import is_uae_company


def create_sales_item_tax_templates(doc=None, method=None) -> None:
	"""Fill missing sales options at install, upgrade and when VAT Accounts are configured."""
	settings = doc or frappe.get_doc("UAE Compliance Settings")
	for row in settings.vat_accounts:
		account = row.output_vat_account
		if not account or not is_uae_company(row.company):
			continue

		# Settings accepts any ledger. An account ERPNext disallows on Item Tax Template
		# must not break migration or prevent saving unrelated settings.
		if frappe.get_cached_value("Account", account, "account_type") not in (
			"Tax",
			"Chargeable",
			"Income Account",
			"Expense Account",
			"Expenses Included In Valuation",
		):
			continue

		existing = _output_rates(row.company, account)
		for category in VAT_CATEGORIES:
			rate = STANDARD_VAT_RATE if category == "Standard Rated" else 0
			# A rate of zero alone still receives part of an Actual charge.
			excluded = int(rate == 0)
			if (category, rate, excluded) in existing:
				continue

			frappe.get_doc(
				{
					"doctype": "Item Tax Template",
					"company": row.company,
					"title": _available_title(row.company, category),
					"uae_vat_category": category,
					"taxes": [{"tax_type": account, "tax_rate": rate, "not_applicable": excluded}],
				}
			).insert()


def _output_rates(company, account):
	template = frappe.qb.DocType("Item Tax Template")
	detail = frappe.qb.DocType("Item Tax Template Detail")
	return (
		frappe.qb.from_(template)
		.join(detail)
		.on(detail.parent == template.name)
		.select(template.uae_vat_category, detail.tax_rate, detail.not_applicable)
		.where((template.company == company) & (template.disabled == 0) & (detail.tax_type == account))
		.run()
	)


def _available_title(company, category):
	# ERPNext names the document from the title and company abbreviation. A local or
	# disabled template may already have that name, including after an account change.
	abbr = frappe.get_cached_value("Company", company, "abbr")
	title = f"UAE {category}"
	number = 1
	while frappe.db.exists("Item Tax Template", f"{title} - {abbr}"):
		number += 1
		title = f"UAE {category} {number}"
	return title
