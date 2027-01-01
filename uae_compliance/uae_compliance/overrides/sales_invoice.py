import frappe
from erpnext.controllers.queries import get_tax_template
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate

from uae_compliance.uae_compliance.constants import TAX_INVOICE_ISSUE_DAYS
from uae_compliance.uae_compliance.constants.einvoice import STATUS_INVALID
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError
from uae_compliance.uae_compliance.einvoice.scope import get_setting_if_required
from uae_compliance.uae_compliance.invoice_validation import invoice_issues, submission_issues
from uae_compliance.uae_compliance.overrides.sales_schemes import (
	validate_margin_scheme,
	validate_tourist_refund,
	warn_if_excise_missing,
)
from uae_compliance.uae_compliance.overrides.sales_vat import has_zero_output, is_group_sale
from uae_compliance.uae_compliance.overrides.transaction import (
	clear_uae_fields,
	set_item_vat_categories,
	set_vat_category_defaults,
)
from uae_compliance.uae_compliance.overrides.vat_checks import (
	validate_no_mixed_vat_category_per_item_code,
	validate_vat_category_tax_consistency,
)
from uae_compliance.uae_compliance.utils.company import is_uae_company
from uae_compliance.uae_compliance.utils.print_data import get_value_before_credit_note
from uae_compliance.uae_compliance.utils.rounding import warn_if_not_commercial_rounding
from uae_compliance.uae_compliance.utils.tax_account import (
	get_input_vat_account,
	get_output_vat_account,
	is_einvoicing_company,
	is_output_vat_account,
)
from uae_compliance.uae_compliance.utils.trn import validate_trn


def onload(doc, method=None):
	"""Keep the submission decision visible even after the company disables e-invoicing."""
	if not doc.docstatus:
		return

	has_history = (
		doc.uae_einvoice_applicable
		or doc.uae_einvoice_exclusion_reason
		or doc.uae_einvoice_uuid
		or doc.uae_einvoice_status
		or doc.uae_einvoice_log
	)
	doc.set_onload("uae_show_einvoice_fields", bool(has_history) or is_einvoicing_company(doc.company))
	if not doc.uae_einvoice_log:
		return

	summary = frappe.db.get_value(
		"UAE E-Invoice Log",
		{
			"name": doc.uae_einvoice_log,
			"direction": "Outbound",
			"reference_doctype": "Sales Invoice",
			"reference_name": doc.name,
		},
		["name", "processing_details", "action_required"],
		as_dict=True,
	)
	doc.set_onload("uae_einvoice_summary", summary)


def on_recurring(doc, method, reference_doc, auto_repeat_doc):
	"""Auto Repeat may reuse the reference's explicit choice. Duplicate still starts blank."""
	if not doc.get("uae_invoice_type") and is_uae_company(doc.company):
		doc.uae_invoice_type = reference_doc.get("uae_invoice_type")


def validate(doc, method=None):
	if not is_uae_company(doc.get("company")):
		clear_uae_fields(doc)
		return

	# Amend copies even no_copy fields. The new invoice gets its own e-invoice on submission.
	if doc.get("amended_from") and doc.is_new():
		doc.uae_einvoice_uuid = None
		doc.uae_einvoice_status = None
		doc.uae_einvoice_log = None
		doc.uae_einvoice_applicable = 0
		doc.uae_einvoice_exclusion_reason = None

	set_vat_category_defaults(doc)
	set_export_flag(doc)
	set_einvoice_exclusion(doc)
	setting = get_setting_if_required(doc)
	issues = invoice_issues(doc, setting) if setting else ""
	if doc.docstatus == 1:
		# validate runs after ERPNext calculates taxes and before GL or e-invoice creation.
		# VAT still applies to sales excluded from electronic submission.
		warnings, _vat = submission_issues(doc, setting, intra_group=is_group_sale(doc))
		issues += warnings
	if issues:
		title = _("Complete the E-Invoice Details") if setting else _("VAT Validation Failed")
		frappe.throw(issues, exc=EInvoiceError, title=title)

	vat = validate_vat_category_tax_consistency(doc)
	validate_no_mixed_vat_category_per_item_code(doc)
	set_simplified_tax_invoice_flag(doc)
	set_supply_date(doc)
	warn_late_tax_invoice(doc)
	validate_margin_scheme(doc)
	validate_reverse_charge_supply(doc, vat)
	validate_tourist_refund(doc)
	validate_billing_types(doc)
	warn_if_excise_missing(doc)


