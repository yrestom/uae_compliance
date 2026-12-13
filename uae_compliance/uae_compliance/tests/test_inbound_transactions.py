import frappe
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_purchase_receipt
from erpnext.buying.report.purchase_order_analysis.purchase_order_analysis import get_billed_qty_data
from frappe.tests import IntegrationTestCase

from uae_compliance.tests import get_vat_accounts, make_purchase_invoice
from uae_compliance.uae_compliance.einvoice import reconciliation
from uae_compliance.uae_compliance.einvoice.inbound_transactions import get_transactions
from uae_compliance.uae_compliance.tests.test_inbound_purchase import DATE, PI, PR, draft, make_source


class TestInboundTransactions(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("inbound_transactions")
		self.addCleanup(frappe.clear_document_cache, "Buying Settings", "Buying Settings")
		self.addCleanup(frappe.db.rollback, save_point="inbound_transactions")

	def purchase(self, doctype):
		target = draft(self.source, doctype)
		target.set_posting_time = 1
		target.posting_date = DATE
		return target

	def test_draft_claim_and_deletion(self):
		self.source = make_source()
		first, other, receipt = self.purchase(PI), self.purchase(PI), self.purchase(PR)
		first.insert().reload()
		self.assertEqual(self.source.reload().invoice_status, "Draft")
		self.assertEqual(self.source.status, "In Progress")
		self.assertRaises(frappe.ValidationError, other.insert)
		self.assertRaises(frappe.ValidationError, receipt.insert)
		self.assertRaises(
			frappe.ValidationError, reconciliation.link_documents, self.source.einvoice_log, first.name
		)

		duplicate = frappe.copy_doc(first, ignore_no_copy=False)
		self.assertFalse(duplicate.uae_inbound_invoice)
		self.assertFalse(duplicate.items[0].uae_inbound_invoice_item)
		first.uae_inbound_invoice = None
		self.assertRaisesRegex(frappe.ValidationError, "original UAE Inbound Invoice", first.save)
		first.reload().delete()
		self.assertEqual(self.source.reload().status, "Ready")
		self.assertFalse(get_transactions(self.source).invoices)
		self.purchase(PI).insert()

	def test_update_stock_counts_rejected_units_for_receipt_and_follows_billing_settings(self):
		frappe.db.set_single_value("Buying Settings", "bill_for_rejected_quantity_in_purchase_invoice", 0)
		self.source = make_source()
		bill = self.purchase(PI).insert()

		def save_with_rejection(accepted):
			bill.reload()
			bill.update_stock = 1
			item = bill.items[0]
			item.qty = accepted
			item.received_qty = accepted + 1
			item.rejected_qty = 1
			item.rejected_warehouse = frappe.db.get_value(
				"Warehouse",
				{"company": bill.company, "is_group": 0, "disabled": 0, "name": ("!=", item.warehouse)},
			)
			bill.save()

		self.assertRaisesRegex(frappe.ValidationError, "remains to receive", save_with_rejection, 2)
		self.assertRaisesRegex(frappe.ValidationError, "full quantity", save_with_rejection, 1)
		frappe.db.set_single_value(
			"Buying Settings",
			{
				"bill_for_rejected_quantity_in_purchase_invoice": 1,
				"set_valuation_rate_for_rejected_materials": 1,
			},
		)
		save_with_rejection(1)
		bill.reload()
		self.assertEqual(self.source.reload().invoice_status, "Draft")
		bill.submit().reload()
		item = bill.items[0]
		self.assertEqual((item.received_qty, item.qty, item.rejected_qty), (2, 1, 1))
		self.assertEqual(
			(bill.net_total, bill.total_taxes_and_charges, bill.outstanding_amount), (900, 45, 945)
		)
		self.assertEqual(self.source.reload().status, "Completed")
		stock = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": bill.name, "is_cancelled": 0},
			fields=["warehouse", "actual_qty"],
		)
		self.assertEqual(
			{r.warehouse: r.actual_qty for r in stock}, {item.warehouse: 1, item.rejected_warehouse: 1}
		)

	def test_update_stock_cancel_amend_and_reconciliation(self):
		self.source = make_source()
		receipt = self.purchase(PR)
		bill = self.purchase(PI).insert()
		bill.update_stock = 1
		bill.save().reload()
		self.assertEqual(bill.items[0].uae_inbound_invoice_item, self.source.items[0].name)
		bill.submit().reload()
		self.assertEqual(bill.items[0].received_qty, 2)
		self.assertEqual(self.source.reload().receipt_status, "Not Required")
		self.assertEqual(self.source.status, "Completed")
		self.assertRaises(frappe.ValidationError, receipt.insert)
		self.assert_posting(bill)
		log = frappe.get_doc(reconciliation.LOG, self.source.einvoice_log)
		self.assertFalse(log.link_name)
		reconciliation.link_documents(log.name, bill.name)
		self.assertEqual(log.reload().link_name, bill.name)
		bill.cancel().reload()
		self.assertFalse(log.reload().link_name)
		self.assertEqual(self.source.reload().status, "Ready")

		amendment = frappe.copy_doc(bill)
		amendment.amended_from = bill.name
		amendment.docstatus = 0
		amendment.insert().submit().reload()
		self.assertEqual(amendment.uae_inbound_invoice, self.source.name)
		self.assertEqual(amendment.items[0].uae_inbound_invoice_item, self.source.items[0].name)
		self.assertEqual(self.source.reload().status, "Completed")
		self.assertEqual(
			{d.name: d.docstatus for d in get_transactions(self.source).invoices},
			{bill.name: 2, amendment.name: 1},
		)
		self.assert_posting(amendment)

	def test_receipt_balance_and_previous_document_are_checked_again(self):
		self.source = make_source()
		stale = self.purchase(PR)
		first = self.purchase(PR).insert()
		first.items[0].qty = first.items[0].received_qty = 1
		first.save().submit().reload()
		self.assertEqual(first.items[0].received_qty, 1)
		self.assertEqual(self.source.reload().receipt_status, "Partial")
		self.assertRaisesRegex(frappe.ValidationError, "remains to receive", stale.insert)
		last = self.purchase(PR).insert().submit().reload()
		self.assertEqual(last.items[0].qty, 1)
		self.assertEqual(self.source.reload().receipt_status, "Submitted")
		bill = self.purchase(PI).insert().reload()
		self.assertEqual({r.purchase_receipt for r in bill.items}, {first.name, last.name})
		bill.items[0].purchase_receipt = bill.items[0].pr_detail = None
		self.assertRaisesRegex(frappe.ValidationError, "Purchase Receipt", bill.submit)
		bill.reload().submit().reload()
		self.assertEqual(self.source.reload().status, "Completed")
		self.assert_posting(bill)
		bill.cancel()
		last.reload().cancel()
		self.assertEqual(self.source.reload().receipt_status, "Partial")
		self.assertEqual(self.purchase(PR).items[0].qty, 1)

	def test_invoice_edits_do_not_release_the_order_or_change_the_billed_quantity(self):
		self.source = make_source()
		bill = self.purchase(PI).insert()
		bill.bill_no = "INV-43"
		self.assertRaisesRegex(frappe.ValidationError, "Supplier Invoice No", bill.save)
		bill.reload().items[0].qty = 1
		self.assertRaisesRegex(frappe.ValidationError, "full quantity", bill.save)
		item = bill.reload().items[0]
		item.po_detail = item.purchase_order = None
		self.assertRaisesRegex(frappe.ValidationError, "Purchase Order", bill.save)
		bill.reload().items[0].uae_inbound_invoice_item = None
		self.assertRaisesRegex(frappe.ValidationError, "Item and UOM", bill.submit)
		bill.reload().submit().reload()
		receipt = self.purchase(PR).insert()
		item = receipt.items[0]
		item.purchase_invoice = item.purchase_invoice_item = None
		self.assertRaisesRegex(frappe.ValidationError, "Purchase Invoice", receipt.submit)
		receipt.reload().submit().reload()
		self.assertEqual(self.source.reload().status, "Completed")
		self.assert_posting(bill)

	def standalone_bill(self):
		self.source = make_source(order=False)
		self.source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": self.source.company, "is_group": 0, "disabled": 0}
		)
		self.source.save()
		return self.independent_bill(self.source, self.source.warehouse)

	def independent_bill(self, doc, warehouse):
		return make_purchase_invoice(
			[dict(item_code=doc.items[0].item_code, qty=2, rate=450, warehouse=warehouse)],
			taxes=[(get_vat_accounts(doc.company)[1], 5, "Add")],
			supplier=doc.supplier,
			company=doc.company,
			bill_no="INV/42",
			bill_date=DATE,
			posting_date=DATE,
			update_stock=1,
		)

	def test_undated_bill_before_fetch_requires_review_without_linking(self):
		def post_bill(order, document):
			self.bill = self.independent_bill(order, order.items[0].warehouse)
			self.bill.bill_date = None
			self.bill.insert().submit().reload()

		self.source = make_source(before_fetch=post_bill)
		self.assertFalse(self.bill.bill_date)
		self.assertEqual(self.source.status, "Needs Review", self.source.review_reason)
		self.assertIn(self.bill.name, self.source.review_reason)
		self.assertFalse(self.source.existing_invoice)
		self.assertFalse(frappe.db.get_value(reconciliation.LOG, self.source.einvoice_log, "link_name"))
		for doctype in (PI, PR):
			self.assertRaisesRegex(frappe.ValidationError, self.bill.name, self.purchase, doctype)
		self.assert_stock_and_gl(self.bill, self.bill.items[0])

	def test_undated_bill_posted_later_blocks_stale_drafts_until_cancelled(self):
		bill = self.standalone_bill()
		bill.posting_date = bill.due_date = "2026-10-07"
		bill.bill_date = None
		bill.bill_no = "INV/43"
		bill.insert().reload()
		self.assertFalse(bill.bill_date)
		self.assertEqual(self.source.reload().status, "Ready", self.source.review_reason)
		invoice, receipt = self.purchase(PI), self.purchase(PR)
		bill.bill_no = "INV/42"
		bill.save().submit().reload()
		self.assertFalse(bill.bill_date)
		self.assertEqual(self.source.reload().status, "Needs Review", self.source.review_reason)
		self.assertIn(bill.name, self.source.review_reason)
		self.assertFalse(self.source.existing_invoice)
		self.assertFalse(frappe.db.get_value(reconciliation.LOG, self.source.einvoice_log, "link_name"))
		for stale in (invoice, receipt):
			self.assertRaisesRegex(frappe.ValidationError, bill.name, stale.insert)
		self.assert_stock_and_gl(bill, bill.items[0])
		bill.cancel()
		self.assertEqual(self.source.reload().status, "Ready", self.source.review_reason)

	def test_equivalent_standalone_bill_prevents_duplicate_before_reconciliation(self):
		bill = self.standalone_bill()
		stale, receipt = self.purchase(PI), self.purchase(PR)
		self.assertEqual(stale.bill_no, "INV-42")
		bill.insert().submit().reload()
		log = frappe.get_doc(reconciliation.LOG, self.source.einvoice_log)
		self.assertFalse(log.link_name)
		self.assertEqual(self.source.reload().status, "Completed", self.source.review_reason)
		self.assertEqual(
			(self.source.invoice_status, self.source.receipt_status), ("Submitted", "Not Required")
		)
		self.assertRaises(frappe.ValidationError, self.purchase, PI)
		self.assertRaises(frappe.ValidationError, self.purchase, PR)
		self.assertRaisesRegex(frappe.ValidationError, bill.name, stale.insert)
		self.assertRaisesRegex(frappe.ValidationError, bill.name, receipt.insert)
		self.assert_stock_and_gl(bill, bill.items[0])
		reconciliation.link_documents(log.name, bill.name)
		self.assertEqual(log.reload().link_name, bill.name)
		self.assertRaises(frappe.ValidationError, self.purchase, PI)
		bill.cancel()
		self.assertEqual(self.source.reload().status, "Ready", self.source.review_reason)

	def test_equivalent_bill_numbers_require_selection(self):
		bill = self.standalone_bill()
		bill.update_stock = 0
		bill.insert().submit()
		other = frappe.copy_doc(bill)
		other.bill_no = "INV-42"
		other.insert()
		self.assertEqual(self.source.reload().status, "Needs Review")
		self.assertIn(bill.name, self.source.review_reason)
		self.assertIn(other.name, self.source.review_reason)
		self.assertRaises(frappe.ValidationError, self.purchase, PI)
		self.source.existing_invoice = bill.name
		self.source.save().reload()
		self.assertEqual(self.source.invoice_status, "Submitted", self.source.review_reason)
		self.assertEqual(self.purchase(PR).items[0].purchase_invoice, bill.name)

	def test_equivalent_bill_number_requires_exact_totals_and_quantities(self):
		bill = self.standalone_bill()
		bill.items[0].qty = 1
		bill.insert().reload()
		self.assertEqual(self.source.reload().status, "Needs Review")
		self.assertIn("totals", self.source.review_reason)
		bill.items[0].rate = 900
		bill.save().submit().reload()
		self.assertEqual(bill.grand_total, 945)
		self.assertEqual(self.source.reload().status, "Needs Review")
		self.assertIn("quantity", self.source.review_reason)
		self.assertRaises(frappe.ValidationError, self.purchase, PI)
		self.assertRaises(frappe.ValidationError, self.purchase, PR)

	def test_receipt_from_standalone_invoice_updates_the_preparation(self):
		self.source = make_source(order=False)
		self.source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": self.source.company, "is_group": 0, "disabled": 0}
		)
		self.source.save()
		bill = self.purchase(PI).insert().submit()
		receipt = make_purchase_receipt(bill.name)
		self.assertFalse(receipt.uae_inbound_invoice)
		receipt.insert().submit()
		self.assertEqual(self.source.reload().status, "Completed")
		receipt.cancel()
		self.assertEqual(self.source.reload().receipt_status, "Ready")

	def assert_posting(self, bill):
		order = frappe.get_doc("Purchase Order", self.source.purchase_order)
		item = order.items[0]
		self.assertEqual((item.qty - item.received_qty, item.billed_amt), (1, 900))
		self.assertEqual(item.qty - get_billed_qty_data(order.items)[item.name], 1)
		self.assert_stock_and_gl(bill, item)

	def assert_stock_and_gl(self, bill, item):
		self.assertEqual(
			(bill.net_total, bill.total_taxes_and_charges, bill.outstanding_amount), (900, 45, 945)
		)
		stock = frappe.get_all(
			"Stock Ledger Entry",
			filters={"item_code": item.item_code, "warehouse": item.warehouse, "is_cancelled": 0},
			pluck="actual_qty",
		)
		self.assertEqual(sum(stock), 2)
		payable = frappe.get_all(
			"GL Entry",
			filters={
				"company": bill.company,
				"party_type": "Supplier",
				"party": bill.supplier,
				"is_cancelled": 0,
			},
			fields=["voucher_no", "credit", "debit"],
		)
		self.assertEqual([(r.voucher_no, r.credit - r.debit) for r in payable], [(bill.name, 945)])
		vat = frappe.get_all(
			"GL Entry",
			filters={
				"voucher_type": PI,
				"voucher_no": bill.name,
				"account": bill.taxes[0].account_head,
				"is_cancelled": 0,
			},
			fields=["debit", "credit"],
		)
		self.assertEqual(sum(r.debit - r.credit for r in vat), 45)
