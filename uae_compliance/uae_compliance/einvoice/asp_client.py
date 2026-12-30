"""The interface every Accredited Service Provider (ASP) adapter implements.

A company sends its e-invoices through one ASP, which signs them, sends them over the Peppol network
and reports them to the FTA. The ASPs differ in transport, authentication and response format, so
everything provider specific lives in an adapter: the app builds and validates the PINT AE XML itself
and talks to a provider only through this interface, with statuses normalized to
uae_compliance.constants.einvoice."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import urlsplit

from frappe import _

from uae_compliance.uae_compliance.einvoice.exceptions import ProviderEnvironmentError

# Stored Select values shared by provider results and the inclusive report filters.
AWAITING_BUYER = "Awaiting Buyer Provider Confirmation"
AWAITING_FTA = "Awaiting FTA Confirmation"
AWAITING_BOTH = "Awaiting Buyer Provider and FTA Confirmation"
REPORT_RECEIVED = "Report Received — Awaiting Final Confirmation"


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
	processing_details: str | None = None
	action_required: bool | None = None


@dataclass
class StatusResult:
	status: str
	detail: str = ""
	raw_response: str = ""
	processing_details: str | None = None
	# A separate problem may need attention even while the document is still in progress.
	action_required: bool | None = None

	def as_submission(self, reference: str, fallback_detail: str = "") -> SubmitResult:
		"""Keep the same evidence when submission finds an invoice already held by the provider."""
		return SubmitResult(
			provider_reference=reference,
			status=self.status,
			detail=self.detail or fallback_detail,
			raw_response=self.raw_response,
			processing_details=self.processing_details,
			action_required=self.action_required,
		)


@dataclass
class InboundDocument:
	"""An e-invoice received for the company, as delivered by the provider: a PINT AE XML document,
	or for providers that hand over the invoice's fields instead, a model with the keys of
	`inbound.parse_document` (kind, type_code, number, uuid, issue_date, currency, seller_*, buyer_*,
	tax_total, payable, lines)."""

	provider_reference: str
	xml: bytes | None = None
	model: dict | None = None
	# Source lines and payment figures belong to the work document, outside the log payload.
	preparation: dict = field(default_factory=dict)


class ASPClient(ABC):
	"""Raise ServiceProviderError (or a subclass) for a failure worth retrying, such as a timeout or
	a rate limit, and ProviderRejectedError when the provider refuses the document for good."""

	#: Registry name, shown in UAE Compliance Settings.
	name: str = ""
	#: Settings the adapter cannot work without; checked when the settings are saved.
	required_settings: tuple[str, ...] = ()
	#: Only hosts confirmed for this provider. A custom endpoint may have no known environment.
	environment_hosts: ClassVar[dict[str, str]] = {}
	require_known_sandbox = False

	def __init__(self, config: ProviderConfig):
		self.config = config
		self.inbound_failures = 0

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
		supports receiving. Adapters that skip failed detail requests count them in
		`inbound_failures` for this fetch."""
		return []

	def validate_environment(self) -> bool:
		"""True for a verified match, False if unsupported. A mismatch or a failed check must stop the call."""
		if not self.environment_hosts:
			return False

		try:
			url = urlsplit(self.config.endpoint_url)
			host = (url.hostname or "").rstrip(".")
			port = url.port
		except ValueError:
			raise ProviderEnvironmentError(_("Check the Endpoint URL for {0}.").format(self.name)) from None

		if url.scheme != "https" or not host or url.username is not None or url.query or url.fragment:
			raise ProviderEnvironmentError(
				_("Enter the HTTPS API base in Endpoint URL for {0}.").format(self.name)
			)

		expected = self.config.environment
		actual = self.environment_hosts.get(host)
		if actual and actual != expected:
			raise ProviderEnvironmentError(
				_(
					"The {0} Endpoint URL is for {1}. UAE Compliance Settings requires {2}. Check the Endpoint URL and Environment."
				).format(self.name, actual, expected)
			)
		if actual and port in (None, 443) and not url.path.strip("/"):
			return True
		if self.require_known_sandbox and expected == "Sandbox":
			raise ProviderEnvironmentError(
				_("The Endpoint URL for {0} must be the approved Sandbox API address.").format(self.name)
			)
		return False

	def validate_credentials(self) -> bool:
		"""Test access and return whether the environment was verified."""
		verified = self.validate_environment()
		self._check_credentials()
		return verified

	def _check_credentials(self) -> None:
		"""Run any access check needed in addition to the environment check."""
		return None

	def register_webhook(self, url: str) -> tuple[str, str]:
		"""Have the provider call `url` when a document changes. Returns the secret its calls are signed
		with, and the result of the provider's own test call. Not every provider has webhooks."""
		raise NotImplementedError
