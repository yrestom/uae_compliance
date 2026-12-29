"""Adapter for Tronstride's E-Invoice External API (the Aigentrix platform).

Tronstride takes the invoice's fields as JSON, builds and validates the PINT AE document itself, and
sends it over Peppol and to the FTA. Behaviour follows the API reference v4.1, except where the
sandbox differs (checked on 2026-12-09): the entry listing is `einvoiceEntryResponseDTOS` with a `meta`
block, filters on the invoice date and ignores `searchString`, and an entry reads back its totals as
`taxAmount`, `totalIncludingTax` and `payableAmount`.

- One key per organisation, sent as `X-API-KEY`. Settings, in UAE Compliance Settings: Endpoint URL
  (`https://app.aigentrix.ai/external/api/v1`), Client Id (the numeric company id, from `GET /companies`)
  and Client Secret (the key). Extra Configuration takes `inbound_days` (default 30) and `timeout` in
  seconds (default 60).
- An entry is made as a draft, read back and compared with our figures, and only then submitted. Our
  number is its `documentId`, which is how a retry finds it: the same number overwrites a draft or a
  failed entry, and a submitted one is left alone.
- An entry is addressed by its id, which is the provider reference.
- Delivery to the buyer and reporting to the FTA are separate statuses; see `map_status`."""

import frappe
import requests
from frappe import _
from frappe.utils import add_days, cint, nowdate
from lxml import etree

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.uae_compliance.einvoice.asp_client import (
	ASPClient,
	InboundDocument,
	OutgoingDocument,
	StatusResult,
	SubmitResult,
)
from uae_compliance.uae_compliance.einvoice.asp_clients import tronstride_mapping as mapping
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderEnvironmentError, ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import ROOTS
from uae_compliance.uae_compliance.einvoice.registry import register_provider

PAGE_SIZE = 200
ENVIRONMENTS = {"Sandbox": "SANDBOX", "Production": "LIVE"}
# The file of an inbound entry that holds the document as it was received.
INBOUND_FILE = "inbound_receive"
# Refusals about the account, not the document: they end once the plan is changed, so they are retried.
ACCOUNT_ERRORS = ("document.limit.exist", "document.plan.missing")
WEBHOOK_EVENTS = ["invoice.status_updated", "invoice.document_ready", "invoice.received"]


