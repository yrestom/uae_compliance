"""Resolve what the supplier counted before converting to the purchase document's UOM."""

import csv
from collections import defaultdict
from functools import cache
from pathlib import Path

import frappe
from erpnext.stock.doctype.item.item import get_uom_conv_factor
from frappe import _
from frappe.utils import flt

from uae_compliance.uae_compliance.constants.pint_ae import UNIT_CODES

COUNT_CODES = {"EA", "H87", "C62"}


@cache
def _catalogue():
	# Code and name columns from PINT-AE 1.0.5 UNECERec20, including the Rec 21 extensions.
	# https://docs.peppol.eu/poac/ae/v1.0.5/pint-ae/trn-invoice/codelist/UNECERec20/
	names = defaultdict(set)
	codes = set()
	with (Path(__file__).parents[1] / "constants" / "unece_units.csv").open(encoding="utf-8") as file:
		rows = csv.reader(file)
		next(rows)
		for code, name in rows:
			codes.add(code)
			names[name.casefold()].add(code)
	return codes, names


def _code(value):
	# Compatibility with this app's original Box setup. Do not strip X from other packaging codes.
	code = (value or "").strip().upper()
	return "XBX" if code == "BX" else code


def _options(value):
	"""Microvista can supply either the code or its display label. 'piece' has two meanings."""
	codes, names = _catalogue()
	label = " ".join((value or "").split())
	code = _code(label)
	if code in codes and label == code:
		return {code}
	return names.get(label.casefold(), {code})


def _local_choices(options, units, enabled):
	# Codes take priority. An unrecognised supplier label can also be an exact local name.
	codes, _names = _catalogue()
	known = options & codes
	matches = [u for u in units if u in enabled and _code(enabled[u].uae_uncefact_code) in options]
	if matches:
		return matches
	return [
		u
		for u in units
		if u in enabled and (not known or not enabled[u].uae_uncefact_code) and _options(u) == options
	]


def _confirmable(options, units, enabled):
	"""Only suggest aliases. Never equate a known package with a single item."""
	codes, _names = _catalogue()
	choices = []
	for u in units:
		if u not in enabled:
			continue
		local = _code(enabled[u].uae_uncefact_code or UNIT_CODES.get(u))
		known = {local} if local else _options(u) & codes
		if not known or options & known or (options & COUNT_CODES and known & COUNT_CODES):
			choices.append(u)
		elif not options.intersection(codes) or options == {"E50"}:
			# An unrecognised supplier label or accounting unit needs an explicit local equivalent.
			choices.append(u)
	return choices


def _net_amount(row, base):
	return flt(row.qty) * flt(row.price) / base + flt(row.charge_amount) - flt(row.allowance_amount)


def _suggest_price_base(row):
	"""Suggest a simple quantity only if it reproduces the invoiced line at money precision."""
	before_adjustments = flt(row.net_amount) - flt(row.charge_amount) + flt(row.allowance_amount)
	if before_adjustments <= 0 or flt(row.price) <= 0 or flt(row.qty) <= 0:
		return
	ratio = flt(row.qty) * flt(row.price) / before_adjustments
	precision = row.precision("net_amount")
	for places in range(row.precision("confirmed_price_base_qty") + 1):
		candidate = flt(ratio, places)
		if candidate > 0 and not flt(_net_amount(row, candidate) - flt(row.net_amount), precision):
			return candidate


