"""Prepare a received invoice for purchasing. Saving only records local choices."""

from collections import defaultdict

import frappe
from erpnext.buying.report.purchase_order_analysis.purchase_order_analysis import get_billed_qty_data
from erpnext.stock.doctype.item.item import get_allowed_uoms
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from uae_compliance.uae_compliance.constants.pint_ae import NO_VAT_CATEGORY_CODES
from uae_compliance.uae_compliance.einvoice import inbound_purchase, inbound_uom
from uae_compliance.uae_compliance.einvoice.inbound_transactions import get_transactions

INVOICE = "UAE Inbound Invoice"
LOG = "UAE E-Invoice Log"
TAX_CATEGORY_LABELS = {
	"Standard rate": "S",
	"Standard Rate": "S",
	"Zero rated": "Z",
	"Exempt": "E",
	"Exempt from tax": "E",
	"Services outside scope of tax / Not subject to tax": "O",
}


class UAEInboundInvoice(Document):
	def before_insert(self):
		if not self.flags.from_receipt:
			frappe.throw(_("Use Fetch Purchase Invoices in UAE Compliance Settings to receive an invoice."))

	def validate(self):
		previous = self.get_doc_before_save()
		if previous and not _same_lines(previous.items, self.items, check_names=True):
			frappe.throw(_("The received invoice lines cannot be changed. Edit the local links only."))

		for row in self.items:
			if row.confirmed_price_base_qty and not row.price_base_qty_missing:
				frappe.throw(
					_("Row {0}: only confirm a Price Base Qty omitted by Microvista.").format(row.idx)
				)

		if (
			self.existing_invoice
			and frappe.db.get_value("Purchase Invoice", self.existing_invoice, "docstatus") != 1
		):
			frappe.throw(_("Choose a submitted Purchase Invoice."))
		receipts = {row.existing_receipt for row in self.items if row.existing_receipt}
		if receipts and frappe.db.count(
			"Purchase Receipt", {"name": ("in", list(receipts)), "docstatus": 1}
		) != len(receipts):
			frappe.throw(_("Choose submitted Purchase Receipts."))
		recalculate(self, auto_map=True)

	def set_mapping_issues(self, *, auto_map=False):
		issues = [self.source_issue] if self.source_issue else []
		if not self.supplier:
			issues.append(_("Select a Supplier."))
		elif frappe.db.get_value("Supplier", self.supplier, "disabled"):
			issues.append(_("Select an enabled Supplier."))
		elif (
			supplier := frappe.db.get_value(LOG, self.einvoice_log, "supplier")
		) and supplier != self.supplier:
			issues.append(_("The Supplier differs from the E-Invoice Log. Check the seller identifiers."))

		if self.items:
			issues.extend(self.map_items(auto_map))
		else:
			issues.append(_("The provider supplied no line details. Check the E-Invoice Log."))
		self.flags.mapping_issues = issues

	def original_inbound_invoice(self):
		"""An unbooked original can still be reviewed using the sender's identifiers."""
		if len(self.preceding_invoices) != 1:
			return
		ref = self.preceding_invoices[0]
		ids = {key: self.get(key) for key in ("seller_tin", "seller_trn") if self.get(key)}
		if not ref.invoice_number or not ids:
			return
		filters = {
			"document_type": "Invoice",
			"invoice_number": ref.invoice_number,
			"company": self.company,
			"currency": self.currency,
			"environment": self.environment,
		}
		if ref.invoice_date:
			filters["invoice_date"] = ref.invoice_date
		matches = frappe.get_all(INVOICE, filters=filters, or_filters=ids, fields=["name", *ids], limit=2)
		if len(matches) == 1 and all(
			not matches[0][key] or matches[0][key] == value for key, value in ids.items()
		):
			return matches[0].name

	@property
	def purchasing(self):
		if self.document_type == "Credit Note":
			from uae_compliance.uae_compliance.einvoice import inbound_debit_note

			return inbound_debit_note
		return inbound_purchase

	def map_items(self, auto_map):
		"""Only exact buyer codes and this supplier's part numbers are evidence of an item."""
		previous = self.get_doc_before_save() if auto_map else None
		parts = defaultdict(set)
		codes = {row.item_code for row in self.items} | {row.buyer_item_code for row in self.items}
		part_numbers = {row.seller_item_code for row in self.items if row.seller_item_code}
		suppliers = {self.supplier}
		if previous:
			suppliers.add(previous.supplier)
		suppliers.discard(None)
		suppliers.discard("")
		if auto_map and suppliers and part_numbers:
			for part in frappe.get_all(
				"Item Supplier",
				filters={
					"parenttype": "Item",
					"supplier": ("in", list(suppliers)),
					"supplier_part_no": ("in", list(part_numbers)),
				},
				fields=["parent", "supplier", "supplier_part_no"],
			):
				parts[part.supplier, part.supplier_part_no].add(part.parent)
				codes.add(part.parent)

		items = frappe.get_all(
			"Item",
			filters={
				"name": ("in", list(filter(None, codes))),
				"disabled": 0,
				"is_purchase_item": 1,
				"has_variants": 0,
			},
			fields=["name", "stock_uom", "variant_of", "is_stock_item", "is_fixed_asset", "uae_item_type"],
		)
		units = get_allowed_uoms(items) if items else {}
		uom_names = {uom for allowed in units.values() for uom in allowed}
		uom_names.update(row.uom for row in self.items if row.uom)
		enabled = {
			unit.name: unit
			for unit in frappe.get_all(
				"UOM",
				filters={"name": ("in", list(uom_names)), "enabled": 1},
				fields=["name", "uae_uncefact_code", "must_be_whole_number"],
			)
		}
		self.flags.item_masters = {item.name: item for item in items}
		self.flags.conflicting_items = set()
		restrict = frappe.get_single_value("Stock Settings", "allow_uom_with_conversion_rate_defined_in_item")
		for index, row in enumerate(self.items):
			old = previous.items[index] if previous else None
			candidates = parts[self.supplier, row.seller_item_code].intersection(units)
			if row.buyer_item_code in units:
				candidates.add(row.buyer_item_code)
			if len(candidates) > 1:
				self.flags.conflicting_items.add(row.idx)
			if old and self.supplier != previous.supplier and row.item_code == old.item_code:
				# Recheck inferred links while preserving an explicit choice on an unidentified line.
				if (
					row.item_code == row.buyer_item_code
					or row.item_code in parts[previous.supplier, row.seller_item_code]
				):
					row.item_code = None
			if auto_map and not row.item_code and len(candidates) == 1:
				row.item_code = next(iter(candidates))

			allowed = units.get(row.item_code, {})
			if old and row.item_code != old.item_code and row.uom == old.uom and row.uom not in allowed:
				row.uom = None
			if (
				old
				and (row.item_code != old.item_code or self.supplier != previous.supplier)
				and row.supplier_uom == old.supplier_uom
			):
				row.supplier_uom = None
			row.flags.suggest_uom = auto_map and not row.uom
			issue = inbound_uom.resolve(
				row, self.flags.item_masters.get(row.item_code), allowed, enabled, restrict, auto_map=auto_map
			)
			row.flags.uom_preview.issue = issue
			row.mapping_status = "Needs Review" if issue else "Mapped"
			if issue:
				yield issue


