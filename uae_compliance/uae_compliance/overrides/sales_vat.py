"""Check a sale against its intended treatment before posting, independently of the ASP."""

import frappe
from frappe import _
from frappe.utils import comma_and, flt

from uae_compliance.uae_compliance.constants import DEFAULT_VAT_CATEGORY, STANDARD_VAT_RATE
from uae_compliance.uae_compliance.overrides.transaction import is_opening_balance
from uae_compliance.uae_compliance.utils.margin import get_original_margin_ratios
from uae_compliance.uae_compliance.utils.print_data import get_output_vat_amount
from uae_compliance.uae_compliance.utils.tax_account import get_item_wise_vat, get_output_vat_account
from uae_compliance.uae_compliance.utils.vat_category import get_item_tax_template_category
from uae_compliance.uae_compliance.utils.vat_return.group import is_intra_group


def is_group_sale(doc) -> bool:
	"""Only ordinary sales to a different member use the current group's VAT treatment."""
	if (
		doc.get("is_return")
		or is_opening_balance(doc)
		or doc.get("uae_is_reverse_charge")
		or doc.get("uae_is_margin_scheme")
		or doc.get("uae_is_deemed_supply")
		or doc.get("uae_tourist_refund")
		or not is_intra_group(doc.company, "Customer", doc.get("customer"))
	):
		return False

	internal, member = frappe.db.get_value(
		"Customer", doc.customer, ["is_internal_customer", "represents_company"]
	)
	return bool(internal and member != doc.company)


def get_sales_vat_issues(
	doc, *, electronic=False, intra_group=None, defaults=None
) -> list[tuple[int | None, str]]:
	"""Return (item index, issue) pairs. None links to Taxes and Charges on the invoice.

	The Desk preview has the totals but not the server's item-wise allocations. At submission,
	check the recalculated ERPNext amounts as well, including non-electronic sales.
	"""
	items = doc.get("items") or []
	company = doc.get("company")
	if not company or not items:
		return []

	issues = _credit_issues(doc, items)
	if doc.get("uae_is_reverse_charge") or doc.get("uae_is_margin_scheme"):
		# The scheme validators already check the tax to be charged on these supplies.
		return issues

	if not electronic and is_opening_balance(doc):
		return issues

	if intra_group is None:
		intra_group = is_group_sale(doc)
	if intra_group:
		return _group_issues(doc, items, defaults)

	# A cleared Item Tax Template can leave a stale read-only category on an edited line.
	for row in items:
		if row.get("uae_vat_category") in ("Exempt", "Out of Scope") and not get_item_tax_template_category(
			row.get("item_tax_template")
		):
			issues.append((row.get("idx"), _("Select the Item Tax Template confirming this VAT Category.")))

	account = get_output_vat_account(company)
	seller = frappe.get_cached_doc("Company", company)
	registered = seller.uae_trn or seller.uae_tax_group
	if not account:
		if registered:
			issues.append((None, _("Configure the company's Output VAT Account in UAE Compliance Settings.")))
		return issues

	taxes = [tax for tax in doc.get("taxes") or [] if tax.get("account_head") == account]
	name = doc.get("taxes_and_charges")
	template = frappe.get_cached_value("Sales Taxes and Charges Template", name, "taxes") if name else []
	rate = _output_rate(template, account)
	if (
		not registered
		and not rate
		and not any(flt(tax.get("rate")) or flt(tax.get("tax_amount")) for tax in taxes)
	):
		# An unregistered seller does not become liable for 5% because the tax table is empty.
		return issues

	standard = [row for row in items if row.get("uae_vat_category") == DEFAULT_VAT_CATEGORY]
	applied_rate = _output_rate(taxes, account)
	if standard and rate is not None and (rate != STANDARD_VAT_RATE or applied_rate not in (None, rate)):
		issues.append(
			(
				None,
				_(
					"The Sales Taxes and Charges Template and the Output VAT row must agree. "
					"Use {0}% for standard rated items or correct the Item Tax Template."
				).format(STANDARD_VAT_RATE),
			)
		)

	issues.extend(_check_amounts(doc, standard, taxes, account))
	return issues


def has_zero_output(template, account):
	return any(tax.tax_type == account and not tax.tax_rate and tax.not_applicable for tax in template.taxes)


