"""Read the purchase list and the corresponding Microvista invoice detail together."""

from datetime import datetime

import pycountry
from frappe import _
from frappe.utils import flt

from uae_compliance.exceptions import ServiceProviderError
from uae_compliance.uae_compliance.constants.pint_ae import ENDPOINT_SCHEME
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument

CREDIT_NOTE_TYPES = {
	"381",
	"tax credit note",
	"credit note",
	"81",
	"commercial credit note",
	"credit note related to goods or services",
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
	credit = any(code.lower() in CREDIT_NOTE_TYPES for code in (listed_type, type_code))
	currency = (invoice.get("invoicecurrencycode") or "").strip() or "AED"
	named_currency = pycountry.currencies.get(name=currency)

	# List totalAmount may be net of VAT. AmountDueForPayment can be zero after prepayment.
	def amount(key, fallback):
		value = totals.get(key.lower())
		return flt(value) if value is not None and str(value).strip() else fallback

	tax = amount("InvoiceTotalTaxAmount", flt(row.get("taxAmount")))
	net = amount("InvoiceTotalAmountWithoutTax", None)
	gross = amount("InvoiceTotalAmountWithTax", net + tax if net is not None else flt(row.get("totalAmount")))
	model = {
		"kind": "CreditNote" if credit else "Invoice",
		"type_code": type_code,
		"number": invoice.get("invoicenumber") or row.get("invoiceNumber") or "",
		"uuid": invoice.get("uuid") or row.get("uuid") or "",
		"issue_date": _iso_date(invoice.get("invoiceissuedate") or row.get("invoiceDate") or ""),
		"currency": named_currency.alpha_3 if named_currency else currency,
		"seller_name": seller.get("name") or row.get("sellerName") or "",
		"tax_total": tax,
		"payable": amount("AmountDueForPayment", gross),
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
		"grand_total": gross,
		"paid_amount": flt(totals.get("paidamount")),
		"rounding_amount": flt(totals.get("roundingamount")),
		"purchase_order_reference": _fields(data.get("additional")).get("purchaseorderreference"),
		"items": [_purchase_item(_fields(line)) for line in lines],
	}
	return InboundDocument(provider_reference=reference, model=model, preparation=preparation)


def _purchase_item(line):
	return {
		"line_id": line.get("invoicelineidentifier"),
		"description": line.get("itemdescription") or line.get("itemname"),
		"seller_item_code": line.get("itemselleridentifier"),
		"buyer_item_code": line.get("itembuyeridentifier"),
		"qty": line.get("invoicedquantity"),
		"source_uom": line.get("invoicedquantityunitofmeasurecode"),
		"price": line.get("itemnetprice"),
		"price_base_qty": line.get("itempricebasequantity"),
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
