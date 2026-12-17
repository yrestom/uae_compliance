"""Buyer identity and reporting addresses for outgoing UAE invoices."""

from frappe import _
from frappe.utils import getdate

from uae_compliance.uae_compliance.constants import DEFAULT_TIN_RE, DEFAULT_TRN_RE
from uae_compliance.uae_compliance.constants.pint_ae import (
	ENDPOINT_BUYER_NOT_ON_NETWORK,
	ENDPOINT_DEEMED_SUPPLY,
	ENDPOINT_EXPORT,
	ENDPOINT_SCHEME,
)


def valid_uae_tin(value: str | None) -> str | None:
	"""A UAE reporting address is not a tax identifier, even in an older queued request."""
	return value if DEFAULT_TIN_RE.fullmatch(value or "") else None


def buyer_trn(customer) -> str | None:
	"""A number retained after deregistration is no longer a buyer VAT identifier."""
	if (
		customer.get("customer_type") == "Company"
		and customer.get("uae_compliance_uae_vat_registered") == "No"
	):
		return None
	return customer.get("uae_trn")


def buyer_endpoint(customer, *, is_export, is_deemed, posting_date) -> str:
	"""Route by delivery and the buyer's registration on the invoice posting date."""
	if is_deemed:
		return ENDPOINT_DEEMED_SUPPLY

	tin = valid_uae_tin(customer.get("uae_tin"))
	if customer.get("customer_type") != "Company":
		# The new registration questions apply to Company customers only.
		return tin or (ENDPOINT_EXPORT if is_export else ENDPOINT_BUYER_NOT_ON_NETWORK)

	if customer.get("uae_compliance_peppol_registered") != "No":
		return tin or ""
	if is_export:
		return ENDPOINT_EXPORT

	status = customer.get("uae_compliance_einvoicing_status")
	if status == "Not subject" and (customer.get("uae_compliance_non_applicability_reason") or "").strip():
		return ENDPOINT_BUYER_NOT_ON_NETWORK

	start = customer.get("uae_compliance_mandatory_from")
	if status == "Required from date" and start and posting_date and getdate(posting_date) < getdate(start):
		return ENDPOINT_BUYER_NOT_ON_NETWORK
	return ""


def buyer_issues(
	customer, *, is_export, is_deemed, is_commercial, posting_date, is_microvista
) -> list[tuple[str, str]]:
	"""Invoice-specific buyer requirements in addition to the Customer master rules."""
	issues = []
	endpoint = buyer_endpoint(customer, is_export=is_export, is_deemed=is_deemed, posting_date=posting_date)
	# Missing answers, reason and date are already reported by customer_issues.
	if (
		is_export is False
		and customer.get("uae_compliance_peppol_registered") == "No"
		and customer.get("uae_compliance_einvoicing_status") == "Required from date"
		and customer.get("uae_compliance_mandatory_from")
		and not endpoint
	):
		issues.append(
			(
				"uae_compliance_peppol_registered",
				_(
					"The posting date is on or after Mandatory From. Confirm Peppol Registered and enter the buyer's TIN (Peppol) for domestic delivery."
				),
			)
		)

	tin = valid_uae_tin(customer.get("uae_tin"))
	if customer.get("uae_tin") and not tin:
		issues.append(
			(
				"uae_tin",
				_(
					"Enter a genuine 10-digit UAE TIN starting with 1. A reporting address cannot replace a TIN."
				),
			)
		)
	trn = buyer_trn(customer)
	if trn and not DEFAULT_TRN_RE.fullmatch(trn):
		issues.append(("uae_trn", _("Enter a 15-digit UAE TRN starting with 1 and ending with 03.")))

	if is_microvista:
		issues.extend(
			microvista_identity_issues(
				is_export=is_export,
				is_commercial=is_commercial,
				endpoint=endpoint,
				tin=tin,
				trn=trn,
				legal_id=customer.get("uae_legal_registration_id"),
			)
		)
	return issues


def microvista_identity_issues(
	*, is_export, is_commercial, endpoint, tin, trn, legal_id, scheme=ENDPOINT_SCHEME
) -> list[tuple[str, str]]:
	"""Check the same buyer identity on drafts and on rebuilt outgoing documents."""
	issues = []
	if is_commercial and not (legal_id or "").strip():
		issues.append(
			(
				"uae_legal_registration_id",
				_("Enter Legal Registration ID for a commercial invoice or commercial credit note."),
			)
		)
	# IBR-135-AE tests the buyer's 0235 address. An off-network TIN can identify the
	# party independently of the reporting address. Delivery may still be unset on preview.
	if (
		is_export is False
		and scheme == ENDPOINT_SCHEME
		and not valid_uae_tin(endpoint)
		and not valid_uae_tin(tin)
		and not trn
	):
		issues.append(
			(
				"uae_trn",
				_(
					"Domestic delivery requires a verified UAE TRN with UAE VAT Registered set to Yes, or a UAE TIN. For a foreign identifier, confirm the scheme with Microvista. Do not enter it in the UAE fields."
				),
			)
		)
	return issues
