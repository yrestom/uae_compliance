import json

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from uae_compliance.uae_compliance.constants.custom_fields import CUSTOM_FIELDS

# Move only app fields still anchored as shipped. Labels and unrelated site properties survive.
OLD_ANCHORS = {
	"uae_supply_date": "uae_tab",
	"uae_emirate": "uae_supply_date_is_default",
	"uae_cb_supply_1": "uae_emirate",
	"uae_einvoice_exclusion": "uae_cb_supply_1",
	"uae_einvoice_section": "uae_einvoice_exclusion_from_items",
	"uae_is_export": "uae_type_section",
	"uae_is_simplified_tax_invoice": "uae_is_export",
	"uae_is_margin_scheme": "uae_is_simplified_tax_invoice",
	"uae_free_zone_beneficiary_id": "uae_is_free_zone_supply",
	"uae_is_ecommerce_supply": "uae_free_zone_beneficiary_id",
	"uae_principal_trn": "uae_is_agent_billing",
	"uae_period_section": "uae_principal_trn",
	"uae_rc_section": "uae_billing_frequency",
	"uae_tourist_section": "uae_rc_declaration",
	"uae_credit_note_section": "uae_tourist_departure_date",
}


def execute():
	fields = CUSTOM_FIELDS["Sales Invoice"]
	create_custom_fields({"Sales Invoice": fields}, ignore_validate=True, update=False)
	definitions = {field["fieldname"]: field for field in fields}
	for name, old in OLD_ANCHORS.items():
		_update(name, {"insert_after": old}, definitions[name], "insert_after")

	_update("uae_type_section", {"hidden": 0}, definitions["uae_type_section"], "hidden")
	for name in ("uae_is_export", "uae_is_simplified_tax_invoice"):
		_update(name, {"depends_on": ["is", "not set"]}, definitions[name], "depends_on")
	_update(
		"uae_emirate",
		{"read_only": 1, "fetch_if_empty": 0},
		definitions["uae_emirate"],
		"read_only",
		"fetch_if_empty",
	)
	frequency = definitions["uae_billing_frequency"]
	_update(
		"uae_billing_frequency",
		{"options": frequency["options"].replace("\nOthers", "")},
		frequency,
		"options",
	)
	_release_old_positions(definitions)
	frappe.clear_cache(doctype="Sales Invoice")


def _release_old_positions(definitions):
	"""Customize Form saves the whole order, including untouched fields. Let insert_after
	position only the old app chains still in their shipped order on the UAE tab."""
	setter = frappe.db.get_value(
		"Property Setter",
		{"doc_type": "Sales Invoice", "property": "field_order", "doctype_or_field": "DocType"},
		["name", "value"],
		as_dict=True,
	)
	if not setter or not setter.value:
		return
	order = json.loads(setter.value)
	if "uae_tab" not in order:
		return

	release = set()
	previous = "uae_tab"
	for name in order[order.index("uae_tab") + 1 :]:
		if name in definitions:
			anchor = OLD_ANCHORS.get(name, definitions[name]["insert_after"])
			if anchor == previous and (name in OLD_ANCHORS or anchor in release):
				release.add(name)
		previous = name

	if release:
		frappe.db.set_value(
			"Property Setter",
			setter.name,
			"value",
			json.dumps([name for name in order if name not in release]),
			update_modified=False,
		)


def _update(name, filters, definition, *properties):
	frappe.db.set_value(
		"Custom Field",
		{"dt": "Sales Invoice", "fieldname": name, **filters},
		{prop: definition[prop] for prop in properties},
		update_modified=False,
	)
