"""Read-only presentation data shared by the UAE Sales Invoice print formats."""

import json

import frappe
from frappe import _
from frappe.core.utils import html2text
from frappe.utils import flt, money_in_words

from uae_compliance.uae_compliance.constants import STANDARD_VAT_RATE
from uae_compliance.uae_compliance.constants import pint_ae as ae
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import PintAEBuilder
from uae_compliance.uae_compliance.utils.print_data import get_credit_note_values, get_tax_invoice_data
from uae_compliance.uae_compliance.utils.qr_code import get_tax_invoice_qr_code
from uae_compliance.uae_compliance.utils.vat_return import CategoryResolver


def uae_invoice_print(doc) -> dict:
	"""Use the linked document as prepared at issue, never regenerate XML or a UUID on print."""
	payload = None
	if doc.get("docstatus") and doc.get("uae_einvoice_log"):
		payload = frappe.db.get_value(
			"UAE E-Invoice Log",
			{"name": doc.uae_einvoice_log, "reference_doctype": "Sales Invoice", "reference_name": doc.name},
			"payload",
		)

	model = json.loads(payload) if payload else _invoice_data(doc)
	# The registered name is for electronic delivery. Print the branch recorded on the invoice.
	model["buyer"]["legal_name"] = doc.customer_name or model["buyer"]["name"]
	company_currency = "AED" if payload else model["company_currency"]
	model.update(
		title={
			ae.INVOICE_TYPE_CODE: _("Tax Invoice"),
			ae.CREDIT_NOTE_TYPE_CODE: _("Tax Credit Note"),
			ae.OUT_OF_SCOPE_INVOICE_TYPE_CODE: _("Commercial Invoice"),
			ae.OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE: _("Commercial Credit Note"),
		}[model["type_code"]],
		issued=bool(payload),
		company_currency=company_currency,
		is_aed_company=company_currency == "AED",
		is_margin=bool(doc.get("uae_is_margin_scheme")),
		is_reverse_charge=bool(doc.get("uae_is_reverse_charge")),
		has_discount=any(line["discount"] for line in model["lines"]),
		endpoint_scheme=ae.ENDPOINT_SCHEME,
		profile_id=ae.PROFILE_ID,
		customization_id=ae.CUSTOMIZATION_ID,
	)

	for key, display in (("seller", "company_address_display"), ("buyer", "address_display")):
		party = model[key]
		address = party["address"]
		party["address_text"] = ", ".join(
			filter(None, (address.get(field) for field in ("street", "city", "subdivision", "country")))
		)
		if not payload and doc.get(display):
			party["address_text"] = " ".join(html2text(doc.get(display), strip_links=True).split())

	labels = {
		"S": _("Standard Rated"),
		"Z": _("Zero Rated"),
		"E": _("Exempt"),
		"O": _("Out of Scope"),
		ae.REVERSE_CHARGE_CODE: _("Reverse Charge"),
		ae.MARGIN_SCHEME_CODE: _("Profit Margin Scheme"),
	}
	units = {item.idx: item.uom for item in doc.items}
	rate = model.get("exchange_rate") or 1
	for line in model["lines"]:
		line["uom"] = units.get(line["id"]) or line.get("unit_code")
		line["category_label"] = labels.get(line["category_code"], line["category_code"])
		line["unit_price_aed"] = flt(line["gross_price"] * rate, 6)
		line["discount_aed"] = flt(line["discount"] * rate, 6)
		line.setdefault("net_amount_aed", flt(line["net_amount"] * rate, 2))
	for row in model["breakdown"]:
		row["category_label"] = labels.get(row["code"], row["code"])

	totals = model["totals"]
	totals.setdefault("charges", 0)
	totals.setdefault("tax_exclusive_aed", flt(totals["tax_exclusive"] * rate, 2))
	model["in_words"] = money_in_words(totals["payable"], model["currency"])

	# Use the saved eligibility decision. Later changes to Company or Customer must not
	# change a reprint from a full invoice to a simplified invoice or vice versa.
	paper_tax_invoice = not payload and model["type_code"] == ae.INVOICE_TYPE_CODE
	model["is_simplified"] = bool(
		paper_tax_invoice and not model["is_reverse_charge"] and doc.get("uae_is_simplified_tax_invoice")
	)
	# The optional QR includes the VAT amount, which is not shown on a margin invoice.
	model["qr_code"] = get_tax_invoice_qr_code(doc) if paper_tax_invoice and not model["is_margin"] else None
	model["credit_values"] = {}
	if model["type_code"] == ae.CREDIT_NOTE_TYPE_CODE and not (payload and model["is_margin"]):
		# The electronic model states credit amounts as positive. The correction table
		# shows the signed adjustment, even after a change in the Output VAT account.
		issued_vat = -totals["tax_total_aed"] if payload else None
		model["credit_values"] = get_credit_note_values(doc, tax_on_difference=issued_vat)
	return model


