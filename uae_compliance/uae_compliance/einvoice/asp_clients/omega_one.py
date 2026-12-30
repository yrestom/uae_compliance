"""Adapter for the Omega One partner API.

Omega One is a front end to TallyPrime: it takes the invoice's fields as JSON, checks them, numbers and
posts them, and queues them for Tally, which issues the e-invoice. Behaviour follows its OpenAPI
specification (v1.2); check it against the sandbox once that is available.

- One key per company, sent as `X-Omega-Key`. Settings, in UAE Compliance Settings: Endpoint URL (the
  full API base, `https://one.omegainfosystems.net/ords/omega/api/v1`; the host alone answers 404 for
  every call) and Client Secret (the key). Extra Configuration takes `inbound_days` (default 30) and
  `timeout` in seconds (default 60).
- Invoices name a customer and items that must exist in Omega One, so they are found by TRN and by
  name, and made when missing.
- An invoice is made as a draft, its totals are compared with ours, and only then posted: a posted
  document is final. Our number goes in `reference`, which is how a retry finds the document.
- A document is addressed by "<collection>/<id>" (`sales-invoices/12`, `credit-notes/13`).
- Omega One answers before Tally does, so a document is Submitted until its `tallyStatus` is `sent`."""

import uuid
from datetime import timedelta

import frappe
import requests
from frappe import _
from frappe.utils import cint, now_datetime

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.uae_compliance.constants.einvoice import (
	DIRECTION_OUTBOUND,
	STATUS_PENDING_SUBMISSION,
	STATUS_SUBMITTED,
	SUBMIT_PENDING_STATUSES,
)
from uae_compliance.uae_compliance.einvoice.asp_client import (
	ASPClient,
	InboundDocument,
	OutgoingDocument,
	StatusResult,
	SubmitResult,
)
from uae_compliance.uae_compliance.einvoice.asp_clients import omega_one_mapping as mapping
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.registry import register_provider

PAGE_SIZE = 50  # the most Omega One allows: a larger limit is refused with 400
INVOICES = "sales-invoices"
CREDIT_NOTES = "credit-notes"
WEBHOOK_EVENTS = ["document.sent", "document.failed", "purchase_invoice.received"]


