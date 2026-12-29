"""Resolve a saved supplier invoice against current buying balances. Never reserve or post here."""

from collections import defaultdict

import frappe
from erpnext.accounts.doctype.purchase_invoice import purchase_invoice
from erpnext.buying.doctype.purchase_order import purchase_order
from erpnext.buying.report.purchase_order_analysis.purchase_order_analysis import get_billed_qty_data
from erpnext.stock.doctype.purchase_receipt import purchase_receipt
from erpnext.stock.get_item_details import get_item_warehouse_
from frappe import _
from frappe.utils import flt, getdate

from uae_compliance.uae_compliance.einvoice.inbound_transactions import (
	billed_qty,
	matching_bills,
	returned_stock,
)
from uae_compliance.uae_compliance.einvoice.reconciliation import bill_numbers_match
from uae_compliance.uae_compliance.overrides.purchase_invoice import set_vat_category_defaults
from uae_compliance.uae_compliance.utils.company import is_uae_company
from uae_compliance.uae_compliance.utils.tax_account import get_input_vat_account, get_item_tax_details

PI = "Purchase Invoice"
PR = "Purchase Receipt"
PO = "Purchase Order"


def document_discount(doc):
	"""ERPNext distributes one signed discount across the entire Net Total."""
	return flt(doc.document_allowance) - flt(doc.document_charge)


def apply_document_discount(doc, target):
	discount = document_discount(doc)
	if not discount:
		return
	target.apply_discount_on = "Net Total"
	target.additional_discount_percentage = 0
	target.discount_amount = -discount if target.is_return else discount


def supplier_line_amount(doc, item):
	"""The supplier's line net excludes the document adjustment allocated by ERPNext."""
	if document_discount(doc):
		return item.net_amount + flt(item.distributed_discount_amount)
	return item.net_amount


def _references(doc):
	return {
		ref for ref in [doc.purchase_order_reference, *(r.purchase_order_reference for r in doc.items)] if ref
	}


def _same_party(doc, target):
	return (target.company, target.supplier, target.currency) == (doc.company, doc.supplier, doc.currency)


def map_order(doc):
	"""Suggest only a unique order and compatible line. An employee can disambiguate repeated items."""
	if not doc.purchase_order and doc.supplier and len(refs := _references(doc)) == 1:
		doc.purchase_order = frappe.db.get_value(
			PO,
			dict(
				name=refs.pop(),
				company=doc.company,
				supplier=doc.supplier,
				currency=doc.currency,
				docstatus=1,
				status=("not in", ["Closed", "On Hold", "Completed"]),
			),
		)
	order = frappe.get_doc(PO, doc.purchase_order) if doc.purchase_order else None
	items = order.items if order and _same_party(doc, order) else []
	for row in doc.items:
		item = _order_item(row, items)
		row.purchase_order_item = None
		if not item or (not row.item_code and row.idx in doc.flags.conflicting_items):
			continue
		row.item_code = item.item_code
		if row.flags.suggest_uom:
			row.uom = item.uom
		if row.uom:
			row.purchase_order_item = item.name


def _order_item(row, items):
	selected = row.purchase_order_item
	ref = row.purchase_order_line_reference
	candidates = [item for item in items if not row.item_code or item.item_code == row.item_code]
	if row.uom and not row.flags.suggest_uom:
		candidates = [item for item in candidates if item.uom == row.uom]
	if selected and any(item.name == selected for item in candidates):
		candidates = [item for item in candidates if item.name == selected]
	elif ref:
		candidates = [item for item in candidates if str(ref) in (str(item.idx), item.name)]
	elif not row.item_code:
		candidates = []
	elif len(candidates) > 1 and row.uom:
		candidates = [item for item in candidates if item.uom == row.uom]
	return candidates[0] if len(candidates) == 1 else None


