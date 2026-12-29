from unittest import TestCase

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.test_uae_inbound_invoice import purchase_detail
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import _source_issues
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import read_purchase
from uae_compliance.uae_compliance.einvoice.inbound import parse_document
from uae_compliance.uae_compliance.einvoice.inbound_purchase import purchase_warnings
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import NAMESPACES, ROOTS
from uae_compliance.uae_compliance.tests.test_inbound_debit_note import debit, purchase, receive_credit
from uae_compliance.uae_compliance.tests.test_inbound_purchase import PI, PR, draft, make_source
from uae_compliance.uae_compliance.tests.test_inbound_uom import box_setup


class TestAdjustmentSources(TestCase):
	def test_ubl_separates_document_line_and_price(self):
		def adjustment(amount, charge="false"):
			return f"""<cac:AllowanceCharge><cbc:ChargeIndicator>{charge}</cbc:ChargeIndicator>
				<cbc:Amount>{amount}</cbc:Amount></cac:AllowanceCharge>"""

		xml = f"""<Invoice xmlns="{ROOTS['Invoice']}" xmlns:cac="{NAMESPACES['cac']}" xmlns:cbc="{NAMESPACES['cbc']}">
			{adjustment(4.5)}{adjustment(2.5)}{adjustment(3, 'true')}
			<cac:LegalMonetaryTotal><cbc:PayableRoundingAmount>0.01</cbc:PayableRoundingAmount></cac:LegalMonetaryTotal>
			<cac:InvoiceLine>{adjustment(2)}
				<cac:Price><cbc:PriceAmount>11</cbc:PriceAmount>{adjustment(1)}</cac:Price>
			</cac:InvoiceLine>
		</Invoice>"""
		source = parse_document(xml.encode())["preparation"]
		self.assertEqual((source["document_allowance"], source["document_charge"]), (7, 3))
		self.assertEqual(source["rounding_amount"], 0.01)
		line = source["items"][0]
		self.assertEqual((line["price"], line["allowance_amount"], line["charge_amount"]), ("11", 2, 0))

	def test_microvista_no_inference_or_double_counting(self):
		detail = purchase_detail()
		row = {"invoiceMasterId": "ref-42"}
		totals = detail["InvoiceDetail"]
		totals.update(SUMofDocumentLevelallowances=None, PaidAmount=945, AmountDueForPayment=0)
		document = read_purchase(row, detail)
		self.assertFalse(document.preparation.get("document_allowance"))
		self.assertFalse(list(_source_issues(document.model, document.preparation)))
		detail["Invoice"]["SumOfAllowancesOnDocumentLevel"] = 25
		totals.update(
			SUMofDocumentLevelallowances="25.00",
			SUMofDocumentLevelcharges=5,
			InvoiceDetailDocuments=[
				{
					"AllowancesOnDocumentLevel": 10,
					"DocumentLevelAllowanceVatCategory": "S",
					"DocumentLevelAllowanceVatRate": 5,
				},
				{"AllowancesOnDocumentLevel": 15},
				{"ChargesOnDocumentLevel": 5},
			],
			InvoiceTotalAmountWithoutTax=880,
			InvoiceTotalTaxAmount=44,
			InvoiceTotalAmountWithTax=924,
			PaidAmount=924,
		)
		document = read_purchase(row, detail)
		self.assertEqual(document.preparation["document_allowance"], 25)
		self.assertEqual(document.preparation["document_charge"], 5)
		self.assertFalse(list(_source_issues(document.model, document.preparation)))
		totals["InvoiceDetailDocuments"][0]["DocumentLevelAllowanceVatCategory"] = "Z"
		document = read_purchase(row, detail)
		self.assertTrue(list(_source_issues(document.model, document.preparation)))
		del totals["InvoiceDetailDocuments"]
		for value in (0, 20, "invalid", -25):
			totals["SUMofDocumentLevelallowances"] = value
			document = read_purchase(row, detail)
			self.assertTrue(list(_source_issues(document.model, document.preparation)))


def adjust(document, allowance=0, charge=0):
	document.preparation.update(document_allowance=allowance, document_charge=charge)
	net = document.model["taxable"] - allowance + charge
	tax = flt(net * 0.05, 2)
	document.model.update(taxable=net, tax_total=tax, payable=net + tax)


