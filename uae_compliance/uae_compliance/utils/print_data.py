import frappe
from frappe.utils import flt, get_datetime, get_time, getdate
from lxml import etree

from uae_compliance.uae_compliance.einvoice.buyer import buyer_trn
from uae_compliance.uae_compliance.utils.margin import (
	get_margin_weights,
	get_original_margin_ratios,
	share_in_cents,
)
from uae_compliance.uae_compliance.utils.tax_account import (
	get_item_wise_vat,
	get_output_vat_account,
	is_output_vat_account,
)


def get_print_buyer_trn(doc) -> str | None:
	"""Reprints use the issued invoice or credit note even if the buyer has since deregistered."""
	if doc.get("uae_einvoice_log") and doc.get("docstatus"):
		from uae_compliance.uae_compliance.einvoice.pint_ae_builder import NAMESPACES

		xml = frappe.db.get_value(
			"UAE E-Invoice Log",
			{"name": doc.uae_einvoice_log, "reference_doctype": "Sales Invoice", "reference_name": doc.name},
			"xml",
		)
		if xml:
			return etree.fromstring(xml.encode()).findtext(
				"cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID",
				namespaces=NAMESPACES,
			)

	if not doc.get("customer"):
		return None

	customer = frappe.db.get_value(
		"Customer",
		doc.customer,
		["customer_type", "uae_compliance_uae_vat_registered", "uae_trn"],
		as_dict=True,
	)
	return buyer_trn(customer) if customer else None


def get_output_vat_amount(doc, base: bool = False) -> float | None:
	"""Sum of only the tax rows posted to the company's configured Output VAT account (not every
	charge: freight, discount, ... are not VAT). Document currency, or company currency (AED) if
	`base`. None, not 0, when no Output VAT account is configured, so print formats can warn
	instead of printing a misleading zero."""
	company = doc.get("company")
	if not get_output_vat_account(company):
		return None

	field = "base_tax_amount_after_discount_amount" if base else "tax_amount_after_discount_amount"
	return sum(
		flt(tax.get(field))
		for tax in doc.get("taxes") or []
		if is_output_vat_account(tax.get("account_head"), company)
	)


def get_tax_invoice_data(doc) -> dict:
	"""Invoice lines in document and company currency, using ERPNext's allocated base amounts."""
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	foreign = doc.currency != company_currency
	total_vat = get_output_vat_amount(doc)
	total_base_vat = get_output_vat_amount(doc, base=True)
	margin = doc.get("uae_is_margin_scheme")
	if margin:
		ratios = get_original_margin_ratios(doc.items) if doc.is_return else {}
		weights = get_margin_weights(doc.items, doc, ratios)
		margin_vat = share_in_cents(flt(total_vat), weights)
		base_margin_vat = share_in_cents(flt(total_base_vat), weights)
	else:
		item_vat = get_item_wise_vat(doc)

	lines = []
	for index, item in enumerate(doc.items):
		net = flt(item.net_amount)
		if margin:
			rate = None
			vat, base_vat = margin_vat[index], base_margin_vat[index]
		else:
			detail = item_vat.get(item.idx)
			rate = detail.rate if detail else None
			base_vat = flt(detail.amount, 2) if detail else 0.0
			vat = base_vat
			if foreign:
				vat = flt(net * rate / 100 if rate is not None else base_vat / doc.conversion_rate, 2)
		lines.append(
			{
				"item": item,
				"vat_rate": rate,
				"vat_amount": vat,
				"base_vat_amount": base_vat,
				"total": net + vat,
				"base_total": flt(flt(item.get("base_net_amount")) + base_vat, 2),
			}
		)

	return {
		"company_currency": company_currency,
		"is_aed_company": company_currency == "AED",
		"is_foreign_currency": foreign,
		"lines": lines,
		"vat": total_vat,
		"base_vat": total_base_vat,
	}


def get_value_before_credit_note(doc, issued_before=None) -> float:
	"""The invoice value (excluding VAT, in company currency) a credit note starts from: the original
	invoice value less the credit notes already submitted against it. `issued_before` restricts that
	to credit notes issued earlier, as returned by get_issue_order(); only the one-off
	backfill of credit notes from before the value was stored uses it."""
	original = doc.get("return_against")
	if not original:
		return 0.0

	filters = {
		"return_against": original,
		"docstatus": 1,
		"name": ["!=", doc.get("name")],
	}
	earlier = frappe.db.get_all(
		"Sales Invoice",
		filters=filters,
		fields=["base_net_total as total", "posting_date", "posting_time", "creation", "name"],
	)
	if issued_before:
		earlier = [row for row in earlier if get_issue_order(row) < issued_before]
	earlier_total = sum(flt(row.total) for row in earlier)

	return flt(frappe.db.get_value("Sales Invoice", original, "base_net_total")) + earlier_total


def get_issue_order(row) -> tuple:
	"""Sort key for the order credit notes were issued in. Posting times come back from the database
	as timedeltas and from documents as strings, so they are normalized before being compared."""
	return (getdate(row.posting_date), get_time(row.posting_time or "00:00:00"), get_datetime(row.creation))


def get_credit_note_values(doc, *, tax_on_difference: float | None = None) -> dict:
	"""Figures a tax credit note must show (ER Art 60(1)), in company currency (AED): the original
	value, the corrected value, the difference and the tax on the difference. Several credit notes
	against one invoice each start from the value left after the earlier ones.

	The starting value is stored on the credit note when it is submitted, so reprinting it never
	changes with the order other credit notes were drafted in. A draft shows a live preview of the
	value left after the credit notes submitted so far."""
	if not doc.get("return_against"):
		return {}

	if doc.get("docstatus") == 1:
		before = flt(doc.get("uae_credit_note_original_value"))
	else:
		before = get_value_before_credit_note(doc)

	difference = flt(doc.get("base_net_total"))

	return {
		"original_value": before,
		"difference": difference,
		"corrected_value": before + difference,
		"tax_on_difference": (
			tax_on_difference if tax_on_difference is not None else get_output_vat_amount(doc, base=True)
		),
	}