def _group_issues(doc, items, defaults):
	"""Check the actual template, including manually chosen templates that also override charges."""
	account = get_output_vat_account(doc.company)
	if not account:
		return [
			(None, _("Set the Output VAT Account for {0} in UAE Compliance Settings.").format(doc.company))
		]

	conflicts = []
	manual = []
	for row in items:
		if row.get("item_tax_template"):
			template = frappe.get_cached_doc("Item Tax Template", row.item_tax_template)
			if (
				template.uae_vat_category == "Out of Scope"
				and template.company == doc.company
				and not template.disabled
				and has_zero_output(template, account)
			):
				continue
		if defaults is not None and not defaults[row.idx - 1]:
			manual.append(row.idx)
		else:
			conflicts.append(row.idx)

	issues = []
	for numbers, action in (
		(
			conflicts,
			_("Choose Apply Out of Scope where available or select an Out of Scope Item Tax Template."),
		),
		(
			manual,
			_(
				"Check the Item and Item Group tax rules. Select an enabled Out of Scope Item Tax Template "
				"for {0} with Output VAT at 0%, Not Applicable checked and any other charges preserved."
			).format(doc.company),
		),
	):
		if numbers:
			message = (
				_("Row {0} needs Out of Scope because both companies belong to the same VAT group.")
				if len(numbers) == 1
				else _("Rows {0} need Out of Scope because both companies belong to the same VAT group.")
			)
			issues.append((numbers[0], message.format(comma_and(numbers, add_quotes=False)) + " " + action))

	preview = isinstance(doc, dict)
	precision = 2 if preview else doc.precision("net_total")
	if any(
		flt(tax.get("tax_amount_after_discount_amount"), precision) or flt(tax.get("tax_amount"), precision)
		for tax in doc.get("taxes") or []
		if tax.get("account_head") == account
	) or (
		not preview
		and any(
			line.rate or flt(line.amount, doc.precision("base_net_total"))
			for line in get_item_wise_vat(doc).values()
		)
	):
		issues.append(
			(
				None,
				_(
					"Output VAT must be zero within the VAT group. Check Taxes and Charges, including Actual amounts."
				),
			)
		)
	return issues


def _check_amounts(doc, standard, taxes, account):
	issues = []
	preview = isinstance(doc, dict)
	precision = 2 if preview else doc.precision("net_total")
	allocated = {} if preview else get_item_wise_vat(doc)
	expected = [flt(row.get("net_amount")) * STANDARD_VAT_RATE / 100 for row in standard]
	charged = sum(flt(tax.get("tax_amount_after_discount_amount", tax.get("tax_amount"))) for tax in taxes)
	total = flt(sum(expected), precision)
	row_total = flt(sum(flt(amount, precision) for amount in expected), precision)
	# ERPNext can round per row or on the total. Inclusive prices may also use an
	# unrounded net amount before extracting the tax.
	tolerance = 10**-precision if any(t.get("included_in_print_rate") for t in taxes) else 0
	if (not taxes and standard) or min(
		abs(flt(charged - amount, precision)) for amount in (total, row_total)
	) > tolerance:
		issues.append(
			(
				None,
				_(
					"Expected Output VAT at {0}% on standard rated items: {1}. Applied: {2}. "
					"Reapply the Sales Taxes and Charges Template or correct the Item Tax Template."
				).format(STANDARD_VAT_RATE, total, flt(charged, precision)),
			)
		)

	if not taxes or (issues and len(taxes) == 1 and taxes[0].get("charge_type") == "Actual"):
		return issues

	# ERPNext 16 stores cumulative base amounts, then posts any difference from
	# row-wise rounding to the last allocation of the tax row. Actual never qualifies.
	residue = 0
	last_idx = max(allocated, default=None)
	if (
		not preview
		and len(taxes) == 1
		and taxes[0].charge_type == "On Net Total"
		and frappe.flags.round_row_wise_tax
		and flt(charged, precision) == row_total
	):
		conversion = flt(doc.conversion_rate) or 1
		residue = flt(taxes[0].base_tax_amount_after_discount_amount) - flt(
			total * conversion, doc.precision("base_net_total")
		)

	for row, amount in zip(standard, expected, strict=True):
		idx = row.get("idx")
		if preview:
			# In the browser the item tax map takes precedence over the invoice rate.
			item_rate = frappe.parse_json(row.get("item_tax_rate") or "{}").get(account)
			if len(taxes) == 1 and taxes[0].get("charge_type") == "On Net Total":
				effective_rate = taxes[0].get("rate") if item_rate is None else item_rate
				if flt(effective_rate) != STANDARD_VAT_RATE:
					issues.append((idx, _rate_issue()))
			continue
		detail = allocated.get(idx)
		if not detail or (detail.rate is not None and detail.rate != STANDARD_VAT_RATE):
			issues.append((idx, _rate_issue()))
		elif _wrong_allocation(detail, amount, doc, precision, residue if idx == last_idx else 0):
			issues.append(
				(
					idx,
					_(
						"Output VAT does not match {0}% of this item's net amount. "
						"Check its Item Tax Template and the VAT distribution."
					).format(STANDARD_VAT_RATE),
				)
			)

	return issues


