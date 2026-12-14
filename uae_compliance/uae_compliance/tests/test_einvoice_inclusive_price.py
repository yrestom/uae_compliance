from erpnext.controllers.sales_and_purchase_return import make_return_doc
from lxml import etree

from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import to_payload
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase, _find, _text
from uae_compliance.uae_compliance.einvoice.validators import validate_xml


class TestInclusivePrice(EInvoiceTestCase):
	def inclusive_invoice(self, rows, **kwargs):
		return self.invoice(
			rows,
			taxes=[
				{
					"account_head": self.output,
					"charge_type": "On Net Total",
					"rate": 5,
					"description": "VAT",
					"included_in_print_rate": 1,
				}
			],
			**kwargs,
		)

	def assert_prices(self, doc, expected):
		xml, _, model = build_document(doc)
		self.assertEqual(validate_xml(xml), [])
		prices = _find(etree.fromstring(xml), ".//cac:Price")
		items = to_payload(model)["items"]
		self.assertEqual(len(prices), len(expected))
		for price, item, amounts in zip(prices, items, expected, strict=True):
			self.assertEqual(
				tuple(
					float(_text(price, key))
					for key in (
						"cac:AllowanceCharge/cbc:BaseAmount",
						"cac:AllowanceCharge/cbc:Amount",
						"cbc:PriceAmount",
					)
				),
				amounts,
			)
			self.assertEqual(
				tuple(item[key] for key in ("itemGrossPrice", "itemPriceDiscount", "itemNetPrice")), amounts
			)

	def test_mixed_invoice_and_return(self):
		doc = self.inclusive_invoice(
			[
				{"item_code": "_Test EInv Service", "rate": 787.50, "price_list_rate": 787.50, "qty": 2},
				{"item_code": "_Test EInv Zero", "rate": 100, "price_list_rate": 100, "vat_rate": 0},
			]
		)
		doc.items[0].qty = 1
		doc.save()
		doc.submit()
		doc.reload()
		self.assertEqual(doc.grand_total, 887.50)
		expected = [(750, 0, 750), (100, 0, 100)]
		self.assert_prices(doc, expected)
		credit = make_return_doc("Sales Invoice", doc.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.insert()
		self.assert_prices(credit, expected)

	def test_line_and_invoice_discounts(self):
		doc = self.inclusive_invoice(
			[
				{
					"item_code": "_Test EInv Service",
					"price_list_rate": 1050,
					"rate": 945,
					"discount_percentage": 10,
				},
			]
		)
		self.assert_prices(doc, [(1000, 100, 900)])
		doc.apply_discount_on = "Net Total"
		doc.discount_amount = 50
		doc.save()
		self.assert_prices(doc, [(1000, 150, 850)])

	def test_invoice_discount_only(self):
		doc = self.inclusive_invoice(
			[{"item_code": "_Test EInv Service", "price_list_rate": 1050, "rate": 1050}],
			apply_discount_on="Grand Total",
			discount_amount=105,
		)
		self.assert_prices(doc, [(1000, 100, 900)])

	def test_rounding_in_invoice_currency(self):
		doc = self.inclusive_invoice(
			[{"item_code": "_Test EInv Service", "rate": 99.90, "price_list_rate": 99.90}],
			currency="USD",
			conversion_rate=3.6725,
		)
		self.assert_prices(doc, [(95.14, 0, 95.14)])

	def test_exclusive_list_rate_is_already_before_vat(self):
		doc = self.invoice(
			[
				{
					"item_code": "_Test EInv Service",
					"price_list_rate": 1050,
					"rate": 945,
					"discount_percentage": 10,
				}
			]
		)
		self.assert_prices(doc, [(1050, 105, 945)])
