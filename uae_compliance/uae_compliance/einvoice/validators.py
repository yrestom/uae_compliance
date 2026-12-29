"""Checks an e-invoice before it is sent, so a rejection by the network is caught early.

These are the arithmetic, identifier and conditional-presence rules of the PINT AE Schematron that
matter for the invoices this app builds, written in Python. They are not the full Schematron: that
needs an XSLT 2 processor. Validate against the official files too before going live (see
docs/UAE_COMPLIANCE_ARCHITECTURE.md)."""

import re

import frappe
from frappe import _
from frappe.utils import cint, flt
from lxml import etree

from uae_compliance.uae_compliance.constants.pint_ae import (
	CREDIT_NOTE_TYPE_CODE,
	CREDIT_REASONS,
	CUSTOMIZATION_ID,
	EMIRATE_SUBDIVISIONS,
	ENDPOINT_BUYER_NOT_ON_NETWORK,
	ENDPOINT_DEEMED_SUPPLY,
	ENDPOINT_EXPORT,
	ENDPOINT_SCHEME,
	GTIN_SCHEME,
	INVOICE_TYPE_CODE,
	NO_VAT_CATEGORY_CODES,
	OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE,
	OUT_OF_SCOPE_INVOICE_TYPE_CODE,
	PINT_TIN_PATTERN,
	PINT_TRN_PATTERN,
	PROFILE_ID,
	REVERSE_CHARGE_NATURE_CODES,
)
from uae_compliance.uae_compliance.einvoice.buyer import microvista_identity_issues, valid_uae_tin
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import NAMESPACES, ROOTS
from uae_compliance.uae_compliance.utils.company import UAE

TOLERANCE = 0.011
# AED figures are the document figures times the exchange rate, each rounded to the cent.
AED_TOLERANCE = 0.05


def _x(xml: etree._Element, path: str):
	return xml.xpath(
		path,
		namespaces={
			"cac": NAMESPACES["cac"],
			"cbc": NAMESPACES["cbc"],
			"i": ROOTS["Invoice"],
			"n": ROOTS["CreditNote"],
		},
	)


def _text(xml, path: str) -> str:
	found = _x(xml, path)
	return (found[0].text or "").strip() if found else ""


def validate_xml(xml_bytes: bytes, *, customer: str | None = None, provider: str | None = None) -> list[str]:
	"""The problems found in a PINT AE document, empty when it passes."""
	try:
		xml = etree.fromstring(xml_bytes)
	except etree.XMLSyntaxError as e:
		return [_("The XML is not well formed: {0}").format(str(e))]

	is_credit_note = xml.tag == f"{{{ROOTS['CreditNote']}}}CreditNote"
	line_tag = "CreditNoteLine" if is_credit_note else "InvoiceLine"
	errors: list[str] = []

	errors += _check_header(xml, is_credit_note)
	errors += _check_parties(xml, customer, provider)
	errors += _check_lines(xml, line_tag, is_credit_note)
	errors += _check_totals(xml, line_tag)
	errors += _check_currency(xml)
	errors += _check_conditional(xml, is_credit_note, line_tag)

	return errors


