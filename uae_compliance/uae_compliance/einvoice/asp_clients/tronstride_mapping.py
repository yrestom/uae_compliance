"""Translation between our invoice model and the Tronstride (Aigentrix) API: what goes out, and what
comes back.

Pure functions, so the adapter stays about the conversation. Field names follow the E-Invoice External
API reference v4.1 (section 5)."""

from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import flt

from uae_compliance.uae_compliance.constants.einvoice import (
	STATUS_CLEARED,
	STATUS_DELIVERED,
	STATUS_REJECTED,
	STATUS_SUBMITTED,
)
from uae_compliance.uae_compliance.constants.pint_ae import (
	ENDPOINT_BUYER_NOT_ON_NETWORK,
	ENDPOINT_DEEMED_SUPPLY,
	ENDPOINT_EXPORT,
	ENDPOINT_SCHEME,
	LEGAL_REGISTRATION_TYPES,
)
from uae_compliance.uae_compliance.einvoice.asp_client import AWAITING_FTA, REPORT_RECEIVED, StatusResult

TOLERANCE = 0.01
# Entries Tronstride lets a new submission overwrite or edit; any other status is past that point.
EDITABLE_STATUSES = ("DRAFT", "VALIDATION_FAILED", "REJECTED", "TRANSMISSION_FAILED")
# Tronstride chooses these routing addresses itself. They are never buyer TINs.
PLACEHOLDER_ENDPOINTS = (ENDPOINT_BUYER_NOT_ON_NETWORK, ENDPOINT_DEEMED_SUPPLY, ENDPOINT_EXPORT)


def invoice_payload(model: dict, company_id: int, environment: str) -> dict:
	"""The body of `POST /eInvoiceEntry/createFull`. The entry is stored as a draft: nothing is sent
	until it is submitted. Lines carry the net price, so a discount cannot make Tronstride's figures
	drift by rounding."""
	credit = model.get("credit_note") or {}
	period = model.get("invoice_period") or {}
	delivery = model.get("delivery") or {}
	totals = model["totals"]
	payload = {
		"companyId": company_id,
		"environment": environment,
		"invoiceRef": model["number"],
		"documentId": model["number"],
		"issueDate": model["issue_date"],
		"invoiceTypeCode": model["type_code"],
		"invoiceTransactionType": model["transaction_flags"],
		"documentCurrencyCode": model["currency"],
		"taxCurrencyCode": model.get("tax_currency"),
		"exchangeRate": model.get("exchange_rate"),
		"paymentDueDate": model.get("due_date"),
		"taxPointDate": model.get("vat_point_date"),
		"buyerReference": model.get("buyer_reference"),
		"originalInvoiceReference": credit.get("preceding_number"),
		"originalInvoiceReferenceDate": credit.get("preceding_date"),
		"creditNoteReasonCode": credit.get("reason_code"),
		"beneficiaryId": model.get("beneficiary_id"),
		"principalId": model.get("principal_id"),
		"invoicePeriodStartDate": period.get("start"),
		"invoicePeriodEndDate": period.get("end"),
		"billingFrequency": period.get("frequency") if period.get("start") else None,
		"invoiceSupplyDate": delivery.get("date"),
		"deliveryAddressLine1": delivery.get("street"),
		"deliveryCity": delivery.get("city"),
		"deliveryCountrySubdivision": delivery.get("subdivision"),
		"deliveryCountryCode": delivery.get("country"),
		"lines": [_line_payload(line) for line in model["lines"]],
		"lineExtensionTotal": totals["line_total"],
		"taxAmount": totals["tax_total"],
		"totalIncludingTax": totals["tax_inclusive"],
		"prepaidAmount": totals.get("prepaid") or None,
		"roundingAmount": totals["rounding"],
		"payableAmount": totals["payable"],
		"vatInAccountingCurrency": totals["tax_total_aed"] if model.get("exchange_rate") else None,
		"totalInLocalCurrency": totals["tax_inclusive_aed"] if model.get("exchange_rate") else None,
		**_party_payload("seller", model["seller"]),
		**_party_payload("buyer", model["buyer"]),
	}
	if model.get("payment_means_code"):
		payload["payments"] = [{"paymentMeansCode": model["payment_means_code"]}]

	return _clean(payload)