def _map_choices(doc, auto_map):
	doc.set_mapping_issues(auto_map=auto_map)
	if not auto_map:
		return
	before = [(row.item_code, row.uom) for row in doc.items]
	if doc.document_type == "Invoice":
		inbound_purchase.map_order(doc)
	else:
		doc.purchasing.map_original_units(doc)
	if before != [(row.item_code, row.uom) for row in doc.items]:
		doc.set_mapping_issues()


@frappe.whitelist()
def preview_uom(
	name: str,
	row_name: str,
	item_code: str,
	uom: str | None = None,
	supplier_uom: str | None = None,
	confirmed_price_base_qty: float | None = None,
):
	"""Preview unsaved local links using only the original received quantities and prices."""
	doc = frappe.get_doc(INVOICE, name)
	row = doc.get("items", {"name": row_name}, limit=1)
	if not row:
		frappe.throw(_("Reload the inbound invoice to review this line."))
	doc.items = row
	line = row[0]
	line.item_code = item_code
	line.uom = uom
	line.supplier_uom = supplier_uom
	if confirmed_price_base_qty is not None:
		line.confirmed_price_base_qty = confirmed_price_base_qty
	_map_choices(doc, True)
	return line.flags.uom_preview


def recalculate(doc, *, auto_map=False):
	"""Make suggestions only on save. Checking a purchase always uses the saved choices."""
	_map_choices(doc, auto_map)
	transactions = get_transactions(doc)
	plan = doc.purchasing.purchase_plan(doc, transactions)
	if doc.missing_totals:
		missing = ", ".join(_(name) for name in doc.missing_totals.split(", "))
		plan.warnings.append(
			_(
				"Microvista omitted these totals: {0}. The displayed values may be estimates or zero placeholders. Check the supplier document before posting."
			).format(missing)
		)
		if plan.status in ("Ready", "Partially Ready"):
			plan.status = "Needs Review"
	doc.status = plan.status
	doc.invoice_status = plan.invoice_status
	doc.receipt_status = plan.receipt_status
	plan.remaining = []
	if doc.receipt_status == "Partial":
		plan.remaining = [
			_("Row {0}: {1} {2} still to receive.").format(line.row.idx, line.remaining, line.row.uom)
			for line in plan.lines.values()
			if line.stock and line.remaining
		]
	doc.review_reason = "\n".join(
		dict.fromkeys(plan.invoice_issues + plan.receipt_issues + plan.remaining + plan.warnings)
	)
	return transactions, plan


