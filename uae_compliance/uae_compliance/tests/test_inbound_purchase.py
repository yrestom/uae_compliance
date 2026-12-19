import frappe
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_purchase_receipt
from erpnext.buying.doctype.purchase_order import purchase_order
from erpnext.stock.doctype.purchase_receipt import purchase_receipt
from frappe.core.doctype.user.test_user import test_user
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, getdate

from uae_compliance.tests import (
	create_submitted_purchase_invoice,
	get_uae_test_company,
	get_vat_accounts,
	make_item,
)
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import open_orders
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument
from uae_compliance.uae_compliance.einvoice.inbound import _log_document
from uae_compliance.uae_compliance.einvoice.inbound_purchase import (
	make_draft,
	purchase_plan,
	purchase_warnings,
)
from uae_compliance.uae_compliance.einvoice.inbound_transactions import get_transactions

DATE = "2026-10-05"
PI = "Purchase Invoice"
PR = "Purchase Receipt"


def make_source(
	*,
	order=True,
	stock=True,
	qty=2,
	rate=450,
	order_qty=3,
	base_qty=1,
	paid=0,
	split=False,
	order_rate=None,
	currency="AED",
	service=False,
	before_fetch=None,
):
	"""An independently received invoice. Roll back the company settings with the transaction."""
	company = get_uae_test_company()
	_, tax = get_vat_accounts(company)
	supplier = frappe.get_doc(
		doctype="Supplier", supplier_name="_Test Inbound Seller", uae_tin="1555555555"
	).insert()
	item = make_item("_Test Inbound Chair")
	item.is_stock_item = stock
	item.save()
	warehouse = frappe.db.get_value("Warehouse", {"company": company, "is_group": 0, "disabled": 0})
	frappe.db.set_value("UOM", "Nos", "uae_uncefact_code", "H87")
	po = None
	if order:
		po = (
			frappe.get_doc(
				doctype="Purchase Order",
				company=company,
				supplier=supplier.name,
				transaction_date=DATE,
				schedule_date=DATE,
				currency="AED",
				disable_rounded_total=1,
				items=[
					dict(
						item_code=item.name,
						qty=order_qty,
						rate=order_rate if order_rate is not None else rate / base_qty,
						warehouse=warehouse,
					)
				],
				taxes=[
					dict(
						category="Total",
						charge_type="On Net Total",
						account_head=tax,
						rate=5,
						description="VAT",
					)
				],
			)
			.insert()
			.submit()
		)
	net = flt(qty * rate / base_qty, 2)
	vat = flt(net * 0.05, 2)
	document = InboundDocument(
		provider_reference="ref-42",
		model=dict(
			kind="Invoice",
			type_code="380",
			number="INV-42",
			uuid="uuid-42",
			currency=currency,
			seller_tin=supplier.uae_tin,
			seller_name=supplier.supplier_name,
			seller_trn="",
			taxable=net,
			tax_total=vat,
			payable=net + vat - paid,
			issue_date=DATE,
			buyer_tin="",
			buyer_trn="",
		),
		preparation=dict(
			purchase_order_reference=po.name if po else None,
			paid_amount=paid,
			items=[
				dict(
					buyer_item_code=item.name,
					qty=qty,
					source_uom="H87",
					price=rate,
					price_base_qty=base_qty,
					price_base_uom="H87",
					net_amount=net,
					tax_category="S",
					tax_rate=5,
					tax_amount=vat,
				)
			],
		),
	)
	if service:
		extra = make_item("_Test Inbound Service")
		document.preparation["items"].append(
			dict(
				buyer_item_code=extra.name,
				qty=1,
				price=50,
				source_uom="H87",
				price_base_qty=1,
				net_amount=50,
				tax_rate=5,
				tax_amount=2.5,
				tax_category="S",
			)
		)
		document.model.update(taxable=net + 50, tax_total=vat + 2.5, payable=net + vat + 52.5)
	if split:
		row = document.preparation["items"][0]
		document.preparation["items"] = [
			dict(row, qty=qty / 2, net_amount=net / 2, tax_amount=vat / 2) for _ in range(2)
		]
	if before_fetch:
		before_fetch(po, document)
	_log_document(frappe._dict(company=company, environment="Sandbox", provider="Microvista"), document)
	return frappe.get_doc("UAE Inbound Invoice", {"company": company, "uuid": "uuid-42"})


