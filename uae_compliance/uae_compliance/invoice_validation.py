"""Actionable e-invoice checks shared by draft warnings, Save and Submit."""

from html import escape

import frappe
from frappe import _
from frappe.utils import cint, comma_and, flt, get_url_to_form, get_url_to_list, getdate

from uae_compliance.uae_compliance.constants import SALES_REVERSE_CHARGE_TYPES
from uae_compliance.uae_compliance.constants.pint_ae import CREDIT_REASONS
from uae_compliance.uae_compliance.einvoice.buyer import buyer_issues, buyer_trn
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import (
	PintAEBuilder,
	get_item_gtin,
	invoice_type_for,
)
from uae_compliance.uae_compliance.einvoice.unit_codes import get_unit_code
from uae_compliance.uae_compliance.einvoice.validators import require_hsn_sac_code
from uae_compliance.uae_compliance.overrides.party import customer_issues
from uae_compliance.uae_compliance.overrides.sales_vat import get_sales_vat_issues
from uae_compliance.uae_compliance.utils.company import UAE


def _issue(field, reason, doctype=None, name=None, row=None):
	"""Open linked records separately. Keep navigation within an unsaved invoice local to the form."""
	row_label = _("Row {0}").format(cint(row)) if row else ""
	if doctype:
		url = get_url_to_form(doctype, name) + f"?scroll_to={field}" if name else get_url_to_list(doctype)
		label = " · ".join(filter(None, (row_label, _(doctype), name)))
		link = f'<a href="{escape(url)}" target="_blank" rel="noopener">{escape(label)}</a>'
	else:
		label = row_label or _("Sales Invoice")
		link = (
			f'<button type="button" class="btn btn-link p-0 uae-invoice-field" '
			f'data-field="{field}" data-row="{cint(row)}">{escape(label)}</button>'
		)
	reason = escape(reason).replace("\n", "<br>")
	return f"<li>{link} — {reason}</li>"


def _as_list(issues):
	return "<ul>" + "".join(issues) + "</ul>" if issues else ""


def _commercial_rows(rows):
	return bool(rows) and all(row.uae_vat_category in ("Exempt", "Out of Scope") for row in rows)


def _invoice_type_message(rows, selected, expected, is_return):
	action = _("Select {0} as the Invoice Type.").format(_(expected))
	if selected not in ("Tax Invoice", "Tax Credit Note", "Commercial Invoice", "Commercial Credit Note"):
		return action
	if is_return != (selected in ("Tax Credit Note", "Commercial Credit Note")):
		reason = _("Is Return is checked.") if is_return else _("Is Return is unchecked.")
		return f"{reason} {action}"

	details = [_("Invoice Type and VAT Category mismatch.")]
	if selected in ("Tax Invoice", "Tax Credit Note"):
		details.append(_("All items are Exempt or Out of Scope."))
		rule = _("At least one item must be Standard Rated or Zero Rated.")
	else:
		rule = _("All items must be Exempt or Out of Scope.")
		for category, label in (
			("Standard Rated", _("Standard Rated")),
			("Zero Rated", _("Zero Rated (0% VAT)")),
		):
			numbers = [row.idx or i for i, row in enumerate(rows, 1) if row.uae_vat_category == category]
			if numbers:
				message = _("Row {0} is {1}.") if len(numbers) == 1 else _("Rows {0} are {1}.")
				details.append(message.format(comma_and(numbers, add_quotes=False), label))

	review = _("If you intended to issue a {0}, review the Item Tax Template on each affected row.").format(
		_(selected)
	)
	change = _("If the VAT categories are correct, select {0}.").format(_(expected))
	return "\n".join((" ".join(details), f"{review} {rule}", change))


