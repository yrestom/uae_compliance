"""Adapter for the Microvista Peppol API.

Microvista takes the invoice's fields as JSON (not a PINT AE document), builds and checks the PINT AE
document itself with the official rules, sends it over the Peppol network and reports it to the FTA.
Behaviour was established against its sandbox:

- Authentication is a bearer token from `/api/auth/generate-authtoken` (valid for six minutes), sent
  together with the `x-apiSecret`, `x-secretKey` and `x-clientCode` headers on every call.
- `generate-invoice` answers HTTP 200 with `statusCode` 1 and the invoice id as `data` once the invoice
  is saved. A problem it can see at once comes back as `statusCode` 3 ("Validation failed") with
  messages; a number that was already used is one of them. Problems found by the PINT AE rules arrive
  later, as a failed status with the rule IDs and texts in `invoiceErrors`.
- Status is by invoice id, passed as the `invoiceId` query parameter.
- Received invoices are listed per taxpayer and fetched by id as JSON.

Settings, in UAE Compliance Settings: Endpoint URL (the API base), Client ID (the API secret), Client
Secret (the secret key), and Extra Configuration with `client_code` and optionally `version` (default
`v1`), `inbound_days` (default 30) and `timeout` in seconds (default 60). The company's TIN is the
taxpayer."""

import hashlib
from datetime import date, timedelta
from time import monotonic
from typing import ClassVar

import frappe
import requests
from frappe import _
from frappe.utils import cint

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.uae_compliance.constants import pint_ae
from uae_compliance.uae_compliance.constants.einvoice import (
	STATUS_CLEARED,
	STATUS_DELIVERED,
	STATUS_REJECTED,
	STATUS_SUBMITTED,
)
from uae_compliance.uae_compliance.constants.pint_ae import (
	ENDPOINT_SCHEME,
	LEGAL_REGISTRATION_TYPES,
	OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE,
	OUT_OF_SCOPE_INVOICE_TYPE_CODE,
)
from uae_compliance.uae_compliance.einvoice.asp_client import (
	AWAITING_BOTH,
	AWAITING_BUYER,
	AWAITING_FTA,
	ASPClient,
	InboundDocument,
	OutgoingDocument,
	StatusResult,
	SubmitResult,
)
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista_inbound import (
	_fields,
	_iso_date,
	_tin,
	read_purchase,
)
from uae_compliance.uae_compliance.einvoice.buyer import valid_uae_tin
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.registry import register_provider

# The token lasts 360 seconds; it is renewed a minute early.
TOKEN_TTL = 300
PAGE_SIZE = 100
SALES_PAGE_SIZE = 500
MAX_PURCHASE_PAGE_SIZE = 2000
# Statuses of an invoice that failed, by code. The text also starts with "Failed".
FAILED_CODES = (3, 4, 5, 6)
DELIVERED_CODE = 200
DUPLICATE_MESSAGE = "already exists"
COMMERCIAL_TYPES = (OUT_OF_SCOPE_INVOICE_TYPE_CODE, OUT_OF_SCOPE_CREDIT_NOTE_TYPE_CODE)


