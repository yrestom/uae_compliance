"""Prepare the accounting return for a supplier credit against one submitted bill."""

from collections import defaultdict

import frappe
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
from erpnext.controllers.sales_and_purchase_return import get_stock_qty_left_to_return
from frappe import _
from frappe.utils import flt, getdate

from uae_compliance.uae_compliance.einvoice.inbound_purchase import (
	_line_data,
	_same_party,
	apply_document_discount,
	document_discount,
	supplier_line_amount,
)
from uae_compliance.uae_compliance.einvoice.inbound_transactions import PI, matching_bills, returned_stock
from uae_compliance.uae_compliance.einvoice.reconciliation import bill_numbers_match
from uae_compliance.uae_compliance.utils.tax_account import get_input_vat_account, get_item_wise_vat


def _original(doc, issues, lock):
	if len(doc.preceding_invoices) != 1 or not doc.preceding_invoices[0].invoice_number:
		issues.append(_("A Debit Note needs exactly one preceding invoice number. Review the references."))
		return
	if not doc.supplier:
		return
	ref = doc.preceding_invoices[0]
	filters = dict(
		company=doc.company, supplier=doc.supplier, currency=doc.currency, docstatus=1, is_return=0
	)
	if ref.invoice_date:
		filters["bill_date"] = ref.invoice_date
	names = matching_bills(PI, filters, [(ref.invoice_number, ref.invoice_date)])
	if len(names) != 1:
		issues.append(
			_(
				"Check that exactly one submitted Purchase Invoice matches {0}, its date, Supplier and Currency."
			).format(ref.invoice_number)
		)
		return
	original = frappe.get_doc(PI, names.pop(), for_update=lock)
	if original.docstatus != 1:
		issues.append(_("Check the cancelled original Purchase Invoice."))
		return
	if source := doc.original_inbound_invoice():
		supplier, selected = frappe.db.get_value(doc.doctype, source, ["supplier", "existing_invoice"])
		if (
			(original.uae_inbound_invoice and source != original.uae_inbound_invoice)
			or (supplier and supplier != original.supplier)
			or (selected and selected != original.name)
		):
			issues.append(_("Check the conflicting original invoice links on {0}.").format(source))
			return
	return original


def map_original_units(doc):
	"""Use the original bill's unit for a return when it identifies one purchase UOM."""
	original = _original(doc, [], False)
	if not original:
		return
	for row in doc.items:
		if row.flags.suggest_uom:
			units = {item.uom for item in original.items if item.item_code == row.item_code}
			if len(units) == 1:
				row.uom = units.pop()


def _existing_note(doc, invoices, current, issues):
	linked = {pi.name: pi for pi in invoices if pi.docstatus != 2}
	names = set(linked)
	if doc.supplier:
		names.update(
			matching_bills(
				PI,
				dict(company=doc.company, supplier=doc.supplier, is_return=1, docstatus=("<", 2)),
				[(doc.invoice_number, doc.invoice_date)],
			)
		)
	if matched := frappe.db.get_value("UAE E-Invoice Log", doc.einvoice_log, "link_name"):
		names.add(matched)
	if current:
		names.discard(current.name)
	if not names:
		return
	if len(names) > 1:
		issues.append(_("Check the conflicting Debit Notes {0}.").format(", ".join(sorted(names))))
		return
	name = names.pop()
	note = linked.get(name) or frappe.get_doc(PI, name)
	if (
		not note.is_return
		or not _same_party(doc, note)
		or not bill_numbers_match(note.bill_no, doc.invoice_number)
		or not note.bill_date
		or getdate(note.bill_date) != getdate(doc.invoice_date)
		or (note.uae_inbound_invoice and note.uae_inbound_invoice != doc.name)
	):
		issues.append(
			_("Review the type, supplier, bill and date of the existing Purchase Invoice {0}.").format(name)
		)
		return
	return note


