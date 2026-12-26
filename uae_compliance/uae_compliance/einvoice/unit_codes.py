"""The UN/ECE unit code of a line (IBT-130). Finance keeps it on the UOM, so a unit is never guessed:
an invoice with a unit that has no code is stopped, not sent as a piece."""

import csv
from functools import cache
from pathlib import Path

import frappe
from frappe import _

from uae_compliance.uae_compliance.constants.pint_ae import UNIT_CODES
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError


@cache
def unit_catalogue() -> dict[str, str]:
	# PINT-AE 1.0.5 UNECERec20, including the Rec 21 extensions.
	# https://docs.peppol.eu/poac/ae/v1.0.5/pint-ae/trn-invoice/codelist/UNECERec20/
	with (Path(__file__).parents[1] / "constants" / "unece_units.csv").open(encoding="utf-8") as file:
		return {row["code"]: row["unit"] for row in csv.DictReader(file)}


@frappe.whitelist()
def get_unit_options():
	"""Send the local catalogue once for Desk to search by code or name."""
	units = unit_catalogue()
	# Frappe limits suggestions. Show defaults and short codes before compound units.
	codes = sorted(units, key=lambda code: (code not in UNIT_CODES.values(), len(code), len(units[code])))
	return [{"value": code, "description": units[code]} for code in codes]


def get_unit_code(uom: str | None) -> str | None:
	code = uom and frappe.get_cached_value("UOM", uom, "uae_uncefact_code")
	# Earlier installs seeded BX on Box. Use the PINT packaging code without changing the master.
	if uom == "Box" and code == "BX":
		return UNIT_CODES["Box"]
	return code or None


def validate_unit_codes(doc) -> None:
	"""Stop an invoice with a unit of measure that has no UN/ECE code."""
	missing = sorted({row.uom for row in doc.items if not get_unit_code(row.uom)})
	if missing:
		frappe.throw(
			_("Set the UN/ECE Code on the unit of measure: {0}.").format(
				", ".join([frappe.bold(uom) for uom in missing])
			),
			exc=EInvoiceError,
			title=_("Unit Code Missing"),
		)
