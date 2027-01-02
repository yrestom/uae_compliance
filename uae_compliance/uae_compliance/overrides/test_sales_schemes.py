import itertools
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from uae_compliance.tests import (
	create_submitted_sales_invoice,
	get_customer_address,
	make_item,
	make_sales_invoice,
)
from uae_compliance.uae_compliance.doctype.uae_vat_return.test_uae_vat_return import (
	VATReturnTestCase,
	_boxes,
)
from uae_compliance.uae_compliance.overrides.sales_schemes import (
	get_expected_excise,
	get_expected_margin_vat,
	warn_if_excise_missing,
)
from uae_compliance.uae_compliance.report.uae_vat_sales_register import uae_vat_sales_register
from uae_compliance.uae_compliance.setup import create_excise_rates


class TestMarginScheme(VATReturnTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")

	def _margin_kwargs(self, net, cost, vat):
		taxes = (
			[{"charge_type": "Actual", "account_head": self.output, "description": "VAT", "tax_amount": vat}]
			if vat
			else []
		)
		make_item("_Test Margin Item")
		return {
			"rows": [{"item_code": "_Test Margin Item", "rate": net, "uae_margin_purchase_price": cost}],
			"customer": "_Test UAE Customer",
			"posting_date": self.date,
			"taxes": taxes,
			"uae_is_margin_scheme": 1,
		}

	def _draft(self, net=1000, cost=600, vat=20):
		"""An unsaved margin invoice."""
		kwargs = self._margin_kwargs(net, cost, vat)
		return make_sales_invoice(kwargs.pop("rows"), **kwargs)

	def _submitted(self, net=1000, cost=600, vat=20):
		kwargs = self._margin_kwargs(net, cost, vat)
		return create_submitted_sales_invoice(kwargs.pop("rows"), **kwargs)

	def test_vat_is_the_standard_rate_of_the_margin(self):
		invoice = self._draft()
		invoice.calculate_taxes_and_totals()
		self.assertEqual(get_expected_margin_vat(invoice), 20)
		invoice.insert()

	def test_wrong_vat_is_rejected(self):
		invoice = self._draft(vat=50)
		self.assertRaises(frappe.ValidationError, invoice.insert)

	def test_a_row_sold_at_a_loss_owes_nothing(self):
		invoice = self._draft(net=500, cost=600, vat=0)
		invoice.calculate_taxes_and_totals()
		self.assertEqual(get_expected_margin_vat(invoice), 0)
		invoice.insert()

	def test_purchase_price_is_required(self):
		invoice = self._draft(cost=0)
		self.assertRaises(frappe.ValidationError, invoice.insert)

	def test_only_standard_rated_rows_qualify(self):
		make_item("_Test Margin Zero", "Zero Rated")
		invoice = make_sales_invoice(
			[
				{
					"item_code": "_Test Margin Zero",
					"rate": 1000,
					"uae_margin_purchase_price": 600,
					"vat_rate": 0,
				}
			],
			customer="_Test UAE Customer",
			posting_date=self.date,
			uae_is_margin_scheme=1,
		)
		self.assertRaises(frappe.ValidationError, invoice.insert)

	def test_return_reports_the_full_sales_value_and_the_purchase_price(self):
		self._submitted()
		doc = self.new_return()
		doc.generate_return()
		boxes = _boxes(doc)

		# Box 1: price including the VAT (1000 + 20) and the VAT on the margin; box 9: purchase price.
		self.assertEqual((boxes["1b"].amount, boxes["1b"].vat_amount), (1020, 20))
		self.assertEqual((boxes["9"].amount, boxes["9"].vat_amount), (600, 0))
		self.assertEqual(doc.profit_margin_scheme_applied, 1)
		self.assertEqual(doc.total_due_tax, 20)

	def test_register_amount_matches_the_return(self):
		self._submitted()
		_columns, data = uae_vat_sales_register.execute(
			{"company": self.company, "from_date": self.date, "to_date": self.date}
		)
		self.assertEqual((data[0]["amount"], data[0]["vat_amount"]), (1020, 20))

	def test_return_without_margin_sales_leaves_the_flag_off(self):
		self.sale(rate=1000)
		doc = self.new_return()
		doc.generate_return()
		self.assertEqual(doc.profit_margin_scheme_applied, 0)

	def test_flag_is_cleared_when_the_margin_sales_are_gone(self):
		invoice = self._submitted()
		doc = self.new_return()
		doc.generate_return()
		self.assertEqual(doc.profit_margin_scheme_applied, 1)

		invoice.cancel()
		doc.generate_return()
		self.assertEqual(doc.profit_margin_scheme_applied, 0)

	def test_a_partial_margin_credit_note_keeps_its_vat(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		from uae_compliance.uae_compliance.utils.vat_return import get_invoice_rows

		kwargs = self._margin_kwargs(1000, 600, 20)
		kwargs["rows"][0].update({"rate": 500, "qty": 2})
		original = create_submitted_sales_invoice(kwargs.pop("rows"), **kwargs)
		credit = make_return_doc("Sales Invoice", original.name)
		credit.posting_date = self.date
		credit.set_posting_time = 1
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Half returned"
		credit.items[0].qty = -1  # half of the two units
		credit.taxes = []
		credit.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": self.output,
				"description": "VAT",
				"tax_amount": -10,
			},
		)
		credit.insert()
		credit.submit()

		rows = get_invoice_rows("Sales Invoice", self.company, self.date, self.date)
		returned = next(row for row in rows if row.is_return)

		self.assertEqual(round(returned.output_vat_amount, 2), -10)

	def test_a_full_margin_credit_note_keeps_the_original_split(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		from uae_compliance.uae_compliance.utils.vat_return import get_invoice_rows

		make_item("_Test Margin Item")
		original = create_submitted_sales_invoice(
			[
				{"item_code": "_Test Margin Item", "rate": 1000, "uae_margin_purchase_price": 600},
				{"item_code": "_Test Margin Item", "rate": 500, "uae_margin_purchase_price": 600},
			],
			customer="_Test UAE Customer",
			posting_date=self.date,
			taxes=[
				{
					"charge_type": "Actual",
					"account_head": self.output,
					"description": "VAT",
					"tax_amount": 20,
				}
			],
			uae_is_margin_scheme=1,
		)
		credit = make_return_doc("Sales Invoice", original.name)
		credit.posting_date = self.date
		credit.set_posting_time = 1
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Everything returned"
		credit.taxes = []
		credit.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": self.output,
				"description": "VAT",
				"tax_amount": -20,
			},
		)
		credit.insert()
		credit.submit()

		rows = get_invoice_rows("Sales Invoice", self.company, self.date, self.date)
		returned = sorted(round(row.output_vat_amount, 2) for row in rows if row.is_return)

		# All of the returned VAT belongs to the row that carried it; the loss row has none.
		self.assertEqual(returned, [-20.0, 0.0])

	def test_margin_vat_is_split_between_rows_by_margin(self):
		from uae_compliance.uae_compliance.utils.print_data import get_tax_invoice_data
		from uae_compliance.uae_compliance.utils.vat_return import get_invoice_rows

		make_item("_Test Margin Item")
		make_item("_Test Margin Loss")
		doc = create_submitted_sales_invoice(
			[
				{"item_code": "_Test Margin Item", "rate": 1000, "uae_margin_purchase_price": 600},
				{"item_code": "_Test Margin Loss", "rate": 500, "uae_margin_purchase_price": 600},
			],
			customer="_Test UAE Customer",
			posting_date=self.date,
			taxes=[
				{
					"charge_type": "Actual",
					"account_head": self.output,
					"description": "VAT",
					"tax_amount": 20,
				}
			],
			uae_is_margin_scheme=1,
		)

		rows = get_invoice_rows("Sales Invoice", self.company, self.date, self.date)
		vat = {row.item_code: row.output_vat_amount for row in rows}

		# All of the VAT belongs to the first row; the row sold at a loss owes none.
		self.assertEqual(vat, {"_Test Margin Item": 20, "_Test Margin Loss": 0})
		self.assertEqual([line["total"] for line in get_tax_invoice_data(doc)["lines"]], [1020, 500])

	def test_invoice_shows_no_tax_amount(self):
		invoice = self._submitted()
		html = frappe.get_print("Sales Invoice", invoice.name, print_format="UAE Tax Invoice")

		self.assertIn("Profit Margin Scheme", html)
		self.assertIn("Total Payable", html)
		self.assertNotIn("Total VAT", html)
		self.assertNotIn("VAT %", html)


