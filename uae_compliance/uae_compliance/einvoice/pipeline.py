"""Sending Sales Invoices as e-invoices.

On submission an in-scope invoice gets a UAE E-Invoice Log, its PINT AE XML is built and checked, and
it is queued automatically or held until the user chooses Send E-Invoice. The scheduler retries
transient failures with backoff and polls until the invoice is Cleared (reported to the FTA) or Rejected."""

import json
from functools import partial

import frappe
from frappe import _
from frappe.utils import add_to_date, add_years, cint, flt, get_datetime, getdate, now_datetime

from uae_compliance.exceptions import ServiceProviderError
from uae_compliance.uae_compliance.constants.einvoice import (
	BACKOFF_MINUTES,
	DEFAULT_RETRY_LIMIT,
	DIRECTION_OUTBOUND,
	POLL_STATUSES,
	REAL_ESTATE_RETENTION_YEARS,
	RETENTION_YEARS,
	SENT_STATUSES,
	STATUS_CLEARED,
	STATUS_FAILED,
	STATUS_GENERATED,
	STATUS_INVALID,
	STATUS_PENDING_SUBMISSION,
	STATUS_REJECTED,
	SUBMIT_PENDING_STATUSES,
)
from uae_compliance.uae_compliance.einvoice.asp_client import OutgoingDocument, StatusResult, SubmitResult
from uae_compliance.uae_compliance.einvoice.charge_checks import validate_no_extra_charges
from uae_compliance.uae_compliance.einvoice.company_checks import validate_company_registration
from uae_compliance.uae_compliance.einvoice.exceptions import (
	EInvoiceError,
	EInvoiceNotSupportedError,
	ProviderEnvironmentError,
	ProviderRejectedError,
	provider_error_message,
)
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document, build_xml
from uae_compliance.uae_compliance.einvoice.registry import get_client, get_company_setting
from uae_compliance.uae_compliance.einvoice.scope import get_setting_if_required, set_applicability
from uae_compliance.uae_compliance.einvoice.unit_codes import validate_unit_codes
from uae_compliance.uae_compliance.einvoice.validators import validate_xml

DOCTYPE = "Sales Invoice"
LOG = "UAE E-Invoice Log"
C3_TIMEOUT = "Timed out waiting for MLS from C3"


# ---------------------------------------------------------------- document hooks


def validate_before_submit(doc, method=None):
	"""Stop an invoice that cannot be sent from being issued, so its problems are fixed while it is
	still a draft. An invoice that uses something the builder does not support yet is let through and
	logged as Invalid on submission instead, to be sent by other means."""
	set_applicability(doc)
	setting = get_setting_if_required(doc)
	if not setting:
		return

	validate_company_registration(doc.company)
	validate_unit_codes(doc)
	validate_no_extra_charges(doc)

	try:
		xml, _summary = build_xml(doc)
	except EInvoiceNotSupportedError:
		return

	errors = validate_xml(xml, customer=doc.customer, provider=setting.provider)
	if errors:
		frappe.throw("<br>".join(errors), exc=EInvoiceError, title=_("Invalid E-Invoice"))


def queue_einvoice(doc, method=None):
	"""Record the issued document and queue it unless it awaits manual submission."""
	row = get_setting_if_required(doc)
	if not row:
		return

	log = create_log(doc, row)
	doc.uae_einvoice_status = log.status
	doc.uae_einvoice_log = log.name
	if log.status == STATUS_GENERATED:
		_enqueue_submission(log.name)
	elif log.status == STATUS_INVALID:
		frappe.msgprint(
			_("This invoice could not be turned into an e-invoice: {0}. See {1}.").format(
				log.errors, frappe.utils.get_link_to_form(LOG, log.name)
			),
			indicator="orange",
			alert=True,
		)


def _enqueue_submission(name: str) -> None:
	frappe.enqueue(
		"uae_compliance.uae_compliance.einvoice.pipeline.submit_log",
		log=name,
		queue="short",
		enqueue_after_commit=True,
	)