@frappe.whitelist(methods=["POST"])
def preview(invoice: str, details: int = 0) -> str | dict:
	"""Check the current draft without saving it, allocating a UUID or calling the provider.

	Older Desk clients expect only errors that block Save. Keep new Submit checks separate.
	"""
	doc = frappe.parse_json(invoice)
	if not is_uae_company(doc.company):
		return {"intra_group": False} if cint(details) else ""
	if not doc.customer or not doc.posting_date:
		return (
			{"intra_group": False, "einvoicing_enabled": is_einvoicing_company(doc.company)}
			if cint(details)
			else ""
		)

	doc.doctype = "Sales Invoice"
	rows = [frappe._dict(row) for row in doc.get("items") or []]
	for index, row in enumerate(rows, 1):
		row.idx = index
	doc["items"] = [row for row in rows if row.item_code or row.item_name]
	set_einvoice_exclusion(doc, preview=True)
	setting = get_setting_if_required(doc)
	set_item_vat_categories(doc)
	doc.uae_is_export = is_export_candidate(doc)
	errors = invoice_issues(doc, setting) if setting else ""
	if not cint(details):
		return errors

	doc["taxes"] = [frappe._dict(row) for row in doc.get("taxes") or []]
	intra_group = is_group_sale(doc)
	commercial = setting and doc.uae_invoice_type in ("Commercial Invoice", "Commercial Credit Note")
	defaults = None
	if intra_group or (commercial and not (doc.is_return and doc.return_against)):
		defaults = _out_of_scope_templates(doc, rows)
	warnings, tax_warning = submission_issues(doc, setting, intra_group=intra_group, defaults=defaults)
	result = {
		"intra_group": intra_group,
		"errors": errors,
		"warnings": warnings,
		"tax_warning": tax_warning,
		"applicable": bool(setting),
		"einvoicing_enabled": bool(setting) or is_einvoicing_company(doc.company),
		"allow_other_frequency": bool(setting and setting.provider == "Microvista"),
		"export": doc.uae_is_export,
		"categories": [row.uae_vat_category for row in rows],
	}
	if defaults is not None:
		result["out_of_scope_templates"] = defaults
	return result


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def commercial_template_query(doctype, txt, searchfield, start, page_len, filters):
	"""Restrict ERPNext's row-specific choices to the two commercial VAT categories."""
	company = filters.get("company")
	if not company:
		return []

	criteria = {"company": company, "disabled": 0, "uae_vat_category": ["in", ["Exempt", "Out of Scope"]]}
	if filters.get("item_code"):
		# ERPNext's custom query ignores extra Link filters. Intersect with its results
		# to retain Item and Item Group rules for the date, tax category and rate.
		criteria["name"] = ["in", _item_template_names(filters, txt)]
	elif txt:
		criteria["name"] = ["like", f"%{txt}%"]

	return frappe.get_list(
		"Item Tax Template",
		filters=criteria,
		as_list=True,
		order_by="name asc",
		start=start,
		page_length=page_len,
	)


def _item_template_names(filters, txt=""):
	return [row[0] for row in get_tax_template("Item Tax Template", txt, "name", 0, 0, filters)]