def _check_header(xml, is_credit_note: bool) -> list[str]:
	errors = []
	if _text(xml, "cbc:CustomizationID") != CUSTOMIZATION_ID:
		errors.append(_("The specification identifier must be {0}.").format(CUSTOMIZATION_ID))
	if _text(xml, "cbc:ProfileID") != PROFILE_ID:
		errors.append(_("The business process must be {0}.").format(PROFILE_ID))
	if not re.fullmatch(r"[01]{8}", _text(xml, "cbc:ProfileExecutionID")):
		errors.append(_("The transaction type must be eight characters of 0 and 1."))
	for tag, label in (
		("ID", _("invoice number")),
		("UUID", _("unique identifier")),
		("IssueDate", _("issue date")),
	):
		if not _text(xml, f"cbc:{tag}"):
			errors.append(_("The {0} is missing.").format(label))

	# A document whose lines are all exempt or out of scope is an out of scope invoice or credit note
	# (480/81); any other is 380/381 (rules ibr-151-ae and ibr-122-ae).
	line_tag = "CreditNoteLine" if is_credit_note else "InvoiceLine"
	categories = {
		_text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID") for line in _x(xml, f"cac:{line_tag}")
	}
	only_no_vat = bool(categories) and categories <= set(NO_VAT_CATEGORY_CODES)
	if is_credit_note:
		expected = OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE if only_no_vat else CREDIT_NOTE_TYPE_CODE
	else:
		expected = OUT_OF_SCOPE_INVOICE_TYPE_CODE if only_no_vat else INVOICE_TYPE_CODE

	type_tag = "CreditNoteTypeCode" if is_credit_note else "InvoiceTypeCode"
	if _text(xml, f"cbc:{type_tag}") != expected:
		errors.append(_("The document type code must be {0}.").format(expected))

	if not re.fullmatch(r"[A-Z]{3}", _text(xml, "cbc:DocumentCurrencyCode")):
		errors.append(_("The document currency is missing or not a currency code."))

	return errors


PREDEFINED_BUYER_ENDPOINTS = (ENDPOINT_BUYER_NOT_ON_NETWORK, ENDPOINT_EXPORT, ENDPOINT_DEEMED_SUPPLY)


def _check_parties(xml, customer, provider) -> list[str]:
	errors = []
	type_code = _text(xml, "cbc:InvoiceTypeCode | cbc:CreditNoteTypeCode")
	commercial = type_code in (OUT_OF_SCOPE_INVOICE_TYPE_CODE, OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE)
	for role, label in (("AccountingSupplierParty", _("seller")), ("AccountingCustomerParty", _("buyer"))):
		base = f"cac:{role}/cac:Party"
		is_buyer = role == "AccountingCustomerParty"
		country = _text(xml, f"{base}/cac:PostalAddress/cac:Country/cbc:IdentificationCode")
		is_domestic = country in ("", "AE")
		endpoint = _text(xml, f"{base}/cbc:EndpointID")
		predefined = is_buyer and endpoint in PREDEFINED_BUYER_ENDPOINTS

		# The seller always has a TIN. A buyer has one too, or one of the predefined endpoints for a
		# buyer that is not on the network or is abroad.
		if not endpoint:
			errors.append(_("The {0} has no Peppol endpoint (TIN).").format(label))
		elif not predefined and not re.fullmatch(PINT_TIN_PATTERN, endpoint):
			errors.append(_("The {0} TIN {1} must be 10 digits, starting with 1.").format(label, endpoint))

		trn = _text(xml, f"{base}/cac:PartyTaxScheme/cbc:CompanyID")
		legal_id = _text(xml, f"{base}/cac:PartyLegalEntity/cbc:CompanyID")
		if is_buyer and provider == "Microvista":
			identity_issues = microvista_identity_issues(
				is_export=_text(xml, "cbc:ProfileExecutionID").endswith("1"),
				is_commercial=commercial,
				is_credit_note=type_code in (CREDIT_NOTE_TYPE_CODE, OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE),
				endpoint=endpoint,
				tin=valid_uae_tin(_text(xml, f"{base}/cac:PartyIdentification/cbc:ID")),
				trn=trn,
				legal_id=legal_id,
			)
			errors.extend(reason for _, reason in identity_issues)
		if trn and not re.fullmatch(PINT_TRN_PATTERN, trn):
			errors.append(
				_("The {0} TRN {1} must be 15 digits, starting with 1 and ending with 03.").format(label, trn)
			)
		# The primary address determines the Customer registration rule. The address in the XML
		# is the billing address and remains authoritative for its own subdivision.
		uae_registration = is_domestic
		if is_buyer and customer and not legal_id:
			party = frappe.db.get_value(
				"Customer", customer, ["customer_type", "customer_primary_address"], as_dict=True
			)
			if party.customer_type == "Company" and party.customer_primary_address:
				uae_registration = (
					frappe.db.get_value("Address", party.customer_primary_address, "country") == UAE
				)
		# Microvista uses the seller TIN alone on 480/81. The endpoint check above still applies.
		needs_trn = (
			(uae_registration and not legal_id) if is_buyer else not (provider == "Microvista" and commercial)
		)
		if not trn and needs_trn:
			errors.append(_("The {0} has no VAT registration number (TRN).").format(label))

		if not _text(xml, f"{base}/cac:PartyLegalEntity/cbc:RegistrationName"):
			errors.append(_("The {0} has no legal name.").format(label))

		if not legal_id and (not is_buyer or (uae_registration and not predefined)):
			errors.append(_("The {0} has no legal registration identifier.").format(label))

		legal_entity = _x(xml, f"{base}/cac:PartyLegalEntity/cbc:CompanyID")
		if legal_entity and legal_entity[0].get("schemeAgencyID") == "TL":
			# Rule ibr-172-ae.
			if not legal_entity[0].get("schemeAgencyName"):
				errors.append(_("The {0} trade license needs the authority that issued it.").format(label))
		if legal_entity and legal_entity[0].get("schemeAgencyID") == "PAS":
			if not re.fullmatch(r"[A-Z]{2}", legal_entity[0].get("schemeAgencyName") or ""):
				errors.append(_("The {0} passport needs the country that issued it.").format(label))

		for tag, what in (("StreetName", _("address line")), ("CityName", _("city"))):
			if not _text(xml, f"{base}/cac:PostalAddress/cbc:{tag}"):
				errors.append(_("The {0} has no {1}.").format(label, what))

		subdivision = _text(xml, f"{base}/cac:PostalAddress/cbc:CountrySubentity")
		if not subdivision and not is_domestic and is_buyer:
			# Rule ibr-144-ae asks for it whatever the country, and ClearTax enforces it for a buyer abroad.
			errors.append(_("The {0} has no state or province.").format(label))

		if is_domestic:
			if not subdivision:
				errors.append(_("The {0} has no emirate.").format(label))
			elif subdivision not in EMIRATE_SUBDIVISIONS.values():
				errors.append(
					_("The {0} emirate code {1} is not one of {2}.").format(
						label, subdivision, ", ".join(EMIRATE_SUBDIVISIONS.values())
					)
				)

	return errors


