"""Local, read-only Compliance Dashboard. Each number and its detail share a source and calendar."""

from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import contextmanager
from math import fsum

import frappe
from frappe import _
from frappe.utils import get_system_timezone, getdate, now_datetime

from uae_compliance.uae_compliance.utils.tax_account import is_einvoicing_company
from uae_compliance.uae_compliance.utils.vat_return.period import get_filing_frequency

from . import uae_dashboard_dates as dates
from . import uae_dashboard_rows as source

ACTIVITY = ("activity", "outbound", "inbound", "cleared", "exceptions")
SALES = ("sales", "before", "credits")
MONTHS = ("month_cleared", "month_inbound", "credit_month")
AGE_KEYS = {f"over_{hours}": hours for hours in source.AGE_LIMITS}
WORK = ("action", "progress", "review", "unmatched", "waiting", "timeout", *AGE_KEYS)


@contextmanager
def section(errors, key, message):
	"""Report an unavailable source inline without interrupting independent sections."""
	muted = frappe.flags.mute_messages
	frappe.flags.mute_messages = True
	try:
		yield
	except Exception:
		errors[key] = message
		frappe.logger().exception("Could not load dashboard section %s", key)
	finally:
		frappe.flags.mute_messages = muted


def selection(company, period, from_date, to_date, group_by, compare):
	if compare not in ("off", "directions", "previous"):
		frappe.throw(_("Choose a valid comparison."))
	now = now_datetime()
	companies = frappe.get_list(
		"Company", fields=["name", "default_currency", "uae_tax_group"], order_by="name asc"
	)
	companies = [row for row in companies if is_einvoicing_company(row.name)]
	available = [row.name for row in companies]
	selected = [row for row in companies if not company or row.name == company]
	if company and not selected:
		frappe.throw(_("Choose a company from the list."))
	currencies = {row.name: row.default_currency for row in selected}
	groups = {row.name: row.uae_tax_group for row in selected}
	errors = {}
	owners = []
	vat = warning = None
	with section(errors, "vat", _("VAT filing settings are unavailable.")):
		owners, scope_error = source.filing_companies(groups, currencies, available)
		if scope_error:
			errors["vat"] = scope_error
		periods = {dates.vat_period(now.date(), get_filing_frequency(owner)) for owner in owners}
		if len(periods) == 1:
			vat = periods.pop()
	vat_error = (
		None if vat else _("Select companies with the same known VAT period or use Custom Date Range.")
	)
	if not vat and period in dates.VAT_PERIODS:
		period = "this_month"
		warning = _("VAT periods are unavailable for this selection. Showing This Month.")
	current, previous = dates.period_ranges(now.date(), period, from_date, to_date, vat)
	return frappe._dict(
		now=now,
		companies=available,
		currencies=currencies,
		period=period,
		current=current,
		previous=previous,
		vat_companies=owners,
		warning=warning,
		vat_period_error=vat_error,
		group_by=dates.grouping(group_by, (current[1] - current[0]).days + 1),
		months=dates.month_range(now.date(), 3),
		credit_months=dates.month_range(current[1], 6),
		year=dates.previous_year(now.date()),
		errors=errors,
	)


def period_summary(span):
	return frappe._dict(
		from_date=span[0],
		to_date=span[1],
		sales=None,
		vat=None,
		outbound=None,
		inbound=None,
		cleared=None,
		series=None,
	)


