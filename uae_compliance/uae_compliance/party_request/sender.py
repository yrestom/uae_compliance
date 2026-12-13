"""Creates the information requests and emails the magic links, in bulk and as reminders."""

import secrets

import frappe
from frappe import _
from frappe.model.naming import getseries
from frappe.query_builder.functions import Count
from frappe.utils import add_days, add_to_date, get_datetime, get_url, now_datetime, today
from frappe.utils.data import cint

from uae_compliance.uae_compliance.party_request.submission import OPEN_STATUSES, split_emails

DOCTYPE = "UAE Party Information Request"
SCOPE_ALL = "All customers"
SCOPE_MISSING = "Customers missing TRN or TIN"
BULK_ROLES = ("System Manager", "Accounts Manager")
CHUNK_SIZE = 500


class DailyLimitReached(frappe.ValidationError):
	pass


class RequestSender:
	"""Sends one customer a link to the public form."""

	def send(self, customer: str) -> str:
		"""Emails the customer a link and returns the request. Throws when nothing can be sent."""
		# Apply the same native customer permissions as the bulk query. Lock the
		# customer even when there is no open request to lock yet.
		contacts = frappe.qb.get_query(
			"Customer",
			fields=["customer_primary_contact"],
			filters={"name": customer, "disabled": 0},
			ignore_permissions=False,
			for_update=True,
		).run(pluck=True)
		if not contacts:
			frappe.throw(_("Choose an enabled customer."))

		recipients = split_emails(contact_email(contacts[0], for_update=True))
		if not recipients:
			frappe.throw(
				_("Customer {0} has no email address in the primary contact.").format(frappe.bold(customer))
			)

		open_request = frappe.db.get_value(
			DOCTYPE,
			{"customer": customer, "status": ["in", OPEN_STATUSES]},
			["name", "status", "recipient_email", "expires_on"],
			as_dict=True,
			for_update=True,
		)
		if open_request:
			if open_request.status == "Submitted" or (
				open_request.recipient_email == recipients[0]
				and open_request.expires_on
				and get_datetime(open_request.expires_on) > now_datetime()
			):
				frappe.throw(
					_("Customer {0} already has an open information request.").format(frappe.bold(customer))
				)
			frappe.db.set_value(DOCTYPE, open_request.name, "status", "Expired")

		reserve_email()
		token = secrets.token_urlsafe(32)
		request = self.create(customer, recipients, token)
		self.mail(request, token)
		return request.name

	def remind(self, request) -> None:
		if not recipient_is_current(request):
			request.db_set("status", "Expired")
			return
		reserve_email()
		self.mail(request, request.get_password("token"), reminder=True)
		request.db_set("reminders_sent", cint(request.reminders_sent) + 1)

	def create(self, customer, recipients, token):
		validity = cint(get_setting("info_request_validity_days"))
		request = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"customer": customer,
				"recipient_email": "; ".join(recipients),
				"token": token,
				"expires_on": add_days(now_datetime(), validity),
				"sent_on": now_datetime(),
			}
		)
		request.flags.from_request_sender = True
		return request.insert()

	def mail(self, request, token: str, reminder: bool = False) -> None:
		customer_name = frappe.db.get_value("Customer", request.customer, "customer_name")
		queued = frappe.sendmail(
			recipients=split_emails(request.recipient_email),
			subject=_("Please complete your customer information form"),
			template="uae_party_information_request",
			args={
				"customer_name": customer_name,
				"link": form_link(request.name, token),
				"expires_on": frappe.utils.format_datetime(request.expires_on),
				"reminder": reminder,
			},
			reference_doctype=DOCTYPE,
			reference_name=request.name,
			redact_message_after_send=True,
		)
		if not queued:
			frappe.throw(_("The information request email could not be queued."))
		request.db_set("last_sent_on", now_datetime())


@frappe.whitelist()
def get_bulk_counts(scope: str) -> dict:
	"""How many customers a bulk send would email, and how many it would skip for want of an email."""
	frappe.only_for(BULK_ROLES)
	to_send = customer_count(scope, with_email=True)
	return {
		"to_send": to_send,
		"without_email": customer_count(scope, with_email=False),
		"daily_room": remaining_today(),
	}


