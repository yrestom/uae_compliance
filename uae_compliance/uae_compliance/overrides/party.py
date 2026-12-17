import frappe
from frappe import _

from uae_compliance.uae_compliance.utils.company import UAE
from uae_compliance.uae_compliance.utils.trn import validate_tin, validate_trn


def validate_trn_and_tin(doc, method=None):
	doc.uae_trn = validate_trn(doc.uae_trn, label=f"{doc.doctype} TRN")
	doc.uae_tin = validate_tin(doc.uae_tin, label=f"{doc.doctype} TIN")
	if doc.doctype == "Customer":
		# ERPNext creates the linked Address from these transient inputs in on_update.
		creating_address = doc.is_new() and bool(doc.get("address_line1"))
		issues = customer_issues(doc, creating_address=creating_address)
	else:
		issues = _registration_issues(doc)
	if issues:
		frappe.throw(
			"<br>".join(reason for _, reason in issues), title=_("Missing {0} Details").format(_(doc.doctype))
		)


def is_business_buyer(customer) -> bool:
	return customer.get("customer_type") == "Company" and customer.get("uae_buyer_category") in ("B2B", "B2G")


def customer_issues(customer, *, creating_address=False, primary_countries=None) -> list[tuple[str, str]]:
	"""Return the Customer fields missing at save, during invoicing or in the master data report."""
	issues = []
	if customer.get("customer_type") == "Company" and not customer.get("uae_buyer_category"):
		issues.append(("uae_buyer_category", _("Select Buyer Category for a Company customer.")))

	if is_business_buyer(customer):
		address = customer.get("customer_primary_address")
		country = None
		if creating_address:
			country = customer.get("country")
		elif not address:
			issues.append(
				("customer_primary_address", _("Set Customer Primary Address for a B2B or B2G customer."))
			)
		elif primary_countries is not None:
			country = primary_countries.get(address)
		else:
			country = frappe.db.get_value("Address", address, "country")

		vat = customer.get("uae_compliance_uae_vat_registered")
		peppol = customer.get("uae_compliance_peppol_registered")
		if vat not in ("Yes", "No"):
			issues.append(
				(
					"uae_compliance_uae_vat_registered",
					_("Answer UAE VAT Registered for a B2B or B2G customer."),
				)
			)
		elif vat == "Yes" and not customer.get("uae_trn"):
			issues.append(("uae_trn", _("Enter TRN for a customer registered for UAE VAT.")))
		if peppol not in ("Yes", "No"):
			issues.append(
				("uae_compliance_peppol_registered", _("Answer Peppol Registered for a B2B or B2G customer."))
			)
		elif peppol == "Yes" and not customer.get("uae_tin"):
			issues.append(("uae_tin", _("Enter TIN (Peppol) for a customer registered on Peppol.")))
		elif peppol == "No":
			issues.extend(_off_network_issues(customer))

		if (
			country == UAE
			and (vat == "No" or peppol == "Yes")
			and not (customer.get("uae_legal_registration_id") or "").strip()
		):
			issues.append(
				(
					"uae_legal_registration_id",
					_(
						"Enter Legal Registration ID for a UAE buyer without UAE VAT registration or registered on Peppol."
					),
				)
			)

	return issues + _registration_issues(customer)


def _off_network_issues(customer) -> list[tuple[str, str]]:
	status = customer.get("uae_compliance_einvoicing_status")
	if status == "Not subject":
		if not (customer.get("uae_compliance_non_applicability_reason") or "").strip():
			return [
				(
					"uae_compliance_non_applicability_reason",
					_("Enter Reason for Non-Applicability for a buyer not subject to UAE e-invoicing."),
				)
			]
	elif status == "Required from date":
		if not customer.get("uae_compliance_mandatory_from"):
			return [
				(
					"uae_compliance_mandatory_from",
					_("Enter Mandatory From to confirm when UAE e-invoicing becomes required."),
				)
			]
	else:
		return [
			(
				"uae_compliance_einvoicing_status",
				_("Select UAE E-Invoicing Status for a buyer not registered on Peppol."),
			)
		]
	return []


def _registration_issues(doc) -> list[tuple[str, str]]:
	issues = []
	registration_type = doc.get("uae_legal_registration_type")
	if doc.get("uae_legal_registration_id") and not registration_type:
		issues.append(
			(
				"uae_legal_registration_type",
				_("Set the Legal Registration Type for the Legal Registration ID."),
			)
		)
	if registration_type == "Trade License" and not (doc.get("uae_licence_authority") or "").strip():
		issues.append(("uae_licence_authority", _("Set the Licence Issuing Authority for a Trade License.")))
	if registration_type == "Passport" and not doc.get("uae_passport_country"):
		issues.append(("uae_passport_country", _("Set the Passport Issuing Country for a Passport.")))
	return issues