def resolve(row, item, units, enabled, restrict, *, auto_map):
	"""The preview and purchase planner both use this calculation. No supplier fields are modified."""
	options = _options(row.source_uom)
	base = _options(row.price_base_uom) if row.price_base_uom else options
	common = options & base
	if common:
		options = common
	matches = _local_choices(options, units, enabled) if row.source_uom else []
	ambiguous = len(options) > 1 or not matches or len({units[u] for u in matches}) > 1
	choices = matches or _confirmable(options, units, enabled)
	result = frappe._dict(
		needs_confirmation=bool(ambiguous or row.supplier_uom),
		allowed_supplier_uoms=choices,
		source_code=next(iter(options)) if len(options) == 1 else None,
		source_unit=None,
		suggestion=choices[0] if ambiguous and len(choices) == 1 else None,
		stock_uom=item.stock_uom if item else None,
		is_stock_item=bool(item and item.is_stock_item),
		uom=row.uom,
	)
	row.flags.uom_preview = result
	if row.price_base_qty_missing and not row.confirmed_price_base_qty:
		result.suggested_price_base_qty = _suggest_price_base(row)
	if not units:
		return _("Row {0}: select an enabled purchase Item Code.").format(row.idx)

	if row.supplier_uom and row.supplier_uom in choices:
		result.source_unit = row.supplier_uom
	elif not ambiguous:
		# Multiple labels with one factor are safe for quantity, but do not pick a target arbitrarily.
		result.source_unit = row.uom if row.uom in matches else matches[0]
	if auto_map and not row.uom and (len(matches) == 1 or row.supplier_uom):
		row.uom = result.uom = result.source_unit

	if not common:
		return _("Row {0}: check the different Source UOM and Price Base UOM.").format(row.idx)
	if not row.source_uom or not row.source_uom.strip():
		return _("Row {0}: check the missing Source UOM with the supplier.").format(row.idx)
	if not choices:
		return _("Row {0}: set up the supplier unit and its conversion on Item {1}.").format(
			row.idx, row.item_code
		)
	if not result.source_unit or (row.supplier_uom and row.supplier_uom not in choices):
		return _("Row {0}: confirm the Supplier Unit Equivalent for the Source UOM.").format(row.idx)
	if row.uom not in enabled or (restrict and row.uom not in units):
		return _("Row {0}: select a UOM for the item.").format(row.idx)

	factor = units.get(row.uom) or get_uom_conv_factor(row.uom, item.stock_uom)
	if not factor or factor <= 0:
		return _("Row {0}: check the item UOM conversion.").format(row.idx)
	if flt(row.qty) <= 0:
		return _("Row {0}: check the quantity and Price Base Qty.").format(row.idx)

	price_base = flt(row.price_base_qty)
	if row.price_base_qty_missing:
		price_base = flt(row.confirmed_price_base_qty)
		if price_base <= 0:
			return _(
				"Row {0}: Microvista omitted Price Base Qty. Check the original e-invoice and enter Confirmed Price Base Qty."
			).format(row.idx)
	elif price_base <= 0:
		return _(
			"Row {0}: Price Base Qty is missing or invalid. Request the correct details from the supplier or provider."
		).format(row.idx)

	stock_qty = flt(flt(row.qty) * units[result.source_unit], 9)
	qty = flt(stock_qty / factor, 9)
	if not qty:
		return _("Row {0}: check the item UOM conversion.").format(row.idx)
	for uom, value in ((result.source_unit, flt(row.qty)), (row.uom, qty), (item.stock_uom, stock_qty)):
		if uom in enabled and enabled[uom].must_be_whole_number and value != int(value):
			return _("Row {0}: {1} requires a whole quantity. Check the UOM conversion.").format(row.idx, uom)
	net = _net_amount(row, price_base)
	if row.price_base_qty_missing and flt(net - flt(row.net_amount), row.precision("net_amount")):
		return _(
			"Row {0}: Confirmed Price Base Qty does not match the supplier's Net Amount. Check the original e-invoice."
		).format(row.idx)
	result.update(
		factor=factor,
		stock_qty=stock_qty,
		qty=qty,
		rate=net / qty,
		net=net,
		converted=units[result.source_unit] != factor,
	)
	if result.converted and flt(net - flt(row.net_amount), row.precision("net_amount")):
		return _(
			"Row {0}: the converted net amount differs from the supplier amount. Check the price and adjustments."
		).format(row.idx)
	return None