@frappe.whitelist()
@frappe.read_only()
def get_summary(
	company: str = "",
	period: str = "this_month",
	from_date: str | None = None,
	to_date: str | None = None,
	group_by: str = "auto",
	compare: str = "off",
):
	sel = selection(company, period, from_date, to_date, group_by, compare)
	result = period_summary(sel.current)
	result.update(
		company=company,
		companies=sel.companies,
		period=sel.period,
		group_by=sel.group_by,
		compare=compare,
		refreshed_at=sel.now.strftime("%Y-%m-%d %H:%M:%S"),
		timezone=get_system_timezone(),
		errors=sel.errors,
		vat_period_error=sel.vat_period_error,
		warning=sel.warning,
		vat_companies=sel.vat_companies,
		providers=[],
		environments=[],
		statuses=None,
		exceptions=None,
		months=None,
		credit_months=None,
		year=sel.year[0].year,
		year_statuses=None,
		waiting=None,
		work=frappe._dict(
			action=None, progress=None, review=None, unmatched=None, waiting=None, over_24=None, timeout=None
		),
		by_company=[
			frappe._dict(
				company=name,
				currency=currency,
				net=None,
				outbound=None,
				inbound=None,
				action=None,
				review=None,
				share=None,
			)
			for name, currency in sel.currencies.items()
		],
		previous=period_summary(sel.previous),
	)
	if not sel.companies:
		return result
	with section(sel.errors, "sales", _("Sales invoices are unavailable.")):
		sales_summary(sel, result)
	with section(sel.errors, "logs", _("E-invoice logs are unavailable.")):
		log_summary(sel, result)
	with section(sel.errors, "action", _("The invoices needing action report is unavailable.")):
		actions = source.actions(sel.currencies)
		result.work.action = len(actions)
		result.work.timeout = len(source.timeouts(actions))
		counts = Counter(row.company for row in actions)
		for row in result.by_company:
			row.action = counts[row.company]
	with section(sel.errors, "review", _("Inbound invoices are unavailable.")):
		reviews = source.reviews(sel.currencies)
		result.work.review = len(reviews)
		counts = Counter(row.company for row in reviews)
		for row in result.by_company:
			row.review = counts[row.company]
	with section(sel.errors, "vat", _("The VAT Sales Register is unavailable.")):
		if "vat" not in sel.errors:
			result.vat = source.output_vat(sel.vat_companies, sel.currencies, sel.current)
			if result.vat is None:
				sel.errors["vat"] = _("Output VAT accounts are missing for one or more companies.")
			result.previous.vat = source.output_vat(sel.vat_companies, sel.currencies, sel.previous)
	return result


def sales_totals(rows, currencies):
	by_currency = {currency: [] for currency in dict.fromkeys(currencies.values())}
	for row in rows:
		by_currency[row.currency].append(row)
	return [
		{
			"currency": currency,
			"net": fsum(row.amount for row in items),
			"before": fsum(row.amount for row in items if not row.is_return),
			"credits": fsum(row.amount for row in items if row.is_return),
			"count": sum(bool(row.is_return) for row in items),
		}
		for currency, items in by_currency.items()
	]


def sales_summary(sel, result):
	rows = source.sales(sel.currencies, sel.current)
	result.sales = sales_totals(rows, sel.currencies)
	by_company = defaultdict(list)
	for row in rows:
		by_company[row.company].append(row.amount)
	for row in result.by_company:
		row.net = fsum(by_company[row.company])
	if (
		len(result.sales) == 1
		and result.sales[0]["net"] > 0
		and all(row.net >= 0 for row in result.by_company)
	):
		for row in result.by_company:
			row.share = row.net * 100 / result.sales[0]["net"]
	if result.previous:
		result.previous.sales = sales_totals(source.sales(sel.currencies, sel.previous), sel.currencies)
	credits = source.sales(sel.currencies, sel.credit_months, "credits")
	result.credit_months = series(sel.credit_months, "month", {"count": credits})


def series(span, group_by, groups):
	points = [
		{"from_date": first, "to_date": last, **dict.fromkeys(groups, 0)}
		for first, last in dates.buckets(span, group_by)
	]
	ends = [point["to_date"] for point in points]
	for label, rows in groups.items():
		for row in rows:
			points[bisect_left(ends, getdate(row.date))][label] += 1
	return points


def activity(rows, span, group_by, result):
	outbound = [row for row in rows if row.direction == "Outbound"]
	inbound = [row for row in rows if row.direction == "Inbound"]
	result.update(
		outbound=len(outbound),
		inbound=len(inbound),
		cleared=sum(row.status == "Cleared" for row in outbound),
		series=series(span, group_by, {"outbound": outbound, "inbound": inbound}),
	)
	return {
		"outbound": Counter(row.status for row in outbound),
		"inbound": Counter(row.status for row in inbound),
	}


