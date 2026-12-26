"""Keep saved purchase documents and preparation status in the same transaction."""

from collections import defaultdict

import frappe
from erpnext.buying.doctype.buying_settings.buying_settings import bills_rejected_quantity
from frappe import _
from frappe.utils import flt, getdate

from uae_compliance.uae_compliance.einvoice.reconciliation import bill_numbers_match

SOURCE = "UAE Inbound Invoice"
PI = "Purchase Invoice"
PR = "Purchase Receipt"


def get_transactions(doc, current=None):
	"""Read linked history. A locking read also sees the last writer after a wait on the source."""
	transactions = frappe._dict(invoices=[], receipts=[])
	if doc.is_new():
		return transactions

	lock = current is not None or bool(doc.flags.for_update)
	for doctype, records in ((PI, transactions.invoices), (PR, transactions.receipts)):
		names = frappe.db.get_values(doctype, {"uae_inbound_invoice": doc.name}, pluck=True, for_update=lock)
		for name in names:
			if current and doctype == current.doctype and name == current.name:
				continue
			records.append(frappe.get_doc(doctype, name, for_update=lock))
	return transactions


def update_status(name):
	from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import recalculate

	source = frappe.get_doc(SOURCE, name, for_update=True)
	recalculate(source)
	fields = ("invoice_status", "receipt_status", "status", "review_reason")
	frappe.db.set_value(SOURCE, name, {field: source.get(field) for field in fields}, update_modified=False)


def refresh_status(doc, method):
	if method == "on_update" and doc.docstatus == 1:
		return  # ERPNext posts the movement and updates the order during on_submit.

	names = _affected_sources(doc)
	before = doc.get_doc_before_save()
	if method == "on_update" and before and not doc.uae_inbound_invoice:
		# A draft entered separately can change supplier, bill number or order.
		names.update(_affected_sources(before))
	for name in sorted(names):
		update_status(name)


def matching_bills(doctype, filters, bills):
	"""Check equivalent numbers on matching or missing bill dates and literal numbers across dates."""
	number, date = ("bill_no", "bill_date") if doctype == PI else ("invoice_number", "invoice_date")
	numbers = {value for value, _ in bills if value}
	if not numbers:
		return set()
	dates = {day for value, day in bills if value and day}
	alternatives = [[number, "in", list(numbers)]]
	if doctype == SOURCE and any(value and not day for value, day in bills):
		# An undated purchase can affect any invoice from this supplier, even if posted later.
		alternatives = None
	elif dates:
		alternatives.append([date, "in", list(dates)])
		if doctype == PI:
			alternatives.append([date, "is", "not set"])
	key = "parent" if doctype == "UAE Preceding Invoice" else "name"
	rows = frappe.get_all(doctype, filters=filters, or_filters=alternatives, fields=[key, number])
	return {row[key] for row in rows if any(bill_numbers_match(row[number], value) for value in numbers)}


def _affected_sources(doc):
	# A purchase entered outside the preparation form can also consume an open balance.
	names = {doc.uae_inbound_invoice} if doc.uae_inbound_invoice else set()
	orders = {row.purchase_order for row in doc.items if row.purchase_order}
	filters = {"company": doc.company, "supplier": doc.supplier}
	links = {}
	if orders:
		links["purchase_order"] = ("in", list(orders))
	if doc.doctype == PI:
		links["existing_invoice"] = doc.name
		if doc.docstatus:
			# Posting or cancelling a bill or a return changes the quantity available to credits.
			bill = (doc.bill_no, doc.bill_date)
			if doc.return_against:
				# A submitted Debit Note also changes what remains to receive on the original bill.
				links["existing_invoice"] = ("in", [doc.name, doc.return_against])
				bill = frappe.db.get_value(PI, doc.return_against, ["bill_no", "bill_date"])
				if bill:
					names.update(matching_bills(SOURCE, filters, [bill]))
			if bill and (credits := matching_bills("UAE Preceding Invoice", {}, [bill])):
				links["name"] = ("in", list(credits))
		names.update(matching_bills(SOURCE, filters, [(doc.bill_no, doc.bill_date)]))
	else:
		names.update(frappe.get_all(SOURCE + " Item", filters={"existing_receipt": doc.name}, pluck="parent"))
		invoices = {
			row.purchase_invoice for row in doc.items if row.purchase_invoice and not row.purchase_order
		}
		if invoices and not doc.uae_inbound_invoice:
			# A receipt made directly from a standalone invoice has no order or inbound link.
			links["existing_invoice"] = ("in", list(invoices))
			bills = frappe.get_all(
				PI, filters={"name": ("in", list(invoices))}, fields=["bill_no", "bill_date"], as_list=True
			)
			names.update(matching_bills(SOURCE, filters, bills))
	if links:
		names.update(frappe.get_all(SOURCE, filters=filters, or_filters=links, pluck="name"))
	return names