@frappe.whitelist()
def purchase_status(name: str):
	"""Refresh links when returning from a purchase, even when Desk cached this form."""
	doc = frappe.get_doc(INVOICE, name)
	transactions, plan = recalculate(doc)
	history = {}
	for target in [*transactions.invoices, *transactions.receipts, plan.invoice, *plan.receipts]:
		if target:
			history[target.doctype, target.name] = {
				"doctype": target.doctype,
				"name": target.name,
				"docstatus": target.docstatus,
				"status": target.status,
				"update_stock": target.get("update_stock"),
			}
	result = {
		"status": doc.status,
		"invoice_status": doc.invoice_status,
		"receipt_status": doc.receipt_status,
		"review_reason": doc.review_reason,
		"purchases": list(history.values()),
		"uom_previews": {row.name: row.flags.uom_preview for row in doc.items},
	}
	if doc.document_type == "Credit Note":
		result["original_inbound_invoice"] = doc.original_inbound_invoice()
		result["original_purchase_invoice"] = plan.original.name if plan.original else None
	return result


@frappe.whitelist()
def check_readiness(name: str):
	doc = frappe.get_doc(INVOICE, name)
	transactions, plan = recalculate(doc)
	results = {}
	for path, doctype in (("invoice", "Purchase Invoice"), ("receipt", "Purchase Receipt")):
		status = plan[path + "_status"]
		issues = plan[path + "_issues"]
		if status in ("Ready", "Partial") and not issues:
			try:
				doc.purchasing.make_draft(doc, transactions, doctype, plan=plan)
			except frappe.ValidationError as exc:
				frappe.clear_last_message()
				status = "Needs Review"
				issues = [str(exc)]
		results[path] = {"status": status, "issues": issues}
	results["receipt"]["issues"] = results["receipt"]["issues"] + plan.remaining
	results["warnings"] = list(dict.fromkeys(plan.warnings))
	return results


@frappe.whitelist()
def make_purchase_invoice(source_name: str):
	return _purchase_draft(source_name, "Purchase Invoice")


@frappe.whitelist()
def make_purchase_receipt(source_name: str):
	return _purchase_draft(source_name, "Purchase Receipt")


@frappe.whitelist()
def make_debit_note(source_name: str):
	return _purchase_draft(source_name, "Purchase Invoice", debit_note=True)