def _line_data(doc, plan, issues):
	po_items = {item.name: item for item in plan.order.items} if plan.order else {}
	for row in doc.items:
		if row.mapping_status != "Mapped":
			continue
		item = doc.flags.item_masters[row.item_code]
		po = po_items.get(row.purchase_order_item)
		if plan.order and (not po or po.item_code != row.item_code or po.uom != row.uom):
			issues.append(
				_("Row {0}: select the matching Purchase Order row for this item and UOM.").format(row.idx)
			)
			continue
		conversion = row.flags.uom_preview
		factor = conversion.factor
		if po and po.conversion_factor != factor:
			issues.append(_("Row {0}: check the item UOM conversion.").format(row.idx))
			continue
		qty, rate, net = conversion.qty, conversion.rate, conversion.net
		if flt(net - flt(row.net_amount), row.precision("net_amount")):
			plan.warnings.append(
				_("Row {0}: price and adjustments give {1}, supplier net amount is {2}.").format(
					row.idx, flt(net, row.precision("net_amount")), row.net_amount
				)
			)
		if po and flt(rate - po.rate, po.precision("rate")):
			plan.warnings.append(
				_("Row {0}: Purchase Order rate {1}, supplier rate {2}.").format(row.idx, po.rate, rate)
			)
		plan.lines[row.name] = frappe._dict(
			row=row,
			qty=qty,
			remaining=qty,
			factor=factor,
			rate=rate,
			stock=bool(item.is_stock_item or item.is_fixed_asset),
			po_item=po,
			invoice_item=None,
			receipt_items=[],
			receipt_qty={},
			receipt_refs=set(),
		)


def _compatible(line, item):
	return (
		line.row.item_code == item.item_code
		and line.row.uom == item.uom
		and line.factor == item.conversion_factor
		and (line.po_item.name if line.po_item else None)
		== (item.get("po_detail") or item.get("purchase_order_item") or None)
		and (not line.po_item or line.po_item.project == item.project)
	)


def _completed_order(doc, plan, pi):
	"""Use a submitted invoice's order as evidence only. Never offer completed orders for new work."""
	orders = {item.purchase_order for item in pi.items}
	if pi.docstatus != 1 or len(orders) != 1 or not all(orders) or _references(doc) - orders:
		return
	order = frappe.get_doc(PO, orders.pop())
	if order.docstatus != 1 or order.status != "Completed" or not _same_party(doc, order):
		return

	details = {item.po_detail for item in pi.items}
	items = [item for item in order.items if item.name in details]
	for line in plan.lines.values():
		item = _order_item(line.row, items)
		if item and item.conversion_factor == line.factor:
			line.po_item = item
	plan.order = order


def _find_invoice(doc, plan, invoices, current, issues):
	"""An invoice number locates candidates. It cannot establish identity by itself."""
	matched = frappe.db.get_value("UAE E-Invoice Log", doc.einvoice_log, "link_name")
	selected = doc.existing_invoice or matched
	linked = {pi.name: pi for pi in invoices if pi.docstatus != 2 and pi != current}
	candidates = set()
	if doc.supplier:
		candidates = matching_bills(
			PI,
			dict(company=doc.company, supplier=doc.supplier, is_return=0, docstatus=("<", 2)),
			[(doc.invoice_number, doc.invoice_date)],
		)
	if current and current.doctype == PI:
		candidates.discard(current.name)
		linked.pop(current.name, None)
	if selected and frappe.db.get_value(PI, selected, "docstatus") == 1:
		if (matched and selected != matched) or (linked and selected not in linked):
			issues.append(_("Check the conflicting existing Purchase Invoice and linked invoice."))
			return
		candidates = {selected}
	candidates.update(linked)
	if len(candidates) > 1:
		issues.append(
			_("Select the existing Purchase Invoice. Check {0}.").format(", ".join(sorted(candidates)))
		)
		return
	if not candidates:
		return
	name = candidates.pop()
	pi = linked.get(name) or frappe.get_doc(PI, name)
	if pi.docstatus == 2:
		return
	external = name not in linked
	if (
		not _same_party(doc, pi)
		or pi.is_return
		or (
			external
			and (
				pi.uae_inbound_invoice
				or not bill_numbers_match(pi.bill_no, doc.invoice_number)
				or not pi.bill_date
				or getdate(pi.bill_date) != getdate(doc.invoice_date)
				or flt(pi.net_total - doc.net_total, pi.precision("net_total"))
				or flt(pi.grand_total - doc.grand_total, pi.precision("grand_total"))
			)
		)
	):
		issues.append(
			_("Check the supplier, bill, dates, currency and totals of Purchase Invoice {0}.").format(name)
		)
		return
	if external and not plan.order:
		_completed_order(doc, plan, pi)
	totals = defaultdict(float)
	amounts = defaultdict(float)
	for item in pi.items:
		options = [
			line
			for line in plan.lines.values()
			if _compatible(line, item) and (external or line.row.name == item.uae_inbound_invoice_item)
		]
		if len(options) != 1:
			issues.append(_("Check the items and order rows of Purchase Invoice {0}.").format(name))
			return
		line = options[0]
		line.invoice_item = item
		if item.pr_detail:
			line.receipt_refs.add(item.pr_detail)
		totals[line.row.name] += billed_qty(pi, item)
		amounts[line.row.name] += supplier_line_amount(doc, item)
	for key, line in plan.lines.items():
		if flt(totals[key] - line.qty, 6) or (
			external and flt(amounts[key] - line.row.net_amount, line.row.precision("net_amount"))
		):
			issues.append(
				_("Row {0}: check the quantity and amount on Purchase Invoice {1}.").format(
					line.row.idx, name
				)
			)
			return
	plan.invoice = pi


