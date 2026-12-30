import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime, getdate, now_datetime, nowdate

from uae_compliance.uae_compliance.constants.einvoice import (
	DIRECTION_OUTBOUND,
	STATUS_FAILED,
	STATUS_GENERATED,
	STATUS_INVALID,
)


class UAEEInvoiceLog(Document):
	"""The record of one e-invoice: the XML sent, the provider's answers and where it stands. E-invoices
	have to be kept for five years, so a log cannot be deleted before its retention date."""

	def onload(self):
		from uae_compliance.uae_compliance.einvoice.pipeline import can_recheck_timeout, timeout_window

		timeout = can_recheck_timeout(self)
		self.set_onload("can_recheck_timeout", timeout)
		if timeout:
			cutoff, _due = timeout_window(now_datetime())
			self.set_onload(
				"manual_timeout_check",
				not self.last_attempt_on or get_datetime(self.last_attempt_on) <= cutoff,
			)
		self.set_onload(
			"can_retry",
			self.direction == DIRECTION_OUTBOUND
			and self.status in (STATUS_INVALID, STATUS_FAILED, STATUS_GENERATED)
			and self.reference_doctype == "Sales Invoice"
			and bool(self.reference_name)
			and frappe.db.get_value("Sales Invoice", self.reference_name, "docstatus") == 1,
		)

	def on_trash(self):
		if self.retain_until and getdate(self.retain_until) >= getdate(nowdate()):
			frappe.throw(
				_("E-invoices must be kept until {0}.").format(
					frappe.format(self.retain_until, {"fieldtype": "Date"})
				),
				title=_("Retention Period"),
			)

	@frappe.whitelist()
	def retry(self):
		"""Rebuild and send the document again after a failure or after fixing its data. A rejected document
		is not sent again: its number is not reused."""
		from uae_compliance.uae_compliance.einvoice.pipeline import retry_log

		frappe.has_permission(self.doctype, "write", doc=self, throw=True)
		retry_log(self.name)

	@frappe.whitelist()
	def check_status(self):
		from uae_compliance.uae_compliance.einvoice.pipeline import poll_log

		frappe.has_permission(self.doctype, "write", doc=self, throw=True)
		errors = []
		poll_log(self.name, errors=errors)
		if errors:
			frappe.msgprint(
				_("The invoice status has not changed. {0}").format(errors[0]),
				title=_("Status Check Failed"),
				indicator="red",
			)
