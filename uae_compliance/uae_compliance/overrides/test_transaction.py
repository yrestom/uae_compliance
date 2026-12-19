import frappe
from erpnext.buying.doctype.purchase_order import purchase_order
from erpnext.selling.doctype.sales_order import sales_order
from frappe.tests.utils import FrappeTestCase, change_settings

from uae_compliance.tests import (
	configure_vat_settings,
	get_rate_template,
	get_uae_test_company,
	make_address,
	make_customer,
	make_item,
)


class TestTransaction(FrappeTestCase):
	def _sales_order(self, item, **kwargs):
		make_customer("_Test UAE Customer")
		return frappe.get_doc(
			{
				"doctype": "Sales Order",
				"company": get_uae_test_company(),
				"customer": "_Test UAE Customer",
				"transaction_date": frappe.utils.today(),
				"delivery_date": frappe.utils.add_days(frappe.utils.today(), 3),
				"items": [{"item_code": item, "qty": 1, "rate": 100}],
				**kwargs,
			}
		)

	def test_item_tax_follows_sales_order_to_invoice(self):
		order = self._sales_order(make_item("_Test Order Item").name, uae_emirate="Dubai")
		output, _ = configure_vat_settings(order.company)
		self.check_mapped_tax(order, output, sales_order.make_sales_invoice)

	def test_item_tax_follows_purchase_order_to_invoice(self):
		company = get_uae_test_company()
		_, input_account = configure_vat_settings(company)
		supplier = frappe.get_doc(doctype="Supplier", supplier_name="_Test Order Supplier").insert()
		order = frappe.get_doc(
			doctype="Purchase Order",
			company=company,
			supplier=supplier.name,
			transaction_date=frappe.utils.today(),
			schedule_date=frappe.utils.today(),
			items=[dict(item_code=make_item("_Test Order Item").name, qty=1, rate=100)],
		)
		self.check_mapped_tax(order, input_account, purchase_order.make_purchase_invoice)

	def check_mapped_tax(self, order, account, make_invoice):
		frappe.db.savepoint("order_item_tax")
		self.addCleanup(frappe.db.rollback, save_point="order_item_tax")
		order.items[0].item_tax_template = get_rate_template(order.company, account, 5)
		with change_settings("Accounts Settings", {"add_taxes_from_item_tax_template": 1}):
			order.insert().submit().reload()
		self.assertTrue(order.taxes[0].uae_compliance_from_item_tax_template)
		invoice = make_invoice(order.name)
		if invoice.doctype == "Purchase Invoice":
			invoice.bill_no = "ORDER-VAT"
		invoice.insert().submit().reload()
		self.assertTrue(invoice.taxes[0].uae_compliance_from_item_tax_template)
		self.assertEqual((invoice.taxes[0].tax_amount, invoice.grand_total), (5, 105))

	def test_defaults_from_item_master(self):
		item = make_item("_Test Exempt Item", "Exempt")
		doc = self._sales_order(item.name)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Exempt")

	def test_defaults_to_standard_rated_when_vat_is_charged(self):
		output, _input = configure_vat_settings(get_uae_test_company())
		item = make_item("_Test Plain Item")
		doc = self._sales_order(
			item.name,
			taxes=[{"charge_type": "On Net Total", "account_head": output, "rate": 5, "description": "VAT"}],
		)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")

	def test_defaults_to_zero_rated_when_no_vat_is_charged(self):
		configure_vat_settings(get_uae_test_company())
		item = make_item("_Test Plain Item")
		doc = self._sales_order(item.name)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Zero Rated")

	def test_designated_zone_address_never_auto_zero_rates(self):
		zone = frappe.get_all("UAE Designated Zone", pluck="name", limit=1)[0]
		address = make_address(
			"_Test Zone Addr",
			"United Arab Emirates",
			customer="_Test UAE Customer",
			uae_designated_zone=zone,
			uae_emirate="Dubai",
		)
		output, _input = configure_vat_settings(get_uae_test_company())
		item = make_item("_Test Zone Item")
		doc = self._sales_order(
			item.name,
			customer_address=address.name,
			taxes=[{"charge_type": "On Net Total", "account_head": output, "rate": 5, "description": "VAT"}],
		)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")
