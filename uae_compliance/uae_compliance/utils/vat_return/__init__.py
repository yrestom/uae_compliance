from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from uae_compliance.uae_compliance.constants import DEFAULT_VAT_CATEGORY
from uae_compliance.uae_compliance.constants.vat_return import (
	REPORTABLE_VAT_CATEGORIES,
	REVERSE_CHARGE_SUPPLY_CATEGORY,
)
from uae_compliance.uae_compliance.utils.margin import (
	get_margin_weights,
	get_original_margin_ratios,
	share_in_cents,
)
from uae_compliance.uae_compliance.utils.tax_account import (
	get_input_vat_account,
	get_output_vat_account,
	legacy_item_tax_details,
)
from uae_compliance.uae_compliance.utils.vat_return.cash_payments import get_invoices_paid_in_cash_over_limit

_PARENT_FIELDS = {
	"Sales Invoice": (
		"customer",
		"uae_emirate",
		"uae_is_export",
		"uae_tourist_refund",
		"conversion_rate",
		"uae_is_margin_scheme",
		"uae_is_reverse_charge",
	),
	"Purchase Invoice": (
		"supplier",
		"is_paid",
		"mode_of_payment",
		"uae_cash_payment_intended",
		"return_against",
		"posting_date",
		"base_grand_total",
		"uae_is_reverse_charge",
		"uae_is_gcc_supplier",
		"uae_is_import_of_goods",
		"uae_is_postponed_import_vat",
	),
}

_CHILD_FIELDS = {
	"Sales Invoice": ("uae_margin_purchase_price", "sales_invoice_item"),
	"Purchase Invoice": ("uae_input_tax_not_recoverable", "uae_input_tax_attribution"),
}


def get_invoice_headers(doctype: str, company: str, from_date, to_date, *, limit=0) -> list:
	"""Use the same submitted invoices for account requirements and VAT calculations."""
	# get_all bypasses per-document permissions to be able to sum every invoice in the period, so
	# the one thing gated on the caller's own access, the Company, is checked explicitly.
	frappe.has_permission("Company", "read", doc=company, throw=True)

	return frappe.get_all(
		doctype,
		filters={
			"company": company,
			"posting_date": ["between", [from_date, to_date]],
			"docstatus": 1,
		},
		fields=["name", "is_return", *_PARENT_FIELDS[doctype]],
		limit_page_length=limit,
	)