def _out_of_scope_templates(doc, rows):
	"""Suggest safe defaults to Desk only. Never change VAT on Save, import or type change."""
	output = get_output_vat_account(doc.company)
	candidates = []
	if output:
		for name in frappe.get_list(
			"Item Tax Template",
			filters={"company": doc.company, "disabled": 0, "uae_vat_category": "Out of Scope"},
			pluck="name",
			order_by="name asc",
		):
			# Avoid applying unrelated rates or overriding charges from a custom template.
			template = frappe.get_cached_doc("Item Tax Template", name)
			if len(template.taxes) == 1 and has_zero_output(template, output):
				candidates.append(name)

	defaults = [None] * len(rows)
	if not candidates:
		return defaults

	vat_accounts = {output, get_input_vat_account(doc.company)}
	for index, row in enumerate(rows):
		if not (row.item_code or row.item_name) or row.uae_vat_category in ("Exempt", "Out of Scope"):
			continue
		if row.item_tax_template:
			# Replacing the template discards every rate it overrides, including freight and excise.
			source = frappe.get_cached_doc("Item Tax Template", row.item_tax_template)
			if any(tax.tax_type not in vat_accounts for tax in source.taxes):
				continue
		if not row.item_code:
			defaults[index] = candidates[0]
			continue
		allowed = _item_template_names(
			{
				"company": doc.company,
				"item_code": row.item_code,
				"item_group": row.item_group or frappe.get_cached_value("Item", row.item_code, "item_group"),
				"valid_from": doc.posting_date,
				"tax_category": doc.tax_category,
				"base_net_rate": row.base_net_rate,
			}
		)
		defaults[index] = next((name for name in candidates if name in allowed), None)

	return defaults


def get_dashboard_data(data):
	"""Show the invoice's E-Invoice Logs under Connections. The log points back through a Dynamic Link."""
	data["non_standard_fieldnames"] = {
		**data.get("non_standard_fieldnames", {}),
		"UAE E-Invoice Log": "reference_name",
	}
	data["dynamic_links"] = {
		**data.get("dynamic_links", {}),
		"reference_name": ["Sales Invoice", "reference_doctype"],
	}
	data["transactions"].append({"label": _("E-Invoice"), "items": ["UAE E-Invoice Log"]})
	return data


def set_einvoice_exclusion(doc, *, preview=False) -> None:
	"""An invoice whose rows all carry the same E-Invoice Exclusion on their Items is left out of
	e-invoicing. A reason copied from the Items follows the rows when they change; a reason chosen on
	the invoice is kept."""
	reason = doc.get("uae_einvoice_exclusion")
	if reason and doc.get("uae_einvoice_exclusion_from_items"):
		# Another reason than the saved one, copied from the Items, was chosen by the user.
		before = (
			frappe.db.get_value("Sales Invoice", doc.name, ["uae_einvoice_exclusion"], as_dict=True)
			if preview
			else doc.get_doc_before_save()
		)
		if before and before.get("uae_einvoice_exclusion") != reason:
			doc.uae_einvoice_exclusion_from_items = 0

	if reason and not doc.get("uae_einvoice_exclusion_from_items"):
		return

	reasons = {
		frappe.get_cached_value("Item", row.item_code, "uae_einvoice_exclusion") if row.item_code else None
		for row in doc.get("items")
	}
	reason = reasons.pop() if len(reasons) == 1 else None
	doc.uae_einvoice_exclusion = reason or ""
	doc.uae_einvoice_exclusion_from_items = 1 if reason else 0


# Only an invoice that is not logged, or whose retry rebuilds the document (Invalid), can still take the
# frequency: one waiting to be sent, sent, rejected (its number is not reused) or failed (which the
# provider may hold) cannot.
EDITABLE_STATUSES = (None, "", STATUS_INVALID)


def before_update_after_submit(doc, method=None):
	if is_uae_company(doc.get("company")):
		validate_billing_frequency_after_submit(doc)


def validate_billing_frequency_after_submit(doc) -> None:
	"""The frequency can be filled in on a submitted summary invoice that lacks it, so that it can be
	sent, but never changed once it has a value or the invoice has been sent."""
	if doc.docstatus != 1:
		return

	before = doc.get_doc_before_save()
	if not before or before.get("uae_billing_frequency") == doc.get("uae_billing_frequency"):
		return

	if doc.get("uae_billing_frequency") == "Others" and not (doc.get("uae_invoice_note") or "").strip():
		frappe.throw(_("Frequency of Billing set to Others requires an Invoice Note on the draft."))

	if before.get("uae_billing_frequency") or doc.get("uae_einvoice_status") not in EDITABLE_STATUSES:
		frappe.throw(
			_(
				"The Frequency of Billing can only be filled in while it is blank and the e-invoice has not been sent or is waiting to be sent."
			),
			title=_("Frequency of Billing"),
		)