def _receipt_balance(receipt):
	"""Use ERPNext's return and direct billing rules. FIFO billing against the order
	can consume a receipt without an invoice row pointing at it.
	"""
	invoiced = purchase_receipt.get_invoiced_qty_map(receipt.name)
	returned = purchase_receipt.get_item_wise_returned_qty(receipt)
	direct = purchase_receipt.get_billed_amount_against_pr([item.name for item in receipt.items])
	bill_rejected = frappe.get_single_value(
		"Buying Settings", "bill_for_rejected_quantity_in_purchase_invoice"
	)
	for item in receipt.items:
		qty = item.received_qty if bill_rejected else item.qty - flt(returned.get(item.name))
		pending = qty - invoiced.get(item.name, 0)
		indirect = flt(item.billed_amt - direct.get(item.name, 0), item.precision("amount")) > 0
		if item.purchase_invoice_item or receipt.status == "Closed":
			pending = 0
		elif indirect:
			pending = 0 if item.billed_amt >= item.amount else None
		yield item, qty, pending, indirect


def _find_receipts(doc, plan, receipts, current, issues):
	linked = {pr.name: pr for pr in receipts if pr.docstatus != 2}
	selected = {row.existing_receipt for row in doc.items if row.existing_receipt}
	po_items = [line.po_item.name for line in plan.lines.values() if line.po_item]
	pi_items = [item.name for item in plan.invoice.items] if plan.invoice else []
	names = set(linked) | selected
	if plan.invoice:
		names.update(item.purchase_receipt for item in plan.invoice.items if item.purchase_receipt)
	if po_items or pi_items:
		names.update(
			frappe.get_all(
				"Purchase Receipt Item",
				filters={"docstatus": ("<", 2)},
				or_filters={
					"purchase_order_item": ("in", po_items),
					"purchase_invoice_item": ("in", pi_items),
				},
				pluck="parent",
			)
		)
	if current and current.doctype == PR:
		names.discard(current.name)
	possible = defaultdict(list)
	fifo = defaultdict(dict)
	for name in sorted(names):
		pr = linked.get(name) or frappe.get_doc(PR, name)
		if pr.docstatus == 2 or pr.is_return or (pr.uae_inbound_invoice and name not in linked):
			if name in selected:
				issues.append(_("Check the selected Purchase Receipt {0}.").format(name))
			continue
		for item, qty, available, indirect in _receipt_balance(pr):
			for key, line in plan.lines.items():
				row = line.row
				open_qty = qty if plan.invoice or name in linked else available
				if name in linked:
					if item.uae_inbound_invoice_item != key:
						continue
					if not _compatible(line, item) or not _same_party(doc, pr):
						issues.append(
							_("Row {0}: check the original item and order on Purchase Receipt {1}.").format(
								row.idx, name
							)
						)
						continue
					if not plan.invoice and available != qty:
						issues.append(
							_("Row {0}: check the amount already billed on Purchase Receipt {1}.").format(
								row.idx, name
							)
						)
				elif not _compatible(line, item) or not _same_party(doc, pr):
					continue
				elif plan.invoice and not line.po_item:
					# Without an order, only the bill's own rows and the selected balance count.
					if item.purchase_invoice_item == line.invoice_item.name:
						line.receipt_refs.add(item.name)
					elif item.name not in line.receipt_refs:
						if item.name != row.existing_receipt_item:
							continue
						open_qty = available
				elif (
					plan.invoice
					and item.name not in line.receipt_refs
					and item.purchase_invoice_item != line.invoice_item.name
				):
					if item.purchase_invoice_item or line.receipt_refs or plan.invoice.update_stock:
						continue
					if pr.docstatus and not indirect:
						continue
					other = flt(line.po_item.billed_amt - line.invoice_item.amount, item.precision("amount"))
					# A linked invoice could only be saved from the order if the earlier
					# receipt had already been fully billed. FIFO can now include both bills.
					if (
						plan.invoice.uae_inbound_invoice
						and pr.creation < plan.invoice.creation
						and available == 0
						and other >= item.billed_amt
					):
						continue
					if pr.docstatus and not other and available == 0 and qty <= line.qty:
						fifo[key][item.name] = qty
					elif pr.docstatus and not row.existing_receipt:
						issues.append(
							_("Row {0}: select the matching Purchase Receipt and row. Check {1}.").format(
								row.idx, name
							)
						)
						continue
				elif (
					not plan.invoice
					and item.name != row.existing_receipt_item
					and (not line.po_item or available == 0)
				):
					continue
				possible[key].append((pr, item, open_qty))
	returned = {}
	if plan.invoice and plan.invoice.docstatus == 1 and not plan.invoice.update_stock:
		returned = returned_stock(plan.invoice, lock=current is not None)
	used = set()
	found = {}
	for key, line in plan.lines.items():
		row = line.row
		candidates = possible[key]
		# Keep known allocations even when one receipt was selected manually.
		if plan.invoice:
			if flt(sum(fifo[key].values()) - line.qty, 6) <= 0:
				line.receipt_refs.update(fifo[key])
		elif (
			line.po_item
			and all(pr.docstatus == 1 and qty and qty > 0 for pr, _, qty in candidates)
			and not flt(sum(qty for _, _, qty in candidates) - line.qty, 6)
		):
			# Every open balance is needed to invoice this order line in full.
			line.receipt_refs.update(item.name for _, item, _ in candidates)
		if row.existing_receipt:
			selection = (row.existing_receipt, row.existing_receipt_item)
			if not any((p.name, item.name) == selection for p, item, _ in candidates):
				issues.append(_("Row {0}: check the selected receipt and item.").format(row.idx))
			candidates = [
				(p, item, qty)
				for p, item, qty in candidates
				if p.name in linked or item.name in line.receipt_refs or (p.name, item.name) == selection
			]
		unlinked = [
			p.name
			for p, item, _ in candidates
			if p.name not in linked and item.name not in line.receipt_refs and not item.purchase_invoice_item
		]
		if len(unlinked) > 1:
			issues.append(
				_("Row {0}: select the matching Purchase Receipt and row from {1}.").format(
					row.idx, ", ".join(unlinked)
				)
			)
			continue
		for pr, item, qty in candidates:
			if item.name in used or qty is None or qty <= 0:
				issues.append(
					_("Row {0}: check the billed balance and allocation of Purchase Receipt {1}.").format(
						row.idx, pr.name
					)
				)
				continue
			used.add(item.name)
			found[pr.name] = pr
			if flt(item.rate - line.rate, item.precision("rate")):
				plan.warnings.append(
					_("Row {0}: Purchase Receipt rate {1}, supplier rate {2}.").format(
						row.idx, item.rate, line.rate
					)
				)
			if pr.docstatus == 1:
				line.receipt_items.append(item)
				line.receipt_qty[item.name] = min(qty, line.remaining)
				line.remaining = max(0, flt(line.remaining - qty, 9))
		if item := line.invoice_item:
			# Receipts against the order may not be included in the bill's received quantity.
			pending = min(line.remaining, item.qty - flt(item.received_qty))
			credited = returned.get(item.name, 0) / line.factor
			line.remaining = max(0, flt(pending - credited, item.precision("qty")))
	plan.receipts = list(found.values())