def require_hsn_sac_code() -> bool:
	"""PINT AE makes the classification codes optional, so the check is a setting."""
	value = frappe.db.get_single_value("UAE Compliance Settings", "require_hsn_sac_code")
	return True if value is None else bool(cint(value))


def adjustment_totals(node, *, errors=None, by_category=None) -> tuple[float, float]:
	"""Direct UBL allowances and charges only. Price discounts are already in PriceAmount."""
	allowance = charge = 0.0
	for row in _x(node, "cac:AllowanceCharge"):
		indicator = _text(row, "cbc:ChargeIndicator")
		amount = _text(row, "cbc:Amount")
		if indicator not in ("true", "1", "false", "0") or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", amount):
			if errors is not None:
				errors.append(_("Each allowance or charge needs a valid charge indicator and amount."))
			continue

		value = flt(amount)
		is_charge = indicator in ("true", "1")
		if is_charge:
			charge += value
		else:
			allowance += value

		if errors is None:
			continue
		currency = _text(node.getroottree().getroot(), "cbc:DocumentCurrencyCode")
		if _x(row, "cbc:Amount")[0].get("currencyID") != currency:
			errors.append(_("Allowance and charge amounts must use the document currency."))

		if by_category is not None:
			category = _text(row, "cac:TaxCategory/cbc:ID")
			rate = _text(row, "cac:TaxCategory/cbc:Percent")
			if (
				len(_x(row, "cac:TaxCategory")) != 1
				or category not in ("S", "AE", "Z", "E", "O")
				or (category in ("S", "AE") and flt(rate) <= 0)
				or (category in ("Z", "E", "O") and flt(rate))
			):
				errors.append(_("Check the VAT category and rate of each document allowance or charge."))
				continue
			key = (category, flt(rate))
			by_category[key] = by_category.get(key, 0) + (value if is_charge else -value)
	return allowance, charge