def validate_billing_types(doc) -> None:
	"""The summary invoice, continuous supply and disclosed agent billing transaction types of the
	e-invoice. A summary invoice needs the period it covers (rule ibr-138-ae), a disclosed agent bills
	for a principal with another TRN than its own (rules ibr-137-ae and ibr-176-ae)."""
	start, end = doc.get("uae_invoice_period_start"), doc.get("uae_invoice_period_end")
	if doc.get("uae_is_summary_invoice"):
		if not (start and end and doc.get("uae_billing_frequency")):
			frappe.throw(
				_("A summary invoice needs the Invoice Period Start and End and the Frequency of Billing."),
				title=_("Summary Invoice"),
			)

		if all(row.get("uae_vat_category") in ("Exempt", "Out of Scope") for row in doc.items):
			frappe.throw(
				_("A summary invoice cannot have only exempt or out of scope rows (rule ibr-157-ae)."),
				title=_("Summary Invoice"),
			)

	has_period = start or end or doc.get("uae_billing_frequency")
	if has_period and not (doc.get("uae_is_summary_invoice") or doc.get("uae_is_continuous_supply")):
		frappe.throw(
			_("The invoice period belongs to a summary invoice or a continuous supply: tick one of them."),
			title=_("Invoice Period"),
		)

	if bool(start) != bool(end):
		frappe.throw(_("Enter both the start and the end of the invoice period."), title=_("Invoice Period"))

	if start and end and getdate(start) > getdate(end):
		frappe.throw(_("The invoice period cannot end before it starts."), title=_("Invoice Period"))

	if doc.get("uae_is_agent_billing"):
		principal = validate_trn(doc.get("uae_principal_trn"), label="Principal TRN")
		if not principal:
			frappe.throw(_("Enter the Principal TRN."), title=_("Disclosed Agent Billing"))

		doc.uae_principal_trn = principal
		if principal == frappe.db.get_value("Company", doc.company, "uae_trn"):
			frappe.throw(
				_("The principal cannot be the company itself: it bills as the agent of another person."),
				title=_("Disclosed Agent Billing"),
			)
	elif doc.get("uae_principal_trn"):
		frappe.throw(
			_("The Principal TRN belongs to disclosed agent billing: tick it."), title=_("Principal")
		)


def validate_reverse_charge_supply(doc, vat) -> None:
	"""A supply the recipient accounts for the VAT on (CD 127/2024 and CD 153/2025 Art 2): the supplier
	charges and reports no VAT, must hold the recipient's declarations, and may not use it for a zero
	rated supply, which the decisions exclude. Every row is then a standard rated supply."""
	if not doc.get("uae_is_reverse_charge"):
		return

	if not doc.get("uae_reverse_charge_type"):
		frappe.throw(_("Choose the Reverse Charge Type."), title=_("Reverse Charge"))

	if not doc.get("uae_rc_declaration"):
		frappe.throw(
			_(
				"Tick Recipient Declarations Held: before the supply the supplier must hold the recipient's written declarations of intended use and of registration."
			),
			title=_("Reverse Charge"),
		)

	if not frappe.db.get_value("Customer", doc.customer, "uae_trn"):
		frappe.throw(
			_("The customer needs a TRN: a reverse charge supply is only made to a registered recipient."),
			title=_("Reverse Charge"),
		)

	if doc.get("uae_is_export") or doc.get("uae_is_margin_scheme") or doc.get("uae_tourist_refund"):
		frappe.throw(
			_(
				"A reverse charge supply cannot be an export, a margin scheme supply or have a tourist refund."
			),
			title=_("Reverse Charge"),
		)

	if any(row.get("uae_vat_category") != "Standard Rated" for row in doc.get("items") or []):
		frappe.throw(
			_(
				"Every row of a reverse charge supply must be Standard Rated: it does not apply to zero rated, exempt or out of scope supplies."
			),
			title=_("Reverse Charge"),
		)

	# Both the rates and the amounts: an Actual charge on the Output VAT account has a tax amount but no
	# item-wise rate.
	charged_amount = sum(
		abs(flt(tax.get("tax_amount")))
		for tax in doc.get("taxes") or []
		if is_output_vat_account(tax.get("account_head"), doc.get("company"))
	)
	if any(line.rate for line in vat.values()) or charged_amount:
		frappe.throw(
			_("A reverse charge supply carries no VAT: remove the Output VAT from the taxes."),
			title=_("Reverse Charge"),
		)