def validate_purchase(doc, method):
	before = doc.get_doc_before_save()
	source_name = doc.get("uae_inbound_invoice")
	original = before and before.get("uae_inbound_invoice")
	if doc.is_new() and doc.amended_from:
		original = frappe.db.get_value(doc.doctype, doc.amended_from, "uae_inbound_invoice")
	if original and original != source_name:
		frappe.throw(_("Keep the original UAE Inbound Invoice {0}.").format(original))
	if not source_name:
		if any(row.get("uae_inbound_invoice_item") for row in doc.items):
			frappe.throw(_("Keep the UAE Inbound Invoice linked to these items."))
		if doc.doctype == PR and not doc.is_return:
			_validate_direct_receipt(doc)
		return

	from uae_compliance.uae_compliance.einvoice.inbound_purchase import purchase_warnings

	source = frappe.get_doc(SOURCE, source_name, for_update=True)
	invoicing = doc.doctype == PI
	credit = source.document_type == "Credit Note"
	if (
		bool(doc.is_return) != credit
		or (credit and not invoicing)
		or any(doc.get(key) != source.get(key) for key in ("company", "supplier", "currency"))
	):
		frappe.throw(
			_("Check the purchase type, Company, Supplier and Currency against {0}.").format(source.name)
		)
	if invoicing and (
		doc.bill_no != source.invoice_number
		or not doc.bill_date
		or getdate(doc.bill_date) != source.invoice_date
	):
		frappe.throw(
			_("Keep the Supplier Invoice No and Supplier Invoice Date from {0}.").format(source.name)
		)

	transactions = get_transactions(source, current=doc)
	plan = source.purchasing.purchase_plan(source, transactions, current=doc)
	issues = plan.invoice_issues if invoicing else plan.receipt_issues
	if issues:
		frappe.throw(issues, as_list=True)
	if invoicing and plan.invoice:
		frappe.throw(_("Use the existing Purchase Invoice {0}.").format(plan.invoice.name))
	if credit:
		return
	if any(receipt.docstatus == 0 for receipt in plan.receipts):
		frappe.throw(_("Finish the existing Purchase Receipt draft for {0}.").format(source.name))
	if not invoicing and plan.invoice and plan.invoice.update_stock:
		frappe.throw(_("Check Purchase Invoice {0} before receiving stock.").format(plan.invoice.name))
	if invoicing and doc.update_stock and plan.receipts:
		frappe.throw(_("Stock already received. Clear Update Stock."))

	_validate_rows(source, plan, doc)
	for warning in purchase_warnings(source, doc, plan):
		frappe.msgprint(warning, indicator="orange")


def returned_stock(original, *, lock, exclude=None):
	"""Lock prior returns on save so a waiter sees quantities submitted against the same bill."""
	bills = frappe.db.get_values(
		PI, dict(return_against=original.name, docstatus=1, is_return=1), pluck=True, for_update=lock
	)
	if exclude and exclude.name in bills:
		bills.remove(exclude.name)
	returned = defaultdict(float)
	if bills:
		for row in frappe.db.get_values(
			PI + " Item",
			{"parent": ("in", bills)},
			["purchase_invoice_item", "qty", "conversion_factor"],
			as_dict=True,
			for_update=lock,
		):
			returned[row.purchase_invoice_item] += abs(row.qty) * row.conversion_factor
	return returned


def pending_receipt_qty(item, returned, unreceived=None):
	pending = item.qty - flt(item.received_qty)
	if unreceived is not None:
		# Receipts against the order may not be included in the bill's received quantity.
		pending = min(pending, unreceived)
	credited = returned.get(item.name, 0) / item.conversion_factor
	return max(0, flt(pending - credited, item.precision("qty")))