@frappe.whitelist(methods=["POST"])
def send_einvoice(invoice: str) -> None:
	"""Release the document prepared at Submit, without rebuilding it from changed master data."""
	doc = frappe.get_doc(DOCTYPE, invoice, for_update=True)
	if doc.docstatus != 1 or not doc.uae_einvoice_log:
		frappe.throw(_("Only a submitted invoice awaiting manual submission can be sent."))

	# In v15 the update-after-submit transition checks Submit permission on the locked invoice.
	doc.check_docstatus_transition(doc.docstatus)

	# A repeat click must not wait for the worker's log lock while holding the invoice it needs.
	if doc.uae_einvoice_status != STATUS_PENDING_SUBMISSION:
		frappe.throw(_("This e-invoice is not awaiting manual submission. Refresh the invoice."))

	log = frappe.get_doc(LOG, doc.uae_einvoice_log, for_update=True)
	if (
		log.direction != DIRECTION_OUTBOUND
		or log.reference_doctype != DOCTYPE
		or log.reference_name != doc.name
		or log.status != STATUS_PENDING_SUBMISSION
	):
		frappe.throw(_("This e-invoice is not awaiting manual submission. Refresh the invoice."))

	_set_status(log, STATUS_GENERATED)
	log.db_set(
		{
			"status": log.status,
			"processing_details": log.processing_details,
			"action_required": log.action_required,
			"next_attempt_on": now_datetime(),
		}
	)
	_mirror_status(log)
	_enqueue_submission(log.name)


def guard_cancellation(doc, method=None):
	"""A sent e-invoice cannot be cancelled: a credit note corrects it. One that was never sent is
	closed, so that no queued job, scheduler run or retry sends it afterwards."""
	name = frappe.db.get_value(LOG, {"reference_doctype": DOCTYPE, "reference_name": doc.name})
	if not name:
		return

	# The lock is the one sending takes, so a send in progress finishes before this decides.
	log = frappe.get_doc(LOG, name, for_update=True)
	if log.status in SENT_STATUSES:
		frappe.throw(
			_("This invoice has been sent as an e-invoice ({0}). Issue a credit note instead.").format(
				_(log.status)
			),
			title=_("E-Invoice Already Sent"),
		)

	if log.last_attempt_on and frappe.db.get_single_value(
		"UAE Compliance Settings", "block_cancellation_after_attempt"
	):
		frappe.throw(
			_(
				"Sending this invoice as an e-invoice was attempted ({0}), and UAE Compliance Settings block"
				" the cancellation of such an invoice. Issue a credit note instead."
			).format(_(log.status)),
			title=_("E-Invoice Was Attempted"),
		)

	if log.last_attempt_on and log.status in (STATUS_GENERATED, STATUS_FAILED):
		frappe.throw(
			_(
				"Sending this invoice was attempted and its outcome is not known: the provider may hold it. "
				"Retry it until it is settled, then issue a credit note if needed."
			),
			title=_("E-Invoice Status Unknown"),
		)

	# The invoice is still submitted in the database during before_cancel.
	# Keep a rejection or validation error intact and close only the outstanding task.
	if log.status == STATUS_REJECTED or (log.status == STATUS_INVALID and log.errors):
		if log.action_required == "Yes":
			log.db_set({"processing_details": None, "action_required": "No"})
		return

	_close_unsent(log, _("The invoice was cancelled."), _("Cancelled before it was sent"))
	doc.uae_einvoice_status = log.status


def _close_unsent(log, error: str, detail: str):
	log.errors = error
	log.status = STATUS_INVALID
	log.status_detail = detail
	log.processing_details = None
	if log.action_required:
		log.action_required = "No"
	log.next_attempt_on = None
	log.flags.ignore_permissions = True
	log.save()
	_mirror_status(log)


# ---------------------------------------------------------------- the log


def get_log(doc_name: str):
	name = frappe.db.get_value(LOG, {"reference_doctype": DOCTYPE, "reference_name": doc_name})
	return frappe.get_doc(LOG, name) if name else None


def get_retention_years(invoice: str) -> int:
	"""Seven years when the invoice has a real estate item, else five."""
	row = frappe.qb.DocType("Sales Invoice Item")
	item = frappe.qb.DocType("Item")
	found = (
		frappe.qb.from_(row)
		.join(item)
		.on(item.name == row.item_code)
		.select(row.name)
		.where((row.parent == invoice) & (item.uae_is_real_estate == 1))
		.limit(1)
		.run()
	)
	return REAL_ESTATE_RETENTION_YEARS if found else RETENTION_YEARS