@frappe.whitelist(methods=["POST"])
def send_bulk(scope: str) -> None:
	frappe.only_for(BULK_ROLES)
	frappe.has_permission(DOCTYPE, "create", throw=True)
	total = customer_count(scope, with_email=True)
	if not total or remaining_today() == 0:
		frappe.throw(_("No information requests can be sent today."))
	frappe.enqueue(run_bulk, queue="long", scope=scope, user=frappe.session.user, total=total)


@frappe.whitelist(methods=["POST"])
def send_to_customer(customer: str) -> str:
	if not customer:
		frappe.throw(_("Choose a customer."))
	return RequestSender().send(customer)


def run_bulk(scope: str, user: str, total: int, done: int = 0, failed: list | None = None) -> None:
	"""Sends one chunk, then queues the next, so no job runs long enough to be killed. A customer that
	failed is left out of the later chunks, which would else meet it again."""
	failed = failed or []
	room = remaining_today()
	size = CHUNK_SIZE if room is None else min(CHUNK_SIZE, room)
	sender = RequestSender()
	# A limit of 0 means no limit to the query, so a full day sends no chunk at all.
	customers = eligible_customers(scope, skip=failed, limit=size) if size else []
	for customer in customers:
		try:
			sender.send(customer)
		except DailyLimitReached:
			frappe.db.rollback()
			break
		except Exception:
			frappe.db.rollback()
			failed.append(customer)
			frappe.log_error(title=_("Information request failed for {0}").format(customer))
		else:
			done += 1
		frappe.db.commit()

	left = eligible_customers(scope, skip=failed, limit=1)
	if left and remaining_today() != 0:
		frappe.publish_realtime(
			"progress",
			{
				"percent": done * 100 / max(total, 1),
				"title": _("Sending information requests"),
				"description": _("{0} of {1} sent").format(done, total),
			},
			user=user,
		)
		frappe.enqueue(run_bulk, queue="long", scope=scope, user=user, total=total, done=done, failed=failed)
		return

	remaining = customer_count(scope, with_email=True, skip=failed) if left else 0
	frappe.publish_realtime("msgprint", bulk_summary(done, remaining, failed), user=user)


def bulk_summary(done: int, left: int, failed: list) -> str:
	message = _("Information requests sent: {0}.").format(done)
	if left:
		message += " " + _(
			"The daily email limit was reached. {0} customers are still to be sent: run the action again tomorrow."
		).format(left)

	if failed:
		message += " " + _("Failed requests: {0}. See the Error Log.").format(len(failed))

	return message


def daily_series() -> str:
	return f"UAE-PIR-MAIL-{today()}"


def reserve_email() -> None:
	"""One sequence increment per email, in the same transaction as the queue entry.
	The series lock serializes senders. A failed send rolls back its reservation.
	"""
	limit = cint(get_setting("info_request_daily_limit"))
	number = cint(getseries(daily_series(), 1))
	if limit and number > limit:
		frappe.throw(_("The daily email limit has been reached."), DailyLimitReached)


def remaining_today() -> int | None:
	limit = cint(get_setting("info_request_daily_limit"))
	if not limit:
		return None

	series = frappe.qb.DocType("Series")
	row = frappe.qb.from_(series).select(series.current).where(series.name == daily_series()).run()
	return max(limit - (row[0][0] if row else 0), 0)


def eligible_customers(scope: str, skip: list | tuple = (), limit: int | None = None) -> list[str]:
	"""Enabled customers with no open request, whose primary contact has an email."""
	rows = customer_rows(scope, skip=skip, limit=limit, with_email=True)
	return [row.name for row in rows]


def contact_email(contact, *, for_update=False):
	if contact:
		return frappe.db.get_value("Contact", contact, "email_id", for_update=for_update)


def recipient_is_current(request) -> bool:
	"""Customer.email_id can be stale when someone edits Contact directly."""
	contact = frappe.db.get_value(
		"Customer", {"name": request.customer, "disabled": 0}, "customer_primary_contact"
	)
	return bool(request.recipient_email and request.recipient_email == contact_email(contact))