def _check_lines(xml, line_tag: str, is_credit_note: bool) -> list[str]:
	errors = []
	lines = _x(xml, f"cac:{line_tag}")
	if not lines:
		return [_("The document has no lines.")]

	quantity_tag = "CreditedQuantity" if is_credit_note else "InvoicedQuantity"
	rate_to_aed = flt(_text(xml, "cac:TaxExchangeRate/cbc:CalculationRate")) or 1
	require_code = require_hsn_sac_code()
	for line in lines:
		number = _text(line, "cbc:ID")
		quantity = flt(_text(line, f"cbc:{quantity_tag}"))
		net = flt(_text(line, "cbc:LineExtensionAmount"))
		price = flt(_text(line, "cac:Price/cbc:PriceAmount"))
		base = flt(_text(line, "cac:Price/cbc:BaseQuantity")) or 1

		allowance, charge = adjustment_totals(line, errors=errors)
		if abs(net - (quantity * price / base - allowance + charge)) > TOLERANCE:
			errors.append(
				_(
					"Line {0}: the line amount {1} is not quantity times net price after line allowances and charges."
				).format(number, net)
			)

		category = _text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID")
		rate = _text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent")
		if not category:
			errors.append(_("Line {0}: the VAT category is missing.").format(number))
		if category == "Z" and flt(rate):
			errors.append(_("Line {0}: a zero rated line must have a 0% rate.").format(number))
		if category == "E" and not _text(
			line, "cac:Item/cac:ClassifiedTaxCategory/cbc:TaxExemptionReasonCode"
		):
			errors.append(_("Line {0}: an exempt line needs a VAT exemption reason code.").format(number))
		if category == "O" and rate:
			errors.append(_("Line {0}: an out of scope line must not carry a rate.").format(number))
		if category == "AE":
			errors += _check_reverse_charge_line(line, number)
		if category == "N" and not flt(rate):
			errors.append(_("Line {0}: a margin scheme line needs a rate above 0%.").format(number))
		if category == "S" and not flt(rate):
			errors.append(_("Line {0}: a standard rated line needs a rate above 0%.").format(number))

		if not _text(line, "cac:Item/cbc:Name") or not _text(line, "cac:Item/cbc:Description"):
			errors.append(_("Line {0}: the item name and description are required.").format(number))

		item_type = _text(line, "cac:Item/cac:CommodityClassification/cbc:CommodityCode")
		hs_codes = _x(line, "cac:Item/cac:CommodityClassification/cbc:ItemClassificationCode[@listID='HS']")
		sac_codes = _x(line, "cac:Item/cac:AdditionalItemIdentification/cbc:ID[@schemeID='SAC']")
		if require_code:
			if item_type in ("G", "B") and not hs_codes:
				errors.append(_("Line {0}: goods need an HS code (HSN/SAC Code on the Item).").format(number))
			if item_type in ("S", "B") and not sac_codes:
				errors.append(
					_("Line {0}: services need a service accounting code on the Item.").format(number)
				)

		if category != "E":
			extension_tax = _text(line, "cac:ItemPriceExtension/cac:TaxTotal/cbc:TaxAmount")
			extension_amount = _text(line, "cac:ItemPriceExtension/cbc:Amount")
			if not extension_tax or not extension_amount:
				errors.append(_("Line {0}: the AED line amount and VAT amount are required.").format(number))
			else:
				# The builder rounds the VAT in the document currency before converting it.
				# A reverse charge line states the rate but charges no VAT.
				vat = 0.0 if category in ("AE", "N") else flt(net * flt(rate) / 100, 2)
				if (
					abs(flt(extension_tax) - vat * rate_to_aed) > AED_TOLERANCE
					or abs(flt(extension_amount) - (net + vat) * rate_to_aed) > AED_TOLERANCE
				):
					errors.append(
						_("Line {0}: the AED line amount or VAT amount does not match the line.").format(
							number
						)
					)
		elif _x(line, "cac:ItemPriceExtension/cac:TaxTotal/cbc:TaxAmount"):
			errors.append(_("Line {0}: an exempt line must not carry a VAT amount.").format(number))

	return errors


