"""Prepare a received invoice for purchasing. Saving only records local choices."""

from collections import defaultdict

import frappe
from erpnext.stock.doctype.item.item import get_allowed_uoms
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from uae_compliance.uae_compliance.constants.pint_ae import NO_VAT_CATEGORY_CODES

INVOICE = "UAE Inbound Invoice"
LOG = "UAE E-Invoice Log"
# Some Microvista quantities use unit names while their price bases use UN/ECE codes.
UNIT_LABELS = {"one": "C62", "accounting unit": "E50"}
TAX_CATEGORY_LABELS = {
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
			frappe.throw(_("The received invoice lines cannot be changed. Edit Item Code and UOM only."))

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
			issues.extend(self.map_items(previous))
		else:
			issues.append(_("The provider supplied no line details. Check the E-Invoice Log."))
		self.review_reason = "\n".join(issues)
		self.status = "Needs Review" if issues else "Mapped"

	def map_items(self, previous):
		"""Only exact buyer codes and this supplier's part numbers are evidence of an item."""
		parts = defaultdict(set)
		codes = {row.item_code for row in self.items} | {row.buyer_item_code for row in self.items}
		part_numbers = {row.seller_item_code for row in self.items if row.seller_item_code}
		suppliers = {self.supplier}
		if previous:
			suppliers.add(previous.supplier)
		suppliers.discard(None)
		suppliers.discard("")
		if suppliers and part_numbers:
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
			fields=["name", "stock_uom", "variant_of"],
		)
		units = get_allowed_uoms(items) if items else {}
		uom_names = {uom for allowed in units.values() for uom in allowed}
		uom_names.update(row.uom for row in self.items if row.uom)
		unit_codes = dict(
			frappe.get_all(
				"UOM",
				filters={"name": ("in", list(uom_names)), "enabled": 1},
				fields=["name", "uae_uncefact_code"],
				as_list=True,
			)
		)
		restrict = frappe.get_single_value("Stock Settings", "allow_uom_with_conversion_rate_defined_in_item")
		for index, row in enumerate(self.items):
			old = previous.items[index] if previous else None
			candidates = parts[self.supplier, row.seller_item_code].intersection(units)
			if row.buyer_item_code in units:
				candidates.add(row.buyer_item_code)
			if old and self.supplier != previous.supplier and row.item_code == old.item_code:
				# Recheck inferred links while preserving an explicit choice on an unidentified line.
				if (
					row.item_code == row.buyer_item_code
					or row.item_code in parts[previous.supplier, row.seller_item_code]
				):
					row.item_code = None
			if not row.item_code and len(candidates) == 1:
				row.item_code = next(iter(candidates))

			allowed = units.get(row.item_code, {})
			if old and row.item_code != old.item_code and row.uom == old.uom and row.uom not in allowed:
				row.uom = None
			source = _unit_code(row.source_uom)
			if not row.uom and source:
				matches = [u for u in allowed if u in unit_codes and source in (unit_codes[u], u.upper())]
				if len(matches) == 1:
					row.uom = matches[0]

			row.mapping_status = "Needs Review"
			if not allowed:
				yield _("Row {0}: select an enabled purchase Item Code.").format(row.idx)
			elif row.uom not in unit_codes or (restrict and row.uom not in allowed):
				yield _("Row {0}: select a UOM for the item.").format(row.idx)
			elif row.price_base_uom and source != _unit_code(row.price_base_uom):
				yield _("Row {0}: check the different Source UOM and Price Base UOM.").format(row.idx)
			else:
				row.mapping_status = "Mapped"


def _unit_code(unit):
	unit = (unit or "").strip()
	return UNIT_LABELS.get(unit.lower(), unit.upper())


def _same_lines(left, right, *, check_names=False):
	if len(left) != len(right):
		return False
	for original, candidate in zip(left, right, strict=True):
		if check_names and original.name != candidate.name:
			return False
		before, after = original.get_valid_dict(), candidate.get_valid_dict()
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


def _source_issues(details, preparation):
	if not details["number"] or not details["uuid"] or not (details["seller_tin"] or details["seller_trn"]):
		yield _("Check the missing invoice or seller identifiers in the E-Invoice Log.")
	for index, item in enumerate(preparation.get("items", []), 1):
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
	if details["kind"] == "CreditNote":
		return _("Credit note. Review the original invoice in the E-Invoice Log.")
	if details["kind"] != "Invoice" or str(details.get("type_code")).lower() not in (
		"380",
		"480",
		"tax invoice",
	):
		return _("Review the invoice type in the E-Invoice Log before purchasing.")

	invoice = frappe.get_doc(
		{
			"doctype": INVOICE,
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
			"source_issue": "\n".join(_source_issues(details, preparation)),
			**preparation,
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
				if f.set_only_once and f.fieldname != "einvoice_log"
			)
			if same_header and _same_lines(other.items, invoice.items):
				return _("Already received as {0}.").format(name)
			reason = _(
				"Another receipt with this UUID has different details. Check E-Invoice Log {0}."
			).format(log.name)
			if reason not in (other.source_issue or ""):
				other.db_set(
					{
						"source_issue": (reason + "\n" + (other.source_issue or "")).strip(),
						"review_reason": (reason + "\n" + (other.review_reason or "")).strip(),
						"status": "Needs Review",
					}
				)
			return reason

	invoice.flags.from_receipt = True
	invoice.insert()
	return invoice.name