def _check_order_balances(plan, current):
	"""One PO row may supply several invoice lines or partial receipts."""
	invoicing = current and current.doctype == PI
	receiving = current and current.doctype == PR
	billed = get_billed_qty_data(plan.order.items)
	for po in plan.order.items:
		lines = [line for line in plan.lines.values() if line.po_item == po]
		if not lines:
			continue
		qty = sum(line.qty for line in lines)
		net = sum(line.qty * line.rate for line in lines)
		receive = sum(line.remaining for line in lines if line.stock)
		if invoicing:
			net = sum(item.amount for item in current.items if item.po_detail == po.name)
		if receiving:
			receive = sum(item.received_qty for item in current.items if item.purchase_order_item == po.name)
		if not plan.invoice:
			left = po.qty - flt(billed.get(po.name))
			amount = po.amount - po.billed_amt
			if flt(qty - left, po.precision("qty")) > 0 or flt(net - amount, po.precision("amount")) > 0:
				plan.invoice_issues.append(
					_("Purchase Order row {0}: only {1} units and {2} remain to bill.").format(
						po.idx, left, amount
					)
				)
		left = po.qty - po.received_qty
		if receive and (po.delivered_by_supplier or flt(receive - left, po.precision("qty")) > 0):
			issue = _("Purchase Order row {0}: check the remaining receipt quantity ({1}).").format(
				po.idx, left
			)
			plan.receipt_issues.append(issue)
			if invoicing and current.update_stock:
				plan.invoice_issues.append(issue)