def before_submit(doc, method=None):
	if not is_uae_company(doc.get("company")):
		return

	validate_customer_address(doc)
	validate_exemption_reasons(doc)
	if is_einvoicing_company(doc.company):
		warn_if_not_commercial_rounding()
	validate_emirate(doc)
	validate_credit_note_reason(doc)
	store_value_before_credit_note(doc)


def store_value_before_credit_note(doc) -> None:
	"""Fix the value a credit note starts from at the moment it is submitted, so that it follows the
	order of issue and not the order the drafts were created in."""
	if doc.get("is_return") and doc.get("return_against"):
		doc.uae_credit_note_original_value = get_value_before_credit_note(doc)


def validate_credit_note_reason(doc) -> None:
	"""A tax credit note must state a brief reason (ER Art 60(1))."""
	if doc.get("is_return") and not (doc.get("uae_credit_note_reason") or "").strip():
		frappe.throw(
			_("Reason for Credit Note is required: a tax credit note must state why it was issued."),
			title=_("Reason Missing"),
		)


def validate_customer_address(doc) -> None:
	"""A registered buyer's address is part of a tax invoice (ER Art 59(1)(c), Art 60(1)(c)), and of
	the e-invoice. An unregistered buyer's is not, so a counter sale to a walk-in needs none. It is
	chosen on the invoice: the customer's primary address is not assumed."""
	if doc.get("customer_address") or not is_customer_address_required(doc):
		return

	frappe.throw(
		_("Select the Customer Address: it is required for a customer with a TRN or an e-invoice."),
		title=_("Customer Address Missing"),
	)


def is_customer_address_required(doc) -> bool:
	if frappe.db.get_value("Customer", doc.get("customer"), "uae_trn"):
		return True

	return bool(get_setting_if_required(doc))


def validate_exemption_reasons(doc) -> None:
	"""An exempt line goes out with its reason (IBT-186, rule ibr-167-ae); the network rejects it without."""
	rows = [str(row.idx) for row in doc.items if is_exempt_without_reason(row)]
	if rows:
		frappe.throw(
			_("Set the VAT Exemption Reason on the exempt items in row {0}.").format(", ".join(rows)),
			title=_("VAT Exemption Reason Missing"),
		)


def is_exempt_without_reason(row) -> bool:
	return row.get("uae_vat_category") == "Exempt" and not row.get("uae_exemption_reason_code")


def validate_emirate(doc) -> None:
	"""Standard rated supplies are reported per emirate in VAT 201 box 1 (1a-1g)."""
	has_standard_rated = any(row.get("uae_vat_category") == "Standard Rated" for row in doc.items)
	if has_standard_rated and not doc.get("uae_emirate"):
		frappe.throw(
			_(
				"VAT Emirate is required: standard rated supplies are reported per emirate. Set the"
				" Emirate on the company address or select it on this invoice."
			),
			title=_("VAT Emirate Missing"),
		)


def set_export_flag(doc) -> None:
	"""Shipping address is the better signal of where goods go than the customer (billing)
	address, so it is checked first."""
	previous_value = bool(doc.get("uae_is_export"))
	doc.uae_is_export = is_export_candidate(doc)

	if previous_value != doc.uae_is_export:
		frappe.msgprint(
			_("Export set to {0}, based on the Shipping/Customer Address's country.").format(
				_("Yes") if doc.uae_is_export else _("No")
			),
			indicator="blue",
			alert=True,
		)


def is_export_candidate(doc) -> bool:
	address = doc.get("shipping_address_name") or doc.get("customer_address")
	if not address:
		return False

	address_country = frappe.db.get_value("Address", address, "country")
	company_country = frappe.get_cached_value("Company", doc.company, "country")
	if not address_country or not company_country:
		return False

	return address_country != company_country


