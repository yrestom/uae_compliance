"""Read only the fields used by the dashboard, with native list and report permissions."""

from collections import Counter, defaultdict
from html import unescape
from math import fsum

import frappe
from frappe import _
from frappe.desk import query_report
from frappe.utils import get_datetime

from uae_compliance.uae_compliance.einvoice.asp_client import (
	AWAITING_BOTH,
	AWAITING_BUYER,
	AWAITING_FTA,
	REPORT_RECEIVED,
)
from uae_compliance.uae_compliance.utils.vat_return.group import (
	get_return_companies,
	get_return_owner,
	missing_output_accounts,
)

from .uae_dashboard_dates import DAY

LOG = "UAE E-Invoice Log"
SALE = "Sales Invoice"
REVIEW = "UAE Inbound Invoice"
ACTION = "UAE E-Invoices Needing Action"
REGISTER = "UAE VAT Sales Register"
WAITING = {
	AWAITING_BUYER: "Buyer Provider",
	AWAITING_FTA: "FTA",
	AWAITING_BOTH: "Both",
	REPORT_RECEIVED: "FTA",
	"Awaiting Confirmation": "Other",
}
AGE_LIMITS = (1, 6, 12, 24)
EXCEPTIONS = (("Outbound", "Rejected"), ("Outbound", "Failed"), ("Inbound", "Invalid"))


def report_rows(name, filters):
	result = query_report.run(name, filters=filters, ignore_prepared_report=True, are_default_filters=False)
	rows = result["result"]
	# The register can split an invoice over several boxes, including a negative refund.
	return rows[:-1] if result["add_total_row"] else rows


def filing_companies(groups, currencies, available):
	"""Only link a group register if its entire filing scope is available on the dashboard."""
	owners = sorted({get_return_owner(name) if group else name for name, group in groups.items()})
	error = None
	for owner in owners:
		if owner in groups and not groups[owner]:
			continue
		members = get_return_companies(owner)
		if any(member not in available for member in members):
			return [], _("The full tax group is unavailable on this dashboard.")
		if any(member not in groups for member in members):
			error = _("Output VAT is reported for the whole tax group. Open the representative's register.")
		elif any(currencies[member] != currencies[owner] for member in members):
			error = _("The tax group has different base currencies.")
	return owners, error


def output_vat(owners, currencies, span):
	if missing_output_accounts(currencies, span):
		return None
	amounts = defaultdict(list)
	for owner in owners:
		rows = report_rows(REGISTER, {"company": owner, "from_date": str(span[0]), "to_date": str(span[1])})
		amounts[currencies[owner]].extend(row["vat_amount"] for row in rows)
	return [{"currency": currency, "amount": fsum(values)} for currency, values in amounts.items()]


def sales(currencies, span, key="sales"):
	filters = {
		"company": ["in", list(currencies)],
		"posting_date": ["between", list(span)],
		"docstatus": 1,
		"uae_einvoice_applicable": 1,
	}
	if key != "sales":
		filters["is_return"] = int(key != "before")
	rows = frappe.get_list(
		SALE,
		filters=filters,
		fields=["name", "company", "posting_date", "base_grand_total", "is_return", "status"],
		order_by="posting_date desc, name desc",
	)
	for row in rows:
		row.update(
			doctype=SALE,
			reference=row.name,
			date=row.posting_date,
			currency=currencies[row.company],
			direction="Outbound",
			amount=row.base_grand_total,
		)
	return rows


def logs(companies, key, span=None, names=None):
	field = "cleared_on" if key == "month_cleared" else "creation"
	filters = [["company", "in", list(companies)]]
	if span:
		filters.extend([[field, ">=", get_datetime(span[0])], [field, "<", get_datetime(span[1] + DAY)]])
	if names is not None:
		filters.append(["name", "in", names])
	if key in ("outbound", "cleared", "year", "month_cleared", "progress"):
		filters.append(["direction", "=", "Outbound"])
	if key in ("inbound", "month_inbound", "unmatched"):
		filters.append(["direction", "=", "Inbound"])
	if key in ("month_cleared", "cleared"):
		filters.append(["status", "=", "Cleared"])
	if key == "progress":
		filters.append(["status", "in", ["Pending", "Generated", "Submitted", "Delivered"]])
	if key == "unmatched":
		filters.extend([["link_name", "is", "not set"], ["recon_action", "!=", "Ignore"]])
	rows = frappe.get_list(
		LOG,
		filters=filters,
		fields=[
			"name",
			"company",
			"direction",
			"status",
			"processing_details",
			"action_required",
			"reference_doctype",
			"reference_name",
			"document_number",
			"document_type",
			"provider_reference",
			"provider",
			"environment",
			"currency",
			"total_amount",
			"last_attempt_on",
			field,
		],
		order_by=f"{field} desc, name desc",
	)
	if key == "exceptions":
		rows = exceptions(rows)
	for row in rows:
		row.doctype = LOG
		row.timeout = (
			row.provider == "Microvista"
			and row.status == "Rejected"
			and row.processing_details == "Buyer Provider Confirmation Timed Out"
		)
		row.date = row[field]
		row.amount = row.total_amount if row.currency else None
		row.reference = row.reference_name or row.document_number or row.provider_reference or row.name
		if row.direction == "Inbound":
			row.is_return = int(row.document_type in ("Credit Note", _("Credit Note")))
	return rows