def get_invoice_rows(doctype: str, company: str, from_date, to_date) -> list:
	"""One dict per submitted Sales/Purchase Invoice Item row in [from_date, to_date] for `company`,
	with its parent's classification flags, its resolved VAT category and its share of the VAT
	posted to the company's Output and Input VAT accounts. Every section function filters and sums
	these rows. Rows are in company currency (AED), and credit notes and returns carry negative
	values, so they net into the box they belong to (the VAT 201 form asks for reductions due to
	credit notes to be included in the amount and VAT columns).

	Out of Scope rows are left out: they are not reported on the return."""
	invoices = get_invoice_headers(doctype, company, from_date, to_date)
	if not invoices:
		return []

	invoices_by_name = {invoice.name: invoice for invoice in invoices}

	item_fields = [
		"name",
		"parent",
		"item_code",
		"uae_vat_category",
		"item_tax_template",
		"base_net_amount",
		*_CHILD_FIELDS.get(doctype, ()),
	]
	legacy_flags = [
		fieldname
		for fieldname in ("is_zero_rated", "is_exempt")
		if frappe.db.has_column(f"{doctype} Item", fieldname)
	]
	items = frappe.get_all(
		f"{doctype} Item",
		filters={"parent": ["in", list(invoices_by_name)]},
		fields=[*item_fields, *legacy_flags],
		order_by="idx asc",  # Resolve equal margin remainders in the same order as the invoice.
	)
	if not items:
		return []

	# Input VAT on a large payment in cash is not recoverable (ER Art 54(3)); empty while the Minister's
	# amount is not configured.
	cash_paid = (
		get_invoices_paid_in_cash_over_limit(invoices_by_name, company)
		if doctype == "Purchase Invoice"
		else set()
	)

	resolver = CategoryResolver()
	for item in items:
		# A supply the recipient accounts for the VAT on is not reported by the supplier (CD 127/2024 and
		# CD 153/2025, Art 2(1)(a)) and has no box of its own on the VAT 201. It is still a taxable supply
		# for the input VAT recovery ratio, and the audit file lists it with the tax code RC.
		if doctype == "Sales Invoice" and invoices_by_name[item.parent].get("uae_is_reverse_charge"):
			item.category = REVERSE_CHARGE_SUPPLY_CATEGORY
		else:
			item.category = resolver.resolve(item)

	_validate_unambiguous_item_codes(items)

	output = get_output_vat_account(company)
	input_account = get_input_vat_account(company)
	vat = _get_item_vat_amounts(doctype, invoices_by_name, items, output, input_account)

	rows = []
	for item in items:
		# A sale under the reverse charge stays in the rows (the recovery ratio and the audit file need it);
		# no box section picks it up, as each selects its own categories.
		if item.category not in REPORTABLE_VAT_CATEGORIES and item.category != REVERSE_CHARGE_SUPPLY_CATEGORY:
			continue

		invoice = invoices_by_name[item.parent]
		row = frappe._dict(item)
		row.invoice = item.parent
		row.is_return = bool(invoice.is_return)
		row.output_vat_amount = vat.get((item.parent, item.name, output), 0)
		row.input_vat_amount = vat.get((item.parent, item.name, input_account), 0)
		for field in _PARENT_FIELDS[doctype]:
			row[field] = invoice.get(field)

		if item.parent in cash_paid:
			row.uae_input_tax_not_recoverable = 1

		# Profit margin scheme: the VAT is part of the price, and the return reports the full sales
		# value in box 1 and the full purchase price in box 9. A return keeps the sign of its row.
		row.reported_amount = flt(item.base_net_amount)
		row.margin_purchase_price = 0.0
		if doctype == "Sales Invoice" and invoice.uae_is_margin_scheme:
			row.reported_amount += row.output_vat_amount
			sign = 1 if flt(item.base_net_amount) >= 0 else -1
			row.margin_purchase_price = (
				abs(flt(item.uae_margin_purchase_price)) * (flt(invoice.conversion_rate) or 1) * sign
			)

		rows.append(row)

	return rows


def _get_item_vat_amounts(doctype, invoices, items, output, input_account):
	"""Signed company-currency VAT per invoice item row and account, across the selected invoices."""
	amounts = defaultdict(float)
	accounts = [account for account in (output, input_account) if account]
	if not accounts:
		return amounts

	margin_invoices = {name for name, doc in invoices.items() if doc.get("uae_is_margin_scheme")}
	if margin_invoices and output:
		_set_margin_vat(amounts, invoices, margin_invoices, items, output)

	parents = list(invoices.keys() - margin_invoices)
	if not parents:
		return amounts

	tax_doctype = "Sales Taxes and Charges" if doctype == "Sales Invoice" else "Purchase Taxes and Charges"
	if not frappe.get_meta(doctype).has_field("item_wise_tax_details"):
		by_parent = defaultdict(list)
		for item in items:
			by_parent[item.parent].append(item)
		for tax in frappe.get_all(
			tax_doctype,
			filters={"parenttype": doctype, "parent": ["in", parents], "account_head": ["in", accounts]},
			fields=[
				"parent",
				"account_head",
				"item_wise_tax_detail",
				"base_tax_amount_after_discount_amount",
			],
		):
			for item, _, _, amount in legacy_item_tax_details(by_parent[tax.parent], [tax]):
				amounts[item.parent, item.name, tax.account_head] += amount
		return amounts

	from erpnext.accounts.report.item_wise_sales_register.item_wise_sales_register import (
		get_tax_details_query,
	)

	detail = frappe.qb.DocType("Item Wise Tax Detail")
	tax = frappe.qb.DocType(tax_doctype)
	query = (
		get_tax_details_query(doctype, tax_doctype)
		.where(detail.parent.isin(parents))
		.where(tax.account_head.isin(accounts))
	)
	if doctype == "Purchase Invoice":
		query = query.select(tax.add_deduct_tax)

	for row in query.run(as_dict=True):
		# ERPNext 16 signs Deduct against the supplier total. Report the corresponding
		# output liability as VAT due, keeping the opposite sign for returns.
		deduct = row.account_head == output and row.get("add_deduct_tax") == "Deduct"
		amounts[row.parent, row.item_row, row.account_head] += -row.amount if deduct else row.amount

	return amounts