class TestInboundAdjustments(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("inbound_adjustments")
		self.addCleanup(frappe.db.rollback, save_point="inbound_adjustments")

	def test_native_rounding_and_supplier_amounts(self):
		def discount(order, document):
			adjust(document, allowance=20)
			document.model.update(tax_total=19.03, payable=399.53)

		source = make_source(rate=200.25, before_fetch=discount)
		bill = draft(source, PI)
		self.assertEqual((bill.apply_discount_on, bill.discount_amount), ("Net Total", 20))
		self.assertEqual((bill.items[0].rate, bill.net_total), (200.25, 380.5))
		self.assertEqual(
			(source.items[0].net_amount, source.tax_amount, source.grand_total), (400.5, 19.03, 399.53)
		)
		warnings = purchase_warnings(source, bill)
		self.assertFalse(
			any(
				"VAT on supplier lines" in warning or "supplier net amount" in warning for warning in warnings
			)
		)
		self.assertEqual(any("Grand Total" in warning for warning in warnings), bill.grand_total != 399.53)

	def test_receipt_and_bill_apply_once_after_unit_conversion(self):
		def discount(order, document):
			box_setup(order, document)
			adjust(document, allowance=20)

		source = make_source(qty=10, rate=120, order_qty=240, order_rate=5, before_fetch=discount)
		receipt = draft(source, PR).insert().submit().reload()
		bill = draft(source, PI).insert().submit().reload()
		for target in (receipt, bill):
			self.assertEqual((target.items[0].qty, target.items[0].rate), (240, 5))
			self.assertEqual((target.discount_amount, target.net_total, target.grand_total), (20, 1180, 1239))
		self.assertEqual(bill.items[0].pr_detail, receipt.items[0].name)
		self.assertEqual(source.reload().status, "Completed")

	def test_charge_and_line_allowance_are_applied_at_different_levels(self):
		def charge(order, document):
			document.preparation["items"][0].update(price=11, allowance_amount=2)
			adjust(document, charge=4)

		source = make_source(rate=10, before_fetch=charge)
		bill = draft(source, PI).insert().submit().reload()
		self.assertEqual(
			(bill.items[0].rate, bill.discount_amount, bill.net_total, bill.grand_total), (10, -4, 24, 25.2)
		)
		self.assertEqual((source.items[0].price, source.document_charge), (11, 4))

	def test_no_full_discount_on_partial_receipt_or_manually_changed_draft(self):
		source = make_source(before_fetch=lambda order, document: adjust(document, allowance=20))
		receipt = draft(source, PR)
		receipt.items[0].qty = receipt.items[0].received_qty = 1
		self.assertRaisesRegex(frappe.ValidationError, "partial receipt", receipt.insert)
		bill = draft(source, PI)
		bill.discount_amount = 0
		self.assertRaisesRegex(frappe.ValidationError, "document allowance", bill.insert)

	def test_inconsistent_supplier_totals_need_review(self):
		def discount(order, document):
			document.preparation["document_allowance"] = 20

		source = make_source(before_fetch=discount)
		self.assertIn("totals", source.source_issue)
		self.assertRaises(frappe.ValidationError, draft, source, PI)

	def test_mixed_categories_need_review(self):
		def discount(order, document):
			document.preparation["items"][1].update(tax_category="Z", tax_rate=0, tax_amount=0)
			adjust(document, allowance=20)

		source = make_source(split=True, before_fetch=discount)
		self.assertIn("VAT categories", source.source_issue)
		self.assertRaises(frappe.ValidationError, draft, source, PI)

	def test_partial_credit_reverses_the_original_adjusted_rate(self):
		source = make_source(before_fetch=lambda order, document: adjust(document, allowance=20))
		bill = purchase(source).insert().submit().reload()
		credit = receive_credit(source, allowance=10)
		note = debit(credit).insert().submit().reload()
		self.assertEqual((note.return_against, note.items[0].qty), (bill.name, -1))
		self.assertEqual((note.discount_amount, note.net_total, note.grand_total), (-10, -440, -462))
		self.assertEqual(bill.reload().grand_total, 924)