def _validate_direct_receipt(doc):
	"""ERPNext 15 maps a bill directly to a receipt without subtracting Debit Notes."""
	requested = defaultdict(float)
	bills = set()
	for row in doc.items:
		if row.purchase_invoice and row.purchase_invoice_item:
			bills.add(row.purchase_invoice)
			requested[row.purchase_invoice_item] += row.received_qty * row.conversion_factor
	if not bills:
		return

	# A supplier credit can be linked even when the original bill was entered separately.
	linked = frappe.get_all(
		PI,
		filters={"uae_inbound_invoice": ("is", "set"), "docstatus": 1},
		or_filters={"name": ("in", list(bills)), "return_against": ("in", list(bills))},
		fields=["name", "return_against"],
	)
	for name in sorted({row.return_against or row.name for row in linked} & bills):
		bill = frappe.get_doc(PI, name, for_update=True)
		returned = returned_stock(bill, lock=True)
		for item in bill.items:
			if item.name not in requested or not returned.get(item.name):
				continue
			left = pending_receipt_qty(item, returned)
			if flt(requested[item.name] / item.conversion_factor - left, item.precision("qty")) > 0:
				frappe.throw(
					_(
						"Only {0} {1} remains to receive on Purchase Invoice {2} row {3} after Debit Notes."
					).format(left, item.uom, bill.name, item.idx)
				)


def billed_qty(invoice, item):
	if item.rejected_qty and bills_rejected_quantity(invoice):
		return item.qty + item.rejected_qty
	return item.qty


def _validate_rows(source, plan, doc):
	invoicing = doc.doctype == PI
	receiving = not invoicing or doc.update_stock
	billed = defaultdict(float)
	received = defaultdict(float)
	receipts = set()
	for row in doc.items:
		key = row.uae_inbound_invoice_item
		line = plan.lines.get(key)
		if (
			not line
			or row.item_code != line.row.item_code
			or row.uom != line.row.uom
			or flt(row.conversion_factor - line.factor, row.precision("conversion_factor"))
		):
			frappe.throw(_("Row {0}: check the Item and UOM against {1}.").format(row.idx, source.name))

		order = line.po_item
		detail = row.po_detail if invoicing else row.purchase_order_item
		if (row.purchase_order or None, detail or None) != (
			order.parent if order else None,
			order.name if order else None,
		):
			frappe.throw(_("Row {0}: keep the Purchase Order and its original row.").format(row.idx))

		if invoicing:
			_validate_receipt_link(row, line, receipts)
			qty = billed_qty(doc, row)
			billed[key] += qty
		else:
			qty = row.received_qty
			invoice = line.invoice_item
			if (row.purchase_invoice or None, row.purchase_invoice_item or None) != (
				invoice.parent if invoice else None,
				invoice.name if invoice else None,
			):
				frappe.throw(_("Row {0}: keep the Purchase Invoice and its original row.").format(row.idx))

		if receiving:
			received[key] += row.received_qty
		if qty <= 0 or (not invoicing and not line.stock):
			frappe.throw(_("Row {0}: check the quantity against {1}.").format(row.idx, source.name))

	precision = doc.precision("qty", "items")
	for key, line in plan.lines.items():
		index = line.row.idx
		if invoicing and flt(billed[key] - line.qty, precision):
			frappe.throw(_("Invoice the full quantity of {0} row {1}.").format(source.name, index))
		if receiving and flt(received[key] - line.remaining, precision) > 0:
			frappe.throw(
				_("Only {0} remains to receive on {1} row {2}.").format(line.remaining, source.name, index)
			)


def _validate_receipt_link(row, line, receipts):
	if not (row.pr_detail or row.purchase_receipt or line.receipt_items):
		return
	if (
		row.pr_detail in receipts
		or not any(r.name == row.pr_detail and r.parent == row.purchase_receipt for r in line.receipt_items)
		or flt(row.qty - line.receipt_qty.get(row.pr_detail, 0), row.precision("qty"))
	):
		frappe.throw(_("Row {0}: check the Purchase Receipt row and quantity left to bill.").format(row.idx))
	receipts.add(row.pr_detail)
