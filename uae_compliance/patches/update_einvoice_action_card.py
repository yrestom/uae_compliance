"""Move only the original standard card to the report, preserving site edits."""

import json

import frappe

CARD = "E-Invoices Needing Action"
LOG = "UAE E-Invoice Log"


def execute():
	card = frappe.db.get_value("Number Card", CARD, "*", as_dict=True)
	if not card or not is_original_card(card):
		return

	frappe.db.set_value(
		"Number Card",
		CARD,
		{
			"type": "Report",
			"document_type": None,
			"function": "Sum",
			"report_name": "UAE E-Invoices Needing Action",
			"report_field": "action_count",
			"report_function": "Sum",
			"filters_json": "{}",
			"dynamic_filters_json": "{}",
			"show_percentage_stats": 0,
		},
		update_modified=False,
	)


def is_original_card(card):
	original = {
		"docstatus": 0,
		"is_standard": 1,
		"module": "UAE Compliance",
		"label": CARD,
		"is_public": 1,
		"type": "Document Type",
		"document_type": LOG,
		"function": "Count",
		"color": "#E24C4C",
		"show_percentage_stats": 1,
		"stats_time_interval": "Daily",
	}
	if any(card.get(field) != value for field, value in original.items()):
		return False

	if any(
		card.get(field)
		for field in (
			"background_color",
			"show_full_number",
			"currency",
			"parent_document_type",
			"aggregate_function_based_on",
			"report_name",
			"report_field",
			"report_function",
			"method",
			"filters_config",
		)
	):
		return False

	try:
		dynamic_filters = json.loads(card.dynamic_filters_json)
		filters = json.loads(card.filters_json)
	except (TypeError, ValueError):
		return False

	return dynamic_filters == [] and filters == [
		[LOG, "direction", "=", "Outbound", False],
		[LOG, "status", "in", ["Invalid", "Failed", "Rejected"], False],
	]