@register_provider
class MicrovistaASP(ASPClient):
	name = "Microvista"
	required_settings = ("endpoint_url", "client_id", "client_secret")
	environment_hosts: ClassVar[dict[str, str]] = {"sandbox-api-ae.microvistatech.com": "Sandbox"}
	require_known_sandbox = True

	# ------------------------------------------------------------------ connection

	@property
	def version(self) -> str:
		return self.config.extra.get("version", "v1")

	@property
	def timeout(self) -> int:
		return cint(self.config.extra.get("timeout")) or 60

	@property
	def taxpayer_tin(self) -> str:
		return frappe.db.get_value("Company", self.config.company, "uae_tin") or ""

	def _url(self, path: str) -> str:
		return f"{self.config.endpoint_url.rstrip('/')}{path}"

	def _token_key(self) -> str:
		"""One token per account: changing the endpoint, credentials or taxpayer must not reuse the
		token of the old ones."""
		account = "|".join(
			[self.config.endpoint_url, self.config.client_id, self.config.client_secret, self.taxpayer_tin]
		)
		digest = hashlib.sha256(account.encode()).hexdigest()[:16]
		return f"uae_compliance_microvista_token:{self.config.company}:{self.config.environment}:{digest}"

	def _require_client_code(self) -> None:
		if not self.config.extra.get("client_code"):
			raise ServiceProviderError(
				_("Microvista needs a client_code in the Extra Configuration of UAE Compliance Settings.")
			)

	def _token(self, refresh: bool = False) -> str:
		self._require_client_code()
		if not refresh:
			cached = frappe.cache().get_value(self._token_key(), expires=True)
			if cached:
				return cached

		response = self._send(
			"/api/auth/generate-authtoken",
			json={
				"apiSecret": self.config.client_id,
				"secretKey": self.config.client_secret,
				"tin": self.taxpayer_tin,
			},
			authenticated=False,
		)
		body = self._json(response)
		token = (body.get("data") or {}).get("access_token") if isinstance(body.get("data"), dict) else None
		if not body.get("success") or not token:
			raise ServiceProviderError(
				_("Microvista refused the credentials: {0}").format(
					body.get("message") or response.status_code
				)
			)

		frappe.cache().set_value(self._token_key(), token, expires_in_sec=TOKEN_TTL)
		return token

	def _headers(self, token: str | None) -> dict:
		headers = {
			"x-apiSecret": self.config.client_id,
			"x-secretKey": self.config.client_secret,
			"x-clientCode": self.config.extra.get("client_code", ""),
			"Content-Type": "application/json",
		}
		if token:
			headers["Authorization"] = f"Bearer {token}"

		return headers

	def _send(self, path: str, *, authenticated: bool = True, token: str | None = None, **kwargs):
		"""One HTTP call. Timeouts, throttling and server errors are transient, so they raise errors the
		pipeline retries."""
		self.validate_environment()
		headers = self._headers(token) if authenticated else {"Content-Type": "application/json"}
		try:
			response = requests.post(
				self._url(path), headers=headers, allow_redirects=False, timeout=self.timeout, **kwargs
			)
		except requests.Timeout as e:
			raise GatewayTimeoutError(_("Microvista did not answer in time")) from e
		except requests.ConnectionError as e:
			raise ServiceProviderError(_("Could not reach Microvista: {0}").format(str(e)[:200])) from e

		if 300 <= response.status_code < 400:
			raise ServiceProviderError(
				_("{0} redirected the request. Check the Endpoint URL.").format(self.name)
			)
		if response.status_code == 429:
			raise ServiceProviderLimitExceededError(_("Microvista is rate limiting this account"))
		if response.status_code >= 500:
			raise ServiceProviderError(_("Microvista failed with HTTP {0}").format(response.status_code))

		return response

	def _call(self, path: str, *, check_status: bool = False, **kwargs) -> dict:
		"""An authenticated call that returns the parsed body. A rejected token is renewed once."""
		path = f"/api/einvoice/{self.version}/{path}"
		response = self._send(path, token=self._token(), **kwargs)
		if response.status_code == 401:
			response = self._send(path, token=self._token(refresh=True), **kwargs)

		if response.status_code in (401, 403):
			raise ServiceProviderError(
				_("Microvista refused the credentials (HTTP {0})").format(response.status_code)
			)
		if check_status and not 200 <= response.status_code < 300:
			raise ServiceProviderError(_("Microvista failed with HTTP {0}").format(response.status_code))

		return self._json(response)

	@staticmethod
	def _json(response) -> dict:
		try:
			body = response.json()
		except ValueError as e:
			raise ServiceProviderError(
				_("Microvista answered with something that is not JSON (HTTP {0})").format(
					response.status_code
				)
			) from e

		return body if isinstance(body, dict) else {"data": body}

	@staticmethod
	def _problems(body: dict) -> list[str]:
		"""The messages of a failed request, whichever of Microvista's shapes they come in."""
		data = body.get("data")
		messages = _error_messages(data) if isinstance(data, list) else []
		if not messages:
			messages = [data if isinstance(data, str) and data else body.get("message") or "Rejected"]
		if any("Data too long for column 'p_City'" in message for message in messages):
			messages.append(_("Check City/Town on the Customer Address. Use no more than 64 characters."))
		return messages

	@staticmethod
	def _rows(body: dict) -> list[dict]:
		"""The rows of a listing. A listing that failed is an error to retry, not an empty page."""
		data = body.get("data")
		rows = data.get("paginationData") if isinstance(data, dict) else None
		if not body.get("success") or not isinstance(rows, list):
			raise ServiceProviderError(
				_("Microvista could not give the list: {0}").format(body.get("message"))
			)

		if any(
			not isinstance(row, dict) or not row.get("invoiceMasterId") or not row.get("invoiceNumber")
			for row in rows
		):
			raise ServiceProviderError(_("Microvista returned a sales invoice without an ID or number."))
		return rows

	# ------------------------------------------------------------------ the interface

	def _check_credentials(self) -> None:
		# Token issuance does not check x-clientCode. Read one page without fetching or logging invoices.
		if self.config.extra.get("client_code") == "CLIENT_CODE":
			raise ServiceProviderError(_("Replace CLIENT_CODE in Extra Configuration."))
		self._token(refresh=True)
		today = date.today()
		self._purchase_rows(today, today, 0, 1)

	def submit(self, document: OutgoingDocument, idempotency_key: str) -> SubmitResult:
		"""A repeat can replace a failed invoice at Microvista, which has no idempotency key."""
		if document.metadata.get("retrying"):
			# A new invoice can briefly be absent from a complete listing. Check again before sending.
			existing = self._find_existing(document) or self._find_existing(document)
			if existing:
				return existing

		body = self._call("generate-invoice", json=to_payload(document.model))

		if body.get("status") == 400 or (not body.get("success") and body.get("statusCode") != 3):
			raise ProviderRejectedError("; ".join(self._problems(body)))

		if body.get("statusCode") == 3:
			problems = self._problems(body)
			if any(DUPLICATE_MESSAGE in problem.lower() for problem in problems):
				if existing := self._find_existing(document):
					return existing
				raise ServiceProviderError(
					_("Microvista has invoice {0} but has not listed it yet. Try again.").format(
						document.number
					)
				)

			buyer = document.model["buyer"]
			if (
				any(problem.endswith("Buyer VAT identifier (IBT-049-1) is required.") for problem in problems)
				and not buyer["trn"]
				and buyer["address"].get("country") == "AE"
				and document.model["transaction_flags"][pint_ae.FLAG_EXPORT] == "0"
			):
				problems.append(
					_(
						"If the buyer is VAT registered, check the TRN on the Customer record. "
						"Otherwise, leave TRN blank and ask Microvista which buyer identifier to use "
						"before amending the invoice."
					)
				)

			raise ProviderRejectedError("; ".join(problems))

		reference = body.get("data")
		if not isinstance(reference, str) or not reference:
			raise ServiceProviderError(_("Microvista did not return an invoice id"))

		return SubmitResult(
			provider_reference=reference,
			status=STATUS_SUBMITTED,
			processing_details="Processing",
			detail=body.get("message") or "",
			raw_response=frappe.as_json(body),
		)

	def _find_existing(self, document: OutgoingDocument) -> SubmitResult | None:
		"""Only a complete list can establish that a number is absent or unique."""
		issued = document.model["issue_date"]
		seen = set()
		page = 0
		total = None
		candidate = None
		while True:
			body = self._call(
				"get-invoice-details",
				check_status=True,
				json={
					"fromDate": f"{issued}T00:00:00.000Z",
					"toDate": f"{issued}T23:59:59.000Z",
					"pageSize": SALES_PAGE_SIZE,
					"pageStart": page,
					"tin": self.taxpayer_tin,
				},
			)
			rows = self._rows(body)
			if rows and total is None:
				total = cint(rows[0].get("totalCount"))
			for row in rows:
				row_id = row["invoiceMasterId"]
				if row_id in seen or total <= 0 or cint(row.get("totalCount")) != total:
					raise ServiceProviderError(
						_("Microvista returned an inconsistent sales invoice list. Try again.")
					)
				seen.add(row_id)
				if row["invoiceNumber"] == document.number:
					if candidate or not _matches_invoice_values(row, document.model):
						raise ServiceProviderError(
							_(
								"Check invoice {0} in Microvista. Its number does not identify a single matching invoice."
							).format(document.number)
						)
					candidate = row

			# pageStart is a zero-based page number. Out-of-range pages can repeat page zero.
			if len(seen) == total or len(rows) < SALES_PAGE_SIZE:
				break
			page += 1

		# totalCount can lag a new invoice. Extra rows can establish a match, never an absence.
		if total is not None and (len(seen) < total or (len(seen) > total and not candidate)):
			raise ServiceProviderError(_("Microvista returned an incomplete sales invoice list. Try again."))
		if not candidate:
			return None

		reference = candidate["invoiceMasterId"]
		if not self._matches_seller(candidate, document.model):
			raise ServiceProviderError(
				_("Check invoice {0} in Microvista. Its seller could not be verified.").format(
					document.number
				)
			)

		# Only the status endpoint can confirm clearance. Keep the ID for normal polling if it is down.
		try:
			current = self.get_status(reference)
		except ServiceProviderError:
			return SubmitResult(
				provider_reference=reference, status=STATUS_SUBMITTED, detail=_("Awaiting Microvista status")
			)
		return current.as_submission(reference, _("Already held by Microvista"))

	def _matches_seller(self, row: dict, model: dict) -> bool:
		seller = model["seller"]
		if (
			row.get("sellerTRN")
			or row.get("sellerElectronicID")
			or model["type_code"] not in COMMERCIAL_TYPES
		):
			if seller["trn"]:
				return row.get("sellerTRN") == seller["trn"]
			return _tin(row.get("sellerElectronicID")) == seller["endpoint"]

		# Microvista omits both seller identifiers from its sales list for commercial documents.
		endpoint = seller["endpoint"]

		reference = row["invoiceMasterId"]
		body = self._call(
			"get-invoice-details-by-id", check_status=True, params={"invoiceId": reference}, json={}
		)
		if not body.get("success") or not isinstance(body.get("data"), dict):
			return False
		data = _fields(body["data"])
		if not isinstance(data.get("invoice"), dict) or not isinstance(data.get("seller"), dict):
			return False
		invoice, party = _fields(data["invoice"]), _fields(data["seller"])
		return (
			invoice.get("invoicemasterid") == reference
			and invoice.get("invoicenumber") == model["number"]
			and invoice.get("invoicetypecode") == model["type_code"]
			and party.get("tin") == endpoint
			and _tin(party.get("electronicaddress")) == endpoint
			and (not party.get("vatidentifier") or party["vatidentifier"] == seller["trn"])
		)

	def get_status(self, provider_reference: str) -> StatusResult:
		body = self._call("get-invoice-status", params={"invoiceId": provider_reference}, json={})
		data = body.get("data")
		if not body.get("success") or not isinstance(data, dict):
			raise ServiceProviderError(
				_("Microvista could not give the status: {0}").format(body.get("message"))
			)

		status, detail = map_status(
			data.get("invoicestatuscode"),
			data.get("invoicestatus"),
			data.get("ftastatus"),
			data.get("buyerstatus"),
		)
		if status == STATUS_REJECTED:
			errors = _rule_errors(data.get("invoiceErrors"))
			if not errors:
				try:
					response = self._call(
						"get-invoice-errors", params={"invoiceId": provider_reference}, json={}
					)
					errors = _rule_errors(response.get("data"))
				except (ServiceProviderError, requests.RequestException):
					# The status is final even when the optional details are unavailable.
					pass
			detail = errors or detail

		result = StatusResult(status=status, detail=detail, raw_response=frappe.as_json(body))
		_set_processing(result, data)
		return result

	def _purchase_rows(self, start_date: date, end_date: date, start: int, size: int) -> list[dict]:
		body = self._call(
			"get-purchase-invoice-details",
			check_status=True,
			json={
				"fromDate": f"{start_date.isoformat()}T00:00:00.000Z",
				"toDate": f"{end_date.isoformat()}T23:59:59.000Z",
				"pageSize": size,
				"pageStart": start,
				"tin": self.taxpayer_tin,
			},
		)
		data = body.get("data")
		rows = data.get("paginationData") if isinstance(data, dict) else None
		if body.get("success") is False or not isinstance(rows, list):
			raise ServiceProviderError(_("Microvista did not return a purchase invoice list."))
		if any(not isinstance(row, dict) or not row.get("invoiceMasterId") for row in rows):
			raise ServiceProviderError(_("Microvista returned a purchase invoice without an ID."))
		return rows

	def purchase_period(self) -> tuple[date, date]:
		today = date.today()
		return today - timedelta(days=cint(self.config.extra.get("inbound_days")) or 30), today

	def can_fetch(self, deadline: float) -> bool:
		# Allow for token issuance, a rejected request, renewal and one retry, then save the batch.
		return monotonic() + 4 * self.timeout + 30 < deadline

	def purchase_headers(self, period: tuple[date, date], deadline: float | None = None) -> dict[str, dict]:
		"""Page numbers start at zero. Microvista can overlap pages, so count distinct IDs,
		including those already logged, and request one complete page when practical."""
		headers = {}
		page, size = 0, PAGE_SIZE
		total = None
		while True:
			if deadline is not None and not self.can_fetch(deadline):
				raise GatewayTimeoutError(_("Microvista took too long to list the purchase invoices."))
			rows = self._purchase_rows(*period, page, size)
			if rows and rows[0].get("totalCount") is not None:
				reported = cint(rows[0]["totalCount"])
				if total is not None and reported != total:
					raise ServiceProviderError(_("The Microvista purchase invoice count changed. Try again."))
				total = reported
				if page == 0 and size < min(total, MAX_PURCHASE_PAGE_SIZE):
					size = min(total, MAX_PURCHASE_PAGE_SIZE)
					continue

			before = len(headers)
			for row in rows:
				headers[row["invoiceMasterId"]] = row

			if (total is None and len(rows) < size) or len(headers) == total:
				return headers
			if len(headers) == before or (total is not None and len(headers) > total):
				raise ServiceProviderError(
					_("Microvista returned an incomplete purchase invoice list. Try again.")
				)
			page += 1

	def fetch_purchase(self, row: dict) -> InboundDocument | None:
		reference = row["invoiceMasterId"]
		try:
			detail = self._purchase_detail(row)
			return read_purchase(row, detail)
		except ServiceProviderLimitExceededError:
			raise
		except ServiceProviderError:
			self.inbound_failures += 1
			frappe.log_error(title=f"Microvista inbound invoice failed: {reference}")
			return None

	def fetch_inbound(self, known_references: set[str] | None = None) -> list[InboundDocument]:
		"""Fetch each new purchase once, leaving the caller's known references unchanged."""
		self.inbound_failures = 0
		known = known_references or set()
		documents = []
		for reference, row in self.purchase_headers(self.purchase_period()).items():
			if reference not in known and (document := self.fetch_purchase(row)):
				documents.append(document)

		return documents

	def _purchase_detail(self, row: dict) -> dict:
		body = self._call(
			"get-purchase-invoice-details-by-id", params={"invoiceId": row["invoiceMasterId"]}, json={}
		)
		detail = body.get("data")
		invoice = detail.get("Invoice") or detail.get("invoice") if isinstance(detail, dict) else None
		if body.get("success") is False or not invoice:
			# Not logged, so that the next fetch tries again instead of keeping a partial record.
			raise ServiceProviderError(
				_("Microvista could not give invoice {0}: {1}").format(
					row["invoiceMasterId"], body.get("message")
				)
			)

		return detail


