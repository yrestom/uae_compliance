"""Tronstride's notices to us: a signed call that an invoice changed, its documents are ready, or an
invoice arrived.

A notice only makes us look: a document is checked as the scheduler would check it, and received
invoices are fetched as the scheduler would fetch them. The calls are idempotent, which is why a
repeated notice does no harm.

Tronstride signs the events with the subscription's secret, and checks the endpoint when the
subscription is made by sending a challenge that the endpoint must sign with the same secret."""

import hashlib
import hmac
import json
import re
import time

import frappe
from frappe import _
from frappe.utils import cint, get_url
from frappe.utils.password import get_decrypted_password, set_encrypted_password

from uae_compliance.exceptions import ServiceProviderError
from uae_compliance.uae_compliance.constants.einvoice import STATUS_FAILED, STATUS_GENERATED, STATUS_INVALID
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.registry import get_client

SETTING = "UAE E-Invoice Company Setting"
LOG = "UAE E-Invoice Log"
PROVIDER = "Tronstride"
MAX_AGE = 300  # seconds a notice may differ from our clock
OUTBOUND_EVENTS = ("invoice.status_updated", "invoice.document_ready")
# What Tronstride's challenges look like. A signed challenge must never be able to pass for a signed
# event, which is "<timestamp>.<body>": no challenge has a dot, and this refuses any that does.
CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
METHOD = "uae_compliance.uae_compliance.einvoice.asp_clients.tronstride_webhook.receive"


def valid_signature(secret: str, header: str | None, body: bytes, now: float | None = None) -> bool:
	"""`X-Aigentrix-Signature` is `t=<timestamp>,v1=<hex>`, where the hex is the HMAC-SHA256 of
	`<timestamp>.<raw body>`."""
	parts = dict(part.partition("=")[::2] for part in (header or "").split(",") if "=" in part)
	try:
		if abs((now if now is not None else time.time()) - int(parts.get("t"))) > MAX_AGE:
			return False
	except (TypeError, ValueError):
		return False

	wanted = _sign(secret, parts["t"].encode() + b"." + body)
	return hmac.compare_digest(wanted, parts.get("v1") or "")


# Guest on purpose: Tronstride has no session. Nothing is queued before the signature has been checked
# against the secret of the row the address names.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
def receive(setting: str | None = None):
	"""The address Tronstride calls. `setting` is the company row the subscription was made for, which
	has the secret to check the signature with."""
	row = frappe.db.get_value(SETTING, setting, ["company", "provider", "enabled", "client_id"], as_dict=True)
	if not row or row.provider != PROVIDER or not row.enabled:
		frappe.local.response["http_status_code"] = 410
		return {"status": "gone"}

	secret = get_decrypted_password(SETTING, setting, "webhook_secret", raise_exception=False)
	body = frappe.request.get_data()
	notice = _notice(body)
	if notice.get("eventType") == "webhook.verification":
		return _answer_challenge(secret, notice)

	if not secret or not valid_signature(secret, frappe.get_request_header("X-Aigentrix-Signature"), body):
		frappe.local.response["http_status_code"] = 401
		return {"status": "refused"}

	event_id = notice.get("eventId")
	key = f"tronstride_event:{setting}:{event_id}"
	if event_id and frappe.cache().get_value(key):
		return {"status": "already handled"}

	_queue(row, notice)
	# After the work is queued: an event whose queuing failed must be handled when Tronstride retries it.
	if event_id:
		frappe.cache().set_value(key, 1, expires_in_sec=86400)

	return {"status": "ok"}


def _answer_challenge(secret: str | None, notice: dict):
	"""Prove that we hold the secret by signing the challenge. Only a challenge of the shape Tronstride
	sends is signed, so this cannot be used to sign anything else."""
	challenge = (notice.get("data") or {}).get("challenge")
	if not secret or not isinstance(challenge, str) or not CHALLENGE.match(challenge):
		frappe.local.response["http_status_code"] = 401
		return {"status": "refused"}

	return {"challenge": challenge, "signature": _sign(secret, challenge.encode())}


def _queue(row, notice: dict) -> None:
	"""Queue the check an event asks for. Events of another company, and the test event, queue nothing."""
	if notice.get("companyId") and cint(notice["companyId"]) != cint(row.client_id):
		return

	event = notice.get("eventType")
	if event == "invoice.received" or notice.get("type") == "INBOUND":
		frappe.enqueue(handle_purchase_invoices, queue="short", company=row.company)
	elif event in OUTBOUND_EVENTS:
		frappe.enqueue(
			handle_document,
			queue="short",
			company=row.company,
			entry_id=notice.get("entryId"),
			number=notice.get("invoiceNumber"),
		)


def _notice(body: bytes) -> dict:
	"""The notice. The body is bytes, which `frappe.parse_json` would hand back unparsed."""
	try:
		parsed = json.loads(body)
	except ValueError:
		return {}

	return parsed if isinstance(parsed, dict) else {}


def _sign(secret: str, content: bytes) -> str:
	return hmac.new(secret.encode(), content, hashlib.sha256).hexdigest()


def handle_document(company: str, entry_id, number: str | None) -> None:
	"""Check the log of the invoice a notice names. A log that never got an answer to its submission is
	submitted again, which finds the entry."""
	from uae_compliance.uae_compliance.einvoice.pipeline import poll_log, retry_log

	# The job runs as the Guest that queued it; the scheduler's own checks run as Administrator too.
	frappe.set_user("Administrator")  # nosemgrep
	filters = {"company": company, "provider": PROVIDER}
	log = (entry_id and frappe.db.get_value(LOG, {**filters, "provider_reference": str(entry_id)})) or (
		number and frappe.db.get_value(LOG, {**filters, "reference_name": number})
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
	"""Where Tronstride is to call: this site, unless the Extra Configuration names another address
	(`webhook_base_url`), as a development site behind a tunnel has. Tronstride only calls a public
	HTTPS address."""
	base = (extra.get("webhook_base_url") or get_url()).rstrip("/")
	return f"{base}/api/method/{METHOD}?setting={setting}"


@frappe.whitelist()
def register_webhook(setting: str) -> str:
	"""Make the subscription for a company row at Tronstride, keep its secret, and have Tronstride
	verify and test the address."""
	frappe.only_for("System Manager")
	row = frappe.get_doc(SETTING, setting)
	client = get_client(row.company)
	secret, _unused = client.register_webhook(
		webhook_url(setting, json.loads(row.extra_config) if row.extra_config else {})
	)
	set_encrypted_password(SETTING, setting, secret, "webhook_secret")
	# Tronstride's verification is a call to this site that needs the secret, and it is another request:
	# it can only read the secret once it has been committed.
	frappe.db.commit()  # nosemgrep
	try:
		tested = client.verify_webhook()
	except (ServiceProviderError, ProviderRejectedError) as error:
		reason = str(error)
	except Exception:
		reason = _("Check the webhook address and try again.")
	else:
		return _("Webhook registered. Tronstride's test call got {0}").format(tested)

	frappe.throw(
		_(
			"The webhook was made and its secret is kept, but Tronstride could not verify the address: {0}"
		).format(reason),
		title=_("Webhook Not Verified"),
	)