def _invoice_data(doc) -> dict:
	"""Drafts and sales outside the electronic pipeline use ERPNext's posted lines and VAT allocations."""
	builder = PintAEBuilder(doc)
	seller, buyer = builder._collect_parties()
	seller["name_ar"] = frappe.get_cached_value("Company", doc.company, "uae_company_name_in_arabic")
	buyer["name_ar"] = frappe.get_cached_value("Customer", doc.customer, "uae_customer_name_in_arabic")
	data = get_tax_invoice_data(doc)
	# Actual VAT allocates amounts without a rate and skips Not Applicable items.
	has_fixed_vat = any(line["vat_rate"] is None and line["vat_amount"] for line in data["lines"])
	resolver = CategoryResolver()
	lines = []
	breakdown = {}
	sign = builder.sign
	for detail in data["lines"]:
		item = detail["item"]
		code = ae.CATEGORY_CODES.get(resolver.resolve(item), "")
		if builder._is_margin_scheme:
			code = ae.MARGIN_SCHEME_CODE
		elif builder._is_reverse_charge and code == "S":
			code = ae.REVERSE_CHARGE_CODE

		qty = sign * item.qty
		total = flt(sign * detail["total"], 2)
		net = total if builder._is_margin_scheme else flt(sign * item.net_amount, 2)
		price = flt(net / qty, 6) if qty else 0
		# Invoice discounts are already allocated to the lines. Item discounts are in
		# the same units as the quoted rate, which can include VAT.
		allocated = flt(item.get("distributed_discount_amount")) * sign / qty if qty else 0
		discount = flt(item.discount_amount)
		if discount and item.rate and any(tax.included_in_print_rate for tax in doc.taxes):
			discount *= (price + allocated) / item.rate
		discount = flt(discount + allocated, 6)
		vat = 0 if builder._is_margin_scheme else sign * detail["vat_amount"]
		rate = detail["vat_rate"]
		if rate is None and has_fixed_vat:
			if code == "S" and vat and vat == flt(net * STANDARD_VAT_RATE / 100, 2):
				rate = STANDARD_VAT_RATE
			elif code == "Z" and not vat:
				rate = 0
		lines.append(
			{
				"id": item.idx,
				"name": item.item_name or item.item_code,
				"description": item.description,
				"quantity": qty,
				"gross_price": price + discount,
				"discount": discount,
				"net_price": price,
				"net_amount": net,
				"category_code": code,
				"exemption_reason_code": item.get("uae_exemption_reason_code") if code == "E" else None,
				"rate": rate,
				"vat_amount": vat,
				"total": total,
				"net_amount_aed": sign * item.base_net_amount,
				"vat_amount_aed": sign * detail["base_vat_amount"],
				"amount_aed": sign * detail["base_total"],
			}
		)
		row = breakdown.setdefault(
			(code, rate),
			{
				"code": code,
				"rate": rate,
				"taxable": 0,
				"tax": 0,
				"reason": item.get("uae_exemption_reason_code"),
			},
		)
		row["taxable"] += net
		row["tax"] += vat

	commercial = bool(lines) and all(line["category_code"] in ae.NO_VAT_CATEGORY_CODES for line in lines)
	if builder.is_credit_note:
		type_code = ae.OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE if commercial else ae.CREDIT_NOTE_TYPE_CODE
	else:
		type_code = ae.OUT_OF_SCOPE_INVOICE_TYPE_CODE if commercial else ae.INVOICE_TYPE_CODE

	# ERPNext deducts cash discounts after VAT, without allocating them to the items.
	cash_discount = base_cash_discount = 0
	if doc.get("apply_discount_on") == "Grand Total" and doc.get("is_cash_or_non_trade_discount"):
		cash_discount = sign * flt(doc.discount_amount)
		base_cash_discount = sign * flt(doc.base_discount_amount)
	total = sign * doc.grand_total
	gross = total + cash_discount
	base_gross = sign * doc.base_grand_total + base_cash_discount
	vat = sign * data["vat"] if data["vat"] is not None else None
	paid = sign * flt(doc.get("paid_amount"))
	if not builder.is_credit_note:
		paid -= flt(doc.get("change_amount"))
	write_off = sign * flt(doc.get("write_off_amount"))
	rounding = sign * flt(doc.get("rounding_adjustment"))
	return {
		"company_currency": builder.company_currency,
		"seller": seller,
		"buyer": buyer,
		"number": doc.name,
		"type_code": type_code,
		"issue_date": doc.posting_date,
		"due_date": None if builder.is_credit_note or builder._is_deemed_supply else doc.due_date,
		"vat_point_date": doc.get("uae_supply_date"),
		"currency": doc.currency,
		"tax_currency": builder.company_currency,
		"exchange_rate": builder.rate if data["is_foreign_currency"] else None,
		"buyer_reference": doc.get("po_no"),
		"invoice_period": builder._invoice_period,
		"payment_means_code": None,
		"lines": lines,
		"breakdown": list(breakdown.values()),
		"totals": {
			"line_total": sign * doc.net_total,
			"charges": flt(gross - vat - sign * doc.net_total, 2) if vat is not None else None,
			"tax_exclusive": gross - vat if vat is not None else sign * doc.net_total,
			"tax_exclusive_aed": base_gross - flt(data["base_vat"]),
			"tax_total": vat,
			"tax_total_aed": sign * data["base_vat"] if data["base_vat"] is not None else None,
			"tax_inclusive": gross,
			"tax_inclusive_aed": base_gross,
			"cash_discount": cash_discount,
			"cash_discount_aed": base_cash_discount,
			"prepaid": builder.prepaid,
			"paid": paid,
			"write_off": write_off,
			"rounding": rounding,
			"payable": flt(total + rounding - builder.prepaid - paid - write_off, 2),
		},
	}
