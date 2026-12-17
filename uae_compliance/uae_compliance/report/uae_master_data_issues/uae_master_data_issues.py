"""Customers and addresses saved before the e-invoice rules, which now refuse them on the next save.
Nothing is changed: this lists what the data team has to correct."""

import frappe
from frappe import _

from uae_compliance.uae_compliance.overrides.party import customer_issues
from uae_compliance.uae_compliance.utils.company import UAE

# Spellings of the country that are not the country (rule: the invoice looks like an export).
COUNTRY_ALIASES = ("UAE", "U.A.E", "U.A.E.", "Emirates", "United Arab Emirate")


def execute(filters=None):
	return get_columns(), get_data()


def get_columns() -> list[dict]:
	return [
		{
			"label": _("Document Type"),
			"fieldname": "document_type",
			"fieldtype": "Link",
			"options": "DocType",
			"width": 130,
		},
		{
			"label": _("Document"),
			"fieldname": "document",
			"fieldtype": "Dynamic Link",
			"options": "document_type",
			"width": 220,
		},
		{"label": _("Issue"), "fieldname": "issue", "fieldtype": "Data", "width": 420},
	]


def get_data() -> list[dict]:
	return [*get_customer_issues(), *get_address_issues()]


def get_customer_issues() -> list[dict]:
	customers = frappe.get_list(
		"Customer",
		fields=[
			"name",
			"customer_type",
			"customer_primary_address",
			"uae_buyer_category",
			"uae_compliance_uae_vat_registered",
			"uae_compliance_peppol_registered",
			"uae_compliance_einvoicing_status",
			"uae_compliance_non_applicability_reason",
			"uae_compliance_mandatory_from",
			"uae_trn",
			"uae_tin",
			"uae_legal_registration_id",
			"uae_legal_registration_type",
			"uae_licence_authority",
			"uae_passport_country",
		],
		order_by="name",
		limit_page_length=0,
	)
	addresses = {row.customer_primary_address for row in customers if row.customer_primary_address}
	countries = (
		dict(
			frappe.get_all(
				"Address", filters={"name": ["in", list(addresses)]}, fields=["name", "country"], as_list=True
			)
		)
		if addresses
		else {}
	)
	return [
		{"document_type": "Customer", "document": customer.name, "issue": reason}
		for customer in customers
		for _, reason in customer_issues(customer, primary_countries=countries)
	]


def get_address_issues() -> list[dict]:
	wrong_countries = get_wrong_country_names()
	return [
		*_rows(
			"Address",
			{"country": UAE, "uae_emirate": ["is", "not set"]},
			_("The address is in the UAE but the Emirate is not set."),
		),
		*(
			_rows(
				"Address",
				{"country": ["in", wrong_countries]},
				_("The country is not written as {0}.").format(UAE),
			)
			if wrong_countries
			else []
		),
	]


def get_wrong_country_names() -> list[str]:
	"""Country records that stand for the UAE under another name."""
	by_code = frappe.get_all("Country", filters={"code": "ae", "name": ["!=", UAE]}, pluck="name")
	by_alias = frappe.get_all("Country", filters={"name": ["in", COUNTRY_ALIASES]}, pluck="name")
	return sorted({*by_code, *by_alias} - {UAE})


def _rows(doctype: str, filters: dict, issue: str) -> list[dict]:
	return [
		{"document_type": doctype, "document": name, "issue": issue}
		for name in frappe.get_list(
			doctype, filters=filters, pluck="name", order_by="name", limit_page_length=0
		)
	]