def _check_paths(doc, plan, current):
	stock = [line for line in plan.lines.values() if line.stock and line.remaining]
	if (
		document_discount(doc)
		and stock
		and any(not line.stock or flt(line.remaining - line.qty, 6) for line in plan.lines.values())
	):
		plan.receipt_issues.append(
			_(
				"Review the document allowance or charge manually. A partial receipt cannot use the full adjustment."
			)
		)
	if plan.order:
		_check_order_balances(plan, current)
	elif frappe.get_single_value("Buying Settings", "po_required") == "Yes":
		issue = _("Select a Purchase Order as required by Buying Settings.")
		plan.receipt_issues.append(issue)
		if not frappe.db.get_value(
			"Supplier", doc.supplier, "allow_purchase_invoice_creation_without_purchase_order"
		):
			plan.invoice_issues.append(issue)
	if stock and not plan.invoice:
		if plan.receipts:
			plan.invoice_issues.append(_("Complete the remaining receipts before invoicing all lines."))
		elif (
			frappe.get_single_value("Buying Settings", "pr_required") == "Yes"
			and not (current and current.get("update_stock"))
			and not frappe.db.get_value(
				"Supplier", doc.supplier, "allow_purchase_invoice_creation_without_purchase_receipt"
			)
		):
			plan.invoice_issues.append(_("Buying Settings require a Purchase Receipt first."))
	if plan.invoice and plan.invoice.docstatus == 0:
		plan.receipt_issues.append(
			_("Submit Purchase Invoice {0} before receiving stock.").format(plan.invoice.name)
		)
	if any(pr.docstatus == 0 for pr in plan.receipts):
		plan.invoice_issues.append(_("Submit the draft Purchase Receipt before invoicing."))
	if stock and not current and not (plan.invoice and plan.invoice.update_stock):
		for line in stock:
			warehouse = (
				doc.warehouse
				or (line.invoice_item and line.invoice_item.warehouse)
				or (line.po_item and line.po_item.warehouse)
			)
			if not warehouse:
				warehouse = get_item_warehouse_(
					frappe._dict(company=doc.company),
					frappe.get_cached_doc("Item", line.row.item_code),
					False,
				)
			if not warehouse or not frappe.db.exists(
				"Warehouse", dict(name=warehouse, company=doc.company, is_group=0, disabled=0)
			):
				plan.receipt_issues.append(
					_("Row {0}: select a Warehouse for this company.").format(line.row.idx)
				)
			line.warehouse = warehouse
	if len({pr.conversion_rate for pr in plan.receipts if pr.docstatus == 1}) > 1:
		plan.invoice_issues.append(_("Check the different exchange rates on the Purchase Receipts."))


