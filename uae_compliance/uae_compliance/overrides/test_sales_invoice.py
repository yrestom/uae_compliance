from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests.utils import FrappeTestCase, change_settings

from uae_compliance.tests import (
	configure_vat_settings,
	disable_einvoicing,
	enable_einvoicing,
	get_customer_address,
	get_uae_test_company,
	make_address,
	make_customer,
	make_einvoice_item,
	make_item,
	make_sales_invoice,
	setup_einvoice_masters,
)


class TestSalesInvoice(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		self.output, self.input = configure_vat_settings(self.company)
		self.standard = make_item("_Test Std Item")
		self.zero = make_item("_Test Zero Item", "Zero Rated")

	def _template(self, category, rate=0):
		name = f"_Test SI {category} - {frappe.get_cached_value('Company', self.company, 'abbr')}"
		if frappe.db.exists("Item Tax Template", name):
			return frappe.get_doc("Item Tax Template", name)

		return frappe.get_doc(
			{
				"doctype": "Item Tax Template",
				"title": f"_Test SI {category}",
				"company": self.company,
				"uae_vat_category": category,
				"taxes": [{"tax_type": self.output, "tax_rate": rate}],
			}
		).insert()

	def test_blank_category_defaults_to_standard_rated(self):
		doc = make_sales_invoice([{"item_code": self.standard.name}])
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")

	def test_category_from_item_master(self):
		doc = make_sales_invoice([{"item_code": self.zero.name, "vat_rate": 0}])
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Zero Rated")

	def test_category_from_item_tax_template_beats_item_master(self):
		template = self._template("Exempt")
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "item_tax_template": template.name, "vat_rate": 0}]
		)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Exempt")

	def test_non_electronic_sale_does_not_require_an_electronic_exemption_code(self):
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "item_tax_template": self._template("Exempt").name}],
			uae_is_summary_invoice=1,
		)
		doc.insert().submit().reload()
		self.assertEqual(doc.items[0].uae_vat_category, "Exempt")
		self.assertFalse(doc.items[0].uae_exemption_reason_code)
		self.assertEqual(doc.total_taxes_and_charges, 0)

	def test_never_overwrites_explicit_category(self):
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "uae_vat_category": "Out of Scope", "vat_rate": 0}]
		)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Out of Scope")

	def test_exempt_row_charged_vat_is_rejected(self):
		doc = make_sales_invoice([{"item_code": self.standard.name, "uae_vat_category": "Exempt"}])
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_out_of_scope_row_cannot_receive_fixed_vat(self):
		doc = make_sales_invoice([{"item_code": self.standard.name, "uae_vat_category": "Out of Scope"}])
		doc.taxes[0].update({"charge_type": "Actual", "rate": 0, "tax_amount": 5})
		with self.assertRaisesRegex(frappe.ValidationError, "Row #1.*Out of Scope.*Actual"):
			doc.insert()

	def test_a_taxed_out_of_scope_row_is_rejected_on_edit(self):
		doc = make_sales_invoice([{"item_code": self.standard.name, "vat_rate": 0}]).insert()
		doc.reload()
		doc.items[0].item_tax_template = None
		doc.items[0].uae_vat_category = "Out of Scope"
		with self.assertRaisesRegex(frappe.ValidationError, "Out of Scope.*5.*% VAT"):
			doc.save()

	def test_manual_tax_rate_replaces_the_item_template_placeholder(self):
		frappe.db.savepoint("edit_item_vat")
		self.addCleanup(frappe.db.rollback, save_point="edit_item_vat")
		doc = make_sales_invoice([{"item_code": self.standard.name, "vat_rate": 5}], taxes=[])
		with change_settings("Accounts Settings", {"add_taxes_from_item_tax_template": 1}):
			doc.insert().reload()
		self.assertTrue(doc.taxes[0].uae_compliance_from_item_tax_template)
		doc.taxes[0].rate = 5
		doc.save().reload()
		self.assertFalse(doc.taxes[0].uae_compliance_from_item_tax_template)
		self.assertEqual(doc.grand_total, 105)
		doc.taxes[0].rate = 0
		with self.assertRaisesRegex(frappe.ValidationError, "charges 0% VAT"):
			doc.save()

	def test_item_template_can_supply_the_output_vat_row(self):
		frappe.db.savepoint("item_output_vat")
		self.addCleanup(frappe.db.rollback, save_point="item_output_vat")
		make_einvoice_item(self.standard.name)
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "vat_rate": 5, "qty": 2}],
			taxes=[],
			uae_emirate="Dubai",
			**setup_einvoice_masters(self.company),
		)
		with change_settings("Accounts Settings", {"add_taxes_from_item_tax_template": 1}):
			doc.insert()
		doc.reload()
		self.assertEqual(doc.grand_total, 210)
		doc.items[0].qty = 1
		doc.save()
		doc.submit()
		doc.reload()
		tax = doc.taxes[0]
		self.assertEqual(
			(tax.account_head, tax.uae_compliance_from_item_tax_template, tax.rate), (self.output, 1, 0)
		)
		self.assertEqual((tax.tax_amount, doc.grand_total), (5, 105))

	def test_a_zero_rate_template_overridden_by_the_item_is_rejected(self):
		doc = make_sales_invoice([{"item_code": "_Test Std Item", "vat_rate": 5}], rate=0)
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.insert()

		self.assertIn("charges 0% VAT", str(ctx.exception))

	def test_a_zero_rate_template_that_is_not_overridden_is_accepted(self):
		make_sales_invoice([{"item_code": "_Test Zero Item"}], rate=0).insert()

	def test_zero_rated_item_is_not_charged_vat(self):
		doc = make_sales_invoice([{"item_code": self.zero.name}])
		doc.insert()
		self.assertEqual(doc.total_taxes_and_charges, 0)

	def test_zero_rated_row_with_zero_vat_is_accepted(self):
		make_sales_invoice([{"item_code": self.zero.name, "vat_rate": 0}]).insert()

	def test_row_category_follows_item_tax_template(self):
		template = self._template("Exempt")
		doc = make_sales_invoice(
			[
				{
					"item_code": self.standard.name,
					"item_tax_template": template.name,
					"uae_vat_category": "Standard Rated",
					"vat_rate": 0,
				}
			]
		)
		doc.insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Exempt")

	def test_deleting_output_vat_warns_then_blocks_posting(self):
		from uae_compliance.uae_compliance.overrides.sales_invoice import preview

		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		template = frappe.get_doc(
			{
				"doctype": "Sales Taxes and Charges Template",
				"title": "_Test VAT Output 5%",
				"company": self.company,
				"taxes": [
					{
						"charge_type": "On Net Total",
						"rate": 5,
						"account_head": self.output,
						"description": "VAT",
					}
				],
			}
		).insert()
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "rate": 500}],
			uae_emirate="Dubai",
			taxes_and_charges=template.name,
		).insert()
		self.assertEqual(doc.grand_total, 525)
		with change_settings("Accounts Settings", {"add_taxes_from_taxes_and_charges_template": 0}):
			doc.set("taxes", [])
			doc.save().reload()
			self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")
			self.assertEqual(doc.grand_total, 500)
			self.assertIn("Expected Output VAT", str(preview(doc.as_json(), details=1)))
			with self.assertRaisesRegex(frappe.ValidationError, "Expected Output VAT.*25"):
				doc.submit()
			doc.reload()
			self.assertEqual(doc.docstatus, 0)
			self.assertFalse(
				frappe.db.exists("GL Entry", {"voucher_type": "Sales Invoice", "voucher_no": doc.name})
			)
			self.assertFalse(frappe.db.exists("UAE E-Invoice Log", {"reference_name": doc.name}))
			doc.taxes_and_charges = ""
			doc.save()
			with self.assertRaisesRegex(frappe.ValidationError, "Expected Output VAT"):
				doc.submit()

		doc.reload()
		doc.append(
			"taxes",
			{"charge_type": "On Net Total", "rate": 5, "account_head": self.output, "description": "VAT"},
		)
		doc.save().submit()
		self.assertEqual(doc.reload().grand_total, 525)

	def test_vat_template_rate_cannot_be_edited_even_if_the_item_supplies_five_percent(self):
		template = frappe.get_doc(
			{
				"doctype": "Sales Taxes and Charges Template",
				"title": "_Test SI Explicit Output Rate",
				"company": self.company,
				"taxes": [
					{
						"charge_type": "On Net Total",
						"rate": 5,
						"account_head": self.output,
						"description": "VAT",
					}
				],
			}
		).insert()
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "rate": 500, "vat_rate": 5}],
			rate=3,
			uae_emirate="Dubai",
			taxes_and_charges=template.name,
		).insert()
		self.assertEqual(doc.grand_total, 525)
		with self.assertRaisesRegex(frappe.ValidationError, "must agree"):
			doc.submit()

	def test_freight_is_not_vat_and_a_stale_out_of_scope_category_is_not_evidence(self):
		from uae_compliance.uae_compliance.overrides.sales_vat import get_sales_vat_issues

		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "rate": 500}],
			taxes=[
				{
					"charge_type": "Actual",
					"account_head": self.input,
					"description": "Freight",
					"tax_amount": 25,
				}
			],
			uae_emirate="Dubai",
		).insert()
		self.assertEqual(doc.grand_total, 525)
		with self.assertRaisesRegex(frappe.ValidationError, "Expected Output VAT"):
			doc.submit()
		doc.reload()
		doc.items[0].uae_vat_category = "Out of Scope"
		self.assertIn("Item Tax Template", get_sales_vat_issues(doc)[0][1])

	def test_explicit_zero_template_and_unregistered_seller_can_have_no_vat(self):
		from uae_compliance.uae_compliance.overrides.sales_vat import get_sales_vat_issues

		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "item_tax_template": self._template("Zero Rated").name}],
			taxes=[],
		).insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Zero Rated")
		self.assertEqual(get_sales_vat_issues(doc), [])
		frappe.db.set_value("Company", self.company, "uae_trn", "")
		untaxed = make_sales_invoice([{"item_code": self.standard.name}], taxes=[]).insert()
		self.assertEqual(get_sales_vat_issues(untaxed), [])

	def test_invalid_manual_vat_and_wrong_fixed_amount_cannot_be_submitted(self):
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		for rate in (0, 3, 10, None):
			with self.subTest(rate=rate):
				doc = make_sales_invoice(
					[{"item_code": self.standard.name, "rate": 500}],
					uae_emirate="Dubai",
					rate=rate or 0,
				)
				if rate is None:
					doc.taxes[0].update({"charge_type": "Actual", "tax_amount": 10})
				doc.insert().reload()
				with self.assertRaisesRegex(frappe.ValidationError, "Expected Output VAT"):
					doc.submit()

	def test_mixed_invoice_partial_credit_and_correction(self):
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "qty": 2}, {"item_code": self.zero.name}],
			uae_emirate="Dubai",
		).insert()
		doc.submit().reload()
		self.assertEqual(doc.grand_total, 310)
		credit = make_return_doc("Sales Invoice", doc.name)
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items = credit.items[:1]
		credit.items[0].qty = -1
		credit.insert()
		self.assertEqual(credit.grand_total, -105)
		credit.items[0].item_tax_template = self._template("Zero Rated").name
		credit.save()
		with self.assertRaisesRegex(frappe.ValidationError, "original invoice"):
			credit.submit()
		credit.reload()
		credit.items[0].item_tax_template = None
		credit.save().submit()
		self.assertEqual(credit.reload().grand_total, -105)

	def test_rounding_and_full_discount_preserve_the_category(self):
		from uae_compliance.uae_compliance.overrides.sales_vat import get_sales_vat_issues

		for price, discount in ((0.01, 0), (500, 500)):
			doc = make_sales_invoice(
				[{"item_code": self.standard.name, "rate": price}],
				uae_emirate="Dubai",
				apply_discount_on="Net Total",
				discount_amount=discount,
			).insert()
			self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")
			self.assertEqual(doc.total_taxes_and_charges, 0)
			self.assertEqual(get_sales_vat_issues(doc), [])

	def test_inclusive_price_and_invoice_discount(self):
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "rate": 525}],
			uae_emirate="Dubai",
			apply_discount_on="Grand Total",
			discount_amount=105,
		)
		doc.taxes[0].included_in_print_rate = 1
		doc.insert().submit()
		self.assertEqual(doc.reload().grand_total, 420)
		self.assertEqual(doc.total_taxes_and_charges, 20)

	def test_changing_the_item_tax_template_changes_the_category(self):
		doc = make_sales_invoice([{"item_code": self.standard.name}]).insert()
		self.assertEqual(doc.items[0].uae_vat_category, "Standard Rated")

		doc.items[0].item_tax_template = self._template("Zero Rated").name
		doc.save()
		self.assertEqual(doc.items[0].uae_vat_category, "Zero Rated")

	def test_same_item_with_mixed_categories_is_rejected(self):
		doc = make_sales_invoice(
			[
				{"item_code": self.standard.name, "uae_vat_category": "Standard Rated"},
				{"item_code": self.standard.name, "uae_vat_category": "Zero Rated", "vat_rate": 0},
			]
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_export_flag_from_shipping_address_country(self):
		customer = make_customer("_Test UAE Customer")
		address = make_address("_Test Export Addr", "India", customer=customer.name)
		doc = make_sales_invoice(
			[{"item_code": self.zero.name, "vat_rate": 0}],
			customer=customer.name,
			shipping_address_name=address.name,
		)
		doc.insert()
		self.assertTrue(doc.uae_is_export)

	def test_domestic_invoice_is_not_export(self):
		doc = make_sales_invoice([{"item_code": self.standard.name}])
		doc.insert()
		self.assertFalse(doc.uae_is_export)

	def test_simplified_flag_for_small_unregistered_customer(self):
		make_customer("_Test Retail Customer")
		doc = make_sales_invoice([{"item_code": self.standard.name}], customer="_Test Retail Customer")
		doc.insert()
		self.assertTrue(doc.uae_is_simplified_tax_invoice)

	def test_no_simplified_flag_for_registered_customer(self):
		make_customer("_Test Registered Customer", "100123456789003")
		doc = make_sales_invoice([{"item_code": self.standard.name}], customer="_Test Registered Customer")
		doc.insert()
		self.assertFalse(doc.uae_is_simplified_tax_invoice)

	def test_no_simplified_flag_above_threshold(self):
		make_customer("_Test Retail Customer")
		doc = make_sales_invoice(
			[{"item_code": self.standard.name, "rate": 20000}], customer="_Test Retail Customer"
		)
		doc.insert()
		self.assertFalse(doc.uae_is_simplified_tax_invoice)

	def test_no_simplified_flag_for_einvoicing_company(self):
		previous = enable_einvoicing(self.company)
		self.addCleanup(disable_einvoicing, self.company, previous)
		make_customer("_Test Retail Customer")
		doc = make_sales_invoice([{"item_code": self.standard.name}], customer="_Test Retail Customer")
		doc.insert()
		self.assertFalse(doc.uae_is_simplified_tax_invoice)

	def test_submit_requires_emirate_for_standard_rated(self):
		doc = make_sales_invoice([{"item_code": self.standard.name}])
		doc.insert()
		doc.uae_emirate = ""
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.submit()
		self.assertIn("VAT Emirate", str(ctx.exception))

	def test_submit_with_emirate_succeeds(self):
		doc = make_sales_invoice([{"item_code": self.standard.name}])
		doc.insert()
		doc.uae_emirate = "Dubai"
		doc.submit()
		self.assertEqual(doc.docstatus, 1)

	def test_zero_rated_only_invoice_does_not_need_emirate(self):
		from uae_compliance.uae_compliance.overrides.sales_invoice import validate_emirate

		doc = make_sales_invoice([{"item_code": self.zero.name, "vat_rate": 0}])
		doc.insert()
		doc.uae_emirate = ""
		validate_emirate(doc)

	def test_non_uae_company_is_not_checked(self):
		from uae_compliance.uae_compliance.overrides.sales_invoice import validate

		doc = make_sales_invoice([{"item_code": self.zero.name, "uae_vat_category": "Zero Rated"}])
		with patch(
			"uae_compliance.uae_compliance.overrides.sales_invoice.is_uae_company", return_value=False
		):
			validate(doc)

		self.assertFalse(doc.get("uae_is_export"))
		self.assertFalse(doc.items[0].get("uae_vat_category") is None)

	def test_einvoice_log_is_listed_in_connections(self):
		from frappe.desk.notifications import get_open_count

		doc = make_sales_invoice([{"item_code": self.standard.name}])
		doc.insert()
		frappe.get_doc(
			{
				"doctype": "UAE E-Invoice Log",
				"company": self.company,
				"direction": "Outbound",
				"status": "Pending",
				"reference_doctype": "Sales Invoice",
				"reference_name": doc.name,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

		counts = get_open_count("Sales Invoice", doc.name)["count"]["external_links_found"]
		self.assertEqual([c["count"] for c in counts if c["doctype"] == "UAE E-Invoice Log"], [1])

	def test_supply_date_defaults(self):
		from uae_compliance.uae_compliance.overrides.sales_invoice import set_supply_date

		today = frappe.utils.today()
		doc = frappe._dict(update_stock=1, posting_date=today, items=[])
		set_supply_date(doc)
		self.assertEqual(doc.uae_supply_date, today)

		doc = frappe._dict(update_stock=1, posting_date=today, uae_supply_date="2020-01-01", items=[])
		set_supply_date(doc)
		self.assertEqual(doc.uae_supply_date, "2020-01-01")

		early, late = frappe.utils.add_days(today, -9), frappe.utils.add_days(today, -5)
		notes = [frappe._dict(name=f"_DN{i}", posting_date=d) for i, d in enumerate((late, early))]
		rows = [frappe._dict(delivery_note=n.name) for n in notes]
		doc = frappe._dict(update_stock=0, posting_date=today, items=rows)
		with patch(
			"uae_compliance.uae_compliance.overrides.sales_invoice.frappe.get_all",
			return_value=[n.posting_date for n in notes],
		):
			set_supply_date(doc)
		self.assertEqual(doc.uae_supply_date, early)

	def test_supply_date_follows_posting_date_until_edited(self):
		today = frappe.utils.today()
		doc = make_sales_invoice([{"item_code": self.standard.name}], update_stock=0)
		doc.update_stock = 1
		doc.insert()
		self.assertEqual(str(doc.uae_supply_date), str(doc.posting_date))

		doc.posting_date = doc.due_date = frappe.utils.add_days(today, 1)
		doc.payment_schedule = []
		doc.save()
		self.assertEqual(str(doc.uae_supply_date), str(doc.posting_date))

		doc.uae_supply_date = today
		doc.posting_date = doc.due_date = frappe.utils.add_days(today, 2)
		doc.payment_schedule = []
		doc.save()
		self.assertEqual(str(doc.uae_supply_date), today)

	def test_entered_supply_date_equal_to_the_default_is_kept(self):
		today = frappe.utils.today()
		doc = make_sales_invoice([{"item_code": self.standard.name}])
		doc.update_stock = 1
		doc.uae_supply_date = doc.posting_date
		doc.insert()

		doc.posting_date = doc.due_date = frappe.utils.add_days(today, 3)
		doc.payment_schedule = []
		doc.save()
		self.assertEqual(str(doc.uae_supply_date), today)

	def test_return_has_no_supply_date(self):
		from uae_compliance.uae_compliance.overrides.sales_invoice import set_supply_date

		doc = frappe._dict(is_return=1, uae_supply_date=frappe.utils.today())
		set_supply_date(doc)
		self.assertIsNone(doc.uae_supply_date)

	def test_late_tax_invoice_warns(self):
		from uae_compliance.uae_compliance.overrides.sales_invoice import warn_late_tax_invoice

		today = frappe.utils.today()
		doc = frappe._dict(posting_date=today, uae_supply_date=frappe.utils.add_days(today, -20), is_return=0)
		with patch("uae_compliance.uae_compliance.overrides.sales_invoice.frappe.msgprint") as msg:
			warn_late_tax_invoice(doc)
		msg.assert_called_once()

		doc.uae_supply_date = frappe.utils.add_days(today, -10)
		with patch("uae_compliance.uae_compliance.overrides.sales_invoice.frappe.msgprint") as msg:
			warn_late_tax_invoice(doc)
		msg.assert_not_called()


class TestCustomerAddressRequired(FrappeTestCase):
	"""ER Art 59(1)(c): the recipient's address is on a tax invoice only where he is a Registrant. The
	e-invoice of a business sale needs it too."""

	def setUp(self):
		self.company = get_uae_test_company()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")
		configure_vat_settings(self.company)
		make_item("_Test Std Item")
		self.walk_in = make_customer("_Test UAE Walk-in Customer")
		self.registered = make_customer("_Test UAE Registered Customer", trn="100123456789003")
		self.business = make_customer("_Test UAE Business Customer")
		self.consumer = make_customer("_Test UAE Consumer Customer")
		frappe.db.set_value("Customer", self.consumer.name, "customer_type", "Individual")

	def draft(self, customer, **kwargs):
		doc = make_sales_invoice(
			[{"item_code": "_Test Std Item"}], customer=customer.name, uae_emirate="Dubai", **kwargs
		)
		doc.customer_address = kwargs.get("customer_address")
		return doc.insert()

	def enable_einvoicing(self):
		previous = enable_einvoicing(self.company)
		self.addCleanup(disable_einvoicing, self.company, previous)

	def test_a_sale_to_an_unregistered_customer_needs_no_address(self):
		self.draft(self.walk_in).submit()

	def test_a_sale_to_a_registered_customer_needs_an_address(self):
		self.assertRaisesRegex(
			frappe.ValidationError, "Select the Customer Address", self.draft(self.registered).submit
		)

	def test_a_sale_to_a_registered_customer_with_an_address_can_be_submitted(self):
		address = get_customer_address(self.registered.name)
		self.draft(self.registered, customer_address=address).submit()

	def test_an_e_invoiced_sale_needs_an_address(self):
		self.enable_einvoicing()
		self.addCleanup(frappe.db.set_value, "Customer", self.business.name, "uae_buyer_category", "B2C")
		frappe.db.set_value("Customer", self.business.name, "uae_buyer_category", "B2B")
		self.assertRaisesRegex(
			frappe.ValidationError, "Select the Customer Address", self.draft, self.business
		)

	def test_a_consumer_sale_needs_no_address_even_when_e_invoicing(self):
		self.enable_einvoicing()
		doc = self.draft(self.consumer)
		doc.submit()
		self.assertEqual(doc.uae_einvoice_applicable, 0)

	def test_a_credit_note_follows_the_same_rule(self):
		invoice = self.draft(self.walk_in)
		invoice.submit()
		credit_note = make_return_doc("Sales Invoice", invoice.name)
		credit_note.uae_credit_note_reason = "Returned"
		credit_note.insert().submit()
