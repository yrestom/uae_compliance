import json
import re
from functools import partial
from time import monotonic

import frappe
from frappe import _
from frappe.handler import check_write_permission
from frappe.model.document import Document
from frappe.utils import escape_html
from frappe.utils.background_jobs import get_queues_timeout, is_job_enqueued
from requests.exceptions import RequestException

from uae_compliance.uae_compliance.einvoice.exceptions import ProviderEnvironmentError, provider_error_message
from uae_compliance.uae_compliance.einvoice.registry import get_client, get_provider_class
from uae_compliance.uae_compliance.utils.rounding import warn_if_not_commercial_rounding


class UAEComplianceSettings(Document):
	def validate(self):
		self.validate_unique_vat_account_per_company()
		self.validate_account_ownership()
		self.validate_distinct_vat_accounts()
		self.validate_patterns()
		self.validate_einvoice_companies()

	def validate_unique_vat_account_per_company(self):
		seen = set()
		for row in self.vat_accounts:
			if row.company in seen:
				frappe.throw(
					_("Company {0} has more than one row in VAT Accounts. Only one is allowed.").format(
						frappe.bold(row.company)
					),
					title=_("Duplicate VAT Account"),
				)

			seen.add(row.company)

	def validate_account_ownership(self):
		"""Each account must belong to its row's company and be a ledger (non-group) account."""
		for row in self.vat_accounts:
			for fieldname in ("output_vat_account", "input_vat_account", "excise_tax_account"):
				account = row.get(fieldname)
				if not account:
					continue

				company, is_group = frappe.db.get_value("Account", account, ["company", "is_group"])
				if company != row.company or is_group:
					frappe.throw(
						_("Row #{0}: {1} must be a non-group account of company {2}.").format(
							row.idx, frappe.bold(account), frappe.bold(row.company)
						),
						title=_("Invalid VAT Account"),
					)

	def validate_distinct_vat_accounts(self):
		"""The VAT return and every VAT check tell the accounts apart, so one account for two of them
		would count each tax row as both."""
		for row in self.vat_accounts:
			accounts = [
				row.get(fieldname)
				for fieldname in ("output_vat_account", "input_vat_account", "excise_tax_account")
			]
			accounts = [account for account in accounts if account]
			if len(accounts) != len(set(accounts)):
				frappe.throw(
					_(
						"Row #{0}: the Output VAT, Input VAT and Excise Tax accounts must all be different."
					).format(row.idx),
					title=_("Same VAT Account"),
				)

	def validate_patterns(self):
		for fieldname, label in (("trn_pattern", "TRN Pattern"), ("tin_pattern", "TIN Pattern")):
			pattern = self.get(fieldname)
			if not pattern:
				continue

			try:
				re.compile(pattern)
			except re.error as e:
				frappe.throw(
					_("{0} is not a valid regular expression: {1}").format(_(label), str(e)),
					title=_("Invalid Pattern"),
				)

	def validate_einvoice_companies(self):
		seen = set()
		for row in self.companies:
			if row.company in seen:
				frappe.throw(
					_("Company {0} has more than one row in E-Invoice Companies.").format(
						frappe.bold(row.company)
					),
					title=_("Duplicate Company"),
				)

			seen.add(row.company)
			self.validate_einvoice_row(row)

		if any(row.enabled for row in self.companies):
			warn_if_not_commercial_rounding()

	def validate_einvoice_row(self, row):
		provider = get_provider_class(row.provider)

		if row.extra_config:
			try:
				extra = json.loads(row.extra_config)
			except ValueError as e:
				frappe.throw(
					_("Row #{0}: the extra configuration is not valid JSON: {1}").format(row.idx, str(e))
				)

			if not isinstance(extra, dict):
				frappe.throw(_("Row #{0}: the extra configuration must be a JSON object.").format(row.idx))

		if not row.enabled:
			return

		missing = [
			frappe.unscrub(field)
			for field in provider.required_settings
			if not (row.get(field) or (field == "client_secret" and self.has_secret(row)))
		]
		if missing:
			frappe.throw(
				_("Row #{0}: {1} needs {2}.").format(row.idx, row.provider, ", ".join(missing)),
				title=_("Missing Provider Settings"),
			)

	def has_secret(self, row) -> bool:
		from frappe.utils.password import get_decrypted_password

		if row.client_secret and row.client_secret != "*" * len(row.client_secret):
			return True

		return bool(get_decrypted_password(row.doctype, row.name, "client_secret", raise_exception=False))

	def on_update(self):
		frappe.clear_document_cache(self.doctype, self.name)


def _saved_company(setting: str, company: str, provider: str, environment: str):
	"""Check the selection against the saved form, including when a worker picks up the job."""
	settings = frappe.get_doc("UAE Compliance Settings")
	check_write_permission(settings.doctype, settings.name)
	settings.apply_fieldlevel_read_permissions()
	selection = (setting, company, provider, environment)
	for row in settings.get("companies") or []:
		if row.enabled and (row.name, row.company, row.provider, row.environment) == selection:
			return row

	frappe.throw(_("Reload UAE Compliance Settings and select a saved, enabled E-Invoice Companies row."))


