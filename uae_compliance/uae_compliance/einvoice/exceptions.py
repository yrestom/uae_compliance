import frappe

from uae_compliance.exceptions import ServiceProviderError


class EInvoiceError(frappe.ValidationError):
	"""An invoice cannot be turned into a valid e-invoice."""


class EInvoiceNotSupportedError(EInvoiceError):
	"""The invoice uses something this app cannot yet express in PINT AE."""


class ProviderRejectedError(EInvoiceError):
	"""The provider refused the document for good. Retrying the same document will not help."""


class ProviderEnvironmentError(ServiceProviderError):
	"""A safe, local explanation of why the environment check stopped a write before it began."""