def _match_rows(doc, plan, lock):
	original = plan.original
	issues = plan.invoice_issues
	returned = returned_stock(original, lock=lock, exclude=plan.invoice)
	if any(not key for key in returned):
		issues.append(
			_("Review earlier Debit Notes without an original invoice row on {0}.").format(original.name)
		)
		return
	vat = get_item_wise_vat(original)
	discount = document_discount(doc)
	for line in plan.lines.values():
		row = line.row
		if doc.credit_note_reason_code == "DL8.61.1.A" and (
			line.stock
			or doc.flags.item_masters[row.item_code].uae_item_type in ("Goods", "Both")
			or (row.item_type or "").strip().lower() in ("goods", "both", "g", "b")
		):
			issues.append(_("Row {0}: only a service cancellation can use this reason.").format(row.idx))
			continue
		matches = [
			item
			for item in original.items
			if item.item_code == row.item_code
			and item.qty > 0
			and item.net_rate >= 0
			and item.uom == row.uom
			and item.conversion_factor == line.factor
			and not flt(
				(item.rate if discount else item.net_rate) * line.qty - flt(row.net_amount),
				item.precision("net_amount"),
			)
		]
		if len(matches) != 1:
			issues.append(
				_("Row {0}: check the item, UOM and price against one row of {1}.").format(
					row.idx, original.name
				)
			)
			continue
		item = line.invoice_item = matches[0]
		remaining = get_stock_qty_left_to_return(item, returned[item.name])
		returned[item.name] += line.qty * line.factor
		if flt(line.qty * line.factor - remaining, item.precision("stock_qty")) > 0:
			issues.append(
				_("Row {0}: only {1} {2} remains to return on {3}.").format(
					row.idx, flt(remaining / line.factor, item.precision("qty")), row.uom, original.name
				)
			)
		tax = vat.get(item.idx)
		if (tax and tax.rate is not None and flt(tax.rate - flt(row.tax_rate), 6)) or flt(
			flt(row.net_amount) * flt(row.tax_rate) / 100 - flt(row.tax_amount), row.precision("tax_amount")
		):
			issues.append(
				_("Row {0}: review the VAT rate and amount against {1}.").format(row.idx, original.name)
			)


def purchase_plan(doc, transactions, current=None):
	"""Use the purchase form's existing history and statuses. Credit notes require no receipt."""
	if doc.flags.mapping_issues is None:
		doc.set_mapping_issues()
	issues = list(doc.flags.mapping_issues)
	lock = current is not None
	plan = frappe._dict(
		lines={},
		receipts=[],
		receipt_status="Not Required",
		receipt_issues=[],
		invoice_issues=issues,
		warnings=[],
		original=_original(doc, issues, lock),
		invoice=_existing_note(doc, transactions.invoices, current, issues),
	)
	if doc.credit_note_reason_code not in ("DL8.61.1.A", "DL8.61.1.D"):
		issues.append(
			_(
				"Review this credit reason manually. Only service cancellations and quantity returns can create a Debit Note."
			)
		)
	_line_data(doc, plan, issues)
	issues.extend(plan.warnings)
	plan.warnings.clear()
	precision = doc.precision("grand_total")
	discount = document_discount(doc)
	if (
		flt(sum(flt(row.net_amount) for row in doc.items) - discount - flt(doc.net_total), precision)
		or (
			not discount
			and flt(sum(flt(row.tax_amount) for row in doc.items) - flt(doc.tax_amount), precision)
		)
		or flt(flt(doc.net_total) + flt(doc.tax_amount) - flt(doc.grand_total), precision)
	):
		issues.append(_("Review the credit totals, VAT and any adjustments outside the supplier lines."))
	if plan.original:
		_match_rows(doc, plan, lock)
	if not issues and (note := current or plan.invoice):
		issues.extend(_note_issues(doc, plan, note))

	plan.status = plan.invoice_status = "Needs Review" if issues else "Ready"
	if plan.invoice:
		plan.invoice_status = "Submitted" if plan.invoice.docstatus else "Draft"
		if not issues:
			plan.status = "Completed" if plan.invoice.docstatus else "In Progress"
	return plan