def extend_retention_for_item(item: str) -> None:
	"""A real estate item was ticked: the logs of invoices that sold it are kept seven years from the
	invoice date and from clearance. Retention is only ever extended, never shortened."""
	invoices = frappe.get_all("Sales Invoice Item", filters={"item_code": item}, pluck="parent")
	if not invoices:
		return

	for name in frappe.get_all(
		LOG,
		filters={
			"direction": DIRECTION_OUTBOUND,
			"reference_doctype": DOCTYPE,
			"reference_name": ("in", invoices),
		},
		pluck="name",
	):
		log = frappe.get_doc(LOG, name)
		dates = [add_years(getdate(frappe.db.get_value(DOCTYPE, log.reference_name, "posting_date")), 7)]
		if log.cleared_on:
			dates.append(add_years(getdate(log.cleared_on), 7))

		log.retention_years = REAL_ESTATE_RETENTION_YEARS
		log.retain_until = max([getdate(log.retain_until), *dates]) if log.retain_until else max(dates)
		log.flags.ignore_permissions = True
		log.save()


def create_log(doc, row):
	"""Prepare the log with the company's submission mode at the time of issue."""
	log = get_log(doc.name)
	if not log:
		years = get_retention_years(doc.name)
		log = frappe.get_doc(
			{
				"doctype": LOG,
				"company": doc.company,
				"direction": DIRECTION_OUTBOUND,
				"reference_doctype": DOCTYPE,
				"reference_name": doc.name,
				"document_number": doc.name,
				"provider": row.provider,
				"environment": row.environment,
				"retention_years": years,
				"retain_until": add_years(getdate(doc.posting_date), years),
			}
		)
		log.flags.ignore_permissions = True
		log.insert()

	manual = frappe.db.get_value("Company", doc.company, "uae_compliance_manual_einvoice_submission")
	prepare(log, doc, manual=manual)
	return log


def prepare(log, doc=None, *, manual=False):
	"""Build and check the XML. Only a successful automatic send or retry is due immediately."""
	doc = doc or frappe.get_doc(DOCTYPE, log.reference_name)
	before = doc.get("uae_einvoice_uuid")

	try:
		# Cancelling a payment can remove an advance from a submitted invoice.
		# A retry must keep the advance recorded when this document was issued.
		prepaid = json.loads(log.payload)["totals"].get("prepaid") if log.payload else None
		xml, _summary, model = build_document(doc, prepaid=prepaid)
		errors = validate_xml(xml, customer=doc.customer, provider=log.provider)
	except EInvoiceError as e:
		xml, model, errors = b"", {}, [str(e)]

	if doc.get("uae_einvoice_uuid") != before:
		frappe.db.set_value(
			DOCTYPE, doc.name, "uae_einvoice_uuid", doc.uae_einvoice_uuid, update_modified=False
		)

	log.uuid = doc.get("uae_einvoice_uuid")
	log.xml = xml.decode() if xml else ""
	log.payload = frappe.as_json(model) if model else ""
	totals = model.get("totals") or {}
	log.total_amount = flt(flt(totals.get("tax_inclusive")) + flt(totals.get("rounding")), 2)
	log.taxable_amount = flt(totals.get("tax_exclusive"))
	log.tax_amount = flt(totals.get("tax_total"))
	log.errors = "\n".join(errors)
	# A new send gets a new key only when the last one definitely did not reach the provider. After a
	# timeout it might have, so the same key is kept and the provider can recognise the repeat.
	uncertain = bool(log.last_attempt_on) and log.status in (STATUS_GENERATED, STATUS_FAILED)
	if not log.idempotency_key or not uncertain:
		log.idempotency_key = f"{log.name}-{frappe.generate_hash(length=8)}"

	log.attempts = 0
	# A due date from the start, so the scheduler sends it if the queued job is lost.
	status = STATUS_PENDING_SUBMISSION if manual else STATUS_GENERATED
	_set_status(log, STATUS_INVALID if errors else status, "")
	log.next_attempt_on = now_datetime() if log.status == STATUS_GENERATED else None
	log.flags.ignore_permissions = True
	log.save()
	_mirror_status(log)