def purchase_plan(doc, transactions, current=None):
	"""Resolve both paths without running transaction mappers during receipt or save."""
	plan = frappe._dict(
		order=frappe.get_doc(PO, doc.purchase_order, for_update=bool(current))
		if doc.purchase_order
		else None,
		lines={},
		invoice=None,
		receipts=[],
		invoice_issues=[],
		receipt_issues=[],
		warnings=[],
	)
	if doc.flags.mapping_issues is None or any(row.flags.uom_preview is None for row in doc.items):
		doc.set_mapping_issues()
	issues = list(doc.flags.mapping_issues)
	_line_data(doc, plan, issues)
	_find_invoice(doc, plan, transactions.invoices, current, issues)
	refs = _references(doc)
	if plan.order:
		if (
			plan.order.docstatus != 1
			or plan.order.status in ("Closed", "On Hold")
			or not _same_party(doc, plan.order)
		):
			issues.append(
				_("Select a submitted, open Purchase Order for this company, supplier and currency.")
			)
	elif len(refs) > 1:
		issues.append(_("Select the Purchase Order. The supplier references differ."))
	elif refs and frappe.db.exists(PO, next(iter(refs))):
		issues.append(_("Check the referenced Purchase Order, supplier, status and currency."))
	elif refs:
		plan.warnings.append(_("Check the supplier's Purchase Order reference. No local order is selected."))
	_find_receipts(doc, plan, transactions.receipts, current, issues)
	if plan.order and plan.order.status == "Completed":
		pending = any(line.stock and line.remaining for line in plan.lines.values())
		if not plan.invoice or plan.invoice.docstatus != 1 or (pending and not plan.invoice.update_stock):
			issues.append(_("Check the existing purchases for the completed Purchase Order."))
	plan.invoice_issues.extend(issues)
	plan.receipt_issues.extend(issues)
	if not issues:
		_check_paths(doc, plan, current)
	plan.invoice_status = "Needs Review" if plan.invoice_issues else "Ready"
	if plan.invoice:
		plan.invoice_status = "Submitted" if plan.invoice.docstatus else "Draft"
	plan.receipt_status = "Needs Review" if plan.receipt_issues else "Ready"
	stock = [line for line in plan.lines.values() if line.stock]
	if plan.invoice and plan.invoice.docstatus == 1 and plan.invoice.update_stock:
		plan.receipt_status = "Not Required"
		plan.warnings.append(_("Stock was updated by Purchase Invoice {0}.").format(plan.invoice.name))
	elif any(pr.docstatus == 0 for pr in plan.receipts):
		plan.receipt_status = "Draft"
	elif not stock and not issues:
		plan.receipt_status = "Not Required"
	elif stock and not any(line.remaining for line in stock):
		plan.receipt_status = "Submitted" if plan.receipts else "Not Required"
	elif plan.receipts:
		plan.receipt_status = "Partial"
	if plan.receipt_status in ("Submitted", "Not Required"):
		plan.receipt_issues.clear()
	if plan.invoice:
		plan.invoice_issues = list(issues)
	if issues:
		plan.status = "Needs Review"
	elif plan.invoice_status == "Submitted" and plan.receipt_status in ("Submitted", "Not Required"):
		plan.status = "Completed"
		if plan.order and not doc.purchase_order:
			doc.purchase_order = plan.order.name
			for line in plan.lines.values():
				line.row.purchase_order_item = line.po_item.name
	elif plan.invoice or plan.receipts:
		plan.status = "In Progress"
	elif not plan.invoice_issues and not plan.receipt_issues:
		plan.status = "Ready"
	elif plan.invoice_status == "Ready" or plan.receipt_status == "Ready":
		plan.status = "Partially Ready"
	else:
		plan.status = "Needs Review"
	return plan


