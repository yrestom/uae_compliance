"""Site-calendar periods and the inclusive buckets shared by the chart and its details."""

from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import add_months, get_first_day, get_last_day

from uae_compliance.uae_compliance.constants.vat_return import MONTHLY, STAGGER_START_MONTHS

DAY = timedelta(days=1)
VAT_PERIODS = ("current_vat_period", "previous_vat_period")


def vat_period(today, frequency):
	if frequency == MONTHLY:
		return get_first_day(today), get_last_day(today)
	if starts := STAGGER_START_MONTHS.get(frequency):
		start = add_months(get_first_day(today), -((today.month - starts[0]) % 3))
		return start, add_months(start, 3) - DAY
	return None


def period_ranges(today, period, from_date=None, to_date=None, vat=None):
	"""Return the selected and comparison ranges, clipping unfinished calendar periods."""
	if period in ("today", "yesterday", "last_7_days", "last_30_days", "custom"):
		if period == "custom":
			try:
				start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
			except (ValueError, TypeError):
				frappe.throw(_("Choose a valid start and end date."))
			if end < start:
				frappe.throw(_("The end date cannot be before the start date."))
		else:
			length = {"last_7_days": 7, "last_30_days": 30}.get(period, 1)
			end = today - DAY if period == "yesterday" else today
			start = end - (length - 1) * DAY
		return (start, end), (start - (end - start) - DAY, start - DAY)

	if period in VAT_PERIODS and vat:
		start, end = vat
		months = 1 if end == get_last_day(start) else 3
	elif period in ("this_month", "last_month"):
		start, months = get_first_day(today), 1
	elif period in ("this_quarter", "last_quarter"):
		start, months = quarter_start(today), 3
	elif period in ("this_year", "last_year", "year_to_date"):
		start, months = today.replace(month=1, day=1), 12
	else:
		frappe.throw(_("Choose a valid dashboard period."))

	if period in ("last_month", "last_quarter", "last_year", "previous_vat_period"):
		start = add_months(start, -months)
	full_end = add_months(start, months) - DAY
	end = min(full_end, today)
	previous_end = start - DAY if end == full_end else add_months(end, -months)
	return (start, end), (add_months(start, -months), previous_end)


def quarter_start(day):
	return day.replace(month=day.month - (day.month - 1) % 3, day=1)


def grouping(group_by, days):
	if group_by == "auto":
		if days <= 31:
			return "day"
		if days <= 100:
			return "week"
		return "month" if days <= 367 else "quarter"
	if group_by not in ("day", "week", "month", "quarter"):
		frappe.throw(_("Choose a valid grouping."))
	return group_by


def buckets(span, group_by):
	start, end = span
	result = []
	while start <= end:
		if group_by == "day":
			last = start
		elif group_by == "week":
			last = start + (6 - start.weekday()) * DAY
		elif group_by == "month":
			last = get_last_day(start)
		else:
			last = add_months(quarter_start(start), 3) - DAY
		result.append((start, min(last, end)))
		start = last + DAY
	return result


def month_range(end, count):
	return add_months(get_first_day(end), 1 - count), get_last_day(end)


def previous_year(today):
	return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