_passports = itertools.count(1000)


class TestTouristRefund(VATReturnTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Company", self.company, "uae_trn", "100123456789003")

	def _invoice(self, rate=1000, refund=20, item="_Test Print Item", **kwargs):
		row = {"item_code": item, "rate": rate}
		if item == "_Test Zero Item":
			row["vat_rate"] = 0
		make_item("_Test Print Item")
		return make_sales_invoice(
			[row],
			customer="_Test UAE Customer",
			uae_tourist_refund=refund,
			**{
				"posting_date": self.date,
				"uae_tourist_passport": f"P{next(_passports)}",
				"uae_tourist_departure_date": add_days(self.date, 10),
				**kwargs,
			},
		)

	def test_valid_refund(self):
		self._invoice().insert()

	def test_refund_cannot_exceed_the_vat_charged(self):
		self.assertRaises(frappe.ValidationError, self._invoice(refund=51).insert)

	def test_purchase_must_reach_the_minimum(self):
		self.assertRaises(frappe.ValidationError, self._invoice(rate=200, refund=5).insert)

	def test_refund_is_capped(self):
		self.assertRaises(frappe.ValidationError, self._invoice(rate=1_000_000, refund=36_000).insert)
		self._invoice(rate=1_000_000, refund=35_000).insert()

	def test_needs_a_standard_rated_row(self):
		self.assertRaises(frappe.ValidationError, self._invoice(item="_Test Zero Item", refund=10).insert)

	def test_negative_refund_is_rejected(self):
		self.assertRaises(frappe.ValidationError, self._invoice(refund=-5).insert)

	def test_goods_must_leave_within_90_days(self):
		last_day = add_days(self.date, 90)
		self._invoice(uae_tourist_departure_date=last_day).insert()
		self.assertRaises(
			frappe.ValidationError,
			self._invoice(uae_tourist_departure_date=add_days(last_day, 1)).insert,
		)

	def test_departure_cannot_precede_the_supply(self):
		self.assertRaises(
			frappe.ValidationError,
			self._invoice(uae_tourist_departure_date=add_days(self.date, -1)).insert,
		)

	def test_passport_and_departure_are_needed(self):
		self.assertRaises(frappe.ValidationError, self._invoice(uae_tourist_passport="").insert)
		self.assertRaises(frappe.ValidationError, self._invoice(uae_tourist_departure_date=None).insert)

	def _submitted(self, passport="PCAP", posting_date=None, **kwargs):
		doc = self._invoice(
			rate=1_000_000,
			posting_date=posting_date or self.date,
			uae_tourist_passport=passport,
			uae_emirate="Dubai",
			**kwargs,
		)
		doc.customer_address = get_customer_address(doc.customer)
		doc.insert()
		doc.submit()
		return doc

	def test_refunds_of_one_tourist_are_capped_per_24_hours(self):
		self._submitted(refund=20_000, posting_time="09:00:00")
		self.assertRaises(frappe.ValidationError, self._submitted, refund=16_000, posting_time="20:00:00")
		self._submitted(refund=15_000, posting_time="20:00:00")

		# Another tourist, or more than 24 hours later, is not counted together.
		self._submitted(passport="POTHER", refund=16_000, posting_time="20:00:00")
		self._submitted(refund=20_000, posting_time="09:00:00", posting_date=add_days(self.date, 1))

	def test_distant_refunds_are_not_added_together(self):
		# 18,000 at 10:00 the day before and at 09:00 the day after, with 18,000 between them, are
		# never inside one 24-hour window with both ends.
		self._submitted(
			passport="PSLIDE", refund=18_000, posting_time="10:00:00", posting_date=add_days(self.date, -1)
		)
		self._submitted(
			passport="PSLIDE", refund=18_000, posting_time="09:00:00", posting_date=add_days(self.date, 1)
		)
		# 15,000 between them makes 33,000 with either neighbour, never 51,000 in one window.
		self._invoice(
			rate=1_000_000, refund=15_000, posting_time="09:30:00", uae_tourist_passport="PSLIDE"
		).insert()
		# 18,000 makes 36,000 with the earlier one.
		too_much = self._invoice(
			rate=1_000_000, refund=18_000, posting_time="09:30:00", uae_tourist_passport="PSLIDE"
		)
		self.assertRaises(frappe.ValidationError, too_much.insert)

	def test_drafts_do_not_count(self):
		self._invoice(
			rate=1_000_000, refund=30_000, posting_time="09:00:00", uae_tourist_passport="PDRAFT"
		).insert()
		self._submitted(passport="PDRAFT", refund=30_000, posting_time="10:00:00")

	def test_passport_is_kept_upper_case_and_trimmed(self):
		first = self._submitted(passport=" pnorm ", refund=20_000, posting_time="09:00:00")
		self.assertEqual(first.uae_tourist_passport, "PNORM")
		self.assertRaises(
			frappe.ValidationError, self._submitted, passport="PNORM", refund=16_000, posting_time="10:00:00"
		)


class TestExcise(VATReturnTestCase):
	def setUp(self):
		super().setUp()
		create_excise_rates()
		# Not the Output or Input VAT account: the settings refuse the same account for two of them.
		vat_accounts = [a for a in (self.output, self.input) if a]
		self.accounts = frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Tax", "is_group": 0, "name": ("not in", vat_accounts)},
			"name",
		)

	def _item(self, code, category, litres=None):
		item = make_item(code)
		frappe.db.set_value(
			"Item",
			item.name,
			{"uae_excise_category": category, "uae_excise_volume_litres": litres or 0},
		)
		frappe.clear_document_cache("Item", item.name)
		return item

	def _invoice(self, item, qty=1, rate=1000):
		doc = make_sales_invoice(
			[{"item_code": item.name, "qty": qty, "rate": rate}],
			customer="_Test UAE Customer",
			posting_date=self.date,
		)
		doc.calculate_taxes_and_totals()
		return doc

	def test_percentage_excise_is_a_share_of_the_net_amount(self):
		item = self._item("_Test Cigarettes", "Tobacco and Tobacco Products")
		self.assertEqual(get_expected_excise(self._invoice(item)), 1000)

	def test_per_litre_excise_uses_the_volume(self):
		item = self._item("_Test Cola", "Sweetened Drinks (8 g or more sugar per 100 ml)", litres=1.5)
		invoice = self._invoice(item, qty=10, rate=5)
		self.assertAlmostEqual(get_expected_excise(invoice), 10 * 1.5 * 1.09)

	def test_per_litre_excise_counts_the_stock_quantity(self):
		item = self._item("_Test Water Carton", "Sweetened Drinks (8 g or more sugar per 100 ml)", litres=0.5)
		invoice = self._invoice(item, qty=1, rate=100)
		invoice.items[0].stock_qty = 24  # one carton of 24 bottles

		self.assertAlmostEqual(get_expected_excise(invoice), 24 * 0.5 * 1.09)

	def test_inactive_and_future_rates_do_not_apply(self):
		item = self._item("_Test Cigarettes 2", "Tobacco and Tobacco Products")
		invoice = self._invoice(item)

		frappe.db.set_value("UAE Excise Rate", "Tobacco and Tobacco Products", "is_active", 0)
		frappe.clear_document_cache("UAE Excise Rate", "Tobacco and Tobacco Products")
		self.assertEqual(get_expected_excise(invoice), 0)

		frappe.db.set_value(
			"UAE Excise Rate",
			"Tobacco and Tobacco Products",
			{"is_active": 1, "effective_from": frappe.utils.add_days(self.date, 30)},
		)
		frappe.clear_document_cache("UAE Excise Rate", "Tobacco and Tobacco Products")
		self.assertEqual(get_expected_excise(invoice), 0)

		frappe.db.set_value(
			"UAE Excise Rate",
			"Tobacco and Tobacco Products",
			"effective_from",
			frappe.utils.add_days(self.date, -30),
		)
		frappe.clear_document_cache("UAE Excise Rate", "Tobacco and Tobacco Products")
		self.assertEqual(get_expected_excise(invoice), 1000)

	def test_goods_without_a_category_owe_none(self):
		item = make_item("_Test Plain Goods")
		self.assertEqual(get_expected_excise(self._invoice(item)), 0)

	def test_warns_when_no_excise_account_is_configured(self):
		item = self._item("_Test Vape", "E-Cigarette Liquids")
		with patch("uae_compliance.uae_compliance.overrides.sales_schemes.frappe.msgprint") as msg:
			warn_if_excise_missing(self._invoice(item))

		self.assertTrue(any("Excise Tax Account" in str(call) for call in msg.call_args_list))

	def test_warns_when_the_excise_charged_differs(self):
		item = self._item("_Test Vape", "E-Cigarette Liquids")
		self.addCleanup(self._clear_excise_account)
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.vat_accounts[0].excise_tax_account = self.accounts
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

		invoice = self._invoice(item)
		invoice.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": self.accounts,
				"description": "Excise",
				"tax_amount": 400,
				"base_tax_amount": 400,
			},
		)
		with patch("uae_compliance.uae_compliance.overrides.sales_schemes.frappe.msgprint") as msg:
			warn_if_excise_missing(invoice)
		self.assertTrue(
			any("1000.0 is expected" in str(call) or "expected" in str(call) for call in msg.call_args_list)
		)

		invoice.taxes[-1].base_tax_amount = 1000
		with patch("uae_compliance.uae_compliance.overrides.sales_schemes.frappe.msgprint") as msg:
			warn_if_excise_missing(invoice)
		msg.assert_not_called()

	def _clear_excise_account(self):
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

	def test_does_not_warn_without_excise_goods(self):
		item = make_item("_Test Plain Goods")
		with patch("uae_compliance.uae_compliance.overrides.sales_schemes.frappe.msgprint") as msg:
			warn_if_excise_missing(self._invoice(item))

		msg.assert_not_called()