def _map_rows(doc, plan, invoicing):
	"""Map each previous document once, retaining its native order and transaction links."""
	groups = defaultdict(dict)
	standalone = []
	for line in plan.lines.values():
		qty = line.qty if invoicing else line.remaining
		if not invoicing and (not line.stock or not qty):
			continue
		if invoicing and line.receipt_items:
			for item in line.receipt_items:
				groups[PR, item.parent][item.name] = [(line, line.receipt_qty[item.name])]
		elif not invoicing and line.invoice_item:
			item = line.invoice_item
			groups[PI, item.parent][item.name] = [(line, qty)]
		elif line.po_item:
			groups[PO, line.po_item.parent].setdefault(line.po_item.name, []).append((line, qty))
		else:
			standalone.append((line, qty))

	target = None
	rows = []
	# Map any services from the order before receipts, whose exchange rate applies to the invoice.
	for (doctype, name), allocations in sorted(groups.items()):
		if doctype == PR:
			mapper, field = purchase_receipt.make_purchase_invoice, "pr_detail"
		elif doctype == PI:
			mapper, field = purchase_invoice.make_purchase_receipt, "purchase_invoice_item"
		elif invoicing:
			mapper, field = purchase_order.make_purchase_invoice, "po_detail"
		else:
			mapper, field = purchase_order.make_purchase_receipt, "purchase_order_item"
		start = len(target.items) if target else 0
		target = mapper(name, target_doc=target, args={"filtered_children": list(allocations)})
		mapped = {item.get(field): item for item in target.items[start:]}
		for key, lines in allocations.items():
			item = mapped.get(key)
			if not item or flt(sum(qty for _, qty in lines) - item.qty, item.precision("qty")) > 0:
				frappe.throw(
					_("Row {0}: check the available quantity on {1}.").format(lines[0][0].row.idx, name)
				)
			for index, (line, qty) in enumerate(lines):
				rows.append((target.append("items", item.as_dict()) if index else item, line, qty))
	if not target:
		target = frappe.new_doc(PI if invoicing else PR)
		target.company = doc.company
		target.supplier = doc.supplier
		target.currency = doc.currency
		target.conversion_rate = None  # Ask ERPNext for the posting date rate.
	for line, qty in standalone:
		item = target.append(
			"items", dict(item_code=line.row.item_code, uom=line.row.uom, conversion_factor=line.factor)
		)
		rows.append((item, line, qty))
	return target, rows


def make_draft(doc, transactions, doctype, plan=None):
	"""Open a native unsaved transaction. The caller can retain the plan to display differences."""
	plan = plan or purchase_plan(doc, transactions)
	invoicing = doctype == PI
	issues = plan.invoice_issues if invoicing else plan.receipt_issues
	if issues:
		frappe.throw(issues, as_list=True)
	if (invoicing and plan.invoice) or (not invoicing and plan.receipt_status not in ("Ready", "Partial")):
		frappe.throw(_("Check the existing purchase documents before creating another draft."))

	target, rows = _map_rows(doc, plan, invoicing)
	target.uae_inbound_invoice = doc.name
	target.discount_amount = target.additional_discount_percentage = 0
	if invoicing:
		target.bill_no, target.bill_date = doc.invoice_number, doc.invoice_date
		target.is_paid = target.paid_amount = target.update_stock = 0
		target.due_date = None
		target.set("payment_schedule", [])
		target.set("advances", [])
		target.total_advance = 0
	for item, line, qty in rows:
		item.uae_inbound_invoice_item = line.row.name
		item.qty = qty
		item.stock_qty = qty * line.factor
		item.rate = line.rate
		if not invoicing:
			item.received_qty = qty
			item.warehouse = line.warehouse
		elif item.purchase_receipt:
			item.received_qty = qty
		elif doc.warehouse and line.stock:
			item.warehouse = doc.warehouse
	target.run_method("set_missing_values")
	if not target.conversion_rate:
		frappe.throw(
			_("Set the buying exchange rate for {0} on {1}.").format(doc.currency, target.posting_date)
		)
	target.set_taxes()
	target.set_taxes_and_charges()
	for item, line, _qty in rows:
		# Remove adjustments copied from the order. ItemNetPrice is already net of price discounts.
		item.discount_percentage = item.discount_amount = item.margin_rate_or_amount = 0
		item.margin_type = ""
		item.mapped_additional_discount_amount = 0
		item.rate = line.rate
		if not item.rate:
			item.price_list_rate = 0
			item.is_free_item = 1
	apply_document_discount(doc, target)
	target.calculate_taxes_and_totals()
	if invoicing:
		if is_uae_company(doc.company):
			set_vat_category_defaults(target)
		if target.allocate_advances_automatically:
			target.set_advances()
			target.calculate_taxes_and_totals()
		target.set_payment_schedule()
		target.set_due_date()
	plan.warnings.extend(purchase_warnings(doc, target, plan))
	return target