@frappe.whitelist(methods=["POST"])
def test_connection(setting: str, company: str, provider: str, environment: str) -> str | dict:
	row = _saved_company(setting, company, provider, environment)
	client = get_client(row.company)
	if row.provider == "Mock":
		return _("Mock runs locally for {0}. No external connection was made.").format(row.company)

	try:
		verified = client.validate_credentials()
	except ProviderEnvironmentError as error:
		message = str(error)
	except (frappe.ValidationError, RequestException):
		message = _(
			"Could not connect to {0} ({1}) for {2}. Check the endpoint, credentials and company details."
		).format(row.provider, row.environment, escape_html(row.company))
	else:
		if verified:
			return _("Connected to {0} ({1}) for {2}.").format(row.provider, row.environment, row.company)

		if row.provider == "Omega One":
			message = _(
				"Connected to Omega One successfully. The environment could not be verified. "
				"Please confirm that the API Key belongs to the intended company and environment."
			)
		else:
			message = _(
				"Connected to {0}. The environment could not be verified. Confirm the Endpoint URL and Environment with the provider."
			).format(row.provider)
		return {"message": message, "indicator": "orange"}

	# Leave the exception handler before throwing. Provider messages can echo credentials in a traceback.
	frappe.throw(message)


@frappe.whitelist(methods=["POST"])
def fetch_purchase_invoices(setting: str, company: str, provider: str, environment: str) -> str:
	return _queue_action("fetch", setting, company, provider, environment)


@frappe.whitelist(methods=["POST"])
def sync_invoice_status(setting: str, company: str, provider: str, environment: str) -> str:
	return _queue_action("sync", setting, company, provider, environment)


def _queue_action(action, setting, company, provider, environment):
	row = _saved_company(setting, company, provider, environment)
	if not enqueue_action(action, row):
		return _("This action is already queued or running for {0}.").format(row.company)
	return _("Queued for {0}. You will see a message when the job finishes.").format(row.company)


def enqueue_action(action, row, *, scheduled=False, progress=None, alternate=False):
	# A running job cannot enqueue its own deduplicated ID. Alternate between two IDs,
	# and keep both the scheduler and the button from starting a second fetch.
	job_id = f"uae-einvoice-{action}-{row.name}"
	if (
		action == "fetch"
		and row.provider == "Microvista"
		and not progress
		and is_job_enqueued(job_id + "-next")
	):
		return None

	return frappe.enqueue(
		_run_action,
		queue="long",
		job_id=job_id + ("-next" if alternate else ""),
		deduplicate=True,
		enqueue_after_commit=bool(progress),
		action=action,
		setting=row.name,
		company=row.company,
		provider=row.provider,
		environment=row.environment,
		scheduled=scheduled,
		progress=progress,
		alternate=alternate,
	)


def _run_action(
	action, setting, company, provider, environment, scheduled=False, progress=None, alternate=False
):
	from uae_compliance.uae_compliance.einvoice.inbound import (
		receive_for_row,
		receive_lock,
		receive_microvista,
	)
	from uae_compliance.uae_compliance.einvoice.pipeline import poll_company

	title = _("Fetch Purchase Invoices") if action == "fetch" else _("Sync Invoice Status")
	label = escape_html(company)
	indicator = "green"
	try:
		if action == "fetch":
			deadline = monotonic() + get_queues_timeout()["long"]
			load_row = partial(_saved_company, setting, company, provider, environment)
			with receive_lock(company):
				row = load_row()
				if provider == "Microvista":
					count, failed, more = receive_microvista(row, load_row, deadline, **(progress or {}))
					if more:
						enqueue_action(
							action, row, scheduled=scheduled, progress=more, alternate=not alternate
						)
						return
				else:
					count, failed = receive_for_row(row)
			if scheduled:
				return
			message = _("New inbound documents logged for {0}: {1}.").format(label, count)
			if failed:
				message += " " + _("Documents that could not be fetched: {0}.").format(failed)
				if provider == "Tronstride":
					message += " " + _(
						"Tronstride did not return the XML. Run Fetch Purchase Invoices again later."
					)
				else:
					message += " " + _("Check Error Log.")
				indicator = "orange" if count else "red"
		else:
			row = _saved_company(setting, company, provider, environment)
			checked, failed, reason = poll_company(row.company, row.provider, row.environment)
			message = _("Invoice statuses checked for {0}: {1}. Failed checks: {2}.").format(
				label, checked, failed
			)
			if failed:
				message += " " + (reason or provider_error_message(None))
				indicator = "orange" if checked else "red"
	except Exception as error:
		if scheduled:
			raise
		message = _("The action failed for {0}. {1}").format(label, provider_error_message(error))
		_notify(title, message, "red", after_commit=False)
		raise

	_notify(title, message, indicator, after_commit=True)


def _notify(title, message, indicator, *, after_commit):
	frappe.publish_realtime(
		"msgprint",
		message={"title": title, "message": message, "indicator": indicator},
		user=frappe.session.user,
		after_commit=after_commit,
	)