def draft(source, doctype):
	source.reload()
	return make_draft(source, get_transactions(source), doctype)


class TestInboundPurchase(FrappeTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("inbound_purchase")
		self.addCleanup(frappe.clear_document_cache, "Buying Settings", "Buying Settings")
		self.addCleanup(frappe.db.rollback, save_point="inbound_purchase")

	def test_invoice_first(self):
		source = make_source(paid=945)
		self.assertEqual(source.status, "Ready", source.review_reason)
		pi = draft(source, PI)
		self.assertTrue(pi.is_new())
		self.assertEqual(pi.items[0].uae_vat_category, "Standard Rated")
		self.assertEqual((pi.bill_no, getdate(pi.bill_date)), ("INV-42", getdate(DATE)))
		self.assertEqual((pi.net_total, pi.total_taxes_and_charges, pi.grand_total), (900, 45, 945))
		self.assertEqual(sum(term.payment_amount for term in pi.payment_schedule), 945)
		self.assertFalse(any("Rounding Adjustment" in warning for warning in purchase_warnings(source, pi)))
		pi.insert().submit().reload()
		self.assertEqual((pi.is_paid, pi.outstanding_amount), (0, 945))
		self.assertEqual(pi.items[0].uae_vat_category, "Standard Rated")
		pr = draft(source, PR)
		self.assertEqual(pr.items[0].purchase_invoice_item, pi.items[0].name)
		pr.insert().submit().reload()
		self.assert_posted(source, pi)

	def test_order_receipt_after_linked_invoice(self):
		source = make_source()
		pi = draft(source, PI).insert().submit().reload()
		stale = draft(source, PR)
		one = purchase_order.make_purchase_receipt(source.purchase_order)
		one.items[0].received_qty = one.items[0].qty = 1
		one.insert().submit().reload()
		self.assertFalse(one.items[0].purchase_invoice_item)
		self.assertEqual(one.items[0].billed_amt, 450)
		self.assertEqual(source.reload().receipt_status, "Partial", source.review_reason)
		self.assertRaises(frappe.ValidationError, stale.insert)
		two = draft(source, PR)
		self.assertEqual((two.items[0].qty, two.items[0].purchase_invoice_item), (1, pi.items[0].name))
		two.insert().submit().reload()
		self.assert_posted(source, pi.reload())

	def test_split_order_receipts_after_linked_invoice(self):
		source = make_source()
		pi = draft(source, PI).insert().submit()

		def receive_one():
			pr = purchase_order.make_purchase_receipt(source.purchase_order)
			pr.items[0].received_qty = pr.items[0].qty = 1
			pr.insert().submit().reload()
			self.assertFalse(pr.items[0].purchase_invoice_item)
			self.assertEqual(pr.items[0].billed_amt, 450)
			return pr

		one = receive_one()
		stale = draft(source, PR)
		self.assertEqual(stale.items[0].qty, 1)
		two = receive_one()
		self.assert_posted(source, pi.reload())
		po_item = frappe.get_doc("Purchase Order", source.purchase_order).items[0]
		self.assertEqual(po_item.qty - po_item.received_qty, 1)

		source.items[0].existing_receipt = one.name
		source.items[0].existing_receipt_item = one.items[0].name
		source.save().reload()
		self.assertEqual((source.status, source.receipt_status), ("Completed", "Submitted"))
		plan = purchase_plan(source, get_transactions(source))
		self.assertEqual({r.name for r in plan.receipts}, {one.name, two.name})
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		self.assertRaisesRegex(frappe.ValidationError, "Only 0", stale.insert)

	def test_multiple_invoices_for_order_receipt_require_selection(self):
		source = make_source()
		earlier = purchase_order.make_purchase_invoice(source.purchase_order)
		earlier.items[0].qty = 1
		earlier.bill_no, earlier.bill_date = "PREVIOUS", DATE
		earlier.insert().submit()
		pi = draft(source, PI).insert().submit()
		one = purchase_order.make_purchase_receipt(source.purchase_order)
		one.items[0].received_qty = one.items[0].qty = 1
		one.insert().submit().reload()
		self.assertEqual(source.reload().status, "Needs Review")
		self.assertIn(one.name, source.review_reason)
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		source.items[0].existing_receipt = one.name
		source.items[0].existing_receipt_item = one.items[0].name
		source.save()
		two = draft(source, PR)
		self.assertEqual((two.items[0].qty, two.items[0].purchase_invoice_item), (1, pi.items[0].name))
		two.insert().submit().reload()
		self.assertEqual(source.reload().status, "Completed", source.review_reason)

	def test_partial_receipts_first(self):
		source = make_source()
		one = draft(source, PR)
		one.items[0].qty = one.items[0].received_qty = 1
		one.insert().submit().reload()
		self.assertEqual(source.reload().receipt_status, "Partial", source.review_reason)
		self.assertRaises(frappe.ValidationError, draft, source, PI)
		two = draft(source, PR)
		self.assertEqual(two.items[0].received_qty, 1)
		two.insert().submit().reload()
		pi = draft(source, PI)
		self.assertEqual({r.pr_detail for r in pi.items}, {one.items[0].name, two.items[0].name})
		self.assertEqual({r.po_detail for r in pi.items}, {source.items[0].purchase_order_item})
		pi.insert().submit().reload()
		self.assert_posted(source, pi)

	def assert_posted(self, source, pi):
		source.reload()
		self.assertEqual(source.status, "Completed", source.review_reason)
		po = frappe.get_doc("Purchase Order", source.purchase_order)
		self.assertEqual((po.items[0].received_qty, po.items[0].billed_amt), (2, 900))
		movements = frappe.get_all(
			"Stock Ledger Entry",
			filters={"item_code": source.items[0].item_code, "is_cancelled": 0},
			pluck="actual_qty",
		)
		self.assertEqual(sum(movements), 2)
		payables = frappe.get_all(
			"GL Entry",
			filters={"company": source.company, "party": source.supplier, "is_cancelled": 0},
			pluck="credit",
		)
		self.assertEqual(sum(payables), 945)
		self.assertEqual((pi.net_total, pi.total_taxes_and_charges, pi.outstanding_amount), (900, 45, 945))
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		self.assertRaises(frappe.ValidationError, draft, source, PI)

	def test_standalone_free_service_keeps_zero_despite_price_list(self):
		source = make_source(order=False, stock=False, rate=0)
		self.assertEqual(source.receipt_status, "Not Required")
		frappe.get_doc(
			doctype="Item Price",
			item_code=source.items[0].item_code,
			price_list="Standard Buying",
			price_list_rate=450,
			uom="Nos",
			valid_from=DATE,
		).insert()
		pi = draft(source, PI)
		self.assertEqual(pi.items[0].net_amount, 0)
		pi.insert().submit().reload()
		self.assertEqual(pi.net_total, 0)
		self.assertEqual(source.reload().status, "Completed")

	def standalone_source(self):
		source = make_source(order=False)
		source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": source.company, "is_group": 0, "disabled": 0}
		)
		source.save()
		return source

	def standalone_bill(self, source, number):
		bill = create_submitted_purchase_invoice(
			[dict(item_code=source.items[0].item_code, qty=2, rate=450, warehouse=source.warehouse)],
			taxes=[(get_vat_accounts(source.company)[1], 5, "Add")],
			supplier=source.supplier,
			company=source.company,
			bill_no=number,
			bill_date=DATE,
			posting_date=DATE,
		).reload()
		self.assertEqual((bill.update_stock, bill.outstanding_amount), (0, 945))
		return bill

	def standalone_receipt(self, source, qty=2):
		pr = draft(source, PR)
		pr.uae_inbound_invoice = pr.items[0].uae_inbound_invoice_item = None
		pr.items[0].qty = pr.items[0].received_qty = qty
		return pr.insert().submit().reload()

	def bill_receipt(self, receipt, number, qty):
		bill = purchase_receipt.make_purchase_invoice(receipt.name)
		bill.bill_no, bill.bill_date = number, DATE
		bill.items[0].qty = bill.items[0].received_qty = qty
		bill.insert().submit().reload()
		self.assertEqual(bill.items[0].pr_detail, receipt.items[0].name)
		return bill

	def select_receipt(self, source, receipt, status, receipt_status, remaining):
		source.items[0].existing_receipt = receipt.name
		source.items[0].existing_receipt_item = receipt.items[0].name
		source.save().reload()
		self.assertEqual(
			(source.status, source.receipt_status), (status, receipt_status), source.review_reason
		)
		plan = purchase_plan(source, get_transactions(source))
		self.assertEqual(plan.lines[source.items[0].name].remaining, remaining)

	def receive_and_cancel(self, source, bill, qty):
		previous = source.receipt_status
		receipt = draft(source, PR)
		receipt.supplier_delivery_note = "DN-42"
		receipt.insert().reload()
		self.assertEqual(source.reload().receipt_status, "Draft")
		self.assertEqual(receipt.items[0].qty, qty)
		receipt.submit().reload()
		self.assertEqual(
			(receipt.items[0].purchase_invoice_item, receipt.items[0].qty), (bill.items[0].name, qty)
		)
		movements = frappe.get_all(
			"Stock Ledger Entry", filters={"voucher_no": receipt.name, "is_cancelled": 0}, pluck="actual_qty"
		)
		self.assertEqual(movements, [qty])
		self.assertEqual((source.reload().status, source.receipt_status), ("Completed", "Submitted"))
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		receipt.cancel().reload()
		self.assertEqual((source.reload().status, source.receipt_status), ("In Progress", previous))
		self.assertEqual(draft(source, PR).items[0].qty, qty)

	def test_standalone_receipt_from_another_bill(self):
		source = self.standalone_source()
		earlier = self.standalone_bill(source, "INV-41")
		receipt = make_purchase_receipt(earlier.name).insert().submit().reload()
		self.assertEqual(receipt.items[0].purchase_invoice_item, earlier.items[0].name)
		bill = self.standalone_bill(source, "INV-42")
		self.select_receipt(source, receipt, "Needs Review", "Needs Review", 2)
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		source.items[0].existing_receipt = source.items[0].existing_receipt_item = None
		source.save().reload()
		self.receive_and_cancel(source, bill, 2)
		own = make_purchase_receipt(bill.name).insert().submit().reload()
		self.select_receipt(source, own, "Completed", "Submitted", 0)

	def test_standalone_receipt_billed_elsewhere(self):
		source = self.standalone_source()
		receipt = self.standalone_receipt(source)
		bill = self.standalone_bill(source, "INV-42")
		self.select_receipt(source, receipt, "Completed", "Submitted", 0)
		earlier = self.bill_receipt(receipt, "INV-40", 1)
		self.select_receipt(source, receipt, "In Progress", "Partial", 1)
		self.receive_and_cancel(source, bill, 1)
		earlier.cancel()
		self.bill_receipt(receipt, "INV-41", 2)
		self.select_receipt(source, receipt, "Needs Review", "Needs Review", 2)
		self.assertRaises(frappe.ValidationError, draft, source, PR)

	def test_standalone_receipt_with_one_or_two_units_free(self):
		source = self.standalone_source()
		receipt = self.standalone_receipt(source, qty=3)
		self.standalone_bill(source, "INV-42")
		earlier = self.bill_receipt(receipt, "INV-40", 1)
		self.select_receipt(source, receipt, "Completed", "Submitted", 0)
		earlier.cancel()
		self.bill_receipt(receipt, "INV-41", 2)
		self.select_receipt(source, receipt, "In Progress", "Partial", 1)

	def test_standalone_receipt_shared_by_two_bills(self):
		source = self.standalone_source()
		receipt = self.standalone_receipt(source, qty=3)
		self.bill_receipt(receipt, "INV-41", 1)
		self.select_receipt(source, receipt, "In Progress", "Submitted", 0)
		bill = draft(source, PI).insert().submit().reload()
		self.assertEqual((bill.items[0].pr_detail, bill.items[0].qty), (receipt.items[0].name, 2))
		self.select_receipt(source, receipt, "Completed", "Submitted", 0)

	def test_standalone_receipt_with_rows_from_two_bills(self):
		source = self.standalone_source()
		earlier = self.standalone_bill(source, "INV-41")
		bill = self.standalone_bill(source, "INV-42")
		receipt = make_purchase_receipt(bill.name)
		receipt.items[0].received_qty = receipt.items[0].qty = 1
		receipt = make_purchase_receipt(earlier.name, target_doc=receipt).insert().submit().reload()
		self.assertEqual(source.reload().receipt_status, "Partial")
		self.select_receipt(source, receipt, "In Progress", "Partial", 1)

	def test_standalone_receipt_then_invoice(self):
		source = self.standalone_source()
		pr = self.standalone_receipt(source)
		self.select_receipt(source, pr, "In Progress", "Submitted", 0)
		pi = draft(source, PI)
		self.assertEqual(pi.items[0].pr_detail, pr.items[0].name)
		pi.insert().submit().reload()
		self.assertEqual(source.reload().status, "Completed")

	def test_order_price_difference_and_free_item(self):
		frappe.db.set_single_value("Buying Settings", "maintain_same_rate_action", "Warn")
		source = make_source(rate=0, order_rate=450)
		plan = purchase_plan(source, get_transactions(source))
		self.assertTrue(any("450" in warning for warning in plan.warnings))
		pi = draft(source, PI)
		pi.insert().submit().reload()
		self.assertEqual((pi.items[0].rate, pi.net_total), (0, 0))

	def test_supplier_rows_share_an_order_row(self):
		source = make_source(split=True)
		pi = draft(source, PI)
		self.assertEqual([r.qty for r in pi.items], [1, 1])
		self.assertEqual({r.uae_inbound_invoice_item for r in pi.items}, {r.name for r in source.items})
		pi.insert().submit()
		draft(source, PR).insert().submit()
		self.assert_posted(source, pi.reload())

	def test_order_balance_is_shared(self):
		source = make_source(split=True, qty=4)
		self.assertEqual(source.status, "Needs Review")
		self.assertRaises(frappe.ValidationError, draft, source, PI)
		self.assertRaises(frappe.ValidationError, draft, source, PR)

	def test_existing_external_receipt(self):
		source = make_source()
		pr = purchase_order.make_purchase_receipt(source.purchase_order)
		pr.items[0].received_qty = pr.items[0].qty = 2
		pr.insert().submit()
		self.assertEqual(source.reload().receipt_status, "Submitted", source.review_reason)
		pi = draft(source, PI)
		self.assertEqual(pi.items[0].pr_detail, pr.items[0].name)
		pi.insert().submit()
		self.assert_posted(source, pi.reload())

	def test_bill_only_the_unreturned_receipt_quantity(self):
		self.check_receipt_balance("Nos", 1)

	def test_bill_after_return_in_a_different_unit(self):
		self.check_receipt_balance("Box", 2)

	def check_receipt_balance(self, uom, factor):
		frappe.db.set_single_value("Buying Settings", "bill_for_rejected_quantity_in_purchase_invoice", 0)
		source = make_source(qty=8, order_qty=10)
		if uom != "Nos":
			item = frappe.get_doc("Item", source.items[0].item_code)
			item.append("uoms", {"uom": uom, "conversion_factor": factor})
			item.save()
		buyer = self.enterContext(test_user(roles=["Purchase User", "Accounts User"]))
		self.enterContext(self.set_user(buyer.name))

		receipt = purchase_order.make_purchase_receipt(source.purchase_order)
		receipt.set_posting_time, receipt.posting_date = 1, DATE
		receipt.insert().submit().reload()
		self.assertEqual(receipt.items[0].qty, 10)
		credit = purchase_receipt.make_purchase_return(receipt.name)
		credit.set_posting_time, credit.posting_date = 1, DATE
		row = credit.items[0]
		row.uom, row.conversion_factor, row.rate = uom, factor, 450 * factor
		row.qty = row.received_qty = -2 / factor
		credit.insert().submit().reload()
		self.assertEqual((credit.items[0].uom, credit.items[0].stock_qty), (uom, -2))

		bill = draft(source, PI)
		bill.set_posting_time, bill.posting_date = 1, DATE
		bill.insert().submit().reload()
		self.assertEqual((bill.items[0].pr_detail, bill.items[0].qty), (receipt.items[0].name, 8))
		self.assertEqual((bill.net_total, bill.total_taxes_and_charges, bill.grand_total), (3600, 180, 3780))
		self.assertEqual(source.reload().status, "Completed", source.review_reason)

	def test_unbilled_order_receipts_before_fetch(self):
		receipts = []

		def receive_both(po, document):
			for _ in range(2):
				pr = purchase_order.make_purchase_receipt(po.name)
				pr.items[0].received_qty = pr.items[0].qty = 1
				pr.insert().submit().reload()
				self.assertEqual(pr.items[0].billed_amt, 0)
				receipts.append(pr)

		source = make_source(before_fetch=receive_both)
		self.assertEqual(
			(source.receipt_status, source.invoice_status), ("Submitted", "Ready"), source.review_reason
		)
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		source.items[0].existing_receipt = receipts[0].name
		source.items[0].existing_receipt_item = receipts[0].items[0].name
		source.save().reload()
		self.assertEqual(source.receipt_status, "Submitted", source.review_reason)
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		third = purchase_order.make_purchase_receipt(source.purchase_order)
		self.assertEqual(third.items[0].qty, 1)
		third.uae_inbound_invoice = source.name
		third.items[0].uae_inbound_invoice_item = source.items[0].name
		self.assertRaisesRegex(frappe.ValidationError, "Only 0", third.insert)

		pi = draft(source, PI)
		self.assertEqual(pi.bill_no, "INV-42")
		self.assertEqual({r.pr_detail for r in pi.items}, {pr.items[0].name for pr in receipts})
		self.assertEqual({r.po_detail for r in pi.items}, {source.items[0].purchase_order_item})
		pi.insert().submit().reload()
		self.assert_posted(source, pi)

	def test_order_billing_exhausted_external_receipt(self):
		source = make_source(qty=1)
		pr = purchase_order.make_purchase_receipt(source.purchase_order)
		pr.items[0].received_qty = pr.items[0].qty = 2
		pr.insert().submit()
		earlier = purchase_order.make_purchase_invoice(source.purchase_order)
		earlier.items[0].qty = 2
		earlier.bill_no, earlier.bill_date = "PREVIOUS", DATE
		earlier.insert().submit()
		self.assertEqual(pr.reload().items[0].billed_amt, 900)
		pi = draft(source, PI)
		self.assertFalse(pi.items[0].pr_detail)
		self.assertEqual(pi.items[0].qty, 1)
		source.items[0].existing_receipt = pr.name
		source.items[0].existing_receipt_item = pr.items[0].name
		source.save()
		self.assertRaises(frappe.ValidationError, draft, source, PI)
		source.items[0].existing_receipt = source.items[0].existing_receipt_item = None
		source.save()
		pi.insert().submit()
		source.items[0].existing_receipt = pr.name
		source.items[0].existing_receipt_item = pr.items[0].name
		source.save()
		self.assertEqual(source.status, "Needs Review")
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		source.items[0].existing_receipt = source.items[0].existing_receipt_item = None
		source.save()
		final = draft(source, PR).insert().submit()
		self.assertEqual(final.items[0].qty, 1)
		self.assertEqual(source.reload().status, "Completed", source.review_reason)

	def test_external_invoice_is_not_billed_again(self):
		source = make_source()
		pi = purchase_order.make_purchase_invoice(source.purchase_order)
		pi.bill_no, pi.bill_date = "INV-42", DATE
		pi.items[0].qty = 2
		pi.insert().submit()
		self.assertEqual(source.reload().invoice_status, "Submitted", source.review_reason)
		self.assertRaises(frappe.ValidationError, draft, source, PI)
		pr = draft(source, PR)
		self.assertEqual(pr.items[0].purchase_invoice_item, pi.items[0].name)
		pr.insert().submit()
		self.assert_posted(source, pi.reload())

	def complete_order(self, po, document):
		self.receipt = purchase_order.make_purchase_receipt(po.name).insert().submit().reload()
		self.invoice = purchase_receipt.make_purchase_invoice(self.receipt.name)
		self.invoice.bill_no, self.invoice.bill_date = "INV-42", DATE
		self.invoice.insert().submit().reload()
		self.assertEqual(po.reload().status, "Completed")

	def test_completed_purchase_before_fetch(self):
		source = make_source(order_qty=2, before_fetch=self.complete_order)
		self.assertEqual(source.status, "Completed", source.review_reason)
		self.assertEqual(source.purchase_order, self.invoice.items[0].purchase_order)
		self.assertEqual(source.items[0].purchase_order_item, self.invoice.items[0].po_detail)
		filters = dict(company=source.company, supplier=source.supplier, currency=source.currency)
		self.assertFalse(open_orders("Purchase Order", source.purchase_order, "name", 0, 10, filters))
		plan = purchase_plan(source, get_transactions(source))
		self.assertEqual(plan.invoice.name, self.invoice.name)
		self.assertEqual([r.name for r in plan.receipts], [self.receipt.name])
		self.assert_posted(source, self.invoice)

	def test_completed_order_without_supplier_reference(self):
		def receive_and_bill(po, document):
			purchase_order.make_purchase_receipt(po.name).insert().submit()
			self.invoice = purchase_order.make_purchase_invoice(po.name)
			self.invoice.bill_no, self.invoice.bill_date = "INV-42", DATE
			self.invoice.insert().submit().reload()
			self.assertFalse(self.invoice.items[0].pr_detail)
			document.preparation["purchase_order_reference"] = None

		source = make_source(order_qty=2, before_fetch=receive_and_bill)
		self.assertEqual(source.purchase_order, self.invoice.items[0].purchase_order)
		self.assert_posted(source, self.invoice)

	def test_completed_order_does_not_resolve_ambiguous_invoice_lines(self):
		source = make_source(order_qty=2, split=True, before_fetch=self.complete_order)
		self.assertEqual(source.status, "Needs Review")
		self.assertFalse(source.purchase_order)
		self.assertRaises(frappe.ValidationError, draft, source, PI)
		self.assertRaises(frappe.ValidationError, draft, source, PR)

	def test_price_base_and_native_vat(self):
		source = make_source(qty=1, rate=100000, base_qty=11)
		pi = draft(source, PI).insert().submit().reload()
		self.assertEqual(
			(pi.net_total, pi.total_taxes_and_charges, pi.grand_total), (9090.91, 454.55, 9545.46)
		)

	def test_invoice_rounding_difference_on_save(self):
		frappe.db.set_value("Currency", "AED", "smallest_currency_fraction_value", 1)
		source = make_source(qty=1)
		pi = draft(source, PI)
		pi.set_posting_time = 1
		pi.posting_date = DATE
		pi.disable_rounded_total = 0
		frappe.clear_messages()
		pi.insert().reload()
		self.assertEqual(pi.grand_total, 472.5)
		self.assertIn(pi.outstanding_amount, (472, 473))
		warnings = [m["message"] for m in frappe.get_message_log() if "Rounding Adjustment" in m["message"]]
		self.assertEqual(len(warnings), 1)
		self.assertIn("Disable Rounded Total", warnings[0])

		def rounding_warnings():
			return [w for w in purchase_warnings(source, pi) if "Rounding Adjustment" in w]

		source.rounding_amount = pi.rounding_adjustment
		self.assertEqual(rounding_warnings(), [])
		pi.disable_rounded_total = 1
		pi.save().reload()
		warnings = rounding_warnings()
		self.assertEqual(len(warnings), 1)
		self.assertNotIn("Disable Rounded Total", warnings[0])
		source.reload()
		self.assertEqual(rounding_warnings(), [])
		pi.submit().reload()
		self.assertEqual((pi.rounding_adjustment, pi.paid_amount, pi.outstanding_amount), (0, 0, 472.5))

	def test_small_tax_difference_and_line_adjustments_are_visible(self):
		source = make_source(order=False)
		row = source.items[0]
		row.allowance_amount, row.charge_amount, row.net_amount = 20, 10, 890
		row.tax_amount += 0.03
		pi = make_draft(source, get_transactions(source), PI)
		self.assertEqual((pi.items[0].rate, pi.net_total), (445, 890))
		self.assertTrue(any("45.03" in warning for warning in purchase_warnings(source, pi)))

	def test_no_warehouse_blocks_receipt_only(self):
		source = make_source(order=False)
		self.addCleanup(frappe.clear_document_cache, "Stock Settings", "Stock Settings")
		frappe.db.set_single_value("Stock Settings", "default_warehouse", None)
		item = frappe.get_doc("Item", source.items[0].item_code)
		for row in item.item_defaults:
			row.default_warehouse = None
		item.save()
		source.save()
		self.assertEqual((source.invoice_status, source.receipt_status), ("Ready", "Needs Review"))
		self.assertEqual(source.status, "Partially Ready")
		self.assertIn("Warehouse", source.review_reason)
		self.assertEqual(draft(source, PI).items[0].qty, 2)

	def test_local_conversion_preserves_stock_and_net(self):
		source = make_source(order=False)
		item = frappe.get_doc("Item", source.items[0].item_code)
		item.append("uoms", {"uom": "Box", "conversion_factor": 2})
		item.save()
		source.items[0].uom = "Box"
		source.save()
		pi = draft(source, PI).insert().submit().reload()
		row = pi.items[0]
		self.assertEqual((row.qty, row.stock_qty, row.net_amount), (1, 2, 900))

	def test_warehouse_and_supplier_exceptions_are_path_specific(self):
		frappe.db.set_single_value("Buying Settings", {"po_required": "Yes", "pr_required": "Yes"})
		source = make_source(order=False)
		frappe.db.set_value(
			"Supplier",
			source.supplier,
			{
				"allow_purchase_invoice_creation_without_purchase_order": 1,
				"allow_purchase_invoice_creation_without_purchase_receipt": 1,
			},
		)
		self.assertRaises(frappe.ValidationError, draft, source, PR)
		self.assertEqual(draft(source, PI).net_total, 900)

	def test_no_exchange_rate_on_posting_date(self):
		self.addCleanup(
			frappe.clear_document_cache, "Currency Exchange Settings", "Currency Exchange Settings"
		)
		frappe.db.set_single_value("Currency Exchange Settings", "disabled", 1)
		source = make_source(order=False, currency="USD")
		self.assertRaisesRegex(frappe.ValidationError, "(?i)exchange rate", draft, source, PI)

	def test_multiple_external_receipts_require_selection(self):
		source = make_source(qty=1)
		for _ in range(2):
			pr = purchase_order.make_purchase_receipt(source.purchase_order)
			pr.items[0].received_qty = pr.items[0].qty = 1
			pr.insert().submit()
		self.assertEqual(source.reload().status, "Needs Review")
		self.assertRaises(frappe.ValidationError, draft, source, PI)
		source.items[0].existing_receipt = pr.name
		source.items[0].existing_receipt_item = pr.items[0].name
		source.save()
		pi = draft(source, PI).insert().submit().reload()
		self.assertEqual(pi.items[0].pr_detail, pr.items[0].name)

	def test_mixed_service_is_invoiced_once_after_receiving_goods(self):
		source = make_source(order=False, service=True)
		source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": source.company, "is_group": 0, "disabled": 0}
		)
		source.save()
		pr = draft(source, PR).insert().submit()
		self.assertEqual(len(pr.items), 1)
		pi = draft(source, PI).insert().submit().reload()
		self.assertEqual((len(pi.items), pi.net_total), (2, 950))
		self.assertEqual([r.pr_detail for r in pi.items if r.pr_detail], [pr.items[0].name])