# ---------------------------------------------------------------------- mapping


def _matches_invoice_values(row: dict, model: dict) -> bool:
	"""Compare the same-day sale to the submitted invoice. The sales list gives the net before VAT."""
	buyer = model["buyer"]
	totals = model["totals"]
	return (
		_iso_date(row.get("invoiceDate") or "") == model["issue_date"]
		and (
			row.get("buyerTRN") == buyer["trn"]
			if buyer["trn"]
			else not row.get("buyerTRN") and row.get("buyerName") == buyer["legal_name"]
		)
		and row.get("totalAmount") == totals["tax_exclusive"]
		and row.get("taxAmount") == totals["tax_total"]
	)


def _error_messages(errors: list) -> list[str]:
	"""Keep the first occurrence of each reason, including its rule and field or line."""
	messages = []
	for error in errors:
		if isinstance(error, dict):
			parts = ("errorId", "field", "errorFieldName", "errorLocationResourceID", "errorText", "message")
			error = ": ".join(str(error[k]) for k in parts if error.get(k))
		if error:
			messages.append(str(error))
	return list(dict.fromkeys(messages))


def _rule_errors(errors) -> str:
	return "; ".join(_error_messages(errors)) if isinstance(errors, list) else ""


def _subdivision(address: dict, foreign_key: str) -> dict:
	"""Microvista uses a different spelling for the province in each section."""
	key = "uaeStateCodes" if (address.get("country") or "AE") == "AE" else foreign_key
	return {key: address.get("subdivision")}


