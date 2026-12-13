"""The interface every Accredited Service Provider (ASP) adapter implements.

A company sends its e-invoices through one ASP, which signs them, sends them over the Peppol network
and reports them to the FTA. The ASPs differ in transport, authentication and response format, so
everything provider specific lives in an adapter: the app builds and validates the PINT AE XML itself
and talks to a provider only through this interface, with statuses normalized to
uae_compliance.constants.einvoice."""

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import wraps

import frappe
from frappe import _

from uae_compliance.exceptions import ServiceProviderError
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError


@dataclass
class ProviderConfig:
	"""What an adapter is configured with, from UAE Compliance Settings."""

	company: str
	environment: str
	endpoint_url: str = ""
	client_id: str = ""
	client_secret: str = ""
	extra: dict = field(default_factory=dict)


@dataclass
class OutgoingDocument:
	"""A document ready to send, in both forms providers ask for: the PINT AE XML, and the same
	invoice as plain data (see PintAEBuilder.build_all) for providers whose API takes the invoice's
	fields rather than a document. Both carry the same figures."""

	number: str
	uuid: str
	xml: bytes
	model: dict
	metadata: dict = field(default_factory=dict)


@dataclass
class SubmitResult:
	provider_reference: str
	status: str
	detail: str = ""
	raw_response: str = ""


@dataclass
class StatusResult:
	status: str
	detail: str = ""
	raw_response: str = ""


@dataclass
class InboundDocument:
	"""An e-invoice received for the company, as delivered by the provider: a PINT AE XML document,
	or for providers that hand over the invoice's fields instead, a model with the keys of
	`inbound.parse_document` (kind, type_code, number, uuid, issue_date, currency, seller_*, buyer_*,
	tax_total, payable, lines)."""

	provider_reference: str
	xml: bytes | None = None
	model: dict | None = None


def provider_operation(method):
	"""Keep request frames out of user and worker tracebacks. A refusal can also arrive as data."""

	@wraps(method)
	def call(self, *args, **kwargs):
		try:
			result = method(self, *args, **kwargs)
			if isinstance(result, SubmitResult | StatusResult):
				result.detail = self._redact(result.detail)
				result.raw_response = self._redact(result.raw_response, encoded=True)
			return result
		except (ServiceProviderError, ProviderRejectedError) as error:
			failure = type(error)(self._redact(str(error)))
		except Exception:
			failure = frappe.ValidationError(
				_("Unexpected response from {0} for {1}. Check the provider settings and try again.").format(
					self.name, self.config.company
				)
			)

		# Raising inside the handler would chain the original exception and its request data.
		raise failure

	return call


class ASPClient(ABC):
	"""Raise ServiceProviderError (or a subclass) for a failure worth retrying, such as a timeout or
	a rate limit, and ProviderRejectedError when the provider refuses the document for good."""

	#: Registry name, shown in UAE Compliance Settings.
	name: str = ""
	#: Settings the adapter cannot work without; checked when the settings are saved.
	required_settings: tuple[str, ...] = ()

	def __init__(self, config: ProviderConfig):
		# An operation can use both a cached token and its replacement.
		self._credentials = {config.client_secret}
		self.config = config

	@abstractmethod
	def submit(self, document: OutgoingDocument, idempotency_key: str) -> SubmitResult:
		"""Send a document. Use whichever form the provider takes. Sending the same idempotency key
		twice must not create a second invoice at the provider."""

	@abstractmethod
	def get_status(self, provider_reference: str) -> StatusResult:
		"""The current normalized status of a submitted document."""

	def fetch_inbound(self, known_references: set[str] | None = None) -> list[InboundDocument]:
		"""Documents received for the company. `known_references` are the provider references already
		logged, which an adapter can skip instead of fetching their details again. Not every provider
		supports receiving."""
		return []

	def validate_credentials(self) -> None:
		"""Raise if the configured credentials do not work."""
		return None

	def register_webhook(self, url: str) -> tuple[str, str]:
		"""Have the provider call `url` when a document changes. Returns the secret its calls are signed
		with, and the result of the provider's own test call. Not every provider has webhooks."""
		raise NotImplementedError

	def _redact(self, text: str, *, encoded: bool = False) -> str:
		"""Mask echoed credentials in diagnostics only. Leave the invoice and its reference intact."""
		if not text:
			return text
		for value in sorted(filter(None, self._credentials), key=len, reverse=True):
			if encoded:
				value = json.dumps(value)[1:-1]
			text = text.replace(value, "********")
		return text

	def _log_inbound_failure(self, reference: str, error: ServiceProviderError) -> None:
		frappe.log_error(
			title=_("{0} inbound invoice failed: {1}").format(self.name, self._redact(str(reference))),
			message=_("Could not fetch the invoice for {0}. The next fetch will retry it. {1}").format(
				self.config.company, self._redact(str(error))
			),
		)