def totals_differ(model: dict, entry: dict) -> str:
	"""A message when the stored entry is not what we sent, else an empty string. Tronstride rebuilds
	the totals from the lines, so this is the last look before the entry is submitted. An entry reads
	back under the names it was sent with, not the `legal...EN` names the reference gives."""
	totals = model["totals"]
	pairs = (
		(_("VAT"), totals["tax_total"], entry.get("taxAmount")),
		(_("total"), totals["tax_inclusive"], entry.get("totalIncludingTax")),
		(_("payable amount"), totals["payable"], entry.get("payableAmount")),
	)
	differences = [
		_("{0} is {1} at Tronstride and {2} here").format(label, flt(theirs), flt(ours))
		for label, ours, theirs in pairs
		if abs(flt(ours) - flt(theirs)) > TOLERANCE
	]

	return "; ".join(differences)


def map_status(entry: dict) -> tuple[str, str]:
	"""Our status and the text to show for an entry.

	Tronstride has two statuses: delivery to the buyer's provider (`status`) and reporting to the FTA
	(`taxStatus`). The FTA's acknowledgement is final, and it does not depend on delivery: a buyer that
	is not on Peppol is reported but never acknowledges."""
	status = entry.get("status") or ""
	tax_status = entry.get("taxStatus") or ""
	reason = entry.get("rejectionReason") or entry.get("errorLog") or ""
	if tax_status == "ACKNOWLEDGED" and status != "REJECTED":
		return STATUS_CLEARED, ""
	if status in ("REJECTED", "VALIDATION_FAILED", "ERROR"):
		return STATUS_REJECTED, reason or _("{0} at Tronstride").format(status)
	if tax_status in ("REJECTED", "TDD_VALIDATION_FAILED", "WITHDRAWN"):
		return STATUS_REJECTED, reason or _("{0} at Tronstride").format(tax_status)
	if status == "TRANSMISSION_FAILED":
		# Tronstride retries on its own, then escalates.
		return STATUS_SUBMITTED, reason or _("Transmission failed. Check the retry status in Tronstride.")
	if status in ("DELIVERED", "ACKNOWLEDGED", "CREDIT_NOTE_ISSUED"):
		return STATUS_DELIVERED, ""

	return STATUS_SUBMITTED, reason


def status_result(entry: dict) -> StatusResult:
	"""Keep the independent tax and delivery evidence, including a tax wait alongside a failure."""
	status, detail = map_status(entry)
	result = StatusResult(status=status, detail=detail, raw_response=frappe.as_json(entry))
	delivery = entry.get("status")
	tax = entry.get("taxStatus")
	problem = None
	if delivery in ("REJECTED", "VALIDATION_FAILED", "TRANSMISSION_FAILED", "ERROR"):
		problem = delivery
	elif tax in (
		"REJECTED",
		"TDD_TRANSMISSION_FAILED",
		"TDD_VALIDATION_FAILED",
		"WITHDRAW_INITIATED",
		"WITHDRAWN",
	):
		problem = tax
	if problem:
		result.action_required = True
		result.detail = (
			detail
			or entry.get("rejectionReason")
			or entry.get("errorLog")
			or _("{0} at Tronstride").format(problem)
		)
		result.processing_details = (
			"Correction Required"
			if problem in ("VALIDATION_FAILED", "TDD_VALIDATION_FAILED")
			else "Review Required"
		)

	if tax == "REPORTING_INITIATED":
		result.processing_details = AWAITING_FTA
	elif tax == "REPORTING_CONFIRMED":
		result.processing_details = REPORT_RECEIVED
	elif not problem:
		if tax == "ACKNOWLEDGED":
			result.processing_details = "Tax Reporting Confirmed"
		elif delivery in ("DELIVERED", "ACKNOWLEDGED"):
			result.processing_details = "Delivery Confirmed"
		elif delivery in ("SUBMITTED", "PROCESSING", "VALIDATION_PASSED", "SENDING"):
			result.processing_details = "Processing"
	return result