def _delivery(details: dict | None) -> dict:
	if not details:
		return {}

	return {
		"actualDeliveryDate": f"{details['date']}T00:00:00.000Z",
		"deliverToAddressLine1": details["street"],
		"deliverToCity": details["city"],
		**_subdivision(details, "deliverToCountrySubdivision"),
		"deliverToCountryCode": details["country"],
	}


# The status API can omit the invoice code. The outer statusCode only describes the API request.
WAITING = {-100: AWAITING_BOTH, 1: AWAITING_BUYER, 2: AWAITING_FTA}
STATUS_TEXT = {
	"waiting for c3 and c5 mls": -100,
	"waiting for c3 mls and c5": -100,
	"waiting for c3 mls": 1,
	"waiting for c5 mls": 2,
	"withdrawal requested": 8,
	"withdrawal successful": 9,
	"delivered successfully": DELIVERED_CODE,
	"delivered": DELIVERED_CODE,
}


def _set_processing(result: StatusResult, data: dict) -> None:
	"""Version 4.1 repeats the invoice text in all three fields. That cannot prove a tax acknowledgement."""
	code = cint(data.get("invoicestatuscode"))
	text = (data.get("invoicestatus") or "").strip().lower()
	text_code = STATUS_TEXT.get(text)
	if result.status == STATUS_REJECTED:
		# A failed invoice may still be awaiting the other party on earlier API versions.
		if code == 4 and (data.get("ftastatus") or "").lower() in ("pending", "waiting for c5 mls"):
			result.processing_details = AWAITING_FTA
		elif code == 5 and (data.get("buyerstatus") or "").lower() in ("pending", "waiting for c3 mls"):
			result.processing_details = AWAITING_BUYER
		elif any(
			error.get("errorId") and error.get("errorFieldName")
			for error in data.get("invoiceErrors") or []
			if isinstance(error, dict)
		):
			result.processing_details = "Correction Required"
		return
	if code in (8, 9) or text_code in (8, 9):
		result.processing_details = "Review Required"
		result.action_required = True
		return
	if code and text_code and code != text_code:
		return
	code = code or text_code
	if code in WAITING:
		result.processing_details = WAITING[code]
	elif code == DELIVERED_CODE:
		fta = (data.get("ftastatus") or "").strip().lower()
		if fta.startswith("failed"):
			result.processing_details = "Review Required"
			result.action_required = True
			result.detail = data["ftastatus"]
		elif fta == "pending" or STATUS_TEXT.get(fta) == 2:
			result.processing_details = AWAITING_FTA
		else:
			result.processing_details = "Delivery Confirmed"
	elif text in ("waiting", "pending"):
		result.processing_details = "Awaiting Confirmation"