def submission_issues(doc, setting, *, intra_group, defaults=None) -> tuple[str, str]:
	"""Warn on drafts. Recheck the user's choice and ERPNext's final VAT before posting."""
	rows = doc.get("items") or []
	issues = []
	if setting:
		selected = doc.get("uae_invoice_type")
		commercial = intra_group or _commercial_rows(rows)
		is_return = bool(cint(doc.get("is_return")))
		expected = invoice_type_for(is_return=is_return, commercial=commercial)
		if not commercial and selected in ("Commercial Invoice", "Commercial Credit Note"):
			# A change of type must not silently drop previously selected flags.
			issues.extend(_commercial_flag_issues(doc))
		if intra_group and selected != expected:
			issues.append(
				_issue("uae_invoice_type", _("Select Commercial Invoice for a sale within the VAT group."))
			)
		elif not selected:
			issues.append(_issue("uae_invoice_type", _("Select the Invoice Type before submitting.")))
		elif rows and selected != expected:
			issues.append(
				_issue("uae_invoice_type", _invoice_type_message(rows, selected, expected, is_return))
			)
		if (
			rows
			and not (setting.provider == "Microvista" and commercial)
			and not frappe.get_cached_value("Company", doc.company, "uae_trn")
		):
			issues.append(
				_issue(
					"uae_trn", _("The seller has no VAT registration number (TRN)."), "Company", doc.company
				)
			)
		address = doc.get("customer_address")
		if (
			setting.provider == "Microvista"
			and address
			and len(frappe.db.get_value("Address", address, "city") or "") > 64
		):
			issues.append(
				_issue(
					"city",
					_(
						"For Microvista invoices, enter no more than 64 characters in City/Town on the Customer Address before submitting."
					),
					"Address",
					address,
				)
			)
		if doc.get("uae_billing_frequency") == "Others":
			note = (doc.get("uae_invoice_note") or "").strip()
			if setting.provider != "Microvista":
				issues.append(
					_issue(
						"uae_billing_frequency",
						_(
							"This integration supports Others only for Microvista. Select a different Frequency of Billing."
						),
					)
				)
			elif not note:
				issues.append(_issue("uae_invoice_note", _("Explain the billing frequency in Invoice Note.")))
			elif len(note) > 300:
				issues.append(
					_issue("uae_invoice_note", _("Shorten Invoice Note to 300 characters for Microvista."))
				)

	vat = (
		[
			_issue("item_tax_template" if idx else "taxes", reason, row=idx)
			for idx, reason in get_sales_vat_issues(
				doc, electronic=bool(setting), intra_group=intra_group, defaults=defaults
			)
		]
		if rows
		else []
	)
	return _as_list(issues + vat), _as_list(vat)


def invoice_issues(doc, setting) -> str:
	"""The invoice has already been checked for scope and had its VAT categories and export flag set."""
	rows = doc.get("items") or []
	commercial = _commercial_rows(rows)
	customer = frappe.get_doc("Customer", doc.customer)
	issues = []
	buyer = dict(customer_issues(customer))
	for field, reason in buyer_issues(
		customer,
		is_export=bool(doc.uae_is_export) if doc.get("shipping_address_name") else None,
		is_deemed=bool(doc.get("uae_is_deemed_supply")),
		is_commercial=commercial,
		is_credit_note=bool(cint(doc.get("is_return"))),
		is_microvista=setting.provider == "Microvista",
		posting_date=doc.posting_date,
	):
		buyer.setdefault(field, reason)
	if doc.get("uae_is_reverse_charge") and not buyer_trn(customer):
		buyer.setdefault(
			"uae_trn",
			_("Confirm UAE VAT Registered and enter the verified UAE TRN for the reverse charge recipient."),
		)
	for field, reason in buyer.items():
		issues.append(_issue(field, reason, "Customer", doc.customer))

	issues.extend(_address_issues(doc))
	issues.extend(_document_issues(doc, commercial))
	issues.extend(_supply_issues(doc, setting.provider))
	issues.extend(_line_issues(doc, rows))
	return _as_list(issues)