def entry_number(row: dict) -> str:
	return row.get("documentId") or row.get("documentIdEN") or ""


def listing_window(issue_date: str) -> tuple[str, str]:
	"""The dates to list around an invoice date. The listing filters on the invoice date, and its
	text search does nothing, so the number is looked for among the entries of those days."""
	day = date.fromisoformat(issue_date)
	return (day - timedelta(days=1)).isoformat(), (day + timedelta(days=1)).isoformat()


def problems(body: dict) -> str:
	"""The text of a refusal. Tronstride uses `error`, `errorKey` or a list of rule failures."""
	if not isinstance(body, dict):
		return ""

	errors = body.get("errors")
	if isinstance(errors, list):
		errors = "; ".join(
			f"{e.get('rule')}: {e.get('message')}" if isinstance(e, dict) else str(e) for e in errors
		)

	details = body.get("details")
	return (
		"; ".join(str(text) for text in (body.get("error"), body.get("errorKey"), errors, details) if text)
		or ""
	)


def _party_payload(prefix: str, party: dict) -> dict:
	address = party.get("address") or {}
	endpoint = party.get("endpoint") or ""
	on_network = endpoint not in PLACEHOLDER_ENDPOINTS
	legal_type = LEGAL_REGISTRATION_TYPES.get(party.get("legal_type"))
	payload = {
		f"{prefix}RegisteredName": party["legal_name"],
		f"{prefix}Name": party["name"],
		f"{prefix}OtherId": endpoint if on_network else party.get("tin"),
		f"{prefix}VatTrn": party.get("trn"),
		f"{prefix}LegalRegistrationId": party.get("legal_id"),
		f"{prefix}LegalRegistrationType": legal_type,
		# The authority of a passport is the country that issued it.
		f"{prefix}LegalRegistrationAuthority": party.get("passport_country")
		if legal_type == "PAS"
		else party.get("authority"),
		f"{prefix}AddressLine1": address.get("street"),
		f"{prefix}City": address.get("city"),
		f"{prefix}CountrySubdivision": address.get("subdivision"),
		f"{prefix}CountryCode": address.get("country"),
	}
	if on_network and endpoint:
		payload["supplierParticipantId" if prefix == "seller" else "customerParticipantId"] = (
			f"{ENDPOINT_SCHEME}:{endpoint}"
		)

	return payload


def _line_payload(line: dict) -> dict:
	return _clean(
		{
			"lineNumber": line["id"],
			"itemName": line["name"],
			"itemDescription": line["description"],
			"itemTypeGoodsServices": line["item_type_code"],
			"itemHsCode": line.get("hs_code"),
			"itemSacCode": line.get("sac_code"),
			"quantity": line["quantity"],
			"quantityUom": line["unit_code"],
			"unitPrice": line["net_price"],
			"lineNetAmount": line["net_amount"],
			"taxCategory": line["category_code"],
			"taxRatePercent": line["rate"] if line["category_code"] not in ("E", "O") else None,
			# Sent as 0 on an exempt line, although the reference says to leave it empty: without it the
			# line's amount is dropped and rule ibr-194-ae fails (found against the sandbox).
			"lineTaxAmount": line["vat_amount"],
			"inclVatAmount": line["total"],
			"vatExemptReasonCode": line.get("exemption_reason_code"),
			"rcmCode": line.get("nature_code"),
			"itemStandardId": line.get("gtin"),
		}
	)


def _clean(payload: dict) -> dict:
	return {key: value for key, value in payload.items() if value not in (None, "")}