def purchase_warnings(doc, target, plan=None):
	"""Show monetary differences at native precision without changing the supplier or ERP totals."""
	warnings = []
	amounts = defaultdict(float)
	quantities = defaultdict(float)
	for item in target.items:
		amounts[item.uae_inbound_invoice_item] += supplier_line_amount(doc, item)
		quantities[item.uae_inbound_invoice_item] += item.qty
	partial = False
	for row in doc.items:
		expected_qty = plan.lines[row.name].qty if plan else row.qty
		expected_net = row.net_amount
		precision = row.precision("net_amount")
		check_net = plan and (row.flags.uom_preview.converted or row.price_base_qty_missing)
		if target.doctype == PR and flt(quantities[row.name] - expected_qty, 6):
			partial = True
			if not check_net or not quantities[row.name]:
				continue
			# Preserve the calculated rate on the accepted part of a delivery.
			expected_net = flt(quantities[row.name] * plan.lines[row.name].rate, precision)
		if flt(amounts[row.name] - expected_net, precision):
			if check_net:
				frappe.throw(
					_(
						"Row {0}: expected net amount {1}, purchase net amount {2}. Check the UOM conversion, price basis and rate. If rounding changes the amount, choose a compatible purchase UOM or check the rate precision."
					).format(row.idx, expected_net, amounts[row.name])
				)
			warnings.append(
				_("Row {0}: supplier net amount {1}, purchase net amount {2}.").format(
					row.idx, row.net_amount, amounts[row.name]
				)
			)
	discount = document_discount(doc)
	if partial:
		if discount:
			frappe.throw(_("A partial receipt cannot use the full document allowance or charge."))
		return []
	if discount and (
		target.apply_discount_on != "Net Total"
		or flt(flt(target.discount_amount) - discount, target.precision("discount_amount"))
		or flt(target.net_total - doc.net_total, target.precision("net_total"))
	):
		frappe.throw(_("Check the document allowance or charge and Net Total against {0}.").format(doc.name))
	account = get_input_vat_account(doc.company)
	if account:
		sources = {row.name: row for row in doc.items}
		for item, tax, rate, _amount in get_item_tax_details(target, (account,)):
			row = sources[item.uae_inbound_invoice_item]
			if tax.charge_type != "Actual" and flt(flt(rate) - flt(row.tax_rate), 6):
				warnings.append(
					_(
						"Row {0}: supplier VAT rate {1}%, purchase VAT rate {2}%. Check the tax template."
					).format(row.idx, row.tax_rate, rate)
				)
	vat = sum(
		(-1 if tax.add_deduct_tax == "Deduct" else 1) * flt(tax.tax_amount_after_discount_amount)
		for tax in target.taxes
		if tax.category in ("Total", "Valuation and Total") and tax.account_head == account
	)
	missing = (doc.missing_totals or "").split(", ")
	totals = [
		(_("Net Total"), "Net Total", doc.net_total, target.net_total),
		(_("Input VAT"), "VAT", doc.tax_amount, vat),
		(_("Grand Total"), "Total incl. VAT", doc.grand_total, target.grand_total),
	]
	# The supplier's line VAT precedes any document adjustment to the taxable amount.
	if not discount:
		totals.append(
			(_("VAT on supplier lines"), "VAT", doc.tax_amount, sum(flt(row.tax_amount) for row in doc.items))
		)
	for label, source_label, source, actual in totals:
		actual = flt(actual, target.precision("grand_total"))
		if flt(actual - source, target.precision("grand_total")):
			message = (
				_("{0}: provisional total {1}, calculated total {2}.")
				if source_label in missing
				else _("{0}: supplier total {1}, calculated total {2}.")
			)
			warnings.append(message.format(label, source, actual))
	if target.doctype == PI:
		precision = target.precision("rounding_adjustment")
		supplier_rounding = flt(doc.rounding_amount, precision)
		adjustment = flt(target.rounding_adjustment, precision)
		if supplier_rounding != adjustment:
			message = _(
				"The supplier's Rounding Amount is {0}. The Purchase Invoice Rounding Adjustment is {1}."
			).format(supplier_rounding, adjustment)
			if not supplier_rounding:
				message += " " + _("Select Disable Rounded Total to keep the unrounded amount.")
			warnings.append(message)
	return warnings