def _set_status(
	log, status: str, detail: str | None = None, *, processing_details=None, action_required=None
):
	"""Record a live processing event. A provider may report a wait and a separate failure together."""
	log.status = status
	if detail is not None:
		log.status_detail = detail
	if log.direction != DIRECTION_OUTBOUND:
		return

	if not processing_details:
		if status == STATUS_GENERATED:
			processing_details = "Automatic Retry Scheduled" if log.attempts else "Processing"
		elif status == STATUS_PENDING_SUBMISSION:
			processing_details = "Pending Manual Submission"
		elif status == STATUS_INVALID:
			processing_details = "Correction Required"
		elif status in (STATUS_REJECTED, STATUS_FAILED):
			processing_details = (
				"Buyer Provider Confirmation Timed Out" if _is_c3_timeout(log) else "Review Required"
			)

	if action_required is None:
		action_required = status in (
			STATUS_PENDING_SUBMISSION,
			STATUS_INVALID,
			STATUS_REJECTED,
			STATUS_FAILED,
		)
	log.processing_details = processing_details
	log.action_required = "Yes" if action_required else "No"


def _mirror_status(log):
	"""Show the status on the invoice."""
	if log.reference_doctype == DOCTYPE:
		frappe.db.set_value(
			DOCTYPE,
			log.reference_name,
			{"uae_einvoice_status": log.status, "uae_einvoice_log": log.name},
			update_modified=False,
		)


# ---------------------------------------------------------------- sending and polling


def _retry_limit() -> int:
	return cint(frappe.db.get_single_value("UAE Compliance Settings", "retry_limit")) or DEFAULT_RETRY_LIMIT


def submit_log(log: str) -> None:
	"""Send a Generated document to the provider. Transient failures are retried later with backoff,
	and a refusal by the provider is final."""
	# Read the latest status under lock even if the scheduler selected this log before a worker sent it.
	log = frappe.get_doc(LOG, log, for_update=True)
	if log.status not in SUBMIT_PENDING_STATUSES:
		return

	if frappe.db.get_value(log.reference_doctype, log.reference_name, "docstatus") != 1:
		_close_unsent(log, _("The invoice is not submitted."), _("The invoice is not submitted"))
		return

	log.attempts = cint(log.attempts) + 1
	previous_attempt = log.last_attempt_on

	try:
		client = _client_for(log)
		# Only a call that can reach the provider makes the outcome uncertain; a settings problem
		# found before it leaves the invoice as unsent as it was.
		# Manual Retry resets attempts, but a previous send can still be awaiting its answer.
		log.last_attempt_on = now_datetime()
		result = client.submit(
			OutgoingDocument(
				number=log.document_number,
				uuid=log.uuid,
				xml=log.xml.encode(),
				model=json.loads(log.payload) if log.payload else {},
				metadata={"company": log.company, "retrying": bool(previous_attempt)},
			),
			log.idempotency_key,
		)
	except ProviderRejectedError as e:
		log.next_attempt_on = None
		log.errors = str(e)
		_set_status(log, STATUS_REJECTED, _("Rejected by the provider"))
	except Exception as e:
		if isinstance(e, ProviderEnvironmentError):
			# No write was attempted. An earlier timeout may still be unresolved.
			log.last_attempt_on = previous_attempt
		_handle_transient_failure(log, e)
	else:
		log.provider_reference = result.provider_reference
		log.response = result.raw_response
		log.errors = ""
		log.next_attempt_on = None
		_apply_result(log, result)

	log.flags.ignore_permissions = True
	log.save()
	_mirror_status(log)


def _client_for(log):
	"""The client for a log, refusing to use settings that are not the ones it was created under: the
	reference of a document is only meaningful to the provider and environment that issued it."""
	row = get_company_setting(log.company)
	if row and (row.provider != log.provider or row.environment != log.environment):
		raise ProviderEnvironmentError(
			_("The provider settings of {0} changed since {1} was created ({2}, {3}).").format(
				log.company, log.name, log.provider, log.environment
			)
		)

	return get_client(log.company)


