"""Omega One's notices to us: a signed call that a document changed or a purchase invoice arrived.

A notice carries no more than the names of the record, so it only makes us look: a document is checked
as the scheduler would check it, and received invoices are fetched as the scheduler would fetch them.
The calls are idempotent, which is why a repeated notice does no harm."""

import hashlib
import hmac
import json
import time

import frappe
from frappe import _
from frappe.utils import get_url
from frappe.utils.password import get_decrypted_password, set_encrypted_password

from uae_compliance.uae_compliance.constants.einvoice import STATUS_FAILED, STATUS_GENERATED, STATUS_INVALID
from uae_compliance.uae_compliance.einvoice.registry import get_webhook_client

SETTING = "UAE E-Invoice Company Setting"
LOG = "UAE E-Invoice Log"
PROVIDER = "Omega One"
MAX_AGE = 300  # seconds a notice may differ from our clock
COLLECTIONS = {"sales_invoice": "sales-invoices", "credit_note": "credit-notes"}
METHOD = "uae_compliance.uae_compliance.einvoice.asp_clients.omega_one_webhook.receive"


def valid_signature(
	secret: str, timestamp: str, signature: str, body: bytes, now: float | None = None
) -> bool:
	"""Omega One signs `<timestamp>.<raw body>` with HMAC-SHA256 and sends `sha256=<hex>`."""
	try:
		if abs((now if now is not None else time.time()) - int(timestamp)) > MAX_AGE:
			return False
	except (TypeError, ValueError):
		return False

	wanted = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
	return hmac.compare_digest(wanted, (signature or "").removeprefix("sha256="))


# Guest on purpose: Omega One has no session. Nothing is queued before the signature has been checked
# against the secret of the row the address names.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
def receive(setting: str | None = None):
	"""The address Omega One calls. `setting` is the company row the webhook was made for, which has the
	secret to check the signature with."""
	row = frappe.db.get_value(SETTING, setting, ["company", "provider", "enabled"], as_dict=True)
	if not row or row.provider != PROVIDER or not row.enabled:
		# Gone: Omega One stops retrying.
		frappe.local.response["http_status_code"] = 410
		return {"status": "gone"}

	secret = get_decrypted_password(SETTING, setting, "webhook_secret", raise_exception=False)
	body = frappe.request.get_data()
	if not secret or not valid_signature(
		secret,
		frappe.get_request_header("X-Omega-Timestamp"),
		frappe.get_request_header("X-Omega-Signature"),
		body,
	):
		frappe.local.response["http_status_code"] = 401
		return {"status": "refused"}

	event = frappe.get_request_header("X-Omega-Event") or ""
	delivery = frappe.get_request_header("X-Omega-Delivery")
	key = f"omega_one_delivery:{setting}:{delivery}"
	if delivery and frappe.cache().get_value(key):
		return {"status": "already handled"}

	data = _data(body)
	if event.startswith("document."):
		frappe.enqueue(handle_document, queue="short", company=row.company, data=data)
	elif event == "purchase_invoice.received":
		frappe.enqueue(handle_purchase_invoices, queue="short", company=row.company)

	# After the work is queued: a delivery whose queuing failed must be handled when Omega One retries it.
	if delivery:
		frappe.cache().set_value(key, 1, expires_in_sec=86400)

	return {"status": "ok"}


def _data(body: bytes) -> dict:
	"""The `data` of a notice. The body is bytes, which `frappe.parse_json` would hand back unparsed."""
	try:
		parsed = json.loads(body)
	except ValueError:
		return {}

	data = parsed.get("data") if isinstance(parsed, dict) else None
	return data if isinstance(data, dict) else {}


def handle_document(company: str, data: dict) -> None:
	"""Check the log of the document a notice names. A log that never got an answer to its submission
	(the posting was refused, or the answer was lost) is submitted again, which finds the document."""
	from uae_compliance.uae_compliance.einvoice.pipeline import poll_log, retry_log

	# The job runs as the Guest that queued it; the scheduler's own checks run as Administrator too.
	frappe.set_user("Administrator")  # nosemgrep
	reference = f"{COLLECTIONS.get(data.get('type'), '')}/{data.get('id')}"
	filters = {"company": company, "provider": PROVIDER}
	log = frappe.db.get_value(LOG, {**filters, "provider_reference": reference}) or frappe.db.get_value(
		LOG, {**filters, "reference_name": data.get("reference")}
	)
	if not log:
		return

	status = frappe.db.get_value(LOG, log, "status")
	if status in (STATUS_GENERATED, STATUS_FAILED, STATUS_INVALID):
		retry_log(log)
	else:
		poll_log(log)

	frappe.db.commit()  # nosemgrep


def handle_purchase_invoices(company: str) -> None:
	from uae_compliance.uae_compliance.einvoice.inbound import receive_one_at_a_time

	# The job runs as the Guest that queued it; the scheduler's own checks run as Administrator too.
	frappe.set_user("Administrator")  # nosemgrep
	receive_one_at_a_time(company)


def webhook_url(setting: str, extra: dict) -> str:
	"""Where Omega One is to call: this site, unless the Extra Configuration names another address
	(`webhook_base_url`), as a development site behind a tunnel has."""
	base = (extra.get("webhook_base_url") or get_url()).rstrip("/")
	return f"{base}/api/method/{METHOD}?setting={setting}"


@frappe.whitelist()
def register_webhook(setting: str) -> str:
	"""Make the webhook for a company row at the provider and keep its secret."""
	frappe.only_for("System Manager")
	client = get_webhook_client(setting, PROVIDER)
	secret, tested = client.register_webhook(webhook_url(setting, client.config.extra))
	set_encrypted_password(SETTING, setting, secret, "webhook_secret")
	return _("Webhook registered. Omega One's test call: {0}").format(tested)