def exceptions(rows):
	return [row for row in rows if (row.direction, row.status) in EXCEPTIONS]


def apply_invoice_facts(rows):
	"""Classify outbound logs and check their amounts in one Sales Invoice batch."""
	outbound = [
		row
		for row in rows
		if row.direction == "Outbound" and row.reference_doctype == SALE and row.reference_name
	]
	if not outbound:
		return {}
	names = {row.reference_name for row in outbound}
	invoices = {
		row.name: row
		for row in frappe.get_list(
			SALE,
			filters={"name": ["in", list(names)]},
			fields=["name", "docstatus", "is_return", "company", "currency", "grand_total"],
		)
	}
	for row in outbound:
		invoice = invoices.get(row.reference_name)
		if not invoice:
			continue
		row.is_return = invoice.is_return
		# The log can default to the site currency or store zero when the build failed.
		if row.currency != invoice.currency or (
			row.status == "Invalid" and row.amount == 0 and invoice.grand_total
		):
			row.amount = None
	return invoices


def actions(companies):
	# Use the already filtered report rows, even when the report has no company filter.
	rows = [row for row in report_rows(ACTION, {}) if row["company"] in companies]
	if not rows:
		return []
	by_name = {r.name: r for r in logs(companies, "action", names=[row["log"] for row in rows])}
	result = []
	for row in rows:
		log = by_name[row["log"]]
		log.detail = unescape(row.get("detail") or "")
		log.date = row["posting_date"]
		result.append(log)
	return result


def timeouts(rows):
	return [row for row in rows if row.timeout]


def inbound_details(invoice):
	# Microvista substitutes the gross total only when Amount Due was omitted.
	missing = (invoice.missing_totals or "").split(", ")
	return {
		"amount": None if "Amount Due" in missing else invoice.amount_due,
		"document_type": invoice.document_type,
		"is_return": int(invoice.document_type == "Credit Note"),
	}


def unmatched(companies):
	rows = logs(companies, "unmatched")
	if not rows:
		return rows

	# Recovery can correct the type and payable without changing the historical log.
	by_log = {row.name: row for row in rows}
	for invoice in frappe.get_list(
		REVIEW,
		filters={"einvoice_log": ["in", list(by_log)]},
		fields=["einvoice_log", "document_type", "amount_due", "missing_totals"],
	):
		by_log[invoice.einvoice_log].update(inbound_details(invoice))
	return rows


def reviews(companies):
	rows = frappe.get_list(
		REVIEW,
		filters={"company": ["in", list(companies)], "status": "Needs Review"},
		fields=[
			"name",
			"company",
			"status",
			"invoice_number",
			"invoice_date",
			"review_reason",
			"einvoice_log",
			"environment",
			"currency",
			"amount_due",
			"document_type",
			"missing_totals",
		],
		order_by="creation desc, name desc",
	)
	for row in rows:
		row.update(
			doctype=REVIEW,
			date=row.invoice_date,
			reference=row.invoice_number or row.name,
			direction="Inbound",
			detail=row.review_reason,
			**inbound_details(row),
		)
	return rows


def waiting(progress, now, invoices=None):
	candidates = [
		row
		for row in progress
		if row.status in ("Submitted", "Delivered")
		and row.processing_details in WAITING
		and row.reference_doctype == SALE
	]
	if invoices is None:
		invoices = apply_invoice_facts(candidates)
	result = []
	for row in candidates:
		invoice = invoices.get(row.reference_name)
		if not invoice or invoice.docstatus != 1 or invoice.company != row.company:
			continue
		row.party = WAITING[row.processing_details]
		row.hours = (
			(now - get_datetime(row.last_attempt_on)).total_seconds() / 3600 if row.last_attempt_on else None
		)
		result.append(row)
	return sorted(result, key=lambda row: row.hours if row.hours is not None else -1, reverse=True)


def over(rows, hours):
	return [row for row in rows if row.hours is not None and row.hours > hours]


def amounts(rows):
	groups = defaultdict(list)
	missing = 0
	missing_credits = 0
	for row in rows:
		if not row.currency or row.amount is None or row.is_return is None:
			missing += 1
			missing_credits += int(bool(row.is_return))
		else:
			groups[row.direction, row.currency, row.is_return].append(row.amount)
	return {
		"amounts": [
			{"direction": direction, "currency": currency, "is_return": credit, "amount": fsum(values)}
			for (direction, currency, credit), values in sorted(groups.items())
		],
		"missing": missing,
		"missing_credits": missing_credits,
	}


def page_of(rows, page, page_size, reason):
	for row in rows:
		row.reason = row.processing_details or (row.detail if row.doctype == REVIEW else None) or row.status
	reasons = Counter(row.reason for row in rows)
	if reason:
		rows = [row for row in rows if row.reason == reason]
	start = (page - 1) * page_size
	page_rows = rows[start : start + page_size]
	page_reasons = dict.fromkeys(row.reason for row in page_rows)
	return {
		"page": page,
		"page_size": page_size,
		"total": len(rows),
		"rows": page_rows,
		"reasons": [{"reason": label, "count": reasons[label]} for label in page_reasons],
		**amounts(rows),
	}
