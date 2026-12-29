"""Read the purchase list and the corresponding Microvista invoice detail together."""

from datetime import datetime
from math import isfinite

import pycountry
from frappe import N_, _
from frappe.utils import flt

from uae_compliance.exceptions import ServiceProviderError
from uae_compliance.uae_compliance.constants.pint_ae import CREDIT_REASONS, ENDPOINT_SCHEME
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

CREDIT_NOTE_TYPES = {
	"381": "381",
	"tax credit note": "381",
	"credit note": "381",
	"81": "81",
	"commercial credit note": "81",
	"credit note related to goods or services": "81",
	"261": "261",
	"self billed credit note": "261",
	"self-billed credit note": "261",
}

# Purchase details may use the descriptions from Microvista's Master data sheet.
CREDIT_REASON_LABELS = {
	"If the supply was cancelled.": "DL8.61.1.A",
	"If the tax treatment of the supply has changed due to a change in the nature of the supply.": "DL8.61.1.B",
	"If the previously agreed consideration for the supply was altered for any reason (i.e. bad debt relief).": "DL8.61.1.C",
	"If the recipient of goods or recipient of services returned them to the registrant in full or in part and the Consideration was returned in full or in part.": "DL8.61.1.D",
	"If the tax was charged or tax treatment was applied in error.": "DL8.61.1.E",
	"Volume Discount.": "VD",
}


def _tin(value) -> str:
	"""A TIN from an electronic id. The list gives the Peppol scheme alone ("0235") where the buyer's
	id is not held, and may prefix the TIN with it, so only what is a 10 digit TIN is kept; an empty
	value is not compared with the company's."""
	text = str(value or "").strip().removeprefix(f"{ENDPOINT_SCHEME}:")
	return text if len(text) == 10 and text.isdigit() else ""


def _iso_date(value: str) -> str:
	"""Microvista lists dates as DD-MM-YYYY."""
	for pattern in ("%d-%m-%Y", "%Y-%m-%d"):
		try:
			return datetime.strptime(value[:10], pattern).date().isoformat()
		except ValueError:
			continue

	return ""


def _fields(data):
	"""The API uses PascalCase and camelCase, including both VATIdentifier and vatIdentifier."""
	return {key.lower(): value for key, value in (data or {}).items()}


def _document_adjustments(invoice, totals):
	"""Microvista can repeat a sum in both headers and break it down in InvoiceDetailDocuments."""
	rows = [_fields(row) for row in totals.get("invoicedetaildocuments") or []]
	categories = []
	adjustments = {}
	for kind in ("allowance", "charge"):
		amounts = [
			invoice.get(f"sumof{kind}sondocumentlevel"),
			totals.get(f"sumofdocumentlevel{kind}s"),
		]
		components = []
		for row in rows:
			amount = row.get(f"{kind}sondocumentlevel")
			if amount in (None, ""):
				if str(row.get("componenttype")).lower() == kind:
					return {"source_issue": _("Check the missing document allowance or charge amount.")}
				continue
			components.append(amount)
			category = row.get(f"documentlevel{kind}vatcategory")
			rate = row.get(f"documentlevel{kind}vatrate")
			if category or rate is not None:
				categories.append((category, rate))
		try:
			values = [float(value) for value in amounts if value is not None and str(value).strip()]
			parts = [float(value) for value in components]
		except (TypeError, ValueError):
			return {"source_issue": _("Check the document allowance and charge amounts with the seller.")}
		if any(not isfinite(value) or value < 0 for value in values + parts):
			return {"source_issue": _("Check the document allowance and charge amounts with the seller.")}
		if parts:
			values.append(sum(parts))
		if len({flt(value, 9) for value in values}) > 1:
			return {
				"source_issue": _("Check the conflicting document allowances or charges with the seller.")
			}
		if values and values[0]:
			adjustments[f"document_{kind}"] = flt(values[0], 9)
	if adjustments:
		adjustments["adjustment_categories"] = categories
	return adjustments


