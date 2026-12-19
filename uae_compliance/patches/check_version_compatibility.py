import erpnext
import frappe
from frappe import _
from semantic_version import SimpleSpec, Version


def execute() -> None:
	for app, version, minimum in (
		("Frappe", frappe.__version__, "15.116.0"),
		("ERPNext", erpnext.__version__, "15.129.1"),
	):
		if Version(version) not in SimpleSpec(f">={minimum},<16.0.0"):
			frappe.throw(
				_(
					"UAE Compliance version 15 requires {0} {1} or later in the 15.x series. Found {2}."
				).format(app, minimum, version),
				title=_("Version Incompatible"),
			)
