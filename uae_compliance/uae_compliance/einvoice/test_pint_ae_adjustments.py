"""Allowances and charges belong to the price, line, or document where they occur."""

from lxml import etree

from uae_compliance.uae_compliance.einvoice.pint_ae_builder import _add
from uae_compliance.uae_compliance.einvoice.test_pint_ae import _find, _text
from uae_compliance.uae_compliance.einvoice.test_pint_ae_cases import CasesTestCase
from uae_compliance.uae_compliance.einvoice.validators import validate_xml


def _adjustment(node, amount, *, charge=False, category=None, rate=None):
	row = _add(node, "cac", "AllowanceCharge")
	_add(row, "cbc", "ChargeIndicator", "true" if charge else "false")
	_add(row, "cbc", "Amount", amount, currencyID="AED")
	if category:
		tax = _add(row, "cac", "TaxCategory")
		_add(tax, "cbc", "ID", category)
		if rate is not None:
			_add(tax, "cbc", "Percent", rate)
	return row


class TestAdjustments(CasesTestCase):
	def test_line_allowance_and_charge_use_the_net_price_once(self):
		xml = self.xml(self.invoice([{"item_code": "_Test EInv Service", "rate": 10, "qty": 2}]))
		line = _find(xml, "cac:InvoiceLine")[0]
		_find(line, "cac:Price/cbc:PriceAmount")[0].text = "11"
		_find(line, "cac:Price/cac:AllowanceCharge/cbc:BaseAmount")[0].text = "12"
		_find(line, "cac:Price/cac:AllowanceCharge/cbc:Amount")[0].text = "1"
		_adjustment(line, 2)
		self.assertEqual(validate_xml(etree.tostring(xml)), [])  # 2 x 11 - 2 = 20

		_adjustment(line, 1, charge=True)
		self.assertIn("quantity times net price", " ".join(validate_xml(etree.tostring(xml))))
		_adjustment(line, 1)
		self.assertEqual(validate_xml(etree.tostring(xml)), [])

	def test_document_discount_reduces_the_vat_basis_only(self):
		xml = self.xml(self.invoice([{"item_code": "_Test EInv Service", "rate": 400.50}]))
		_adjustment(xml, 20, category="S", rate=5)
		total = _find(xml, "cac:LegalMonetaryTotal")[0]
		_add(total, "cbc", "AllowanceTotalAmount", 20, currencyID="AED")
		_find(total, "cbc:TaxExclusiveAmount")[0].text = "380.50"
		_find(total, "cbc:TaxInclusiveAmount")[0].text = "399.53"
		_find(total, "cbc:PayableAmount")[0].text = "399.53"
		for rounding in _find(total, "cbc:PayableRoundingAmount"):
			total.remove(rounding)
		_find(xml, "cac:TaxTotal/cac:TaxSubtotal/cbc:TaxableAmount")[0].text = "380.50"
		_find(xml, "cac:TaxTotal/cac:TaxSubtotal/cbc:TaxAmount")[0].text = "19.03"
		_find(xml, "cac:TaxTotal/cbc:TaxAmount")[0].text = "19.03"
		self.assertEqual(validate_xml(etree.tostring(xml)), [])

		_find(xml, "cac:AllowanceCharge/cac:TaxCategory/cbc:Percent")[0].text = "10"
		self.assertIn("taxable amount", " ".join(validate_xml(etree.tostring(xml))))

	def test_credit_note_charges_and_allowances_are_summed_separately(self):
		xml = self.xml(self.credit_note_of(self.invoice(submit=True)))
		total = _find(xml, "cac:LegalMonetaryTotal")[0]
		_adjustment(xml, 10, category="S", rate=5)
		_adjustment(xml, 5, category="S", rate=5)
		_adjustment(xml, 15, charge=True, category="S", rate=5)
		_add(total, "cbc", "AllowanceTotalAmount", 15, currencyID="AED")
		charge = _add(total, "cbc", "ChargeTotalAmount", 15, currencyID="AED")
		_add(total, "cbc", "PayableRoundingAmount", "0.01", currencyID="AED")
		_find(total, "cbc:PayableAmount")[0].text = "1050.01"
		self.assertEqual(validate_xml(etree.tostring(xml)), [])
		charge.text = "14"
		self.assertIn("charge total", " ".join(validate_xml(etree.tostring(xml))))

	def test_matching_totals_do_not_hide_the_wrong_vat_allocation(self):
		xml = self.xml(
			self.invoice(
				[
					{"item_code": "_Test EInv Service", "rate": 100},
					{"item_code": "_Test EInv Zero", "rate": 100, "vat_rate": 0},
				]
			)
		)
		_adjustment(xml, 10, category="Z", rate=0)
		_adjustment(xml, 10, charge=True, category="S", rate=5)
		total = _find(xml, "cac:LegalMonetaryTotal")[0]
		_add(total, "cbc", "AllowanceTotalAmount", 10, currencyID="AED")
		_add(total, "cbc", "ChargeTotalAmount", 10, currencyID="AED")
		errors = " ".join(validate_xml(etree.tostring(xml)))
		self.assertIn("taxable amount of category S", errors)
		self.assertIn("taxable amount of category Z", errors)

	def test_ambiguous_document_adjustments_are_not_assumed(self):
		xml = self.xml(self.invoice())
		row = _adjustment(xml, 0, category="S")
		self.assertIn("VAT category and rate", " ".join(validate_xml(etree.tostring(xml))))
		_find(row, "cbc:Amount")[0].text = ""
		self.assertIn("indicator and amount", " ".join(validate_xml(etree.tostring(xml))))

	def test_microvista_discount_is_already_in_the_price(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "price_list_rate": 100, "rate": 100, "qty": 2}],
			apply_discount_on="Net Total",
			discount_amount=10,
		)
		xml = self.xml(doc)
		self.assertEqual(_text(xml, "cac:InvoiceLine/cac:Price/cac:AllowanceCharge/cbc:Amount"), "5")
		self.assertEqual(_text(xml, "cac:InvoiceLine/cbc:LineExtensionAmount"), "190.00")
		self.assertEqual(validate_xml(etree.tostring(xml), provider="Microvista"), [])
