import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.client import get
from frappe.desk.query_report import run

from uae_compliance.tests import (
	create_submitted_purchase_invoice,
	create_submitted_sales_invoice,
	get_category_template,
	make_einvoice_item,
	make_sales_invoice,
	setup_einvoice_masters,
)
from uae_compliance.uae_compliance.doctype.uae_vat_return.test_uae_vat_return import (
	VATReturnTestCase,
	_boxes,
)
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import to_payload
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document, build_xml
from uae_compliance.uae_compliance.einvoice.validators import validate_xml
from uae_compliance.uae_compliance.report.uae_vat_purchase_register import (
	uae_vat_purchase_register,
)
from uae_compliance.uae_compliance.report.uae_vat_sales_register import uae_vat_sales_register
from uae_compliance.uae_compliance.utils.faf import generate_faf
from uae_compliance.uae_compliance.utils.print_data import get_tax_invoice_data
from uae_compliance.uae_compliance.utils.test_faf import _tables
from uae_compliance.uae_compliance.utils.vat_return import get_invoice_rows


class TestItemVAT(VATReturnTestCase):
	def setUp(self):
		frappe.db.savepoint("item_vat")
		self.addCleanup(frappe.db.rollback, save_point="item_vat")
		super().setUp()

	def test_mixed_sale_and_input_vat_agree_with_the_ledger(self):
		frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", "H87")
		addresses = setup_einvoice_masters(self.company)
		make_einvoice_item("_Test Taxable Service")
		make_einvoice_item("_Test Zero Item")
		invoice = make_sales_invoice(
			[
				{"item_code": "_Test Taxable Service", "rate": 120},
				{"item_code": "_Test Zero Item", "item_tax_template": get_category_template("Zero Rated")},
			],
			posting_date=self.date,
			uae_emirate="Dubai",
			**addresses,
		).insert()
		invoice.reload()
		self.assertEqual(invoice.grand_total, 226)
		invoice.items[0].rate = 100
		invoice.calculate_taxes_and_totals()
		self.assertEqual(build_xml(invoice)[1]["payable"], 205)
		invoice.save()
		invoice.submit()
		invoice.reload()
		self.assertEqual(build_xml(invoice)[1]["payable"], 205)
		lines = get_tax_invoice_data(invoice)["lines"]
		self.assertEqual([(line["vat_rate"], line["total"]) for line in lines], [(5, 105), (0, 100)])

		purchase = create_submitted_purchase_invoice(taxes=[(self.input, 5, "Add")], posting_date=self.date)
		for doc, account, side in ((invoice, self.output, "credit"), (purchase, self.input, "debit")):
			filters = {"voucher_type": doc.doctype, "voucher_no": doc.name, "account": account}
			self.assertEqual(frappe.db.get_value("GL Entry", filters, side), 5)

		period = {"company": self.company, "from_date": self.date, "to_date": self.date}
		*sales, total = run("UAE VAT Sales Register", period)["result"]
		self.assertEqual(
			[(r["box"], r["amount"], r["vat_amount"]) for r in sales], [("1b", 100, 5), ("4", 100, 0)]
		)
		self.assertEqual(total[-2:], [200, 5])
		self.assertEqual(get("Sales Invoice", sales[0]["invoice"])["grand_total"], 205)
		row, total = run("UAE VAT Purchase Register", period)["result"]
		self.assertEqual((row["box"], row["amount"], row["recoverable_vat"]), ("9", 100, 5))
		self.assertEqual(total[-1], 5)
		self.assertEqual(get("Purchase Invoice", row["invoice"])["grand_total"], 105)

		doc = self.new_return()
		doc.generate_return()
		doc.reload()
		boxes = _boxes(doc)
		for code, vat in (("1b", 5), ("4", 0), ("9", 5)):
			self.assertEqual((boxes[code].amount, boxes[code].vat_amount), (100, vat))

		_company, suppliers, customers, _ledger = _tables(generate_faf(self.company, self.date, self.date))
		self.assertEqual(suppliers[-1], ["100.00", "5.00", "1"])
		self.assertEqual(customers[-1], ["200.00", "5.00", "2"])
		rows = [dict(zip(customers[0], row, strict=True)) for row in customers[1:-2]]
		self.assertEqual({r["TaxCode"]: r["VATValueAED"] for r in rows}, {"SR": "5.00", "ZR": "0.00"})

	def _mixed_sale_for_fixed_vat(self):
		frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", "H87")
		template = frappe.get_doc("Item Tax Template", get_category_template("Zero Rated"))
		self.addCleanup(frappe.clear_document_cache, template.doctype, template.name)
		invoice = make_sales_invoice(
			[
				{"item_code": make_einvoice_item("_Test Taxable Service").name},
				{"item_code": make_einvoice_item("_Test Zero Item").name, "item_tax_template": template.name},
			],
			posting_date=self.date,
			uae_emirate="Dubai",
			**setup_einvoice_masters(self.company),
		).insert()
		invoice.reload()
		return invoice, template

	def test_fixed_vat_on_a_mixed_sale_and_its_credit_note(self):
		invoice, template = self._mixed_sale_for_fixed_vat()
		self.assertEqual(invoice.grand_total, 205)
		fixed_vat = {"charge_type": "Actual", "rate": 0, "tax_amount": 5}
		invoice.taxes[0].update(fixed_vat)
		with self.assertRaisesRegex(
			frappe.ValidationError,
			r"Row #2.*Zero Rated.*Actual.*2\.50.*On Net Total.*Not Applicable.*Output VAT Account.*Item Tax Template",
		):
			invoice.save()

		template.taxes[0].not_applicable = 1
		template.save()
		invoice.reload()
		invoice.taxes[0].update(fixed_vat)
		invoice.save()
		invoice.submit()
		invoice.reload()
		self.assertEqual((invoice.taxes[0].charge_type, invoice.grand_total), ("Actual", 205))
		lines = get_tax_invoice_data(invoice)["lines"]
		self.assertEqual([(line["vat_amount"], line["total"]) for line in lines], [(5, 105), (0, 100)])
		xml, summary, model = build_document(invoice)
		self.assertEqual(validate_xml(xml), [])
		self.assertEqual((summary["tax_total"], summary["payable"]), (5, 205))
		payload = to_payload(model)
		self.assertEqual(
			[(r["invoicedItemTaxCategoryCode"], r["vatLineAmount"]) for r in payload["items"]],
			[("S", 5), ("Z", 0)],
		)
		totals = payload["invoiceDetail"]
		self.assertEqual((totals["taxAmountStandardRate"], totals["taxAmountZeroRated"]), (5, 0))
		self.assertEqual((totals["invoiceTotalTaxAmount"], totals["amountDueForPayment"]), (5, 205))
		doc = self.new_return()
		doc.generate_return()
		boxes = _boxes(doc)
		self.assertEqual((boxes["1b"].vat_amount, boxes["4"].vat_amount), (5, 0))

		credit = make_return_doc("Sales Invoice", invoice.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.insert().submit()
		credit.reload()
		self.assertEqual([line["total"] for line in get_tax_invoice_data(credit)["lines"]], [-105, -100])

	def test_returning_only_the_zero_rated_item_requires_removing_fixed_vat(self):
		invoice, template = self._mixed_sale_for_fixed_vat()
		template.taxes[0].not_applicable = 1
		template.save()
		invoice.taxes[0].update({"charge_type": "Actual", "rate": 0, "tax_amount": 5})
		invoice.save().submit()
		invoice.reload()
		self.assertEqual(invoice.grand_total, 205)

		credit = make_return_doc("Sales Invoice", invoice.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.remove(credit.items[0])
		self.assertEqual(credit.taxes[0].tax_amount, -5)
		with self.assertRaisesRegex(
			frappe.ValidationError, r"Row #1.*Zero Rated.*Actual.*5\.00.*Remove tax row #1.*Amount.*zero"
		):
			credit.insert()

		credit.taxes[0].tax_amount = 0
		credit.insert().submit()
		credit.reload()
		self.assertEqual((credit.return_against, credit.grand_total), (invoice.name, -100))
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": credit.name, "account": self.output}))
		rows = get_invoice_rows(credit.doctype, self.company, credit.posting_date, credit.posting_date)
		self.assertEqual(
			[(r.reported_amount, r.output_vat_amount) for r in rows if r.invoice == credit.name], [(-100, 0)]
		)
		xml, summary, model = build_document(credit)
		self.assertEqual(validate_xml(xml), [])
		self.assertEqual((summary["tax_total"], summary["payable"]), (0, 100))
		payload = to_payload(model)
		self.assertEqual(
			[
				(r["invoicedItemTaxCategoryCode"], r["invoiceLineAmountInAED"], r["vatLineAmount"])
				for r in payload["items"]
			],
			[("Z", 100, 0)],
		)
		totals = payload["invoiceDetail"]
		self.assertEqual((totals["invoiceTotalTaxAmount"], totals["amountDueForPayment"]), (0, 100))

	def test_repeated_item_keeps_erpnext_rounding_per_row(self):
		invoice = create_submitted_sales_invoice(
			[{"item_code": "_Test Print Item", "rate": 100.08} for _ in range(2)], posting_date=self.date
		)
		invoice.reload()
		# ERPNext 15 combines repeated codes. Their allocation must add up to posted VAT.
		vat = invoice.taxes[0].base_tax_amount_after_discount_amount
		share, extra = divmod(round(vat * 100), 2)
		expected = {invoice.items[0].name: (share + extra) / 100, invoice.items[1].name: share / 100}
		lines = get_tax_invoice_data(invoice)["lines"]
		self.assertEqual({line["item"].name: line["vat_amount"] for line in lines}, expected)
		rows = get_invoice_rows("Sales Invoice", self.company, self.date, self.date)
		self.assertEqual({r.name: r.output_vat_amount for r in rows}, expected)

	def test_reverse_charge_return_reverses_both_accounts(self):
		purchase = create_submitted_purchase_invoice(
			taxes=[(self.output, 5, "Deduct"), (self.input, 5, "Add")],
			posting_date=self.date,
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)
		credit = make_return_doc("Purchase Invoice", purchase.name)
		credit.posting_date = self.date
		credit.set_posting_time = 1
		credit.bill_no = "RC-CREDIT"
		credit.insert()
		credit.submit()

		_columns, data = uae_vat_purchase_register.execute(
			{"company": self.company, "from_date": self.date, "to_date": self.date}
		)
		self.assertEqual(
			{r["invoice"]: (r["box"], r["vat_due"], r["recoverable_vat"]) for r in data},
			{purchase.name: ("3 / 10", 5, 5), credit.name: ("3 / 10", -5, -5)},
		)


class TestRegisters(VATReturnTestCase):
	def _filters(self):
		return {"company": self.company, "from_date": self.date, "to_date": self.date}

	def test_sales_register_lists_invoices_by_box(self):
		dubai = self.sale(rate=1000, emirate="Dubai")
		self.sale(item="_Test Zero Item", rate=300, vat_rate=0)
		self.sale(item="_Test Exempt Item", rate=400, vat_rate=0)

		_columns, data = uae_vat_sales_register.execute(self._filters())
		by_box = {row["box"]: row for row in data}

		self.assertEqual(by_box["1b"]["invoice"], dubai.name)
		self.assertEqual((by_box["1b"]["amount"], by_box["1b"]["vat_amount"]), (1000, 50))
		self.assertEqual(by_box["4"]["amount"], 300)
		self.assertEqual(by_box["5"]["amount"], 400)

	def test_sales_register_agrees_with_the_return(self):
		self.sale(rate=1000, emirate="Dubai")
		self.sale(rate=200, emirate="Sharjah")
		doc = self.new_return()
		doc.generate_return()

		_columns, data = uae_vat_sales_register.execute(self._filters())

		self.assertEqual(
			sum(row["amount"] for row in data),
			sum(
				box.amount for box in doc.boxes if box.box_code in ("1a", "1b", "1c", "1d", "1e", "1f", "1g")
			),
		)

	def test_sales_register_lists_tourist_refunds_in_box_2(self):
		self.sale(
			rate=1000,
			uae_tourist_refund=20,
			uae_tourist_passport="P1234567",
			uae_tourist_departure_date=self.date,
		)
		doc = self.new_return()
		doc.generate_return()

		_columns, data = uae_vat_sales_register.execute(self._filters())
		by_box = {row["box"]: row for row in data}

		self.assertEqual(by_box["2"]["vat_amount"], -20)
		# The register's VAT adds up to the VAT due on the return.
		self.assertEqual(sum(row["vat_amount"] for row in data), doc.total_due_tax)

	def test_purchase_register_shows_no_recoverable_vat_for_blocked_rows(self):
		create_submitted_purchase_invoice(
			[{"rate": 100, "uae_input_tax_not_recoverable": 1}],
			taxes=[(self.output, 5, "Deduct"), (self.input, 5, "Add")],
			posting_date=self.date,
			uae_is_reverse_charge=1,
			uae_reverse_charge_type="Import of Services",
		)

		_columns, data = uae_vat_purchase_register.execute(self._filters())

		self.assertEqual((data[0]["vat_due"], data[0]["recoverable_vat"]), (5, 0))

	def test_purchase_register_lists_reported_purchases_only(self):
		create_submitted_purchase_invoice(
			[{"rate": 500}], taxes=[(self.input, 5, "Add")], posting_date=self.date
		)
		create_submitted_purchase_invoice(
			[{"rate": 100, "uae_input_tax_not_recoverable": 1}],
			taxes=[(self.input, 5, "Add")],
			posting_date=self.date,
		)

		_columns, data = uae_vat_purchase_register.execute(self._filters())

		self.assertEqual(len(data), 1)
		self.assertEqual(data[0]["box"], "9")
		self.assertEqual((data[0]["amount"], data[0]["recoverable_vat"]), (500, 25))

	def test_purchase_register_applies_the_recovery_ratio_to_residual_rows(self):
		self.sale(rate=600)
		self.sale(item="_Test Exempt Item", rate=400, vat_rate=0)
		create_submitted_purchase_invoice(
			[{"rate": 1000, "uae_input_tax_attribution": "Residual"}],
			taxes=[(self.input, 5, "Add")],
			posting_date=self.date,
		)
		doc = self.new_return()
		doc.generate_return()

		_columns, data = uae_vat_purchase_register.execute(self._filters())

		self.assertEqual(data[0]["recoverable_vat"], 30)
		self.assertEqual(
			data[0]["recoverable_vat"], next(b for b in doc.boxes if b.box_code == "9").vat_amount
		)

	def test_filters_are_mandatory(self):
		self.assertRaises(frappe.ValidationError, uae_vat_sales_register.execute, {})
		self.assertRaises(frappe.ValidationError, uae_vat_purchase_register.execute, {})