def _address_issues(doc):
	addresses = set()
	for field, label in (
		("customer_address", _("Customer Address")),
		("shipping_address_name", _("Shipping Address Name")),
		("company_address", _("Company Address Name")),
	):
		name = doc.get(field)
		if not name:
			yield _issue(field, _("Select the {0} for this e-invoice.").format(label))
			continue
		if name in addresses:
			continue
		addresses.add(name)
		address = frappe.db.get_value(
			"Address", name, ["country", "city", "address_line1", "state", "uae_emirate"], as_dict=True
		)
		if not address:
			yield _issue(field, _("Select an existing {0} for this e-invoice.").format(label))
			continue
		required = [
			("address_line1", _("Address Line 1")),
			("city", _("City/Town")),
			("country", _("Country")),
		]
		# VAT Emirate is fetched from the company address on save. A draft can still
		# show its old value after the user corrects that address in another tab.
		if name == doc.get("company_address") and any(
			row.uae_vat_category == "Standard Rated" for row in doc.get("items") or []
		):
			required.append(("uae_emirate", _("Emirate (VAT Emirate)")))
		elif address.country == UAE:
			required.append(("uae_emirate", _("Emirate")))
		if address.country and address.country != UAE:
			required.append(("state", _("State/Province")))
		for key, title in required:
			if not (address.get(key) or "").strip():
				yield _issue(key, _("Enter {0} for the {1}.").format(title, label), "Address", name)


def _commercial_flag_issues(doc):
	for field, label in (
		("uae_is_summary_invoice", _("Summary Invoice")),
		("uae_is_margin_scheme", _("Profit Margin Scheme")),
		("uae_is_deemed_supply", _("Deemed Supply")),
	):
		if doc.get(field):
			yield _issue(
				"uae_transaction_type",
				_(
					"Remove {0} from Transaction Type or review the Invoice Type and item VAT categories."
				).format(label),
			)


def _document_issues(doc, commercial):
	if commercial:
		yield from _commercial_flag_issues(doc)

	if doc.get("is_return"):
		reason = doc.get("uae_credit_note_reason_code")
		if reason not in CREDIT_REASONS:
			yield _issue(
				"uae_credit_note_reason_code", _("Select a Credit Note Reason Code for this return.")
			)
		if not (doc.get("uae_credit_note_reason") or "").strip():
			yield _issue(
				"uae_credit_note_reason", _("Enter the Reason for Credit Note to explain the return.")
			)
		if reason != "VD" and not (
			doc.get("return_against")
			and frappe.db.get_value("Sales Invoice", doc.return_against, "posting_date")
		):
			yield _issue(
				None,
				_(
					"Open the original invoice and choose Create → Return / Credit Note to include its reference and issue date. Only volume discounts may omit them."
				),
				"Sales Invoice",
			)
	elif not doc.get("uae_is_deemed_supply") and not doc.get("due_date"):
		# Use the same advance conversion as the builder. No later payment changes the balance at issue.
		amount = doc.get("rounded_total") if not doc.get("disable_rounded_total") else None
		if flt(amount or doc.get("grand_total")) > PintAEBuilder(doc).prepaid:
			yield _issue("due_date", _("Enter the Payment Due Date for the amount still due."))

	if doc.get("currency") and doc.currency != "AED" and flt(doc.get("conversion_rate"), 6) <= 0:
		yield _issue(
			"conversion_rate", _("Enter the Exchange Rate to calculate the invoice and VAT amounts in AED.")
		)


def _supply_issues(doc, provider):
	if doc.get("uae_is_reverse_charge"):
		if doc.get("uae_reverse_charge_type") not in SALES_REVERSE_CHARGE_TYPES:
			yield _issue(
				"uae_reverse_charge_type", _("Select the Reverse Charge Type for the goods supplied.")
			)
		if not doc.get("uae_rc_declaration"):
			yield _issue("uae_rc_declaration", _("Confirm Recipient Declarations Held for reverse charge."))
		if doc.uae_is_export or doc.get("uae_is_margin_scheme") or doc.get("uae_tourist_refund"):
			yield _issue(
				"uae_is_reverse_charge",
				_(
					"Reverse Charge Supply cannot be combined with export, a margin scheme or a tourist refund."
				),
			)

	if doc.get("uae_is_free_zone_supply") and not (doc.get("uae_free_zone_beneficiary_id") or "").strip():
		yield _issue(
			"uae_free_zone_beneficiary_id",
			_("Enter the Free Zone Beneficiary ID for the free trade zone supply."),
		)

	start, end = doc.get("uae_invoice_period_start"), doc.get("uae_invoice_period_end")
	summary = doc.get("uae_is_summary_invoice")
	frequency = doc.get("uae_billing_frequency")
	continuous = doc.get("uae_is_continuous_supply")
	if summary or (continuous and (start or end or (provider == "Microvista" and frequency))):
		if not start:
			yield _issue(
				"uae_invoice_period_start", _("Enter Invoice Period Start to complete the billing period.")
			)
		if not end:
			yield _issue(
				"uae_invoice_period_end", _("Enter Invoice Period End to complete the billing period.")
			)
		if start and end and getdate(start) > getdate(end):
			yield _issue(
				"uae_invoice_period_end", _("Invoice Period End cannot precede Invoice Period Start.")
			)
		if not frequency and (summary or provider == "Microvista"):
			yield _issue("uae_billing_frequency", _("Select Frequency of Billing for this invoice period."))

	if doc.get("uae_is_agent_billing"):
		principal = (doc.get("uae_principal_trn") or "").strip()
		if not principal:
			yield _issue("uae_principal_trn", _("Enter the Principal TRN for disclosed agent billing."))
		elif principal == frappe.db.get_value("Company", doc.company, "uae_trn"):
			yield _issue("uae_principal_trn", _("The Principal TRN must differ from the seller's TRN."))