def customer_query(scope, skip, with_email, fields):
	customer = frappe.qb.DocType("Customer")
	request = frappe.qb.DocType(DOCTYPE)
	contact = frappe.qb.DocType("Contact")
	busy = (
		frappe.qb.from_(request)
		.select(request.customer)
		.where(request.customer.isnotnull())
		.where(
			(request.status == "Submitted")
			| (
				(request.status == "Sent")
				& (request.expires_on > now_datetime())
				& (request.recipient_email == contact.email_id)
			)
		)
	)
	filters = {"disabled": 0}
	if skip:
		filters["name"] = ["not in", skip]

	query = (
		frappe.qb.get_query(
			"Customer",
			filters=filters,
			or_filters=missing_tax_filters(scope),
			fields=fields,
			ignore_permissions=False,
		)
		.left_join(contact)
		.on(customer.customer_primary_contact == contact.name)
		.where(customer.name.notin(busy))
	)
	if with_email is True:
		return query.where(contact.email_id.isnotnull() & (contact.email_id != ""))
	if with_email is False:
		return query.where(contact.email_id.isnull() | (contact.email_id == ""))
	return query


def customer_count(scope: str, with_email: bool, skip=()) -> int:
	return customer_query(scope, skip, with_email, [Count("*")]).run()[0][0]


def customer_rows(scope: str, skip=(), limit=None, with_email: bool | None = None) -> list:
	customer = frappe.qb.DocType("Customer")
	query = customer_query(scope, skip, with_email, ["name"]).orderby(customer.creation, customer.name)
	if limit:
		query = query.limit(limit)
	return query.run(as_dict=True)


def missing_tax_filters(scope: str) -> list:
	if scope == SCOPE_ALL:
		return []

	if scope == SCOPE_MISSING:
		return [["uae_trn", "is", "not set"], ["uae_tin", "is", "not set"]]

	frappe.throw(_("Unknown scope {0}.").format(scope))


def get_setting(fieldname: str):
	"""A single doctype stores no default until it is saved, so an untouched setting reads its default."""
	value = frappe.get_cached_doc("UAE Compliance Settings").get(fieldname)
	if value is None:
		value = frappe.get_meta("UAE Compliance Settings").get_field(fieldname).default

	return value


def form_link(request: str, token: str) -> str:
	return get_url(f"/party-info?request={request}&token={token}", allow_header_override=False)


def process_daily() -> None:
	"""Closes the links that ran out and sends the reminders that are due."""
	frappe.db.set_value(
		DOCTYPE,
		{"status": "Sent", "expires_on": ["<", now_datetime()]},
		"status",
		"Expired",
	)
	# A failed reminder must not undo the expiry of unrelated links.
	frappe.db.commit()
	if cint(get_setting("info_request_max_reminders")):
		send_due_reminders()


def due_requests(filters):
	return frappe.qb.get_query(DOCTYPE, filters=filters, order_by="last_sent_on, name", limit=CHUNK_SIZE).run(
		pluck=True
	)


def send_due_reminders() -> None:
	sender = RequestSender()
	cutoff = add_to_date(now_datetime(), days=-cint(get_setting("info_request_reminder_days")))
	failed = []
	while remaining_today() != 0:
		filters = {
			"status": "Sent",
			"expires_on": [">", now_datetime()],
			"reminders_sent": ["<", cint(get_setting("info_request_max_reminders"))],
			"last_sent_on": ["<=", cutoff],
		}
		if failed:
			filters["name"] = ["not in", failed]
		due = due_requests(filters)
		if not due:
			return

		for name in due:
			try:
				# A customer can submit while this batch is waiting.
				if frappe.db.get_value(DOCTYPE, {**filters, "name": name}, for_update=True):
					sender.remind(frappe.get_doc(DOCTYPE, name, for_update=True))
				else:
					failed.append(name)
			except DailyLimitReached:
				frappe.db.rollback()
				return
			except Exception:
				frappe.db.rollback()
				failed.append(name)
				frappe.log_error(title=_("Information request reminder failed for {0}").format(name))
			frappe.db.commit()