def map_status(
	code, text: str | None, fta_text: str | None, buyer_text: str | None = None
) -> tuple[str, str]:
	"""A Microvista status as one of ours, with the text to show.

	Code 200 is delivered. It counts as Cleared once the FTA corner has it too, and as Delivered while
	only the buyer's side does. Codes 3 through 6 (and anything that reads "Failed") are failures at the
	provider, buyer, or FTA. Everything else is still on its way."""
	text = text or ""
	code = cint(code) if code is not None else None

	if code in FAILED_CODES or text.lower().startswith("failed"):
		return STATUS_REJECTED, text or _("Failed")

	if code == DELIVERED_CODE:
		if fta_text is None or fta_text.lower().startswith("delivered"):
			return STATUS_CLEARED, text
		return STATUS_DELIVERED, text

	return STATUS_SUBMITTED, text


# Microvista uses different suffixes for the amounts and the category code/rate.
VAT_FIELDS = {
	"S": ("StandardRate", "StandardRate"),
	"Z": ("ZeroRated", "ZeroRated"),
	"E": ("Exempt", "Exempted"),
	"AE": ("ReverseCharge", "VATReverseCharge"),
	"O": ("NotSubject", "NotSubjectToVAT"),
	"N": ("AdditionalVat", "StandardRateAdditionalVAT"),
}


