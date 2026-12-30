"""The outbound logs counted by the E-Invoices Needing Action card."""

import frappe
from frappe import _
from frappe.desk.reportview import build_match_conditions
from frappe.query_builder import DocType
from frappe.query_builder.functions import IfNull
from frappe.utils import escape_html
from pypika.terms import Bracket, LiteralValue

from uae_compliance.uae_compliance.constants.einvoice import (
	DIRECTION_OUTBOUND,
	STATUS_FAILED,
	STATUS_INVALID,
	STATUS_REJECTED,
)


def execute(filters=None):
	log = DocType("UAE E-Invoice Log")
	invoice = DocType("Sales Invoice")
	legacy_issue = (IfNull(log.action_required, "") == "") & log.status.isin(
		(STATUS_INVALID, STATUS_FAILED, STATUS_REJECTED)
	)
	query = (
		frappe.qb.from_(log)
		.inner_join(invoice)
		.on((log.reference_doctype == "Sales Invoice") & (log.reference_name == invoice.name))
		.select(
			log.name.as_("log"),
			log.company,
			invoice.name.as_("invoice"),
			invoice.posting_date,
			log.status,
			log.processing_details,
			log.action_required,
			log.errors,
			log.status_detail,
		)
		.where(log.direction == DIRECTION_OUTBOUND)
		.where(invoice.docstatus == 1)
		.where((log.action_required == "Yes") | legacy_issue)
		.orderby(invoice.posting_date, order=frappe.qb.desc)
		.orderby(log.name, order=frappe.qb.desc)
	)
	if conditions := build_match_conditions("UAE E-Invoice Log"):
		query = query.where(Bracket(LiteralValue(conditions)))

	rows = query.run(as_dict=True)
	for row in rows:
		# The card sums this column after Frappe filters the report's Link columns.
		row.action_count = 1
		errors, status_detail = row.pop("errors"), row.pop("status_detail")
		detail = errors or status_detail
		row.detail = escape_html(detail.splitlines()[0]) if detail else ""
		if not row.action_required:
			reason = _("No assessment. Included by status.")
			row.detail = f"{reason} {row.detail}".strip()

	return get_columns(), rows


def get_columns():
	return [
		{
			"label": _("Invoice"),
			"fieldname": "invoice",
			"fieldtype": "Link",
			"options": "Sales Invoice",
			"width": 160,
		},
		{
			"label": _("E-Invoice Log"),
			"fieldname": "log",
			"fieldtype": "Link",
			"options": "UAE E-Invoice Log",
			"width": 150,
		},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 150,
		},
		{"label": _("Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 100},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Select", "width": 150},
		{
			"label": _("Processing Details"),
			"fieldname": "processing_details",
			"fieldtype": "Select",
			"width": 210,
		},
		{"label": _("Action Required"), "fieldname": "action_required", "fieldtype": "Select", "width": 130},
		{"label": _("Detail"), "fieldname": "detail", "fieldtype": "Data", "width": 275},
		{"label": _("Count"), "fieldname": "action_count", "fieldtype": "Int", "hidden": 1},
	]