def _line_issues(doc, rows):
	require_code = require_hsn_sac_code()
	reverse = doc.get("uae_is_reverse_charge")
	margin = doc.get("uae_is_margin_scheme") and not doc.get("is_return")
	gtins = {}
	for row in rows:
		idx = row.idx
		if margin and flt(row.get("uae_margin_purchase_price")) <= 0:
			yield _issue(
				"uae_margin_purchase_price",
				_("Enter the Margin Scheme Purchase Price to calculate VAT on the margin."),
				row=idx,
			)
		if doc.get("uae_is_margin_scheme") and row.uae_vat_category != "Standard Rated":
			yield _issue(
				"item_tax_template",
				_("Profit Margin Scheme requires Standard Rated items. Check the Item Tax Template."),
				row=idx,
			)
		if reverse and row.uae_vat_category != "Standard Rated":
			yield _issue(
				"item_tax_template",
				_("Reverse charge requires Standard Rated goods. Check the Item Tax Template."),
				row=idx,
			)
		if not row.item_code:
			if require_code:
				yield _issue(
					"item_code",
					_("Select an Item with the HSN/SAC Code required by UAE Compliance Settings."),
					row=idx,
				)
			if reverse:
				yield _issue(
					"item_code", _("Select an Item with a valid GTIN for reverse charge goods."), row=idx
				)
		elif reverse:
			if row.item_code not in gtins:
				gtins[row.item_code] = get_item_gtin(row.item_code)
			if not gtins[row.item_code]:
				yield _issue(
					"barcodes",
					_("Enter a valid GTIN in Barcodes for reverse charge goods."),
					"Item",
					row.item_code,
					idx,
				)

		if (
			require_code
			and row.item_code
			and not frappe.get_cached_value("Item", row.item_code, "uae_hsn_sac_code")
		):
			yield _issue(
				"uae_hsn_sac_code",
				_("Enter the HSN/SAC Code required by UAE Compliance Settings."),
				"Item",
				row.item_code,
				idx,
			)
		if not row.uom:
			yield _issue("uom", _("Select a UOM to identify the unit on the e-invoice."), row=idx)
		elif not get_unit_code(row.uom):
			yield _issue(
				"uae_uncefact_code", _("Enter the UN/ECE Code for this unit of measure."), "UOM", row.uom, idx
			)

		if row.uae_vat_category == "Exempt":
			code = row.get("uae_exemption_reason_code")
			if not code and not (row.item_code or row.get("item_tax_template")):
				yield _issue(
					"item_tax_template",
					_("Select an Item Tax Template with a VAT Exemption Reason."),
					row=idx,
				)
			elif not code:
				yield _issue(
					"uae_exemption_reason_code",
					_("Select the VAT Exemption Reason for the exempt item."),
					"Item" if row.item_code else "Item Tax Template",
					row.item_code or row.item_tax_template,
					idx,
				)
			elif not frappe.get_cached_value("UAE Exemption Reason", code, "description"):
				yield _issue(
					"description",
					_("Enter the Description of this VAT exemption."),
					"UAE Exemption Reason",
					code,
					idx,
				)
