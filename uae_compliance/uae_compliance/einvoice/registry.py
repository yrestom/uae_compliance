import json

import frappe
from frappe import _
from frappe.utils.password import get_decrypted_password

from uae_compliance.uae_compliance.einvoice.asp_client import ASPClient, ProviderConfig

_PROVIDERS: dict[str, type[ASPClient]] = {}


def register_provider(cls: type[ASPClient]) -> type[ASPClient]:
	"""Class decorator that makes an adapter selectable in UAE Compliance Settings."""
	if not cls.name:
		raise ValueError("A provider adapter needs a name")

	_PROVIDERS[cls.name] = cls
	return cls


def get_provider_names() -> list[str]:
	_load_adapters()
	return sorted(_PROVIDERS)


def get_provider_class(name: str) -> type[ASPClient]:
	_load_adapters()
	if name not in _PROVIDERS:
		frappe.throw(
			_("The e-invoicing provider {0} is not available. Choose one of: {1}").format(
				frappe.bold(name), ", ".join(sorted(_PROVIDERS))
			),
			title=_("Unknown Provider"),
		)

	return _PROVIDERS[name]


def get_company_setting(company: str, *, cached: bool = True):
	"""The enabled UAE Compliance Settings row of a company, if any."""
	get_settings = frappe.get_cached_doc if cached else frappe.get_doc
	settings = get_settings("UAE Compliance Settings")
	for row in settings.companies:
		if row.company == company and row.enabled:
			return row

	return None


def get_client(company: str) -> ASPClient:
	"""The adapter configured for a company, built with its stored settings and credentials."""
	row = get_company_setting(company)
	if not row:
		frappe.throw(
			_("E-invoicing is not enabled for {0} in UAE Compliance Settings.").format(company),
			title=_("E-Invoicing Not Enabled"),
		)

	return build_client(row)


def get_webhook_client(setting: str, provider: str) -> ASPClient:
	"""Register only with the provider saved on the row that will own the webhook secret."""
	row = frappe.get_doc("UAE E-Invoice Company Setting", setting)
	if not row.enabled or row.provider != provider:
		frappe.throw(
			_(
				"Save UAE Compliance Settings with {0} enabled for this company before registering the webhook."
			).format(provider)
		)

	return build_client(row)


def build_client(row) -> ASPClient:
	"""Build the adapter from the same settings row used to select the invoice logs."""
	secret = get_decrypted_password(row.doctype, row.name, "client_secret", raise_exception=False)
	config = ProviderConfig(
		company=row.company,
		environment=row.environment,
		endpoint_url=row.endpoint_url or "",
		client_id=row.client_id or "",
		client_secret=secret or "",
		extra=json.loads(row.extra_config) if row.extra_config else {},
	)
	return get_provider_class(row.provider)(config)


def _load_adapters() -> None:
	# Importing a module registers the adapters in it. New adapters are listed here.
	from uae_compliance.uae_compliance.einvoice.asp_clients import (
		cleartax,
		microvista,
		mock,
		omega_one,
		tronstride,
	)
