from itertools import product

from frappe.tests import UnitTestCase

from uae_compliance.uae_compliance.overrides.party import customer_issues
from uae_compliance.uae_compliance.utils.company import UAE


class TestBuyerRequirements(UnitTestCase):
	def test_business_buyer_matrix(self):
		for category, country, vat, peppol in product(
			("B2B", "B2G"), (UAE, "Oman"), ("Yes", "No"), ("Yes", "No")
		):
			with self.subTest(category=category, country=country, vat=vat, peppol=peppol):
				buyer = {
					"customer_type": "Company",
					"uae_buyer_category": category,
					"uae_compliance_uae_vat_registered": vat,
					"uae_compliance_peppol_registered": peppol,
					"customer_primary_address": "HQ",
					"uae_compliance_einvoicing_status": "Not subject",
					"uae_compliance_non_applicability_reason": "Confirmed by accounting",
				}
				missing = {name for name, _ in customer_issues(buyer, primary_countries={"HQ": country})}
				self.assertEqual("uae_trn" in missing, vat == "Yes")
				self.assertEqual("uae_tin" in missing, peppol == "Yes")
				self.assertEqual(
					"uae_legal_registration_id" in missing, country == UAE and (vat, peppol) != ("Yes", "No")
				)

	def test_no_business_requirements_for_other_buyers(self):
		for customer_type, category in (("Individual", None), ("Partnership", None), ("Company", "B2C")):
			with self.subTest(customer_type=customer_type):
				self.assertFalse(
					customer_issues({"customer_type": customer_type, "uae_buyer_category": category})
				)

	def test_status_evidence_for_off_network_buyers(self):
		buyer = {
			"customer_type": "Company",
			"uae_buyer_category": "B2B",
			"customer_primary_address": "HQ",
			"uae_compliance_uae_vat_registered": "No",
			"uae_compliance_peppol_registered": "No",
		}

		def missing():
			return [key for key, _ in customer_issues(buyer, primary_countries={"HQ": "Oman"})]

		self.assertEqual(missing(), ["uae_compliance_einvoicing_status"])
		buyer.update(
			uae_compliance_einvoicing_status="Not subject", uae_compliance_non_applicability_reason="  "
		)
		self.assertEqual(missing(), ["uae_compliance_non_applicability_reason"])
		buyer.update(uae_compliance_non_applicability_reason="Foreign buyer")
		self.assertFalse(missing())
		buyer.update(uae_compliance_einvoicing_status="Required from date")
		self.assertEqual(missing(), ["uae_compliance_mandatory_from"])
		buyer.update(uae_compliance_mandatory_from="2025-01-01")
		self.assertFalse(missing())