def _apply_result(log, result: SubmitResult | StatusResult) -> None:
	"""Set a status from the provider, recording the clearance date and retention when it is Cleared."""
	_set_status(
		log,
		result.status,
		result.detail,
		processing_details=result.processing_details,
		action_required=result.action_required,
	)
	if result.status == STATUS_CLEARED:
		log.cleared_on = log.cleared_on or now_datetime()
		log.retain_until = max(
			getdate(log.retain_until or log.cleared_on),
			add_years(getdate(log.cleared_on), log.retention_years or RETENTION_YEARS),
		)


def _handle_transient_failure(log, error: Exception) -> None:
	if not isinstance(error, ServiceProviderError):
		frappe.log_error(title=f"E-invoice submission failed: {log.name}")

	log.errors = str(error)
	if cint(log.attempts) >= _retry_limit():
		_set_status(log, STATUS_FAILED, _("Gave up after {0} attempts").format(log.attempts))
		log.next_attempt_on = None
		return

	delay = BACKOFF_MINUTES * 2 ** (cint(log.attempts) - 1)
	log.next_attempt_on = add_to_date(now_datetime(), minutes=delay)
	_set_status(log, STATUS_GENERATED, _("Will retry in {0} minutes").format(delay))


def _microvista_status(response):
	"""The optional status code and invoice ID are only available in the saved provider response."""
	data = json.loads(response or "{}").get("data")
	return data if isinstance(data, dict) else {}


def _is_c3_timeout(log) -> bool:
	"""Only a missing C3 acknowledgement, without any other rejection reason."""
	if (
		log.status != STATUS_REJECTED
		or log.provider != "Microvista"
		or log.direction != DIRECTION_OUTBOUND
		or log.reference_doctype != DOCTYPE
		or not log.reference_name
		or not log.provider_reference
		# Older responses repeated the same message five times.
		or set((log.status_detail or "").split("; ")) != {C3_TIMEOUT}
	):
		return False

	return _microvista_status(log.response).get("invoicestatuscode") in (None, 4, "4")


def can_recheck_timeout(log) -> bool:
	if not _is_c3_timeout(log):
		return False
	row = get_company_setting(log.company)
	return bool(
		row
		and row.provider == log.provider
		and row.environment == log.environment
		and frappe.db.get_value(DOCTYPE, log.reference_name, "docstatus") == 1
	)


def timeout_window(now):
	"""The last send starts the window. A status check only moves modified."""
	return add_to_date(now, hours=-72), add_to_date(now, hours=-1)


def poll_log(log: str, *, errors: list[str] | None = None, scheduled: bool = False) -> bool | None:
	"""Ask the provider where a sent document stands, without sending it again."""
	name = log
	log = frappe.get_doc(LOG, name, for_update=True)
	if not log.provider_reference:
		return
	if log.status not in POLL_STATUSES:
		if not can_recheck_timeout(log):
			return
		if scheduled:
			cutoff, due = timeout_window(now_datetime())
			if not log.last_attempt_on or log.last_attempt_on <= cutoff or log.modified > due:
				return

	try:
		result = _client_for(log).get_status(log.provider_reference)
		if log.status == STATUS_REJECTED:
			reference = _microvista_status(result.raw_response).get("invoiceid")
			if reference and reference != log.provider_reference:
				raise ServiceProviderError(_("Microvista returned the status of a different invoice."))
	except Exception as error:
		# A failed check is not a failed invoice. Keep Microvista's original send time for C3.
		frappe.log_error(title=f"E-invoice status check failed: {log.name}")
		field = "modified" if log.provider == "Microvista" else "last_attempt_on"
		frappe.db.set_value(LOG, name, field, now_datetime())
		if errors is not None and not errors:
			# One explanation per manual action, even when a batch checks many invoices.
			errors.append(provider_error_message(error))
		return False

	log.response = result.raw_response or log.response
	_apply_result(log, result)

	log.flags.ignore_permissions = True
	log.save()
	_mirror_status(log)
	return True