@register_provider
class OmegaOneASP(ASPClient):
	name = "Omega One"
	required_settings = ("endpoint_url", "client_secret")

	# ------------------------------------------------------------------ the interface

	def _check_credentials(self) -> None:
		self._request("GET", "/ping")

	def submit(self, document: OutgoingDocument, idempotency_key: str) -> SubmitResult:
		model = document.model
		collection = CREDIT_NOTES if model.get("credit_note") else INVOICES
		held = self._find_held(model, collection)
		if held and held.get("status") != "draft":
			return self._status_result(held, held).as_submission(
				f"{collection}/{held['id']}", _("Already held by Omega One")
			)

		draft = held or self._make_draft(model, collection, idempotency_key)
		if difference := mapping.totals_differ(model, draft):
			raise ProviderRejectedError(
				_("Omega One's figures differ from the invoice, so it was not posted: {0}.").format(
					difference
				)
			)

		posted = self._request("POST", f"/{collection}/{draft['id']}/post", key=f"{idempotency_key}-post")
		return SubmitResult(
			provider_reference=f"{collection}/{draft['id']}",
			status=STATUS_SUBMITTED,
			processing_details="Processing",
			detail=_("Posted in Omega One as {0}").format(posted["data"].get("number") or draft["id"]),
			raw_response=frappe.as_json(posted),
		)

	def get_status(self, provider_reference: str) -> StatusResult:
		body = self._request("GET", f"/{provider_reference}")
		return self._status_result(body["data"], body)

	@staticmethod
	def _status_result(document: dict, body: dict) -> StatusResult:
		status, detail = mapping.map_status(document)
		result = StatusResult(status=status, detail=detail, raw_response=frappe.as_json(body))
		tally = document.get("tallyStatus")
		if tally == "failed":
			result.processing_details = "Correction Required"
			result.action_required = True
		elif tally == "sent":
			result.processing_details = {
				"waiting": "Awaiting Confirmation",
				"accepted": "Delivery Confirmed",
				"reported": "Tax Reporting Confirmed",
				None: "Processing",
			}.get(document.get("einvoiceStatus"))
		elif tally == "queued":
			result.processing_details = "Processing"
		return result

	def fetch_inbound(self, known_references: set[str] | None = None) -> list[InboundDocument]:
		"""The purchase invoices received in the last `inbound_days` days that are not logged yet. The
		list has no lines, so each new one is fetched for their number."""
		known = known_references or set()
		since = now_datetime() - timedelta(days=cint(self.config.extra.get("inbound_days")) or 30)
		documents = []
		for row in self._pages("/purchase-invoices", {"receivedSince": mapping.omega_time(since)}):
			reference = str(row["id"])
			if reference in known:
				continue

			detail = self._request("GET", f"/purchase-invoices/{row['id']}")["data"]
			documents.append(
				InboundDocument(
					provider_reference=reference,
					model=mapping.inbound_model(row, len(detail.get("lines") or [])),
				)
			)

		return documents

	def register_webhook(self, url: str) -> tuple[str, str]:
		"""Make Omega One call `url`. The signing secret is only shown when it is made, so a webhook we
		already have for the address gets a new one instead of a second webhook being added."""
		webhook = {"url": url, "events": WEBHOOK_EVENTS, "isActive": True}
		held = next((hook for hook in self._pages("/webhooks", {}) if hook["url"] == url), None)
		if held:
			self._request("PUT", f"/webhooks/{held['id']}", json=webhook)
			saved = self._request("POST", f"/webhooks/{held['id']}/rotate-secret")["data"]
		else:
			saved = self._request("POST", "/webhooks", json={"name": "UAE Compliance", **webhook})["data"]

		return saved["signingSecret"], self._test_webhook(saved["id"])

	def _test_webhook(self, webhook_id: int) -> str:
		"""Omega One's test call, as text. A test that cannot be made is reported, not raised: the secret
		was already changed at Omega One, so the caller must still get it to keep it."""
		try:
			tested = self._request("POST", f"/webhooks/{webhook_id}/test")["data"]
		except Exception as e:
			return _("the test call could not be made ({0})").format(str(e)[:200])

		return f"{tested.get('result')}: {tested.get('message') or ''}".strip()

	# ------------------------------------------------------------------ making documents

	def _make_draft(self, model: dict, collection: str, idempotency_key: str) -> dict:
		if collection == CREDIT_NOTES:
			return self._make_credit_note(model, idempotency_key)

		customer_id = self._customer_id(model["buyer"])
		for line in model["lines"]:
			self._ensure_item(line)

		payload = mapping.invoice_payload(model, customer_id)
		return self._request("POST", f"/{INVOICES}", json=payload, key=idempotency_key)["data"]

	def _make_credit_note(self, model: dict, idempotency_key: str) -> dict:
		number = model["credit_note"]["preceding_number"]
		if not number:
			raise ProviderRejectedError(
				_("Omega One requires an original invoice and cannot issue a standalone volume discount.")
			)
		original = self._find_by_reference(INVOICES, number)
		if not original:
			if self._awaits_sending(number):
				# Its own send is only waiting for its turn: this one follows, so it is not refused.
				raise ServiceProviderError(
					_("Invoice {0} has not reached Omega One yet, so this credit note waits for it.").format(
						number
					)
				)

			raise ProviderRejectedError(_("Omega One has no invoice {0} to credit.").format(number))

		original = self._request("GET", f"/{INVOICES}/{original['id']}")["data"]
		try:
			lines = mapping.credit_lines(model, original)
		except ValueError as e:
			raise ProviderRejectedError(str(e)) from e

		payload = mapping.credit_note_payload(model, lines)
		return self._request(
			"POST", f"/{INVOICES}/{original['id']}/credit-note", json=payload, key=idempotency_key
		)["data"]

	def _awaits_sending(self, number: str) -> bool:
		"""Whether the invoice we are to credit is logged and not sent yet."""
		return bool(
			frappe.db.exists(
				"UAE E-Invoice Log",
				{
					"direction": DIRECTION_OUTBOUND,
					"reference_doctype": "Sales Invoice",
					"reference_name": number,
					"status": ["in", (*SUBMIT_PENDING_STATUSES, STATUS_PENDING_SUBMISSION)],
				},
			)
		)

	def _find_held(self, model: dict, collection: str) -> dict | None:
		"""The document Omega One already holds for our number: what a retry after a lost answer, or
		after a draft that was not posted, finds. Idempotency keys only last a day."""
		return self._find_by_reference(collection, model["number"])

	def _find_by_reference(self, collection: str, number: str) -> dict | None:
		for row in self._pages(f"/{collection}", {"search": number}):
			# Our number is the `reference` of what we made. Omega One's own `number` only stands for a
			# document made without one, never for another system's document that happens to share it.
			if row.get("reference") == number or (not row.get("reference") and row.get("number") == number):
				return row

		return None

	# ------------------------------------------------------------------ masters

	def _customer_id(self, buyer: dict) -> int:
		"""The customer in Omega One: found by TRN, else by name, else made."""
		for term in [term for term in (buyer.get("trn"), buyer["legal_name"]) if term]:
			for row in self._pages("/customers", {"search": term}):
				if term == row.get("trn"):
					return row["id"]

				if term == row["name"]:
					if buyer.get("trn") and row.get("trn") and row["trn"] != buyer["trn"]:
						raise ProviderRejectedError(
							_("Omega One has a customer named {0} with another TRN ({1}), not {2}.").format(
								row["name"], row["trn"], buyer["trn"]
							)
						)

					return row["id"]

		made = self._request("POST", "/customers", json=mapping.party_payload(buyer))
		return made["data"]["id"]

	def _ensure_item(self, line: dict) -> None:
		if any(row["name"] == line["name"] for row in self._pages("/items", {"search": line["name"]})):
			return

		self._request("POST", "/items", json=mapping.item_payload(line))

	# ------------------------------------------------------------------ connection

	@property
	def timeout(self) -> int:
		return cint(self.config.extra.get("timeout")) or 60

	def _pages(self, path: str, params: dict):
		"""Every row of a listing, a page at a time."""
		offset = 0
		while True:
			body = self._request("GET", path, params={**params, "limit": PAGE_SIZE, "offset": offset})
			yield from body["data"]
			if not (body.get("paging") or {}).get("hasMore"):
				return

			offset += PAGE_SIZE

	def _request(self, method: str, path: str, key: str | None = None, **kwargs) -> dict:
		"""One call that returns the parsed body. Timeouts, throttling and server errors are transient,
		so they raise errors the pipeline retries; other refusals are final."""
		headers = {"X-Omega-Key": self.config.client_secret}
		if key:
			# Omega One wants a UUID; the same text always gives the same one.
			headers["Idempotency-Key"] = str(uuid.uuid5(uuid.NAMESPACE_URL, key))

		url = f"{self.config.endpoint_url.rstrip('/')}{path}"
		try:
			response = requests.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
		except requests.Timeout as e:
			raise GatewayTimeoutError(_("Omega One did not answer in time")) from e
		except requests.ConnectionError as e:
			raise ServiceProviderError(_("Could not reach Omega One: {0}").format(str(e)[:200])) from e

		return self._body(response)

	@staticmethod
	def _body(response) -> dict:
		status = response.status_code
		if status == 429:
			raise ServiceProviderLimitExceededError(_("Omega One is rate limiting this key"))
		if status >= 500:
			raise ServiceProviderError(_("Omega One failed with HTTP {0}").format(status))

		try:
			body = response.json()
		except ValueError as e:
			raise ServiceProviderError(
				_("Omega One answered with something that is not JSON (HTTP {0})").format(status)
			) from e

		if status in (401, 403):
			raise ServiceProviderError(
				_(
					"Omega One refused the key (HTTP {0}). A key needs the scope of the call it makes, "
					"such as `webhooks:manage` for webhooks."
				).format(status)
			)
		error = body.get("error") or {}
		if status == 422 and error.get("code") == "HOST_NOT_OPEN":
			raise ProviderRejectedError(
				_("Omega One may not call this site yet: ask Omega to open its host. ({0})").format(
					mapping.problems(error)
				)
			)
		if status >= 400:
			raise ProviderRejectedError(mapping.problems(body.get("error") or {}) or f"HTTP {status}")

		return body