def _check_reverse_charge_line(line, number: str) -> list[str]:
	"""A reverse charge line needs its type of goods (BTAE-09, ibr-006-ae) and the item's GTIN
	(ibr-174-ae)."""
	errors = []
	if (
		_text(line, "cac:Item/cac:CommodityClassification/cbc:NatureCode")
		not in REVERSE_CHARGE_NATURE_CODES.values()
	):
		errors.append(
			_("Line {0}: a reverse charge line needs a type of goods from the list.").format(number)
		)

	gtin = _text(line, f"cac:Item/cac:StandardItemIdentification/cbc:ID[@schemeID='{GTIN_SCHEME}']")
	if not gtin:
		errors.append(
			_(
				"Line {0}: a reverse charge line needs the item's GTIN: add a barcode of 8, 12, 13 or 14 digits with a correct check digit to the Item."
			).format(number)
		)

	return errors


def _check_totals(xml, line_tag: str) -> list[str]:
	errors = []
	lines = _x(xml, f"cac:{line_tag}")
	lines_total = sum(flt(_text(line, "cbc:LineExtensionAmount")) for line in lines)
	monetary = "cac:LegalMonetaryTotal/cbc:"
	if abs(flt(_text(xml, monetary + "LineExtensionAmount")) - lines_total) > TOLERANCE:
		errors.append(_("The sum of the line amounts does not match the invoice total."))

	# Line amounts already include line adjustments. Apply document amounts only to their VAT group.
	by_category: dict[tuple[str, float], float] = {}
	for line in lines:
		key = (
			_text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID"),
			flt(_text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent")),
		)
		by_category[key] = by_category.get(key, 0) + flt(_text(line, "cbc:LineExtensionAmount"))

	allowance, charge = adjustment_totals(xml, errors=errors, by_category=by_category)
	declared_allowance = _text(xml, monetary + "AllowanceTotalAmount")
	declared_charge = _text(xml, monetary + "ChargeTotalAmount")
	if (allowance and not declared_allowance) or abs(flt(declared_allowance) - allowance) > TOLERANCE:
		errors.append(_("The allowance total does not match the document allowances."))
	if (charge and not declared_charge) or abs(flt(declared_charge) - charge) > TOLERANCE:
		errors.append(_("The charge total does not match the document charges."))

	exclusive = flt(_text(xml, monetary + "TaxExclusiveAmount"))
	if abs(exclusive - (lines_total - allowance + charge)) > TOLERANCE:
		errors.append(
			_("The total excluding VAT is not the sum of the lines after document allowances and charges.")
		)

	subtotals = _x(xml, "cac:TaxTotal[cac:TaxSubtotal]/cac:TaxSubtotal")
	tax_total = flt(_text(xml, "cac:TaxTotal[cac:TaxSubtotal]/cbc:TaxAmount"))
	if abs(sum(flt(_text(s, "cbc:TaxAmount")) for s in subtotals) - tax_total) > TOLERANCE:
		errors.append(_("The VAT breakdown does not add up to the total VAT."))

	seen = set()
	for subtotal in subtotals:
		key = (
			_text(subtotal, "cac:TaxCategory/cbc:ID"),
			flt(_text(subtotal, "cac:TaxCategory/cbc:Percent")),
		)
		seen.add(key)
		taxable = flt(_text(subtotal, "cbc:TaxableAmount"))
		tax = flt(_text(subtotal, "cbc:TaxAmount"))
		if abs(taxable - by_category.get(key, 0)) > TOLERANCE:
			errors.append(
				_(
					"The taxable amount of category {0} is not the sum of its lines after document allowances and charges."
				).format(key[0])
			)
		expected_tax = 0 if key[0] in ("AE", "N") else taxable * key[1] / 100
		if abs(tax - expected_tax) > TOLERANCE:
			errors.append(_("A VAT breakdown amount does not equal its taxable amount times its rate."))

	if seen != set(by_category):
		errors.append(_("The VAT breakdown does not cover the categories of the lines."))

	inclusive = flt(_text(xml, monetary + "TaxInclusiveAmount"))
	if abs(exclusive + tax_total - inclusive) > TOLERANCE:
		errors.append(_("The total including VAT is not the total excluding VAT plus the VAT."))

	payable = flt(_text(xml, monetary + "PayableAmount"))
	rounding = flt(_text(xml, monetary + "PayableRoundingAmount"))
	prepaid = flt(_text(xml, monetary + "PrepaidAmount"))
	if abs(inclusive + rounding - prepaid - payable) > TOLERANCE:
		errors.append(
			_("The amount payable must equal the total including VAT plus rounding less prepaid amounts.")
		)

	return errors


def _check_currency(xml) -> list[str]:
	errors = []
	currency = _text(xml, "cbc:DocumentCurrencyCode")
	if currency == "AED":
		return errors

	if _text(xml, "cbc:TaxCurrencyCode") != "AED":
		errors.append(_("A document in {0} needs the tax currency AED.").format(currency))
	exchange = "cac:TaxExchangeRate"
	if not (
		_text(xml, f"{exchange}/cbc:SourceCurrencyCode") == currency
		and _text(xml, f"{exchange}/cbc:TargetCurrencyCode") == "AED"
		and flt(_text(xml, f"{exchange}/cbc:CalculationRate"))
	):
		errors.append(_("A document in {0} needs the exchange rate to AED.").format(currency))
	rate_text = _text(xml, f"{exchange}/cbc:CalculationRate")
	if "." in rate_text and len(rate_text.split(".")[1]) > 6:
		errors.append(_("The exchange rate can have at most six decimals."))
	rate = flt(rate_text)
	aed_tax = _x(xml, "cac:TaxTotal/cbc:TaxAmount[@currencyID='AED']")
	if not aed_tax:
		errors.append(_("The total VAT in AED is required."))
	else:
		tax_total = flt(_text(xml, "cac:TaxTotal[cac:TaxSubtotal]/cbc:TaxAmount"))
		if abs(flt(aed_tax[0].text) - tax_total * rate) > AED_TOLERANCE:
			errors.append(_("The total VAT in AED does not match the VAT times the exchange rate."))

	description = _text(
		xml,
		"cac:AdditionalDocumentReference[cbc:DocumentTypeCode='aedtotal-incl-vat']/cbc:DocumentDescription",
	)
	if not description:
		errors.append(_("The total including VAT in AED is required."))
	else:
		inclusive = flt(_text(xml, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount"))
		if abs(flt(description.replace("AED", "").strip()) - inclusive * rate) > AED_TOLERANCE:
			errors.append(
				_("The total including VAT in AED does not match the total times the exchange rate.")
			)

	return errors


def _check_conditional(xml, is_credit_note: bool, line_tag: str) -> list[str]:
	errors = []
	flags = _text(xml, "cbc:ProfileExecutionID")
	is_deemed = flags[1:2] == "1"
	buyer_endpoint = "cac:AccountingCustomerParty/cac:Party/cbc:EndpointID"
	if is_deemed:
		if _text(xml, f"{buyer_endpoint}[@schemeID='{ENDPOINT_SCHEME}']") != ENDPOINT_DEEMED_SUPPLY:
			errors.append(
				_("A deemed supply must use the buyer endpoint {0}:{1}.").format(
					ENDPOINT_SCHEME, ENDPOINT_DEEMED_SUPPLY
				)
			)
	elif _text(xml, buyer_endpoint) == ENDPOINT_DEEMED_SUPPLY:
		errors.append(
			_("Only a deemed supply can use the buyer endpoint {0}.").format(ENDPOINT_DEEMED_SUPPLY)
		)

	if is_credit_note:
		reason = _text(xml, "cac:DiscrepancyResponse/cbc:ResponseCode")
		if reason == "VD" and _x(xml, "cac:BillingReference"):
			errors.append(_("A volume discount must not include a preceding invoice reference."))
		if reason != "VD" and not _x(xml, "cac:BillingReference/cac:InvoiceDocumentReference/cbc:ID"):
			errors.append(_("A credit note must refer to the invoice it credits."))
		if reason not in CREDIT_REASONS:
			errors.append(
				_("A credit note needs a reason code from the list ({0}).").format(", ".join(CREDIT_REASONS))
			)
	else:
		# A deemed supply has no consideration, so it needs neither a due date nor payment means
		# (rules ibr-127-ae and ibr-191-ae).
		payable = flt(_text(xml, "cac:LegalMonetaryTotal/cbc:PayableAmount"))
		if payable > 0 and not _text(xml, "cbc:DueDate") and not is_deemed:
			errors.append(_("An invoice with an amount due needs a due date."))
		if not _x(xml, "cac:PaymentMeans/cbc:PaymentMeansCode") and not is_deemed:
			errors.append(_("The payment means are required."))

	has_reverse_charge = bool(_x(xml, "//cac:ClassifiedTaxCategory[cbc:ID='AE']"))
	if has_reverse_charge and not _text(
		xml, "cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID"
	):
		errors.append(_("A reverse charge supply needs the buyer's TRN."))

	line_categories = {
		_text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID")
		for line in _x(xml, "cac:InvoiceLine | cac:CreditNoteLine")
	}
	if flags[2:3] == "1" and line_categories != {"N"}:
		errors.append(_("Every line of a margin scheme invoice must be in the margin scheme category."))
	if "N" in line_categories and flags[2:3] != "1":
		errors.append(_("The margin scheme category can only be used on a margin scheme invoice."))
	if flags[:1] == "1" and not _text(xml, "cac:BuyerCustomerParty/cac:Party/cac:PartyIdentification/cbc:ID"):
		errors.append(_("A free trade zone supply needs the beneficiary ID."))
	if flags[3:4] == "1" and not _x(xml, "cac:InvoicePeriod"):
		errors.append(_("A summary invoice needs the invoice period."))
	if _text(xml, "cac:InvoicePeriod/cbc:DescriptionCode") == "OTH" and not _text(xml, "cbc:Note"):
		errors.append(_("Frequency of Billing set to Others requires an Invoice Note."))
	if flags[5:6] == "1":
		principal = _text(xml, "cac:SellerSupplierParty/cac:Party/cac:PartyIdentification/cbc:ID")
		if not re.fullmatch(PINT_TRN_PATTERN, principal):
			errors.append(_("The principal TRN must be 15 digits, starting with 1 and ending with 03."))
		elif principal == _text(
			xml, "cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID"
		):
			errors.append(_("The principal cannot be the seller."))
	if flags[6:7] == "1":
		for tag, what in (
			("StreetName", _("address line")),
			("CityName", _("city")),
			("CountrySubentity", _("emirate")),
		):
			if not _text(xml, f"cac:Delivery/cac:DeliveryLocation/cac:Address/cbc:{tag}"):
				errors.append(_("An e-commerce supply needs the delivery {0}.").format(what))

	if flags[7:8] == "1":
		address = "cac:Delivery/cac:DeliveryLocation/cac:Address"
		for tag, what in (
			("StreetName", _("address line")),
			("CityName", _("city")),
			("CountrySubentity", _("state or province")),
		):
			if not _text(xml, f"{address}/cbc:{tag}"):
				errors.append(_("An export needs the delivery {0}.").format(what))
		country = _text(xml, f"{address}/cac:Country/cbc:IdentificationCode")
		if not country:
			errors.append(_("An export needs the delivery country."))
		elif country == "AE":
			errors.append(_("An export must be delivered outside the UAE."))

	tax_point = _text(xml, "cbc:TaxPointDate")
	if tax_point and tax_point >= _text(xml, "cbc:IssueDate"):
		errors.append(_("The VAT point date must be before the issue date."))

	return errors


def raise_if_invalid(xml_bytes: bytes) -> None:
	errors = validate_xml(xml_bytes)
	if errors:
		from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError

		frappe.throw("<br>".join(errors), exc=EInvoiceError, title=_("Invalid E-Invoice"))
