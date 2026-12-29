"""Receiving e-invoices: reading a PINT AE document sent to a company into its UAE E-Invoice Log."""

from contextlib import contextmanager

import frappe
from frappe import _, scrub
from frappe.utils import add_years, create_batch, flt, getdate
from frappe.utils.synchronization import filelock
from lxml import etree

from uae_compliance.exceptions import GatewayTimeoutError, ServiceProviderError
from uae_compliance.uae_compliance.constants.einvoice import (
	DIRECTION_INBOUND,
	RETENTION_YEARS,
	STATUS_DELIVERED,
	STATUS_INVALID,
)
from uae_compliance.uae_compliance.constants.pint_ae import CREDIT_REASONS
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import (
	INVOICE,
	find_supplier,
	prepare_invoice,
)
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import CREDIT_NOTE_TYPES
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import NAMESPACES, ROOTS
from uae_compliance.uae_compliance.einvoice.registry import build_client, get_company_setting
from uae_compliance.uae_compliance.einvoice.validators import adjustment_totals, validate_xml

LOG = "UAE E-Invoice Log"
_NS = {"cac": NAMESPACES["cac"], "cbc": NAMESPACES["cbc"]}
# The header may also carry an AED total, and ItemPriceExtension carries AED line VAT.
_DOCUMENT_VAT = "cac:TaxTotal/cbc:TaxAmount[@currencyID=/*/cbc:DocumentCurrencyCode]"


def _text(node, path: str) -> str:
	found = node.xpath(path, namespaces=_NS)
	if not found:
		return ""
	return found[0].strip() if isinstance(found[0], str) else (found[0].text or "").strip()


def _invoice_line(line, credit):
	allowance, charge = adjustment_totals(line)
	item = "cac:Item"
	tax = f"{item}/cac:ClassifiedTaxCategory"
	quantity = "cbc:CreditedQuantity" if credit else "cbc:InvoicedQuantity"
	return {
		"item_type": _text(line, f"{item}/cac:CommodityClassification/cbc:CommodityCode") if credit else None,
		"line_id": _text(line, "cbc:ID"),
		"description": _text(line, f"{item}/cbc:Description") or _text(line, f"{item}/cbc:Name"),
		"seller_item_code": _text(line, f"{item}/cac:SellersItemIdentification/cbc:ID"),
		"buyer_item_code": _text(line, f"{item}/cac:BuyersItemIdentification/cbc:ID"),
		"qty": _text(line, quantity),
		"source_uom": _text(line, f"{quantity}/@unitCode"),
		"price": _text(line, "cac:Price/cbc:PriceAmount"),
		"price_base_qty": _text(line, "cac:Price/cbc:BaseQuantity"),
		"price_base_uom": _text(line, "cac:Price/cbc:BaseQuantity/@unitCode"),
		"allowance_amount": allowance,
		"charge_amount": charge,
		"net_amount": _text(line, "cbc:LineExtensionAmount"),
		"tax_category": _text(line, f"{tax}/cbc:ID"),
		"tax_rate": _text(line, f"{tax}/cbc:Percent"),
		"tax_amount": _text(line, _DOCUMENT_VAT) or _text(line, f"cac:ItemPriceExtension/{_DOCUMENT_VAT}"),
		"purchase_order_reference": _text(line, "cac:OrderLineReference/cac:OrderReference/cbc:ID"),
		"purchase_order_line_reference": _text(line, "cac:OrderLineReference/cbc:LineID"),
	}