def _note_issues(doc, plan, note):
	if note.rounding_adjustment:
		yield _("Select Disable Rounded Total to preserve the exact supplier credit.")
	if note.return_against != plan.original.name:
		yield _("Keep the Debit Note against Purchase Invoice {0}.").format(plan.original.name)
	expected = defaultdict(float)
	actual = defaultdict(float)
	for line in plan.lines.values():
		expected[line.invoice_item.name] += line.qty
	originals = {item.name: item for item in plan.original.items}
	unused = plan.lines.copy()
	for item in note.items:
		key = item.purchase_invoice_item
		original = originals.get(key)
		if (
			key not in expected
			or item.qty >= 0
			or item.rejected_qty
			or item.item_code != original.item_code
			or item.uom != original.uom
			or item.conversion_factor != original.conversion_factor
		):
			yield _("Row {0}: check the returned item, unit, quantity and original invoice row.").format(
				item.idx
			)
			return
		if document_discount(doc) and flt(
			item.net_amount - original.net_rate * item.qty, item.precision("net_amount")
		):
			yield _("Row {0}: the adjusted net amount must reverse the original purchase rate.").format(
				item.idx
			)
		line = unused.pop(item.uae_inbound_invoice_item, None)
		if note.uae_inbound_invoice and (
			not line
			or line.invoice_item.name != key
			or (item.po_detail or None) != (original.po_detail or None)
			or (item.pr_detail or None) != (original.pr_detail or None)
			or flt(item.qty + line.qty, item.precision("qty"))
			or flt(supplier_line_amount(doc, item) + line.row.net_amount, item.precision("net_amount"))
		):
			yield _("Row {0}: keep the original invoice row, quantity and amount from {1}.").format(
				item.idx, doc.name
			)
			return
		actual[key] -= item.qty
	if any(flt(qty - actual[key], note.precision("qty", "items")) for key, qty in expected.items()):
		yield _("Keep the quantities from {0}.").format(doc.name)
	if account := get_input_vat_account(doc.company):
		vat = sum(
			(-1 if tax.add_deduct_tax == "Deduct" else 1) * flt(tax.tax_amount_after_discount_amount)
			for tax in note.taxes
			if tax.account_head == account and tax.category in ("Total", "Valuation and Total")
		)
		if flt(vat + doc.tax_amount, note.precision("grand_total")):
			yield _("Check the Input VAT account and amount against the supplier credit.")
	for field, amount in (
		("net_total", doc.net_total),
		("total_taxes_and_charges", doc.tax_amount),
		("grand_total", doc.grand_total),
	):
		if flt(note.get(field) + amount, note.precision(field)):
			yield _("Review {0}. The Debit Note must reverse {1} {2}.").format(
				_(note.meta.get_label(field)), amount, doc.currency
			)


def make_draft(doc, transactions, doctype, plan=None):
	plan = plan or purchase_plan(doc, transactions)
	if doctype != PI or plan.invoice:
		frappe.throw(_("Check the existing purchases before creating a Debit Note."))
	if plan.invoice_issues:
		frappe.throw(plan.invoice_issues, as_list=True)

	note = make_debit_note(plan.original.name)
	note.uae_inbound_invoice = doc.name
	note.bill_no, note.bill_date = doc.invoice_number, doc.invoice_date
	note.update_stock = note.is_paid = note.paid_amount = note.base_paid_amount = 0
	note.mode_of_payment = note.cash_bank_account = None
	note.write_off_amount = note.base_write_off_amount = 0
	# Preserve the exact credit including fils even if the original bill rounded to whole dirhams.
	note.disable_rounded_total = 1
	mapped = {item.purchase_invoice_item: item for item in note.items}
	note.set("items", [])
	for line in plan.lines.values():
		item = note.append("items", mapped[line.invoice_item.name].as_dict())
		item.idx = len(note.items)
		item.uae_inbound_invoice_item = line.row.name
		item.qty = item.received_qty = -line.qty
		item.stock_qty = -line.qty * line.factor
		item.rejected_qty = 0
		if document_discount(doc):
			item.mapped_additional_discount_amount = 0
	apply_document_discount(doc, note)
	note.calculate_taxes_and_totals()
	if issues := list(_note_issues(doc, plan, note)):
		frappe.throw(issues, as_list=True)
	return note