def read_purchase(row, detail):
	data = _fields(detail)
	invoice = _fields(data.get("invoice"))
	seller = _fields(data.get("seller"))
	buyer = _fields(data.get("buyer"))
	totals = _fields(data.get("invoicedetail"))
	lines = data.get("items") or []
	reference = row["invoiceMasterId"]
	if invoice.get("invoicemasterid") and str(invoice["invoicemasterid"]) != str(reference):
		raise ServiceProviderError(_("Microvista returned a different purchase invoice."))

	# A credit note can be labelled on either the list or the detail.
	listed_type = str(row.get("invoiceType") or "").strip()
	type_code = str(invoice.get("invoicetypecode") or listed_type).strip()
	types = {CREDIT_NOTE_TYPES.get(code.lower()) for code in (listed_type, type_code) if code}
	credit = any(types)
	if credit:
		# Conflicting list/detail types stay in the log, never in positive purchasing.
		type_code = types.pop() if len(types) == 1 else ""
	currency = (invoice.get("invoicecurrencycode") or "").strip() or "AED"
	named_currency = pycountry.currencies.get(name=currency)

	# List totalAmount may be net of VAT. AmountDueForPayment can be zero after prepayment.
	missing = []

	def amount(key, label, fallback):
		value = totals.get(key.lower())
		if value is not None and str(value).strip():
			return flt(value)
		missing.append(label)
		return fallback

	tax = amount("InvoiceTotalTaxAmount", N_("VAT"), flt(row.get("taxAmount")))
	net = amount("InvoiceTotalAmountWithoutTax", N_("Net Total"), None)
	gross = amount(
		"InvoiceTotalAmountWithTax",
		N_("Total incl. VAT"),
		net + tax if net is not None else flt(row.get("totalAmount")),
	)
	model = {
		"kind": "CreditNote" if credit else "Invoice",
		"type_code": type_code,
		"number": invoice.get("invoicenumber") or row.get("invoiceNumber") or "",
		"uuid": invoice.get("uuid") or row.get("uuid") or "",
		"issue_date": _iso_date(invoice.get("invoiceissuedate") or row.get("invoiceDate") or ""),
		"currency": named_currency.alpha_3 if named_currency else currency,
		"seller_name": seller.get("name") or row.get("sellerName") or "",
		"tax_total": tax,
		"payable": amount("AmountDueForPayment", N_("Amount Due"), gross),
		"taxable": net if net is not None else gross - tax,
		"lines": len(lines),
	}
	for party, fields in (("seller", seller), ("buyer", buyer)):
		model[f"{party}_tin"] = (
			_tin(fields.get("tin"))
			or _tin(fields.get("electronicaddress"))
			or _tin(row.get(f"{party}ElectronicID"))
		)
		model[f"{party}_trn"] = fields.get("vatidentifier") or row.get(f"{party}TRN") or ""

	preparation = {
		**_document_adjustments(invoice, totals),
		"missing_totals": ", ".join(missing),
		"grand_total": gross,
		"paid_amount": flt(totals.get("paidamount")),
		"rounding_amount": flt(totals.get("roundingamount")),
		"purchase_order_reference": _fields(data.get("additional")).get("purchaseorderreference"),
		"items": [_purchase_item(_fields(line), credit) for line in lines],
	}
	if credit:
		reason = (invoice.get("creditnotereasoncode") or "").strip()
		preparation.update(
			credit_note_reason_code=reason if reason in CREDIT_REASONS else CREDIT_REASON_LABELS.get(reason),
			credit_note_reason=CREDIT_REASONS.get(reason, reason),
			preceding_invoices=[],
		)
		for entry in invoice.get("precedinginvoices") or []:
			fields = _fields(entry)
			number = fields.get("precedinginvoicereference")
			date = fields.get("precedinginvoiceissuedate")
			if number or date:
				preparation["preceding_invoices"].append(
					{"invoice_number": number, "invoice_date": _iso_date(date or "") or None}
				)
	return InboundDocument(provider_reference=reference, model=model, preparation=preparation)


def _purchase_item(line, credit):
	# Preserve the distinction between omission and zero before saving the Float field.
	base = line.get("itempricebasequantity")
	if isinstance(base, str):
		base = base.strip()
	return {
		"item_type": line.get("itemtype") if credit else None,
		"line_id": line.get("invoicelineidentifier"),
		"description": line.get("itemdescription") or line.get("itemname"),
		"seller_item_code": line.get("itemselleridentifier"),
		"buyer_item_code": line.get("itembuyeridentifier"),
		"qty": line.get("invoicedquantity"),
		"source_uom": line.get("invoicedquantityunitofmeasurecode"),
		"price": line.get("itemnetprice"),
		"price_base_qty": base,
		"price_base_qty_missing": base in (None, ""),
		"price_base_uom": line.get("itempricebasequantityunitofmeasurecode"),
		"allowance_amount": line.get("invoicelineallowanceamount"),
		"charge_amount": line.get("invoicelinechargeamount"),
		"net_amount": line.get("invoicelinenetamount"),
		"tax_category": line.get("invoiceditemtaxcategorycode"),
		"tax_rate": line.get("invoiceditemtaxrate"),
		"tax_amount": line.get("vatlineamount"),
		"purchase_order_reference": line.get("invoicelinepurchaseorderreference"),
		"purchase_order_line_reference": line.get("referencedpurchaseorderlinereference"),
	}
