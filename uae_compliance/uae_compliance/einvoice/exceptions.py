import frappe
import requests
from frappe import _
from frappe.utils import escape_html

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)


class EInvoiceError(frappe.ValidationError):
	"""An invoice cannot be turned into a valid e-invoice."""


class EInvoiceNotSupportedError(EInvoiceError):
	"""The invoice uses something this app cannot yet express in PINT AE."""


class ProviderRejectedError(EInvoiceError):
	"""The provider refused the document for good. Retrying the same document will not help."""


class ProviderEnvironmentError(ServiceProviderError):
	"""A safe, local explanation of a failed provider environment check."""


def provider_error_message(error: Exception | None) -> str:
	"""Only local environment errors have displayable text. Provider replies can echo secrets."""
	if isinstance(error, ProviderEnvironmentError):
		return escape_html(str(error))
	cause = error.__cause__ if isinstance(error, ServiceProviderError) else error
	if isinstance(error, GatewayTimeoutError) or isinstance(cause, requests.Timeout):
		return _("The provider did not respond in time. Try again later.")
	if isinstance(error, ServiceProviderLimitExceededError):
		return _("The provider has limited requests for this account. Try again later.")
	if isinstance(cause, requests.ConnectionError):
		return _("Could not reach the provider. Check the connection and try again.")
	return _(
		"Run Test Connection in UAE Compliance Settings and try again. If the problem continues, ask your administrator to check Error Log."
	)
