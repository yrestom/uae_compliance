from collections import defaultdict

import frappe
from frappe.utils import flt

from uae_compliance.uae_compliance.utils.margin import share_in_cents


def get_output_vat_account(company: str | None) -> str | None:
	"""The company's configured Output VAT account (UAE Compliance Settings, one row per company)."""
	return _get_vat_row_value(company, "output_vat_account")


def get_input_vat_account(company: str | None) -> str | None:
	"""The company's configured Input VAT account (also the offset for self-accounted reverse charge)."""
	return _get_vat_row_value(company, "input_vat_account")


def get_excise_tax_account(company: str | None) -> str | None:
	"""The company's configured Excise Tax account (UAE Compliance Settings)."""
	return _get_vat_row_value(company, "excise_tax_account")


def _get_vat_row_value(company: str | None, fieldname: str) -> str | None:
	# Explicitly configured, not guessed from account type: ERPNext's generic account types are
	# shared with unrelated charges (freight, discount, ...).
	if not company:
		return None

	settings = frappe.get_cached_doc("UAE Compliance Settings")
	for row in settings.vat_accounts:
		if row.company == company:
			return row.get(fieldname)

	return None


def is_output_vat_account(account_head: str | None, company: str | None) -> bool:
	return bool(account_head) and account_head == get_output_vat_account(company)


def is_input_vat_account(account_head: str | None, company: str | None) -> bool:
	return bool(account_head) and account_head == get_input_vat_account(company)


def get_item_wise_vat(doc) -> dict:
	"""Effective VAT by invoice item index, including explicit zero rates. Amounts are in
	company currency. Keep each rate tied to its tax row until overrides have been checked."""
	account = (
		get_input_vat_account(doc.company)
		if doc.doctype == "Purchase Invoice"
		else get_output_vat_account(doc.company)
	)
	if not account:
		return {}

	vat = {}
	for item, tax, rate, amount in get_item_tax_details(doc, (account,)):
		line = vat.setdefault(
			item.idx,
			frappe._dict(
				rate=None, included_rate=0.0, amount=0.0, actual_amount=0.0, overrides_zero_rate=False
			),
		)
		line.amount += flt(amount)
		# Actual allocates a fixed amount without specifying a percentage.
		if tax.charge_type == "Actual":
			line.actual_amount += flt(amount)
			continue

		line.rate = flt(line.rate) + flt(rate)
		if tax.get("included_in_print_rate"):
			line.included_rate += flt(rate)
		# ERPNext inserts a zero placeholder when the item template supplies the tax row.
		if (
			tax.charge_type == "On Net Total"
			and not tax.get("uae_compliance_from_item_tax_template")
			and not flt(tax.rate)
			and flt(rate)
		):
			line.overrides_zero_rate = True

	return vat


def get_item_tax_details(doc, accounts):
	"""Yield each tax allocation to the selected accounts before summing rates and amounts."""
	if not doc.meta.has_field("item_wise_tax_details"):
		yield from legacy_item_tax_details(
			doc.items, [tax for tax in doc.taxes if tax.account_head in accounts]
		)
		return

	# During validation ERPNext has calculated the taxes but has yet to assign child row names.
	if doc.get("update_item_wise_tax_details"):
		for detail in doc.get("_item_wise_tax_details") or []:
			if detail.tax.account_head in accounts:
				yield detail.item, detail.tax, detail.rate, detail.amount
		return

	items = {item.name: item for item in doc.items}
	taxes = {tax.name: tax for tax in doc.taxes if tax.account_head in accounts}
	for detail in doc.item_wise_tax_details:
		if detail.tax_row in taxes and detail.item_row in items:
			yield items[detail.item_row], taxes[detail.tax_row], detail.rate, detail.amount


def legacy_item_tax_details(items, taxes):
	"""ERPNext 15 combines repeated item codes on a tax row. Split their VAT by net value."""
	by_code = defaultdict(list)
	for item in items:
		by_code[item.item_code or item.item_name].append(item)

	for tax in taxes:
		# ERPNext 15 can store unrounded FX amounts by item code. Allocate the posted
		# tax once in whole cents for the invoice, print data and VAT registers.
		allocations = []
		for code, (rate, amount) in frappe.parse_json(tax.item_wise_tax_detail or "{}").items():
			rows = by_code.get(code, [])
			net = sum(flt(item.base_net_amount) for item in rows)
			for item in rows:
				share = flt(item.base_net_amount) / net if net else 0
				allocations.append((item, rate, flt(amount) * share))

		total = flt(tax.base_tax_amount_after_discount_amount)
		weights = [abs(amount) for _, _, amount in allocations]
		if any(amount * total < 0 for _, _, amount in allocations):
			amounts = [flt(amount, 2) for _, _, amount in allocations]
		else:
			amounts = share_in_cents(total, weights)
		for (item, rate, _), amount in zip(allocations, amounts, strict=True):
			yield item, tax, rate, amount


def is_einvoicing_company(company: str | None) -> bool:
	"""Whether the company issues e-invoices: enabled in UAE Compliance Settings."""
	if not company:
		return False

	einvoice = frappe.get_cached_doc("UAE Compliance Settings")
	return any(row.company == company and row.enabled for row in einvoice.companies)