def set_simplified_tax_invoice_flag(doc) -> None:
	"""Drives the print format's choice between the full and simplified layout. Simplified tax
	invoices are optional, so this is conservative: only unregistered recipients, up to the
	threshold, and never for e-invoicing companies (ER Art 59(5), 59(16))."""
	previous_value = bool(doc.get("uae_is_simplified_tax_invoice"))
	doc.uae_is_simplified_tax_invoice = is_simplified_tax_invoice_candidate(doc)

	if previous_value != doc.uae_is_simplified_tax_invoice:
		frappe.msgprint(
			_("Simplified Tax Invoice set to {0}, based on the total and the Customer TRN.").format(
				_("Yes") if doc.uae_is_simplified_tax_invoice else _("No")
			),
			indicator="blue",
			alert=True,
		)


def is_simplified_tax_invoice_candidate(doc) -> bool:
	company = doc.get("company")
	if is_einvoicing_company(company):
		return False

	# A simplified tax invoice is not allowed for a supply under the reverse charge (ER Art 59(2)).
	if doc.get("uae_is_reverse_charge"):
		return False

	settings = frappe.get_cached_doc("UAE Compliance Settings")
	threshold = flt(settings.simplified_tax_invoice_threshold)
	if not threshold:
		return False

	# The threshold is in AED, so it is only comparable when the company's base currency is AED.
	if frappe.get_cached_value("Company", company, "default_currency") != settings.settings_currency:
		return False

	# "Consideration" in the Executive Regulation includes the tax. Absolute value: a return has a
	# negative total and must not slip through regardless of size.
	if abs(flt(doc.get("base_grand_total"))) > threshold:
		return False

	customer = doc.get("customer")
	if not customer:
		return False

	return not frappe.db.get_value("Customer", customer, "uae_trn")


def set_supply_date(doc) -> None:
	"""A date the user entered stays. One this method filled in, flagged by uae_supply_date_is_default,
	follows its source and is replaced when the posting date, Update Stock or the Delivery Notes change.
	A date that differs from the saved one was entered by the user, even if it equals the default."""
	if doc.get("is_return"):
		doc.uae_supply_date = None
		doc.uae_supply_date_is_default = 0
		return

	current = _as_date(doc.get("uae_supply_date"))
	saved = doc.get_doc_before_save() if callable(getattr(doc, "get_doc_before_save", None)) else None
	edited = bool(saved) and current != _as_date(saved.get("uae_supply_date"))
	if current and (edited or not doc.get("uae_supply_date_is_default")):
		doc.uae_supply_date_is_default = 0
		return

	doc.uae_supply_date = get_default_supply_date(doc)
	doc.uae_supply_date_is_default = 1 if doc.uae_supply_date else 0


def _as_date(value):
	return getdate(value) if value else None


def get_default_supply_date(doc):
	"""The goods left with this invoice when it updates stock, so the supply is on its posting date.
	When it bills Delivery Notes the supply is the earliest of their dates."""
	if doc.get("update_stock"):
		return doc.get("posting_date")

	delivery_notes = {row.delivery_note for row in doc.get("items") or [] if row.get("delivery_note")}
	if delivery_notes:
		dates = frappe.get_all(
			"Delivery Note", filters={"name": ("in", list(delivery_notes))}, pluck="posting_date"
		)
		return min(dates) if dates else None

	return None


def warn_late_tax_invoice(doc) -> None:
	"""A tax invoice must be issued within 14 days of the supply (Decree-Law Art 67)."""
	supply_date = doc.get("uae_supply_date")
	if not supply_date or doc.get("is_return") or not doc.get("posting_date"):
		return

	if date_diff(doc.posting_date, supply_date) > TAX_INVOICE_ISSUE_DAYS:
		frappe.msgprint(
			_("This tax invoice is dated more than {0} days after the supply date.").format(
				TAX_INVOICE_ISSUE_DAYS
			),
			indicator="orange",
			alert=True,
		)
