import frappe
from erpnext.accounts.doctype.purchase_invoice import purchase_invoice
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from uae_compliance.tests import get_vat_accounts, make_purchase_invoice
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice import uae_inbound_invoice as form
from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.test_uae_inbound_invoice import credit_detail
from uae_compliance.uae_compliance.einvoice import reconciliation
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import read_purchase
from uae_compliance.uae_compliance.einvoice.inbound import _log_document
from uae_compliance.uae_compliance.tests.test_inbound_purchase import DATE, PI, PR, draft, make_source

CREDIT_DATE = "2026-10-06"


def receive_credit(
	source,
	number="CN-42",
	*,
	reason="DL8.61.1.D",
	qty=1,
	price=450,
	refs=None,
	service=False,
	split=False,
	item_type=None,
	omit_base=False,
	allowance=0,
):
	detail = credit_detail(number, number, reason)
	detail["Buyer"].clear()
	detail["Items"][0]["ItemType"] = item_type or ("Service" if service else "Goods")
	detail["Invoice"]["InvoiceIssueDate"] = CREDIT_DATE
	if refs is not None:
		detail["Invoice"]["PrecedingInvoices"] = refs
	if not service:
		net = qty * price
		vat = net * 0.05
		detail["Items"][0].update(
			ItemBuyerIdentifier=source.items[0].item_code,
			InvoicedQuantity=qty,
			InvoicedQuantityUnitOfMeasureCode="H87",
			ItemPriceBaseQuantityUnitOfMeasureCode="H87",
			ItemNetPrice=price,
			InvoiceLineNetAmount=net,
			InvoicedItemTaxCategoryCode="Standard rate",
			InvoicedItemTaxRate=5,
			VatLineAmount=vat,
		)
		if split:
			first = detail["Items"][0]
			first.update(InvoicedQuantity=qty / 2, InvoiceLineNetAmount=net / 2, VatLineAmount=vat / 2)
			detail["Items"].append(dict(first, InvoiceLineIdentifier="20"))
		net -= allowance
		vat = net * 0.05
		detail["InvoiceDetail"].update(
			SUMofDocumentLevelallowances=allowance,
			InvoiceTotalAmountWithoutTax=net,
			InvoiceTotalTaxAmount=vat,
			InvoiceTotalAmountWithTax=net + vat,
			AmountDueForPayment=net + vat,
		)
	if omit_base:
		del detail["Items"][0]["ItemPriceBaseQuantity"]
	document = read_purchase({"invoiceMasterId": number}, detail)
	_log_document(
		frappe._dict(company=source.company, environment="Sandbox", provider="Microvista"), document
	)
	return frappe.get_doc(form.INVOICE, {"company": source.company, "uuid": document.model["uuid"]})


def purchase(source, doctype=PI):
	transaction = draft(source, doctype)
	transaction.set_posting_time = 1
	transaction.posting_date = DATE
	return transaction


def debit(credit):
	note = form.make_debit_note(credit.name)
	note.set_posting_time = 1
	note.posting_date = CREDIT_DATE
	return note