def retry_log(log: str) -> None:
	"""Rebuild the XML from the invoice as it is now and send it again. Not for a rejected document: its
	number is not reused."""
	doc_log = frappe.get_doc(LOG, log, for_update=True)
	if doc_log.status == STATUS_PENDING_SUBMISSION:
		frappe.throw(_("Use Send E-Invoice on the Sales Invoice to send this e-invoice."))

	if doc_log.status in SENT_STATUSES:
		frappe.throw(_("This e-invoice has already been sent."))

	if doc_log.status == STATUS_REJECTED:
		# The provider keeps a rejected document and blocks its number, so the number is never sent again.
		frappe.throw(
			_(
				"The provider rejected this e-invoice, and its number cannot be sent again. Cancel the invoice and amend it, which gives it a new number, or issue a credit note if it cannot be cancelled."
			),
			title=_("E-Invoice Rejected"),
		)

	if frappe.db.get_value(doc_log.reference_doctype, doc_log.reference_name, "docstatus") != 1:
		frappe.throw(_("The invoice is not submitted, so it cannot be sent."))

	prepare(doc_log)
	doc_log.reload()
	if doc_log.status == STATUS_GENERATED:
		submit_log(doc_log.name)
	else:
		frappe.throw(doc_log.errors, exc=EInvoiceError, title=_("Invalid E-Invoice"))


# ---------------------------------------------------------------- scheduler


def process_pending() -> None:
	"""Scheduler job: send what is waiting and is due, then check what has been sent."""
	now = get_datetime(now_datetime())
	due = frappe.get_all(
		LOG,
		filters={
			"direction": DIRECTION_OUTBOUND,
			"status": ["in", SUBMIT_PENDING_STATUSES],
			"next_attempt_on": ["<=", now],
		},
		pluck="name",
		order_by="next_attempt_on asc",
		limit=50,
	)
	for name in due:
		_run(submit_log, name)

	check = partial(poll_log, scheduled=True)
	for name in frappe.get_all(
		LOG,
		filters={"direction": DIRECTION_OUTBOUND, "status": ["in", POLL_STATUSES]},
		pluck="name",
		# Every check or failed check updates the log, so the one checked longest ago comes first.
		order_by="modified asc",
		limit=50,
	):
		_run(check, name)

	# Keep the usual queue moving even when many C3 acknowledgements are late.
	cutoff, due_before = timeout_window(now)
	for name in frappe.get_all(
		LOG,
		filters={
			"direction": DIRECTION_OUTBOUND,
			"provider": "Microvista",
			"status": STATUS_REJECTED,
			"status_detail": ("like", C3_TIMEOUT + "%"),
			"provider_reference": ("is", "set"),
			"last_attempt_on": (">", cutoff),
			"modified": ("<=", due_before),
		},
		pluck="name",
		order_by="modified asc",
		limit=50,
	):
		_run(check, name)

	settings = frappe.get_cached_doc("UAE Compliance Settings")
	for row in settings.companies:
		if row.enabled:
			_run(_receive_pending, row.company)


def _receive_pending(company: str):
	from uae_compliance.uae_compliance.doctype.uae_compliance_settings.uae_compliance_settings import (
		enqueue_action,
	)
	from uae_compliance.uae_compliance.einvoice.inbound import receive_one_at_a_time

	row = get_company_setting(company)
	if row and row.provider == "Microvista":
		# Fetching a large backlog can exceed the scheduler's five-minute timeout.
		return enqueue_action("fetch", row, scheduled=True)

	return receive_one_at_a_time(company)


def poll_company(company: str, provider: str, environment: str) -> tuple[int, int, str | None]:
	"""Check sent invoices for the selected account, without running the scheduler's submission step."""
	candidates = {"status": ("in", POLL_STATUSES)}
	if provider == "Microvista":
		candidates["status_detail"] = ("like", C3_TIMEOUT + "%")
	logs = frappe.get_list(
		LOG,
		filters={
			"company": company,
			"provider": provider,
			"environment": environment,
			"direction": DIRECTION_OUTBOUND,
			"provider_reference": ("is", "set"),
		},
		or_filters=candidates,
		pluck="name",
		limit=0,
	)
	checked = failed = 0
	errors = []
	check = partial(poll_log, errors=errors)
	for name in logs:
		result = _run(check, name)
		if result is True:
			checked += 1
		elif result is False:
			failed += 1

	return checked, failed, errors[0] if errors else None


def _run(function, name: str):
	"""One document's failure must not stop the others."""
	try:
		result = function(name)
		frappe.db.commit()  # nosemgrep
		return result
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"E-invoice job failed: {name}")
		return False