def _vat_breakdown(entries: list[dict]) -> dict:
	"""A zero amount on an actual category matters. An absent category must stay absent."""
	fields = {}
	for entry in entries:
		code = entry["code"]
		amount, category = VAT_FIELDS[code]
		fields[f"taxable{amount}"] = entry["taxable"]
		fields[f"taxAmount{amount}"] = entry["tax"]
		fields[f"taxCategoryCode{category}"] = code
		if code not in ("E", "O"):
			fields[f"taxCategoryRate{category}"] = entry["rate"]
	return fields


def _build_payload(model: dict) -> dict:
	seller, buyer = model["seller"], model["buyer"]
	tin = valid_uae_tin(buyer.get("tin", buyer["endpoint"]))
	credit = model.get("credit_note") or {}
	totals = model["totals"]
	period = model.get("invoice_period") or {}

	return {
		"invoice": {
			"invoiceNumber": model["number"],
			"invoiceIssueDate": model["issue_date"],
			"invoiceIssueTime": model["issue_time"][:8],
			"invoiceTypeCode": model["type_code"],
			"invoiceTransactionTypeCode": model["transaction_flags"],
			"invoiceCurrencyCode": model["currency"],
			"currencyExchangeRate": model["exchange_rate"] or 1.0,
			"taxAccountingCurrency": "AED",
			"vatPointDate": model.get("vat_point_date"),
			"creditNoteReasonCode": credit.get("reason_code"),
			"precedingInvoices": [
				{
					"precedingInvoiceReference": credit["preceding_number"],
					"precedingInvoiceIssueDate": credit.get("preceding_date"),
				}
			]
			if credit.get("preceding_number")
			else [],
			"invoiceNote": model.get("invoice_note"),
			"frequencyOfBilling": period.get("frequency"),
			"invoicingPeriodStartDate": period.get("start"),
			"invoicingPeriodEndDate": period.get("end"),
			"principleID": model.get("principal_id"),
		},
		"seller": {
			"name": seller["legal_name"],
			"supplierTradingName": seller["name"],
			"legalRegistrationIdentifier": seller["legal_id"],
			"legalRegistrationIdentifierType": LEGAL_REGISTRATION_TYPES.get(seller["legal_type"]),
			"authorityName": seller["authority"],
			"passportIssuingCountryCode": seller.get("passport_country"),
			"vatIdentifier": "" if model["type_code"] in COMMERCIAL_TYPES else seller["trn"],
			"tin": seller["endpoint"],
			"electronicaddressScheme": ENDPOINT_SCHEME,
			"electronicAddress": seller["endpoint"],
			"addressLine1": seller["address"].get("street"),
			"city": seller["address"].get("city"),
			"countryCode": seller["address"].get("country") or "AE",
			**_subdivision(seller["address"], "countrySubDivision"),
		},
		"buyer": {
			"buyerName": buyer["legal_name"],
			"tradingName": buyer["name"],
			"type": "BuyerOnly",
			"identifier": tin,
			"buyerSchemeIdentifier": ENDPOINT_SCHEME if tin else None,
			"vatIdentifier": buyer["trn"],
			"legalRegistrationIdentifier": buyer["legal_id"],
			"legalRegistrationIdentifierType": LEGAL_REGISTRATION_TYPES.get(buyer["legal_type"]),
			"authorityName": buyer["authority"],
			"passportIssuingCountryCode": buyer.get("passport_country")
			if buyer["legal_type"] == "Passport"
			else None,
			"tin": tin,
			"electronicAddress": buyer["endpoint"],
			"electronicAddressSchemeIdentifier": ENDPOINT_SCHEME,
			"addressLine1": buyer["address"].get("street"),
			"city": buyer["address"].get("city"),
			**_subdivision(buyer["address"], "countrySubdivision"),
			"countryCode": buyer["address"].get("country") or "AE",
			"beneficiaryID": model.get("beneficiary_id"),
		},
		"invoiceDetail": {
			"sumOfInvoiceLineNetAmount": totals["line_total"],
			"invoiceTotalAmountWithoutTax": totals["tax_exclusive"],
			"invoiceTotalTaxAmount": totals["tax_total"],
			"invoiceTotalAmountWithTax": totals["tax_inclusive"],
			"paidAmount": totals.get("prepaid") or None,
			"roundingAmount": totals["rounding"],
			"amountDueForPayment": totals["payable"],
			"invoiceTotalTaxAmountInTaxAccountingCurrency": totals["tax_total_aed"],
			**_vat_breakdown(model["breakdown"]),
		},
		"delivery": _delivery(model.get("delivery")),
		"payment": [
			{"paymentMeansTypeCode": model["payment_means_code"], "paymentDueDate": model.get("due_date")}
		]
		if model.get("payment_means_code")
		else [],
		"items": [
			{
				"invoiceLineIdentifier": str(line["id"]),
				# Microvista creates a period on each line when a billing period is supplied.
				# Omitting these dates creates empty line periods and fails IBR-CO-20.
				"invoiceLinePeriodStartDate": period.get("start"),
				"invoiceLinePeriodEndDate": period.get("end"),
				"itemType": line["item_type_code"],
				"itemClassificationSchemeIdentifier": "HS" if line["hs_code"] else None,
				"itemClassificationIdentifier": line["hs_code"],
				"serviceAccountingCode": line["sac_code"],
				"typeOfGoodsOrServicesSubjectToRCM": line.get("nature_code"),
				"itemStandardIdentifier": line.get("gtin"),
				"itemName": line["name"],
				"itemDescription": line["description"],
				"itemPriceBaseQuantity": 1.0,
				"itemGrossPrice": line["gross_price"],
				"itemPriceDiscount": line["discount"],
				"itemNetPrice": line["net_price"],
				"invoicedQuantity": line["quantity"],
				"invoicedQuantityUnitOfMeasureCode": line["unit_code"],
				"invoiceLineNetAmount": line["net_amount"],
				"invoicedItemTaxCategoryCode": line["category_code"],
				# An exempt or out of scope line has no rate.
				"invoicedItemTaxRate": line["rate"] if line["category_code"] not in ("E", "O") else None,
				"invoiceLineAmountInAED": line["amount_aed"],
				# Its API wants a VAT amount on every line, 0 for an exempt one.
				"vatLineAmountInAED": line["vat_amount_aed"] or 0.0,
				"vatLineAmount": line["vat_amount"] if line["category_code"] != "E" else 0.0,
				"taxExemptionReasonCode": line["exemption_reason_code"],
				"taxExemptionReasonText": (line.get("exemption_reason_text") or "")[:50],
			}
			for line in model["lines"]
		],
		"additionalDocumentDetails": {"supportingDocuments": []},
	}


# Microvista refuses a request in which one of these fields is absent ("Field Is Missing"), even when
# it is empty, so they are always sent. Found with the sandbox; extend the list if it names more.
ALWAYS_SENT = {
	"seller": ("vatIdentifier",),
	"buyer": ("emailID", "postCode", "buyerCode", "contactNo", "addressLine2", "passportIssuingCountryCode"),
}


def _clean(value, always: tuple[str, ...] = ()):
	"""Drop empty values, so the body carries only what the invoice has, except the fields the API
	insists on."""
	if isinstance(value, dict):
		return {k: _clean(v) for k, v in value.items() if v not in (None, "") or k in always}
	if isinstance(value, list):
		return [_clean(v) for v in value]

	return value


def to_payload(model: dict) -> dict:
	"""The `generate-invoice` body for an invoice model (see PintAEBuilder.build_all)."""
	payload = _build_payload(model)
	for section, fields in ALWAYS_SENT.items():
		for field in fields:
			# A key already there with None (passportIssuingCountryCode) would go out as null.
			if payload[section].get(field) is None:
				payload[section][field] = ""

	return {name: _clean(value, ALWAYS_SENT.get(name, ())) for name, value in payload.items()}