def _set_margin_vat(amounts, invoices, margin_invoices, items, output):
	by_parent = defaultdict(list)
	for item in items:
		if item.parent in margin_invoices:
			by_parent[item.parent].append(item)

	ratios = get_original_margin_ratios(
		item for parent, rows in by_parent.items() if invoices[parent].is_return for item in rows
	)
	totals = defaultdict(float)
	for tax in frappe.get_all(
		"Sales Taxes and Charges",
		filters={
			"parenttype": "Sales Invoice",
			"parent": ["in", list(margin_invoices)],
			"account_head": output,
		},
		fields=["parent", "base_tax_amount_after_discount_amount"],
	):
		totals[tax.parent] += flt(tax.base_tax_amount_after_discount_amount)

	for parent, rows in by_parent.items():
		weights = get_margin_weights(rows, invoices[parent], ratios)
		for item, amount in zip(rows, share_in_cents(totals[parent], weights), strict=True):
			amounts[parent, item.name, output] = amount


class CategoryResolver:
	"""The VAT category of an item row. A row saved by this app carries its own. Rows from before
	the app was installed fall back, in order, to the category of the row's Item Tax Template, the
	ERPNext zero rated / exempt flags on the row, then Standard Rated."""

	def __init__(self):
		self._template: dict[str, str | None] = {}

	def resolve(self, row) -> str:
		if row.get("uae_vat_category"):
			return row.uae_vat_category

		template = row.get("item_tax_template")
		if template:
			if template not in self._template:
				self._template[template] = frappe.db.get_value(
					"Item Tax Template", template, "uae_vat_category"
				)
			if self._template[template]:
				return self._template[template]

		if row.get("is_zero_rated") and not row.get("is_exempt"):
			return "Zero Rated"
		if row.get("is_exempt") and not row.get("is_zero_rated"):
			return "Exempt"

		return DEFAULT_VAT_CATEGORY


def _validate_unambiguous_item_codes(items) -> None:
	"""Refuse to guess how to split the VAT of one item code that appears with different VAT
	treatment on the same invoice. Such invoices are rejected when saved, so this only catches data
	from before that check existed. A return that silently omits transactions is worse than one
	that fails loudly."""
	configs: dict[tuple[str, str], set] = {}
	for item in items:
		configs.setdefault((item.parent, item.item_code), set()).add((item.category, item.item_tax_template))

	for (parent, item_code), item_configs in configs.items():
		if len(item_configs) > 1:
			frappe.throw(
				_(
					"{0}: item {1} appears on more than one row with inconsistent VAT treatment (VAT"
					" Category and/or Item Tax Template differ). Its VAT cannot be split across rows for a"
					" VAT return. Give each combination its own Item Code before generating a return for"
					" this period."
				).format(parent, frappe.bold(item_code)),
				title=_("Ambiguous VAT Category"),
			)


def summarize_box(rows: list, vat_amount_field: str = "output_vat_amount") -> dict:
	"""Sum rows into the amount / VAT / adjustment shape of a VAT 201 box. Returns and credit notes
	are already negative and net into the amount and VAT. The adjustment column is reserved for
	adjustments that are not transactions (bad debt relief, apportionment) and starts at zero."""
	return {
		"amount": sum(flt(row.get("reported_amount", row.base_net_amount)) for row in rows),
		"vat_amount": sum(flt(row.get(vat_amount_field)) for row in rows),
		"adjustment": 0.0,
	}