def parse_document(xml: bytes) -> dict:
	"""The header of a received PINT AE invoice or credit note. Raises ValueError if it is not one."""
	try:
		root = etree.fromstring(xml)
	except etree.XMLSyntaxError as e:
		raise ValueError(str(e)) from e

	kinds = {
		f"{{{ROOTS['Invoice']}}}Invoice": "Invoice",
		f"{{{ROOTS['CreditNote']}}}CreditNote": "CreditNote",
	}
	kind = kinds.get(root.tag)
	if not kind:
		raise ValueError(_("The document is neither an invoice nor a credit note."))

	seller = "cac:AccountingSupplierParty/cac:Party"
	buyer = "cac:AccountingCustomerParty/cac:Party"
	type_tag = "InvoiceTypeCode" if kind == "Invoice" else "CreditNoteTypeCode"
	line_tag = "InvoiceLine" if kind == "Invoice" else "CreditNoteLine"
	lines = root.xpath(f"cac:{line_tag}", namespaces=_NS)
	allowance, charge = adjustment_totals(root)
	reason = _text(root, "cac:DiscrepancyResponse/cbc:ResponseCode")
	return {
		"kind": kind,
		"type_code": _text(root, f"cbc:{type_tag}"),
		"number": _text(root, "cbc:ID"),
		"uuid": _text(root, "cbc:UUID"),
		"issue_date": _text(root, "cbc:IssueDate"),
		"currency": _text(root, "cbc:DocumentCurrencyCode"),
		"seller_tin": _text(root, f"{seller}/cbc:EndpointID"),
		"seller_trn": _text(root, f"{seller}/cac:PartyTaxScheme/cbc:CompanyID"),
		"seller_name": _text(root, f"{seller}/cac:PartyLegalEntity/cbc:RegistrationName"),
		"buyer_tin": _text(root, f"{buyer}/cbc:EndpointID"),
		"buyer_trn": _text(root, f"{buyer}/cac:PartyTaxScheme/cbc:CompanyID"),
		"tax_total": flt(_text(root, _DOCUMENT_VAT)),
		"taxable": flt(_text(root, "cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount")),
		"payable": flt(_text(root, "cac:LegalMonetaryTotal/cbc:PayableAmount")),
		"lines": len(lines),
		"preparation": {
			"document_allowance": flt(allowance, 9),
			"document_charge": flt(charge, 9),
			"adjustment_categories": [
				(_text(row, "cac:TaxCategory/cbc:ID"), _text(row, "cac:TaxCategory/cbc:Percent"))
				for row in root.xpath("cac:AllowanceCharge", namespaces=_NS)
			],
			"grand_total": flt(_text(root, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount")),
			"paid_amount": flt(_text(root, "cac:LegalMonetaryTotal/cbc:PrepaidAmount")),
			"rounding_amount": flt(_text(root, "cac:LegalMonetaryTotal/cbc:PayableRoundingAmount")),
			"purchase_order_reference": _text(root, "cac:OrderReference/cbc:ID"),
			"items": [_invoice_line(line, kind == "CreditNote") for line in lines],
			"credit_note_reason_code": reason,
			"credit_note_reason": CREDIT_REASONS.get(reason),
			"preceding_invoices": [
				{"invoice_number": _text(ref, "cbc:ID"), "invoice_date": _text(ref, "cbc:IssueDate") or None}
				for ref in root.xpath("cac:BillingReference/cac:InvoiceDocumentReference", namespaces=_NS)
			]
			if kind == "CreditNote"
			else [],
		},
	}


REQUIRED_KEYS = (
	"kind",
	"number",
	"uuid",
	"issue_date",
	"currency",
	"seller_name",
	"seller_tin",
	"seller_trn",
	"buyer_tin",
	"buyer_trn",
	"payable",
)


def receive(company: str) -> int:
	"""Fetch the documents the provider holds for a company and log the new ones. Returns how many
	were new. A document already logged under the same provider reference is skipped; references are
	only compared within the provider and environment in use, as another one may reuse them."""
	row = get_company_setting(company, cached=False)
	if not row:
		return 0

	received, _failed = receive_for_row(row)
	return received


def _known_references(row) -> set[str]:
	return set(
		frappe.get_all(
			LOG,
			filters={
				"direction": DIRECTION_INBOUND,
				"company": row.company,
				"provider": row.provider,
				"environment": row.environment,
			},
			pluck="provider_reference",
		)
	)


def receive_for_row(row) -> tuple[int, int]:
	"""Return the number of new logs and the number of failed detail requests."""
	known = _known_references(row)
	received = 0
	client = build_client(row)
	for document in client.fetch_inbound(known):
		if document.provider_reference in known:
			continue

		_log_document(row, document)
		known.add(document.provider_reference)
		received += 1

	return received, client.inbound_failures


def receive_microvista(row, refresh_row, deadline, *, period=None, references=None, received=0, failed=0):
	"""Run under the company lock. Only the unattempted IDs, dates and counts travel between jobs."""
	client = build_client(row)
	period = period or client.purchase_period()
	headers = client.purchase_headers(period, deadline)
	known = _known_references(row)
	pending = [ref for ref in (headers if references is None else references) if ref not in known]
	if references and set(pending).difference(headers):
		raise ServiceProviderError(
			_("Microvista no longer lists all the pending purchase invoices. Try again.")
		)

	attempted = 0
	for batch in create_batch(pending, 10):
		if attempted:
			row = refresh_row()
			client = build_client(row)

		# Inbound and outbound logs lock the same naming series until commit.
		results = []
		for reference in batch:
			if not client.can_fetch(deadline):
				break
			results.append(client.fetch_purchase(headers[reference]))

		attempted += len(results)
		if not attempted:
			raise GatewayTimeoutError(_("Microvista took too long to start fetching purchase invoices."))

		for document in results:
			if document:
				_log_document(row, document)
				received += 1
			else:
				failed += 1
		frappe.db.commit()  # nosemgrep

		if len(results) < len(batch):
			return (
				received,
				failed,
				{
					"period": period,
					"references": pending[attempted:],
					"received": received,
					"failed": failed,
				},
			)

	return received, failed, None


@contextmanager
def receive_lock(company: str):
	"""Start a fresh transaction after waiting, and make new references visible before unlocking."""
	with filelock(f"uae_inbound_{scrub(company)}", timeout=300):
		frappe.db.commit()  # nosemgrep
		yield
		frappe.db.commit()  # nosemgrep


def receive_one_at_a_time(company: str) -> int:
	"""Serialize scheduler and webhook jobs with manual fetches for the same company."""
	with receive_lock(company):
		return receive(company)


def _read_details(document) -> dict:
	"""The header of a received document, from its model or its XML. Raises ValueError when it cannot
	be read, so that one bad document is logged as Invalid instead of stopping the run."""
	if not document.model:
		details = parse_document(document.xml or b"")
		document.preparation = details.pop("preparation")
		return details

	missing = [key for key in REQUIRED_KEYS if key not in document.model]
	if missing:
		raise ValueError(_("The document is missing: {0}.").format(", ".join(missing)))

	return document.model


def _log_document(row, document) -> None:
	log = frappe.get_doc(
		{
			"doctype": LOG,
			"company": row.company,
			"direction": DIRECTION_INBOUND,
			"provider": row.provider,
			"environment": row.environment,
			"provider_reference": document.provider_reference,
			"xml": document.xml.decode(errors="replace") if document.xml else "",
			"payload": frappe.as_json(document.model) if document.model else "",
			# The retention clock starts at receipt, and at the invoice date once that is known.
			"retain_until": add_years(getdate(), RETENTION_YEARS),
		}
	)

	details, issued = _validate_receipt(log, document)
	if details:
		log.reference_doctype = None
		log.document_number = details["number"]
		log.uuid = details["uuid"]
		log.document_type = _("Credit Note") if details["kind"] == "CreditNote" else _("Invoice")
		log.document_date = issued
		log.party_name = details["seller_name"]
		log.party_tin = details["seller_tin"]
		log.total_amount = details["payable"]
		log.tax_amount = flt(details.get("tax_total"))
		# A model without the taxable amount (the provider's list gives the total and the VAT) has it
		# worked out from them.
		log.taxable_amount = (
			flt(details["taxable"])
			if details.get("taxable") is not None
			else flt(details["payable"]) - flt(details.get("tax_total"))
		)
		if issued:
			log.retain_until = max(log.retain_until, add_years(issued, RETENTION_YEARS))

	log.status_detail = _("Received from the provider")
	log.flags.ignore_permissions = True
	log.insert()
	_prepare_if_delivered(log, details, document)


@frappe.whitelist(methods=["POST"])
def revalidate(name: str) -> str:
	"""Check the original XML against current company data without contacting the provider."""
	company = frappe.db.get_value(LOG, name, "company")
	if not company:
		frappe.throw(_("Select a saved E-Invoice Log with a company."))

	with receive_lock(company):
		log = frappe.get_doc(LOG, name, for_update=True)
		if (
			log.company != company
			or log.direction != DIRECTION_INBOUND
			or log.status != STATUS_INVALID
			or not log.xml
		):
			frappe.throw(_("Only invalid inbound documents with saved XML can be revalidated."))
		if frappe.db.exists(INVOICE, {"einvoice_log": name}):
			frappe.throw(_("This log already has a UAE Inbound Invoice."))

		document = InboundDocument(log.provider_reference, xml=log.xml.encode())
		details, _issued = _validate_receipt(log, document)
		log.save()
		_prepare_if_delivered(log, details, document)
		return log.status


def _validate_receipt(log, document):
	problems = []
	try:
		details = _read_details(document)
		issued = _issue_date(details["issue_date"])
	except ValueError as e:
		details, issued = {}, None
		problems.append(str(e))

	if details:
		if frappe.db.exists("Currency", details["currency"]):
			log.currency = details["currency"]
		else:
			problems.append(_("The currency {0} is not known.").format(details["currency"]))
		log.supplier = log.supplier or find_supplier(details)
		problems += _check_addressee(log.company, details)
		problems += _check_specification(document)
		if not issued:
			problems.append(_("The document has no valid issue date."))

	log.errors = "\n".join(problems)
	log.status = STATUS_INVALID if problems else STATUS_DELIVERED
	return details, issued


def _prepare_if_delivered(log, details, document):
	if log.status == STATUS_DELIVERED:
		result = prepare_invoice(log, details, document.preparation)
		log.db_set("status_detail", result)


def _check_specification(document) -> list[str]:
	"""What the sender's XML breaks of the specification. A document delivered as a model, without
	XML, cannot be checked."""
	if not document.xml:
		return []

	return [_("Specification: {0}").format(error) for error in validate_xml(document.xml)]


def _issue_date(value):
	"""The issue date, or None when there is none. Raises ValueError when it is not a date."""
	if not value:
		return None

	try:
		return getdate(value)
	except Exception as e:
		raise ValueError(_("The issue date {0} is not a valid date.").format(value)) from e


def _check_addressee(company: str, details: dict) -> list[str]:
	"""A document delivered to a company should be addressed to it."""
	tin, trn = frappe.db.get_value("Company", company, ["uae_tin", "uae_trn"])
	if details["buyer_tin"] and tin and details["buyer_tin"] != tin:
		return [_("The document is addressed to {0}, not to {1}.").format(details["buyer_tin"], tin)]

	if details["buyer_trn"] and trn and details["buyer_trn"] != trn:
		return [_("The document is addressed to TRN {0}, not to {1}.").format(details["buyer_trn"], trn)]

	return []


def recover_microvista(company: str, environment: str, logs: list[str]) -> dict:
	"""Explicit administrator recovery by log name. Never re-list purchases or rewrite a receipt."""
	results = {}
	with receive_lock(company):
		row = get_company_setting(company, cached=False)
		if not row or row.provider != "Microvista" or row.environment != environment:
			frappe.throw(_("Check the saved Microvista company and environment in UAE Compliance Settings."))

		client = build_client(row)
		for name in logs:
			log = frappe.get_doc(LOG, name)
			if (log.company, log.environment, log.provider, log.direction, log.status) != (
				company,
				environment,
				"Microvista",
				DIRECTION_INBOUND,
				STATUS_DELIVERED,
			) or not log.provider_reference:
				results[name] = _(
					"This is not a delivered Microvista receipt for this company and environment."
				)
				continue

			existing = frappe.db.get_value(INVOICE, {"einvoice_log": name})
			if existing:
				results[name] = _("Already received as {0}.").format(existing)
				continue

			old = frappe.parse_json(log.payload) or {}
			# Recovery only fetches the detail. Keep evidence from the original list too.
			known_credit = old.get("kind") == "CreditNote" or log.document_type in (
				"Credit Note",
				_("Credit Note"),
			)
			old_type = str(old.get("type_code") or "").strip().lower()
			if known_credit and old_type not in CREDIT_NOTE_TYPES:
				results[name] = _("Review the conflicting credit note type in the E-Invoice Log.")
				continue
			document = client.fetch_purchase(
				{"invoiceMasterId": log.provider_reference, "invoiceType": old_type}
			)
			if not document:
				results[name] = _("Details unavailable. Retry this reference later.")
				continue

			details = document.model
			identifiers = {
				"number": log.document_number,
				"uuid": log.uuid,
				"issue_date": str(log.document_date),
				"seller_tin": log.party_tin,
				"seller_trn": old.get("seller_trn"),
				"buyer_tin": old.get("buyer_tin"),
				"buyer_trn": old.get("buyer_trn"),
			}
			if (
				(known_credit and details["kind"] != "CreditNote")
				or any(value and details[key] != value for key, value in identifiers.items())
				or _check_addressee(company, details)
				or not frappe.db.exists("Currency", details["currency"])
			):
				results[name] = _(
					"The details do not match this receipt or company. Review the provider reference."
				)
				continue
			if not document.preparation["items"]:
				results[name] = _("Line details unavailable. Retry this reference later.")
				continue
			# Use today's unique match for preparation only. Never save it on the historical log.
			log.supplier = log.supplier or find_supplier(details)
			results[name] = prepare_invoice(log, details, document.preparation)

	return results
