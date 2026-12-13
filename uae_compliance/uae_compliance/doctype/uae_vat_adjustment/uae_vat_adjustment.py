import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, add_months, flt, getdate

from uae_compliance.uae_compliance.constants import (
	ADJUSTMENT_ANNUAL_APPORTIONMENT,
	ADJUSTMENT_BAD_DEBT_RELIEF,
	ADJUSTMENT_BAD_DEBT_REPAYMENT,
	BAD_DEBT_MONTHS,
)
from uae_compliance.uae_compliance.constants.vat_return import EMIRATE_BOX_CODES
from uae_compliance.uae_compliance.utils.print_data import get_output_vat_amount
from uae_compliance.uae_compliance.utils.vat_return.apportionment import get_annual_apportionment
from uae_compliance.uae_compliance.utils.vat_return.group import get_return_owner, is_intra_group


class UAEVATAdjustment(Document):
	def validate(self):
		self.clear_fields_of_other_types()

		if self.adjustment_type == ADJUSTMENT_BAD_DEBT_RELIEF:
			self.validate_bad_debt_relief()
		elif self.adjustment_type == ADJUSTMENT_BAD_DEBT_REPAYMENT:
			self.validate_bad_debt_repayment()
		elif self.adjustment_type == ADJUSTMENT_ANNUAL_APPORTIONMENT:
			self.validate_annual_apportionment()

	def clear_fields_of_other_types(self):
		"""Hiding a field in the form does not clear it, so switching a draft from one type to another
		would leave the invoice of the old type behind."""
		if self.adjustment_type != ADJUSTMENT_BAD_DEBT_RELIEF:
			self.sales_invoice = None
		if self.adjustment_type != ADJUSTMENT_BAD_DEBT_REPAYMENT:
			self.purchase_invoice = None

	def before_submit(self):
		if not flt(self.vat_amount) and not flt(self.amount):
			frappe.throw(_("Enter the VAT adjustment before submitting."))

		self.validate_period_is_open()

		if self.adjustment_type == ADJUSTMENT_ANNUAL_APPORTIONMENT:
			self.validate_annual_apportionment()

		if self.adjustment_type == ADJUSTMENT_BAD_DEBT_RELIEF:
			self.validate_within_invoice_vat()

	def validate_period_is_open(self):
		"""An adjustment is reported in the return of its period, which cannot change once Filed."""
		filed = frappe.db.get_value(
			"UAE VAT Return",
			{
				# A member of a tax group is reported in its representative's return.
				"company": get_return_owner(self.company),
				"status": "Filed",
				"from_date": ["<=", self.posting_date],
				"to_date": [">=", self.posting_date],
			},
			"name",
		)
		if filed:
			frappe.throw(
				_(
					"The return {0} for this period is already Filed. Date the adjustment in an open period."
				).format(filed),
				title=_("Period Already Filed"),
			)

	def validate_tax_year_length(self):
		"""The annual calculation covers one whole tax year of twelve months, so a shorter range
		cannot silently produce a partial-year figure. (A short first tax year is entered by hand.)"""
		last_day = add_days(add_months(getdate(self.period_from), 12), -1)
		if getdate(self.period_to) != last_day:
			frappe.throw(
				_("A tax year runs for twelve months: from {0} it ends on {1}.").format(
					frappe.format(self.period_from, {"fieldtype": "Date"}),
					frappe.format(last_day, {"fieldtype": "Date"}),
				),
				title=_("Not a Whole Tax Year"),
			)

	def validate_annual_apportionment(self):
		"""One annual apportionment per company and tax year, or the same difference is reported
		twice."""
		if not (self.period_from and self.period_to):
			return

		# Two adjustments saved at the same moment could each find none and both be kept, so the
		# company row is locked: the second waits for the first to commit and then sees it.
		frappe.db.get_value("Company", self.company, "name", for_update=True)

		overlapping = frappe.db.get_value(
			"UAE VAT Adjustment",
			{
				"company": self.company,
				"adjustment_type": ADJUSTMENT_ANNUAL_APPORTIONMENT,
				"docstatus": ["!=", 2],
				"name": ["!=", self.name],
				"period_from": ["<=", self.period_to],
				"period_to": [">=", self.period_from],
			},
			"name",
		)
		if overlapping:
			frappe.throw(
				_("{0} already adjusts the apportionment of an overlapping tax year.").format(overlapping),
				title=_("Duplicate Annual Apportionment"),
			)

	def validate_bad_debt_relief(self):
		"""Decree-Law Art 64: a supplier may reduce its output tax when the supply was made and the tax
		charged and paid, the consideration is written off, more than six months have passed since the
		supply, and the recipient has been told. The VAT adjustment is a negative figure."""
		if not self.sales_invoice:
			return

		invoice = frappe.db.get_value(
			"Sales Invoice",
			self.sales_invoice,
			[
				"company",
				"docstatus",
				"is_return",
				"posting_date",
				"uae_supply_date",
				"uae_emirate",
				"customer",
			],
			as_dict=True,
		)
		if invoice.company != self.company or invoice.docstatus != 1 or invoice.is_return:
			frappe.throw(
				_("{0} must be a submitted sales invoice (not a return) of {1}.").format(
					self.sales_invoice, self.company
				)
			)

		supply_date = getdate(invoice.uae_supply_date or invoice.posting_date)
		if getdate(self.posting_date) <= add_months(supply_date, BAD_DEBT_MONTHS):
			frappe.throw(
				_(
					"Bad debt relief needs more than {0} months to have passed since the supply on {1}."
				).format(BAD_DEBT_MONTHS, frappe.format(supply_date, {"fieldtype": "Date"})),
				title=_("Too Early for Bad Debt Relief"),
			)

		if not self.emirate:
			self.emirate = invoice.uae_emirate
		elif invoice.uae_emirate and self.emirate != invoice.uae_emirate:
			frappe.throw(
				_("The relief is reported in {0}, the emirate of {1}, not {2}.").format(
					invoice.uae_emirate, self.sales_invoice, self.emirate
				),
				title=_("Wrong Emirate"),
			)

		if self.emirate not in EMIRATE_BOX_CODES:
			frappe.throw(
				_(
					"The relief is reported per emirate, and neither this adjustment nor {0} has a VAT Emirate. Select one."
				).format(self.sales_invoice),
				title=_("VAT Emirate Missing"),
			)

		if not self.customer_notified or not self.notification_date:
			frappe.throw(
				_("The customer must be notified of the write-off. Tick it and enter the notification date."),
				title=_("Customer Not Notified"),
			)

		for label, date in (
			(_("Written Off On"), self.write_off_date),
			(_("Notification Date"), self.notification_date),
		):
			if not date or getdate(date) > getdate(self.posting_date):
				frappe.throw(
					_("{0} is required and cannot be after the adjustment date.").format(label),
					title=_("Conditions Not Met"),
				)

		self.validate_negative_vat()
		self.validate_not_intra_group("Customer", invoice.customer, self.sales_invoice)
		self.validate_within_invoice_vat()

	def validate_bad_debt_repayment(self):
		"""The recipient must reduce its input tax if it has not paid more than six months after the
		supplier's notice."""
		if not self.purchase_invoice:
			return

		invoice = frappe.db.get_value(
			"Purchase Invoice",
			self.purchase_invoice,
			["company", "docstatus", "is_return", "supplier"],
			as_dict=True,
		)
		if invoice.company != self.company or invoice.docstatus != 1 or invoice.is_return:
			frappe.throw(
				_("{0} must be a submitted purchase invoice (not a return) of {1}.").format(
					self.purchase_invoice, self.company
				)
			)

		if not self.notification_date or getdate(self.notification_date) > getdate(self.posting_date):
			frappe.throw(
				_("The supplier's notification date is required and cannot be after the adjustment date."),
				title=_("Conditions Not Met"),
			)

		if getdate(self.posting_date) <= add_months(getdate(self.notification_date), BAD_DEBT_MONTHS):
			frappe.throw(
				_("More than {0} months must have passed since the supplier's notice on {1}.").format(
					BAD_DEBT_MONTHS, frappe.format(self.notification_date, {"fieldtype": "Date"})
				),
				title=_("Too Early"),
			)

		self.validate_negative_vat()
		self.validate_not_intra_group("Supplier", invoice.supplier, self.purchase_invoice)

	def validate_not_intra_group(self, party_doctype: str, party: str, invoice: str):
		"""Supplies between the members of a tax group are disregarded for VAT, so there is no VAT
		on them to relieve."""
		if is_intra_group(self.company, party_doctype, party):
			frappe.throw(
				_(
					"{0} is a supply between members of the same tax group, which is disregarded for VAT."
				).format(invoice),
				title=_("Intra-Group Supply"),
			)

	def validate_negative_vat(self):
		if flt(self.vat_amount) >= 0:
			frappe.throw(
				_("The VAT adjustment for {0} must be a negative figure.").format(_(self.adjustment_type)),
				title=_("Invalid Adjustment"),
			)

	def validate_within_invoice_vat(self):
		"""The relief cannot exceed the VAT charged on the invoice, counting earlier reliefs.

		Two claims for one invoice could be submitted at the same moment and each pass the limit
		alone, so the invoice row is locked first: the second submission waits for the first to
		commit and then sees its relief."""
		frappe.db.get_value("Sales Invoice", self.sales_invoice, "name", for_update=True)
		invoice = frappe.get_doc("Sales Invoice", self.sales_invoice)
		charged = get_output_vat_amount(invoice, base=True) or 0

		relieved = frappe.db.get_all(
			"UAE VAT Adjustment",
			filters={
				"sales_invoice": self.sales_invoice,
				"adjustment_type": ADJUSTMENT_BAD_DEBT_RELIEF,
				"docstatus": 1,
				"name": ["!=", self.name],
			},
			fields=[{"SUM": "vat_amount", "as": "total"}],
		)
		already = abs(flt(relieved[0].total)) if relieved else 0

		if abs(flt(self.vat_amount)) + already > flt(charged, 2):
			frappe.throw(
				_("The relief of {0} plus {1} already relieved exceeds the {2} of VAT on {3}.").format(
					abs(flt(self.vat_amount)), already, flt(charged, 2), self.sales_invoice
				),
				title=_("Relief Exceeds VAT Charged"),
			)

	@frappe.whitelist()
	def calculate_apportionment(self):
		"""Fill the annual apportionment from the Filed returns of the tax year."""
		if self.adjustment_type != ADJUSTMENT_ANNUAL_APPORTIONMENT:
			frappe.throw(_("Only an Annual Apportionment can be calculated."))

		if not (self.company and self.period_from and self.period_to):
			frappe.throw(_("Company, Tax Year Start and Tax Year End are required."))

		self.validate_tax_year_length()
		self.validate_annual_apportionment()

		frappe.has_permission("Company", "read", doc=self.company, throw=True)
		result = get_annual_apportionment(self.company, self.period_from, self.period_to)
		self.vat_amount = result["adjustment"]
		self.remarks = _(
			"Annual ratio {0}%. Residual input VAT {1}, recoverable {2}, claimed {3} across {4} filed returns."
		).format(
			result["annual_ratio"],
			result["residual_input_vat"],
			result["annual_recoverable"],
			result["claimed"],
			result["returns"],
		)