def _rate_issue():
	return _("Apply {0}% Output VAT or select an Item Tax Template with the correct VAT Category.").format(
		STANDARD_VAT_RATE
	)


def _output_rate(taxes, account):
	"""An automatic 0% placeholder lets an Item Tax Template supply the actual rate."""
	rates = [
		flt(tax.get("rate"))
		for tax in taxes or []
		if tax.get("account_head") == account
		and tax.get("charge_type") == "On Net Total"
		and not (not flt(tax.get("rate")) and tax.get("set_by_item_tax_template"))
	]
	return sum(rates) if rates else None


def _wrong_allocation(detail, amount, doc, precision, residue):
	# Item-wise allocations are in company currency. ERPNext converts either the
	# original tax or the rounded tax and can put the rounding residue on one row.
	conversion = flt(doc.get("conversion_rate")) or 1
	base_precision = doc.precision("base_net_total")
	unit = 10**-base_precision
	difference = min(
		abs(detail.amount - residue - vat * conversion) for vat in (amount, flt(amount, precision))
	)
	return flt(difference, base_precision) > unit + flt(10**-precision * conversion, base_precision)


def _credit_issues(doc, items):
	"""An ordinary return reverses only the credited rows. A tax correction can change treatment."""
	if (
		not doc.get("is_return")
		or not doc.get("return_against")
		or doc.get("uae_credit_note_reason_code") in ("DL8.61.1.B", "DL8.61.1.E", "VD")
	):
		return []

	original = frappe.get_cached_doc("Sales Invoice", doc.get("return_against"))
	if any(
		bool(doc.get(flag)) != bool(original.get(flag))
		for flag in ("uae_is_margin_scheme", "uae_is_reverse_charge")
	):
		return [(None, _("Use the same VAT scheme as the original invoice for a return."))]

	categories = {row.name: row.uae_vat_category for row in original.items}
	# ERPNext also allows a return entered by item code rather than mapped from a row.
	# The app already enforces one VAT treatment per item code on a single invoice.
	by_code = {row.item_code: row.uae_vat_category for row in original.items if row.item_code}
	issues = []
	for row in items:
		category = categories.get(row.get("sales_invoice_item")) or by_code.get(row.get("item_code"))
		if category and row.get("uae_vat_category") != category:
			issues.append(
				(
					row.get("idx"),
					_(
						"Select an Item Tax Template matching the original invoice's VAT Category ({0})."
					).format(_(category)),
				)
			)

	if doc.get("uae_is_margin_scheme"):
		issues.extend(_margin_credit_issues(doc, items, original))

	return issues


def _margin_credit_issues(doc, items, original):
	# Keep the native row link on a manually entered return so the GL check,
	# XML, printed amounts and VAT return all use the same original margin.
	by_code = {}
	for source in original.items:
		by_code.setdefault(source.item_code, []).append(source.name)
	for row in items:
		matches = by_code.get(row.get("item_code"), [])
		if not row.get("sales_invoice_item") and len(matches) == 1:
			row.sales_invoice_item = matches[0]
		if row.get("sales_invoice_item") not in matches:
			return [
				(
					row.get("idx"),
					_("Create the return from the original invoice to identify the correct margin item."),
				)
			]

	if isinstance(doc, dict):
		return []

	ratios = get_original_margin_ratios(items)
	expected = sum(flt(row.net_amount) * ratios.get(row.name, 0) for row in items) * STANDARD_VAT_RATE / 100
	actual = flt(get_output_vat_amount(doc))
	if abs(flt(actual - expected, doc.precision("net_total"))) > 0.01:
		return [(None, _("Correct the VAT on the credited share of the original profit margin."))]
	return []