class TestInboundDebitNote(FrappeTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("inbound_debit")
		self.addCleanup(frappe.db.rollback, save_point="inbound_debit")

	def test_partial_return_accounts_stock_and_cancellation(self):
		source = make_source()
		receipt = purchase(source, PR).insert().submit().reload()
		bill = purchase(source).insert().submit().reload()
		credit = receive_credit(source)
		self.assertEqual(credit.status, "Ready", credit.review_reason)
		self.assertEqual(form.check_readiness(credit.name)["invoice"]["status"], "Ready")
		self.assertRaises(frappe.ValidationError, form.make_purchase_invoice, credit.name)
		self.assertRaises(frappe.ValidationError, form.make_purchase_receipt, credit.name)
		self.assertRaises(frappe.ValidationError, form.make_debit_note, source.name)
		note, stale = debit(credit), debit(credit)
		self.assertTrue(note.is_new())
		self.assertEqual((note.grand_total, note.outstanding_amount), (-472.5, -472.5))
		self.assertFalse(note.update_stock)
		note.insert().reload()
		self.assertEqual((note.disable_rounded_total, note.outstanding_amount), (1, -472.5))
		self.assertEqual(credit.reload().invoice_status, "Draft")
		self.assertRaises(frappe.ValidationError, stale.insert)
		self.assertRaises(frappe.ValidationError, debit, credit)
		self.assertRaises(
			frappe.ValidationError, reconciliation.link_documents, credit.einvoice_log, note.name
		)
		note.items[0].rate = 449
		self.assertRaises(frappe.ValidationError, note.save)
		note.reload().submit().reload()
		self.assertEqual((note.is_return, note.return_against), (1, bill.name))
		self.assertEqual((note.bill_no, note.bill_date), ("CN-42", getdate(CREDIT_DATE)))
		self.assertEqual(
			(note.net_total, note.total_taxes_and_charges, note.grand_total), (-450, -22.5, -472.5)
		)
		self.assertEqual((note.update_stock, note.paid_amount, note.outstanding_amount), (0, 0, -472.5))
		self.assertEqual(bill.reload().outstanding_amount, 945)
		item = note.items[0]
		self.assertEqual((item.qty, item.rate, item.purchase_invoice_item), (-1, 450, bill.items[0].name))
		self.assertEqual(item.uae_inbound_invoice_item, credit.items[0].name)
		self.assertEqual(item.pr_detail, receipt.items[0].name)
		self.assertEqual(credit.reload().status, "Completed", credit.review_reason)
		self.assertEqual(source.reload().status, "Completed", source.review_reason)
		self.assertEqual((credit.items[0].qty, credit.grand_total), (1, 472.5))
		self.assertEqual(
			frappe.get_all(
				"Stock Ledger Entry",
				filters={"item_code": item.item_code, "is_cancelled": 0},
				pluck="actual_qty",
			),
			[2],
		)
		self.assertEqual(frappe.get_doc("Purchase Order", source.purchase_order).items[0].billed_amt, 900)
		entries = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": note.name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
		self.assertEqual(sum(r.debit - r.credit for r in entries if r.account == note.credit_to), 472.5)
		self.assertEqual(
			sum(r.credit - r.debit for r in entries if r.account == bill.taxes[0].account_head), 22.5
		)
		reconciliation.link_documents(credit.einvoice_log, note.name)
		log = frappe.get_doc(form.LOG, credit.einvoice_log)
		self.assertEqual(log.link_name, note.name)
		note.cancel().reload()
		self.assertFalse(log.reload().link_name)
		self.assertEqual(credit.reload().status, "Ready", credit.review_reason)
		amendment = frappe.copy_doc(note)
		amendment.amended_from = note.name
		amendment.docstatus = 0
		amendment.insert().submit().reload()
		self.assertEqual(amendment.grand_total, -472.5)
		self.assertEqual(credit.reload().status, "Completed", credit.review_reason)
		self.assertEqual(len(form.purchase_status(credit.name)["purchases"]), 2)

	def test_debit_note_after_partial_receipt_without_order(self):
		source = make_source(order=False)
		source.warehouse = frappe.db.get_value(
			"Warehouse", {"company": source.company, "is_group": 0, "disabled": 0}
		)
		source.save()
		bill = purchase(source)
		bill.set("taxes", [])
		bill.append(
			"taxes",
			dict(
				category="Total",
				charge_type="On Net Total",
				account_head=get_vat_accounts(source.company)[1],
				rate=5,
				description="VAT",
			),
		)
		bill.insert().submit().reload()
		receipt = purchase(source, PR).insert()
		receipt.items[0].qty = receipt.items[0].received_qty = 1
		receipt.save().submit().reload()
		note = debit(receive_credit(source)).insert()
		self.assertEqual(source.reload().receipt_status, "Partial")
		stale = purchase(source, PR)
		self.assertEqual(stale.items[0].qty, 1)
		note.submit().reload()
		self.assertRaisesRegex(frappe.ValidationError, "Only 0.*remains to receive", stale.insert)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"Only 0.*remains to receive",
			purchase_invoice.make_purchase_receipt(bill.name).insert,
		)
		self.assertEqual((source.reload().status, source.receipt_status), ("Completed", "Submitted"))
		self.assertRaises(frappe.ValidationError, purchase, source, PR)
		note.cancel()
		self.assertEqual((source.reload().status, source.receipt_status), ("In Progress", "Partial"))
		self.assertEqual(purchase(source, PR).items[0].qty, 1)

	def test_debit_note_before_receipt_reduces_draft_and_save_balance(self):
		source = make_source()
		bill = purchase(source).insert().submit()
		note = debit(receive_credit(source)).insert()
		stale = purchase(source, PR)
		self.assertEqual(stale.items[0].qty, 2)
		note.submit().reload()
		self.assertEqual(purchase(source, PR).items[0].qty, 1)
		self.assertEqual(form.check_readiness(source.name)["receipt"]["status"], "Ready")
		self.assertRaisesRegex(frappe.ValidationError, "Only 1", stale.insert)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"Only 1.*remains to receive",
			purchase_invoice.make_purchase_receipt(bill.name).insert,
		)
		receipt = purchase(source, PR).insert().submit().reload()
		self.assertEqual((receipt.items[0].qty, receipt.items[0].received_qty), (1, 1))
		self.assertEqual((source.reload().status, source.receipt_status), ("Completed", "Submitted"))
		order = frappe.get_doc("Purchase Order", source.purchase_order).items[0]
		self.assertEqual((order.received_qty, order.billed_amt), (1, 900))
		self.assertEqual((bill.reload().outstanding_amount, note.paid_amount), (945, 0))

	def test_direct_receipt_for_manual_bill_accounts_for_inbound_credit(self):
		source = make_source(order=False)
		bill = (
			make_purchase_invoice(
				rows=[dict(item_code=source.items[0].item_code, qty=2, rate=450)],
				taxes=[(get_vat_accounts(source.company)[1], 5, "Add")],
				company=source.company,
				supplier=source.supplier,
				bill_no="INV-42",
				bill_date=DATE,
				posting_date=DATE,
			)
			.insert()
			.submit()
		)
		self.assertFalse(bill.uae_inbound_invoice)
		debit(receive_credit(source)).insert().submit()
		receipt = purchase_invoice.make_purchase_receipt(bill.name)
		self.assertRaisesRegex(frappe.ValidationError, "Only 1.*remains to receive", receipt.insert)
		receipt = purchase_invoice.make_purchase_receipt(bill.name)
		receipt.items[0].qty = receipt.items[0].received_qty = 1
		receipt.insert().submit().reload()
		self.assertEqual((receipt.items[0].purchase_invoice, receipt.items[0].qty), (bill.name, 1))
		self.assertEqual(source.reload().status, "Completed", source.review_reason)

	def test_service_cancellation_waits_for_paid_original_and_does_not_refund(self):
		def zero_rate(order, document):
			document.model.update(tax_total=0, payable=75)
			document.preparation["items"][0].update(tax_rate=0, tax_category="Z", tax_amount=0)

		source = make_source(order=False, stock=False, qty=1, rate=75, before_fetch=zero_rate)
		credit = receive_credit(source, reason="DL8.61.1.A", service=True)
		credit.items[0].item_code = source.items[0].item_code
		credit.items[0].supplier_uom = "Nos"
		credit.save()
		self.assertEqual(form.purchase_status(credit.name)["original_inbound_invoice"], source.name)
		self.assertRaises(frappe.ValidationError, debit, credit)
		# Accounts recorded the original separately with equivalent punctuation.
		bill = make_purchase_invoice(
			rows=[dict(item_code=source.items[0].item_code, rate=75, uae_vat_category="Zero Rated")],
			company=source.company,
			supplier=source.supplier,
			bill_no="INV/42",
			bill_date=DATE,
			posting_date=DATE,
		)
		bill.is_paid = 1
		bill.cash_bank_account = frappe.get_cached_value("Company", source.company, "default_cash_account")
		bill.paid_amount = 75
		bill.insert()
		self.assertRaises(frappe.ValidationError, debit, credit)
		bill.submit().reload()
		self.assertEqual(bill.outstanding_amount, 0)
		self.assertEqual(credit.reload().status, "Ready", credit.review_reason)
		note = debit(credit)
		self.assertEqual(
			(note.is_paid, note.paid_amount, note.base_paid_amount, note.update_stock), (0, 0, 0, 0)
		)
		self.assertEqual(note.grand_total, -75)
		note.insert().submit().reload()
		self.assertEqual((note.items[0].qty, note.grand_total, note.outstanding_amount), (-1, -75, -75))
		self.assertFalse(
			frappe.db.exists("GL Entry", {"voucher_no": note.name, "account": bill.cash_bank_account})
		)
		self.assertEqual(credit.reload().status, "Completed", credit.review_reason)
		reconciliation.run_matching(credit.company, CREDIT_DATE, CREDIT_DATE)
		self.assertEqual(frappe.db.get_value(form.LOG, credit.einvoice_log, "link_name"), note.name)

	def test_prior_returns_consume_only_the_remaining_quantity(self):
		source = make_source()
		bill = purchase(source)
		bill.update_stock = 1
		bill.insert().submit()
		one, two, extra = (receive_credit(source, f"CN-{i}") for i in range(3))
		stale = debit(extra)
		full = receive_credit(source, "CN-all", qty=2, split=True)
		self.assertEqual(debit(full).grand_total, -945)
		first = debit(one).insert().submit()
		self.assertRaises(frappe.ValidationError, debit, full)
		second = debit(two).insert().submit()
		self.assertEqual(extra.reload().status, "Needs Review")
		self.assertRaises(frappe.ValidationError, stale.insert)
		self.assertRaises(frappe.ValidationError, debit, extra)
		self.assertEqual(one.reload().status, "Completed")
		second.cancel()
		self.assertEqual(extra.reload().status, "Ready")
		draft_note = debit(extra).insert()
		draft_note.delete()
		self.assertEqual(extra.reload().status, "Ready")
		self.assertEqual(first.reload().outstanding_amount, -472.5)
		first.cancel()
		note = debit(full).insert().submit().reload()
		self.assertEqual(note.outstanding_amount, -945)
		self.assertEqual(
			[(row.uae_inbound_invoice_item, row.purchase_invoice_item, row.qty) for row in note.items],
			[(row.name, bill.items[0].name, -1) for row in full.items],
		)

	def test_undated_partial_debit_note_prevents_repeating_the_same_credit(self):
		source = make_source()
		bill = purchase(source).insert().submit()
		credit = receive_credit(source)
		stale = debit(credit)
		note = purchase_invoice.make_debit_note(bill.name)
		note.bill_no, note.bill_date = "CN/42", None
		note.posting_date, note.set_posting_time = CREDIT_DATE, 1
		note.disable_rounded_total = 1
		note.items[0].qty = note.items[0].received_qty = -1
		note.insert().submit().reload()
		self.assertFalse(note.bill_date)
		self.assertEqual((note.items[0].qty, note.grand_total, note.outstanding_amount), (-1, -472.5, -472.5))
		self.assertEqual(credit.reload().status, "Needs Review", credit.review_reason)
		self.assertIn(note.name, credit.review_reason)
		self.assertFalse(frappe.db.get_value(form.LOG, credit.einvoice_log, "link_name"))
		self.assertRaisesRegex(frappe.ValidationError, note.name, debit, credit)
		self.assertRaisesRegex(frappe.ValidationError, note.name, stale.insert)
		self.assertEqual(debit(receive_credit(source, "CN-43")).grand_total, -472.5)

	def test_native_debit_note_is_counted_once_and_prevents_a_duplicate(self):
		source = make_source()
		bill = purchase(source).insert().submit()
		credit = receive_credit(source, qty=2)
		stale = debit(credit)
		note = purchase_invoice.make_debit_note(bill.name)
		note.bill_no, note.bill_date = credit.invoice_number, CREDIT_DATE
		note.posting_date, note.set_posting_time = CREDIT_DATE, 1
		note.insert().submit()
		self.assertFalse(note.uae_inbound_invoice)
		self.assertEqual(credit.reload().status, "Completed", credit.review_reason)
		self.assertEqual((source.reload().status, source.receipt_status), ("Completed", "Not Required"))
		self.assertRaises(frappe.ValidationError, stale.insert)
		self.assertRaises(frappe.ValidationError, debit, credit)
		reconciliation.link_documents(credit.einvoice_log, note.name)
		self.assertEqual(form.purchase_status(credit.name)["purchases"][0]["name"], note.name)
		note.cancel()
		self.assertEqual(credit.reload().status, "Ready", credit.review_reason)
		self.assertEqual(purchase(source, PR).items[0].qty, 2)

	def test_select_only_the_matching_item_and_review_ambiguous_bills(self):
		source = make_source(order=False, stock=False)

		def original(number):
			return (
				make_purchase_invoice(
					rows=[dict(rate=300), dict(item_code=source.items[0].item_code, qty=2, rate=450)],
					taxes=[(get_vat_accounts(source.company)[1], 5, "Add")],
					supplier=source.supplier,
					company=source.company,
					bill_no=number,
					bill_date=DATE,
					posting_date=DATE,
				)
				.insert()
				.submit()
			)

		credit = receive_credit(source)
		self.assertEqual(credit.status, "Needs Review")
		bill = original("INV/42")
		self.assertEqual(credit.reload().status, "Ready", credit.review_reason)
		stale = debit(credit)
		self.assertEqual([item.purchase_invoice_item for item in stale.items], [bill.items[1].name])
		self.assertEqual(stale.grand_total, -472.5)
		original("INV-42")
		self.assertEqual(credit.reload().status, "Needs Review", credit.review_reason)
		self.assertRaises(frappe.ValidationError, stale.insert)
		self.assertRaises(frappe.ValidationError, debit, credit)

	def test_service_cancellation_reviews_explicit_goods_even_without_stock(self):
		source = make_source(stock=False)
		purchase(source).insert().submit()
		credit = receive_credit(source, reason="DL8.61.1.A", item_type="Goods")
		self.assertEqual(credit.status, "Needs Review")
		self.assertRaisesRegex(frappe.ValidationError, "service cancellation", debit, credit)
		for item_type in ("Goods", "Both"):
			frappe.db.set_value("Item", source.items[0].item_code, "uae_item_type", item_type)
			credit = receive_credit(source, f"CN-{item_type}", reason="DL8.61.1.A", item_type="Service")
			self.assertEqual(credit.status, "Needs Review")
			self.assertRaisesRegex(frappe.ValidationError, "service cancellation", debit, credit)

	def test_price_tax_volume_and_uncertain_references_need_review(self):
		source = make_source()
		purchase(source).insert().submit()
		ref = {"PrecedingInvoiceReference": "INV-42", "PrecedingInvoiceIssueDate": DATE}
		for i, options in enumerate(
			(
				dict(reason="DL8.61.1.C"),
				dict(reason="DL8.61.1.E"),
				dict(reason="VD"),
				dict(refs=[]),
				dict(refs=[ref, ref]),
				dict(refs=[dict(ref, PrecedingInvoiceIssueDate=CREDIT_DATE)]),
				dict(price=449),
				dict(qty=3),
			)
		):
			with self.subTest(options=options):
				credit = receive_credit(source, f"CN-review-{i}", **options)
				self.assertEqual(credit.status, "Needs Review", credit.review_reason)
				self.assertRaises(frappe.ValidationError, debit, credit)