def _purchase_draft(source_name, doctype, *, debit_note=False):
	doc = frappe.get_doc(INVOICE, source_name)
	if debit_note != (doc.document_type == "Credit Note"):
		frappe.throw(_("Choose the action for this document type."))
	transactions, plan = recalculate(doc)
	draft = doc.purchasing.make_draft(doc, transactions, doctype, plan=plan)
	if plan.warnings:
		frappe.msgprint(
			list(dict.fromkeys(plan.warnings)),
			title=_("Review Differences"),
			as_list=True,
			indicator="orange",
		)
	return draft


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def open_orders(doctype, txt, searchfield, start, page_len, filters):
	if not filters.get("supplier"):
		return []
	return frappe.get_list(
		"Purchase Order",
		fields=["name", "transaction_date", "status"],
		filters={
			"company": filters["company"],
			"supplier": filters["supplier"],
			"currency": filters["currency"],
			"docstatus": 1,
			"status": ("not in", ["Closed", "On Hold", "Completed"]),
			"name": ("like", f"%{txt}%"),
		},
		or_filters={"per_billed": ("<", 100), "per_received": ("<", 100)},
		as_list=True,
		start=start,
		page_length=page_len,
	)


@frappe.whitelist()
def purchase_lines(name: str, is_order: bool):
	doc = frappe.get_doc("Purchase Order" if is_order else "Purchase Receipt", name)
	billed = get_billed_qty_data(doc.items) if is_order else {}
	options = []
	for row in doc.items:
		label = _("#{0} · {1} · {2} {3} at {4} {5}").format(
			row.idx, row.item_code, row.qty, row.uom, row.rate, doc.currency
		)
		if is_order:
			label += _(" · To bill {0} · To receive {1}").format(
				flt(row.qty - flt(billed.get(row.name)), row.precision("qty")),
				flt(row.qty - row.received_qty, row.precision("qty")),
			)
		options.append({"label": label, "value": row.name, "item_code": row.item_code, "uom": row.uom})
	return options


def _same_lines(left, right, *, check_names=False):
	if len(left) != len(right):
		return False
	for original, candidate in zip(left, right, strict=True):
		if check_names and original.name != candidate.name:
			return False
		before = original.get_valid_dict(convert_dates_to_str=True)
		after = candidate.get_valid_dict(convert_dates_to_str=True)
		for field in original.meta.fields:
			if field.read_only and field.fieldname != "mapping_status":
				if (before[field.fieldname] or "") != (after[field.fieldname] or ""):
					return False
	return True


def find_supplier(details):
	"""A TIN and TRN must identify a single active supplier, without contradictory identifiers."""
	ids = {
		field: value
		for field, value in (("uae_tin", details["seller_tin"]), ("uae_trn", details["seller_trn"]))
		if value
	}
	if not ids:
		return None
	suppliers = frappe.get_all(
		"Supplier", filters={"disabled": 0}, or_filters=ids, fields=["name", *ids], limit=2
	)
	if len(suppliers) == 1 and all(
		not suppliers[0][key] or suppliers[0][key] == value for key, value in ids.items()
	):
		return suppliers[0].name


def _adjustment_issues(details, preparation):
	if preparation.get("source_issue"):
		yield preparation["source_issue"]
	allowance = flt(preparation.get("document_allowance"))
	charge = flt(preparation.get("document_charge"))
	if not (allowance or charge):
		return

	items = preparation.get("items", [])
	categories = [(item.get("tax_category"), item.get("tax_rate")) for item in items]
	categories.extend(preparation.get("adjustment_categories", []))
	if len({(TAX_CATEGORY_LABELS.get(code, code), flt(rate)) for code, rate in categories}) != 1:
		yield _("Review the document allowances and charges manually. The VAT categories or rates differ.")
	missing = (preparation.get("missing_totals") or "").split(", ")
	subtotal = sum(flt(item.get("net_amount")) for item in items)
	if (
		allowance < 0
		or charge < 0
		or subtotal <= 0
		or details.get("taxable") is None
		or flt(details["taxable"]) < 0
		or flt(subtotal - allowance + charge - flt(details["taxable"]), 6)
		or {"Net Total", "VAT", "Total incl. VAT"}.intersection(missing)
	):
		yield _("Check the document allowances, charges and totals with the seller before purchasing.")


