import frappe
from lxml import etree

from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import to_payload
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase, _find
from uae_compliance.uae_compliance.einvoice.validators import validate_xml


class TestDeemedSupply(EInvoiceTestCase):
	def test_reporting_endpoint_preserves_the_buyer_identity(self):
		for tin in ("1987654321", ""):
			with self.subTest(tin=tin):
				frappe.db.set_value("Customer", "_Test UAE Customer", "uae_tin", tin)
				doc = self.invoice(
					[{"item_code": "_Test EInv Service", "rate": 7500}], uae_is_deemed_supply=1
				)
				xml, _, model = build_document(doc)
				self.assertEqual(validate_xml(xml), [])
				root = etree.fromstring(xml)
				endpoint = _find(root, "cac:AccountingCustomerParty/cac:Party/cbc:EndpointID")[0]
				self.assertEqual((endpoint.get("schemeID"), endpoint.text), ("0235", "9900000097"))
				self.assertFalse(_find(root, "cbc:DueDate | cac:PaymentMeans"))

				payload = to_payload(model)
				buyer = payload["buyer"]
				self.assertEqual(buyer["electronicAddressSchemeIdentifier"], "0235")
				self.assertEqual(buyer["electronicAddress"], "9900000097")
				self.assertEqual(buyer.get("tin"), tin or None)
				self.assertEqual(buyer.get("identifier"), tin or None)
				self.assertEqual(buyer.get("buyerSchemeIdentifier"), "0235" if tin else None)
				self.assertEqual(buyer["vatIdentifier"], "134567890123003")
				self.assertEqual(buyer["legalRegistrationIdentifier"], "112345679000001")
				self.assertEqual(payload["payment"], [])
				self.assertEqual(payload["invoiceDetail"]["invoiceTotalAmountWithTax"], 7875)
				self.assertEqual(frappe.db.get_value("Customer", doc.customer, "uae_tin"), tin)

	def test_deemed_flag_and_reporting_address_must_agree(self):
		xml, _, _ = build_document(self.invoice(uae_is_deemed_supply=1))
		root = etree.fromstring(xml)
		endpoint = _find(root, "cac:AccountingCustomerParty/cac:Party/cbc:EndpointID")[0]
		for scheme, address in (("0235", "1987654321"), ("0235", "9900000098"), ("9999", "9900000097")):
			endpoint.set("schemeID", scheme)
			endpoint.text = address
			self.assertTrue(any("9900000097" in e for e in validate_xml(etree.tostring(root))))

		ordinary, _, model = build_document(self.invoice())
		self.assertEqual(to_payload(model)["buyer"]["electronicAddress"], "1987654321")
		wrong = ordinary.replace(b">1987654321<", b">9900000097<")
		self.assertTrue(any("9900000097" in e for e in validate_xml(wrong)))