@register_provider
class TronstrideASP(ASPClient):
	name = "Tronstride"
	required_settings = ("endpoint_url", "client_id", "client_secret")
	#: Set by register_webhook: the subscription to verify, and whether it already is.
	webhook_id: int | None = None
	webhook_active = False

	# ------------------------------------------------------------------ the interface

	def validate_environment(self) -> bool:
		company_id = self.company_id
		try:
			company = self._request("GET", f"/companies/{company_id}")
		except (ProviderRejectedError, ServiceProviderError, requests.RequestException):
			raise ProviderEnvironmentError(
				_(
					"Could not verify the Tronstride company environment. Check the connection, Client ID and credentials."
				)
			) from None

		default = company.get("einvoiceDefaultEnv") if isinstance(company, dict) else None
		if default not in ENVIRONMENTS.values():
			raise ProviderEnvironmentError(
				_(
					"Tronstride did not confirm the company environment. Check the default environment in Tronstride."
				)
			)
		if default != self.environment:
			raise ProviderEnvironmentError(
				_(
					"The default environment in Tronstride is {0}. UAE Compliance Settings requires {1}. "
					"Check the Client ID and make sure the environments match."
				).format(default, self.environment)
			)
		return True

	def submit(self, document: OutgoingDocument, idempotency_key: str) -> SubmitResult:
		"""Tronstride has no idempotency key: the document number does that job."""
		model = document.model
		held = self._find_held(model)
		if held and held.get("status") not in mapping.EDITABLE_STATUSES:
			return self._result(held["id"], held)

		# Both networks use the same API. The company default can change after Test Connection.
		self.validate_environment()
		created = self._request(
			"POST",
			"/eInvoiceEntry/createFull",
			json=mapping.invoice_payload(model, self.company_id, self.environment),
		)
		entry_id = created["entryId"]
		entry = self._request("GET", f"/eInvoiceEntry/{entry_id}")
		environment = entry.get("environment")
		if environment and environment != self.environment:
			raise ProviderRejectedError(
				_(
					"Tronstride saved the draft in a different environment ({0}). "
					"Submission stopped. Check the draft and the company default in Tronstride."
				).format(environment if environment in ENVIRONMENTS.values() else _("unknown"))
			)
		if difference := mapping.totals_differ(model, entry):
			raise ProviderRejectedError(
				_("Tronstride's figures differ from the invoice, so it was not submitted: {0}.").format(
					difference
				)
			)

		submitted = self._request(
			"PUT", f"/eInvoiceEntry/{entry_id}", json={"id": entry_id, "status": "SUBMITTED"}
		)
		return self._result(entry_id, submitted)

	def get_status(self, provider_reference: str) -> StatusResult:
		self.validate_environment()
		entry = self._request("GET", f"/eInvoiceEntry/{provider_reference}")
		status, detail = mapping.map_status(entry)
		return StatusResult(status=status, detail=detail, raw_response=frappe.as_json(entry))

	def fetch_inbound(self, known_references: set[str] | None = None) -> list[InboundDocument]:
		"""The entries received in the last `inbound_days` days that are not logged yet, each with the
		document as received."""
		self.validate_environment()
		self.inbound_failures = 0
		known = known_references or set()
		days = cint(self.config.extra.get("inbound_days")) or 30
		# The listing filters on the invoice date, which is not later than the day it arrives.
		window = (add_days(nowdate(), -days), add_days(nowdate(), 1))
		documents = []
		for row in self._entries({"type": "INBOUND"}, window):
			reference = str(row["id"])
			if reference in known:
				continue

			xml = self._inbound_xml(row["id"])
			if xml:
				documents.append(InboundDocument(provider_reference=reference, xml=xml))
			else:
				self.inbound_failures += 1

		return documents

	def register_webhook(self, url: str) -> tuple[str, str]:
		"""Make the subscription Tronstride is to call `url` through, or, when there already is one for
		the address, give it a new secret: the secret is only shown when it is made. Returns the secret.

		The subscription still has to be verified (`verify_webhook`), and that is a call from Tronstride
		to us that is signed with the secret, so the caller must keep the secret first. There is only
		one subscription per company and environment; one for another address is not ours to change."""
		self.validate_environment()
		held = self._subscription()
		if held and held["url"] != url:
			raise ProviderRejectedError(
				_(
					"Tronstride already has a webhook for {0} that calls {1}. Delete it in Tronstride first."
				).format(self.environment, held["url"])
			)

		if held:
			made = self._request("POST", f"/webhookSubscriptions/{held['id']}/rotateSecret")
		else:
			made = self._request(
				"POST",
				"/webhookSubscriptions",
				json={
					"companyId": self.company_id,
					"environment": self.environment,
					"url": url,
					"eventTypes": WEBHOOK_EVENTS,
					"description": "UAE Compliance",
				},
			)

		self.webhook_id = made["id"]
		self.webhook_active = made.get("status") == "ACTIVE"
		return made["secret"], ""

	def verify_webhook(self) -> str:
		"""Activate the subscription made by register_webhook, once its secret is kept, and have Tronstride
		call it as a test. Returns what the test call got, as text."""
		if not self.webhook_active:
			self._request("POST", f"/webhookSubscriptions/{self.webhook_id}/verify")

		tested = self._request("POST", f"/webhookSubscriptions/{self.webhook_id}/test")
		return _("HTTP {0}").format(tested.get("httpStatus") or 200)

	def _subscription(self) -> dict | None:
		body = self._request("GET", "/webhookSubscriptions", params={"companyId": self.company_id})
		return next(
			(row for row in body.get("subscriptions") or [] if row.get("environment") == self.environment),
			None,
		)

	# ------------------------------------------------------------------ entries

	def _find_held(self, model: dict) -> dict | None:
		"""The entry Tronstride already holds for our number: what a retry after a lost answer finds."""
		window = mapping.listing_window(model["issue_date"])
		for row in self._entries({"type": "OUTBOUND"}, window):
			if mapping.entry_number(row) == model["number"]:
				return row

		return None

	def _entries(self, params: dict, window: tuple[str, str]):
		"""Every row of the entry listing for the company, a page at a time. The rows are the whole
		entries, under `einvoiceEntryResponseDTOS`, with the count in `meta`."""
		page = 0
		while True:
			body = self._request(
				"GET",
				"/eInvoiceEntry",
				params={
					**params,
					"companyId": self.company_id,
					"environment": self.environment,
					"startDate": window[0],
					"endDate": window[1],
					"page": page,
					"perPage": PAGE_SIZE,
				},
			)
			yield from body.get("einvoiceEntryResponseDTOS") or []
			page += 1
			meta = body.get("meta") or {}
			if page * PAGE_SIZE >= cint(meta.get("totalCount")):
				return

	def _result(self, entry_id: int, entry: dict) -> SubmitResult:
		status, detail = mapping.map_status(entry)
		return SubmitResult(
			provider_reference=str(entry_id),
			status=status,
			detail=detail,
			raw_response=frappe.as_json(entry),
		)

	def _inbound_xml(self, entry_id: int) -> bytes | None:
		"""The received document, or None while Tronstride does not have it ready: it is fetched on a
		later poll."""
		try:
			return unwrap_document(self._download(f"/print/orgxml/{entry_id}", {"fileName": INBOUND_FILE}))
		except ProviderRejectedError:
			return None

	# ------------------------------------------------------------------ connection

	@property
	def company_id(self) -> int:
		company_id = cint(self.config.client_id)
		if not company_id:
			raise ProviderEnvironmentError(
				_("Client ID must be the Tronstride company ID, a number from GET /companies.")
			)

		return company_id

	@property
	def environment(self) -> str:
		return ENVIRONMENTS.get(self.config.environment, "SANDBOX")

	@property
	def timeout(self) -> int:
		return cint(self.config.extra.get("timeout")) or 60

	def _request(self, method: str, path: str, **kwargs) -> dict:
		"""One call that returns the parsed body. Timeouts, throttling and server errors are transient,
		so they raise errors the pipeline retries; other refusals are final."""
		response = self._send(method, path, **kwargs)
		self._check(response)
		try:
			body = response.json()
		except ValueError as e:
			raise ServiceProviderError(
				_("Tronstride answered with something that is not JSON (HTTP {0})").format(
					response.status_code
				)
			) from e

		# A refusal can arrive as a 200 with `success: false`, as the XML endpoints do.
		if isinstance(body, dict) and body.get("success") is False:
			self._refuse(body, _("Tronstride refused the request"))

		return body

	def _download(self, path: str, params: dict) -> bytes:
		"""A file. A JSON answer is a refusal, never the file, even with a 200."""
		response = self._send("GET", path, params=params)
		self._check(response)
		if "json" in (response.headers.get("Content-Type") or "").lower():
			self._refuse(response.json(), _("Tronstride did not return the file"))

		return response.content

	def _send(self, method: str, path: str, **kwargs):
		headers = {"X-API-KEY": self.config.client_secret}
		url = f"{self.config.endpoint_url.rstrip('/')}{path}"
		try:
			return requests.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
		except requests.Timeout as e:
			raise GatewayTimeoutError(_("Tronstride did not answer in time")) from e
		except requests.ConnectionError as e:
			raise ServiceProviderError(_("Could not reach Tronstride: {0}").format(str(e)[:200])) from e

	@staticmethod
	def _check(response) -> None:
		status = response.status_code
		if status == 429:
			raise ServiceProviderLimitExceededError(_("Tronstride is rate limiting this key"))
		if status >= 500:
			raise ServiceProviderError(_("Tronstride failed with HTTP {0}").format(status))
		if status in (401, 403):
			# Not a final rejection: that would mark the invoice Rejected for good, and it is only the
			# key or the company id that is wrong. It is retried and can be retried by hand once fixed.
			raise ServiceProviderError(
				_("Tronstride refused the key (HTTP {0}). Check the key and the company id.").format(status)
			)
		if status >= 400:
			try:
				body = response.json()
			except ValueError:
				body = None

			TronstrideASP._refuse(body, f"HTTP {status}")

	@staticmethod
	def _refuse(body, fallback: str):
		"""Raise a refusal: final, unless it is about the account (see ACCOUNT_ERRORS)."""
		text = mapping.problems(body) or fallback
		if isinstance(body, dict) and body.get("errorKey") in ACCOUNT_ERRORS:
			raise ServiceProviderLimitExceededError(text)

		raise ProviderRejectedError(text)


def unwrap_document(content: bytes) -> bytes:
	"""The invoice or credit note inside the Peppol envelope (`StandardBusinessDocument`) that
	Tronstride keeps it in. Anything else is returned as it came, for the parser to refuse."""
	try:
		root = etree.fromstring(content)
	except etree.XMLSyntaxError:
		return content

	documents = {f"{{{ROOTS['Invoice']}}}Invoice", f"{{{ROOTS['CreditNote']}}}CreditNote"}
	inner = next((child for child in root if child.tag in documents), None)
	return content if inner is None else etree.tostring(inner, xml_declaration=True, encoding="UTF-8")