def _source_issues(details, preparation):
	yield from _adjustment_issues(details, preparation)
	if not details["number"] or not details["uuid"] or not (details["seller_tin"] or details["seller_trn"]):
		yield _("Check the missing invoice or seller identifiers in the E-Invoice Log.")
	for index, item in enumerate(preparation.get("items", []), 1):
		# Frappe Float fields store an absent base and an explicit zero identically.
		if item.get("price_base_qty") not in (None, "") and flt(item["price_base_qty"]) <= 0:
			yield _("Row {0}: Price Base Qty must be positive when supplied.").format(index)
		required = ["price", "qty", "source_uom", "net_amount", "tax_category"]
		category = item.get("tax_category")
		code = TAX_CATEGORY_LABELS.get(category, category)
		if code not in NO_VAT_CATEGORY_CODES:
			required.append("tax_rate")
		if code != "E":
			required.append("tax_amount")
		if any(item.get(key) in (None, "") for key in required):
			yield _("Row {0}: check the missing quantity, price or tax details with the seller.").format(
				index
			)


def prepare_invoice(log, details, preparation):
	"""Called under the company receipt lock for both new and explicitly recovered logs."""
	credit = details["kind"] == "CreditNote"
	type_code = str(details.get("type_code")).lower()
	if not (
		(credit and type_code in ("381", "81"))
		or (details["kind"] == "Invoice" and type_code in ("380", "480", "tax invoice"))
	):
		return _("Review the invoice type in the E-Invoice Log before purchasing.")

	invoice = frappe.get_doc(
		{
			"doctype": INVOICE,
			"document_type": "Credit Note" if credit else "Invoice",
			"credit_note_type_code": type_code if credit else None,
			"einvoice_log": log.name,
			"company": log.company,
			"environment": log.environment,
			"uuid": details["uuid"],
			"invoice_number": details["number"],
			"invoice_date": getdate(log.document_date),
			"currency": details["currency"],
			"seller_name": details["seller_name"],
			"seller_tin": details["seller_tin"],
			"seller_trn": details["seller_trn"],
			"supplier": log.supplier,
			"net_total": details.get("taxable", log.taxable_amount),
			"grand_total": flt(log.taxable_amount) + flt(log.tax_amount),
			"tax_amount": details.get("tax_total"),
			"amount_due": details["payable"],
			**preparation,
			"source_issue": "\n".join(_source_issues(details, preparation)),
		}
	)
	identifiers = {key: invoice.get(key) for key in ("seller_tin", "seller_trn") if invoice.get(key)}
	if invoice.uuid and identifiers:
		matches = frappe.get_all(
			INVOICE,
			filters={"company": invoice.company, "environment": invoice.environment, "uuid": invoice.uuid},
			pluck="name",
			or_filters=identifiers,
			limit=1,
		)
		if matches:
			name = matches[0]
			other = frappe.get_doc(INVOICE, name)
			same_header = all(
				(other.get(f.fieldname) or "") == (invoice.get(f.fieldname) or "")
				for f in invoice.meta.fields
				if f.set_only_once and f.fieldname not in ("einvoice_log", "preceding_invoices")
			)
			if (
				same_header
				and _same_lines(other.items, invoice.items)
				and _same_lines(other.preceding_invoices, invoice.preceding_invoices)
			):
				return _("Already received as {0}.").format(name)
			reason = _(
				"Another receipt with this UUID has different details. Check E-Invoice Log {0}."
			).format(log.name)
			if reason not in (other.source_issue or ""):
				other.source_issue = (reason + "\n" + (other.source_issue or "")).strip()
				recalculate(other)
				fields = ("source_issue", "status", "invoice_status", "receipt_status", "review_reason")
				other.db_set({field: other.get(field) for field in fields})
			return reason

	invoice.flags.from_receipt = True
	invoice.insert()
	return invoice.name