def log_summary(sel, result):
	companies = sel.currencies
	rows = source.logs(companies, "activity", sel.current)
	result.statuses = activity(rows, sel.current, sel.group_by, result)
	result.providers = sorted({row.provider for row in rows if row.provider})
	result.environments = sorted({row.environment for row in rows if row.environment})
	counts = Counter((row.company, row.direction) for row in rows)
	for row in result.by_company:
		row.outbound = counts[row.company, "Outbound"]
		row.inbound = counts[row.company, "Inbound"]
	if result.previous:
		activity(
			source.logs(companies, "activity", sel.previous), sel.previous, sel.group_by, result.previous
		)

	exceptions = source.exceptions(rows)
	with section(sel.errors, "exceptions", _("Some invoice amounts are unavailable.")):
		source.apply_invoice_facts(exceptions)
	result.exceptions = []
	for direction, status in source.EXCEPTIONS:
		group = [row for row in exceptions if row.direction == direction and row.status == status]
		result.exceptions.append(
			{"direction": direction, "status": status, "count": len(group), **source.amounts(group)}
		)

	result.year_statuses = Counter(row.status for row in source.logs(companies, "year", sel.year))
	result.months = series(
		sel.months,
		"month",
		{
			"cleared": source.logs(companies, "month_cleared", sel.months),
			"inbound": source.logs(companies, "month_inbound", sel.months),
		},
	)
	progress = source.logs(companies, "progress")
	result.work.progress = len(progress)
	result.work.unmatched = len(source.logs(companies, "unmatched"))
	with section(sel.errors, "waiting", _("Awaiting confirmation is unavailable.")):
		waiting = source.waiting(progress, sel.now)
		late = source.over(waiting, 24)
		result.work.waiting = len(waiting)
		result.work.over_24 = len(late)
		parties = {
			party: [row for row in late if row.party == party]
			for party in dict.fromkeys(source.WAITING.values())
		}
		result.waiting = {
			"oldest_hours": max((row.hours for row in waiting if row.hours is not None), default=None),
			"unknown": sum(row.hours is None for row in waiting),
			"ages": {str(age): len(source.over(waiting, age)) for age in source.AGE_LIMITS},
			"parties": {party: len(items) for party, items in parties.items()},
			"party_amounts": {party: source.amounts(items) for party, items in parties.items()},
		}


def detail_span(sel, key, previous, bucket):
	span = sel.previous if previous else sel.current
	group_by = sel.group_by
	if key in MONTHS:
		span = sel.credit_months if key == "credit_month" else sel.months
		group_by = "month"
	elif key == "year":
		return sel.year
	if bucket is None:
		return span
	points = dates.buckets(span, group_by)
	if not 0 <= bucket < len(points):
		frappe.throw(_("Choose a point on the chart."))
	return points[bucket]


def detail_rows(sel, key, span):
	companies = sel.currencies
	if key in ("action", "timeout"):
		rows = source.actions(companies)
		return source.timeouts(rows) if key == "timeout" else rows
	if key == "review":
		return source.reviews(companies)
	if key == "unmatched":
		return source.unmatched(companies)
	if key == "progress":
		return source.logs(companies, key)
	if key == "waiting" or key in AGE_KEYS:
		rows = source.waiting(source.logs(companies, "progress"), sel.now)
		return source.over(rows, AGE_KEYS[key]) if key in AGE_KEYS else rows
	if key in (*SALES, "credit_month"):
		return source.sales(companies, span, key)
	return source.logs(companies, key, span)


@frappe.whitelist()
@frappe.read_only()
def get_details(
	key: str,
	company: str = "",
	period: str = "this_month",
	from_date: str | None = None,
	to_date: str | None = None,
	group_by: str = "auto",
	compare: str = "off",
	page: int = 1,
	page_size: int = 10,
	status: str | None = None,
	bucket: int | None = None,
	party: str | None = None,
	previous: int = 0,
	reason: str | None = None,
):
	if (
		key not in (*ACTIVITY, *SALES, *MONTHS, *WORK, "year")
		or page < 1
		or not 1 <= page_size <= 100
		or previous not in (0, 1)
		or (previous and key not in (*ACTIVITY, *SALES))
		or (key in MONTHS and bucket is None)
		or (bucket is not None and key not in (*ACTIVITY, *MONTHS))
		or (
			status
			and (
				key not in (*ACTIVITY, "year")
				or status not in frappe.get_meta(source.LOG).get_field("status").options.splitlines()
			)
		)
		or (party and (key != "over_24" or party not in source.WAITING.values()))
	):
		frappe.throw(_("Choose valid dashboard details and a valid page."))
	sel = selection(company, period, from_date, to_date, group_by, compare)
	if not sel.companies:
		return source.page_of([], page, page_size, reason)
	rows = detail_rows(sel, key, detail_span(sel, key, previous, bucket))
	if status:
		rows = [row for row in rows if row.status == status]
	if party:
		rows = [row for row in rows if row.party == party]
	if key not in (*SALES, "credit_month", "review", "unmatched", "waiting", *AGE_KEYS):
		with section(sel.errors, "amounts", _("Some invoice amounts are unavailable.")):
			facts = source.apply_invoice_facts(rows)
			if key == "progress":
				source.waiting(rows, sel.now, facts)
	return source.page_of(rows, page, page_size, reason)
