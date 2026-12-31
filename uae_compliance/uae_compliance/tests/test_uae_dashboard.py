from datetime import date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc

from uae_compliance.tests import (
	configure_vat_settings,
	disable_einvoicing,
	enable_einvoicing,
	make_einvoice_item,
	make_uae_company,
	make_usd_party_account,
	setup_einvoice_masters,
)
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase
from uae_compliance.uae_compliance.page.uae_dashboard import uae_dashboard as dashboard
from uae_compliance.uae_compliance.page.uae_dashboard import uae_dashboard_dates as dates
from uae_compliance.uae_compliance.report.uae_vat_sales_register import uae_vat_sales_register
from uae_compliance.uae_compliance.utils.vat_return.group import get_group_rows

NOW = datetime(2026, 12, 31, 12)
LOG = "UAE E-Invoice Log"


class TestDashboardDates(TestCase):
	def test_comparison(self):
		for today, period, expected in (
			("2026-12-15", "this_month", ("2026-11-01", "2026-11-15")),
			("2026-12-31", "this_month", ("2026-11-01", "2026-11-30")),
			("2026-02-28", "this_month", ("2026-01-01", "2026-01-31")),
			("2024-02-29", "year_to_date", ("2023-01-01", "2023-02-28")),
			("2026-04-15", "last_quarter", ("2025-10-01", "2025-12-31")),
			("2026-01-01", "last_7_days", ("2025-12-19", "2025-12-25")),
		):
			with self.subTest(today=today, period=period):
				current, previous = dates.period_ranges(date.fromisoformat(today), period)
				self.assertEqual(tuple(map(str, previous)), expected)
				self.assertLess(previous[1], current[0])

	def test_week_clips_and_auto_grouping(self):
		first = date(2026, 12, 1)
		for days, resolution in ((31, "day"), (32, "week"), (100, "week"), (101, "month"), (368, "quarter")):
			self.assertEqual(dates.grouping("auto", days), resolution)
		self.assertEqual(
			dates.buckets((first, first.replace(day=9)), "week"),
			[(first, first.replace(day=6)), (first.replace(day=7), first.replace(day=9))],
		)

	def test_staggered_vat_quarter_crosses_year(self):
		self.assertEqual(
			dates.vat_period(date(2027, 1, 16), "Quarterly - Stagger 1 (Feb-Apr)"),
			(date(2026, 11, 1), date(2027, 1, 31)),
		)
		self.assertIsNone(dates.vat_period(NOW.date(), None))


class TestDashboardPaging(TestCase):
	def test_review_reasons_only_include_current_page_with_full_counts(self):
		from uae_compliance.uae_compliance.page.uae_dashboard.uae_dashboard_rows import REVIEW, page_of

		rows = [
			frappe._dict(
				doctype=REVIEW, detail=reason, direction="Inbound", currency="AED", is_return=0, amount=105
			)
			for reason in ("Select a Supplier.", "Check bill B-2.", "Select a Supplier.")
		]
		first = page_of(rows, 1, 1, None)
		self.assertEqual(first["reasons"], [{"reason": "Select a Supplier.", "count": 2}])
		self.assertEqual((first["total"], first["amounts"][0]["amount"]), (3, 315))
		second = page_of(rows, 2, 1, None)
		self.assertEqual(second["reasons"], [{"reason": "Check bill B-2.", "count": 1}])
		group = page_of(rows, 1, 1, "Select a Supplier.")
		self.assertEqual(group["reasons"], first["reasons"])
		self.assertEqual((group["total"], group["amounts"][0]["amount"]), (2, 210))


class TestDashboard(PipelineTestCase):
	def setUp(self):
		frappe.db.savepoint("dashboard")
		self.addCleanup(frappe.db.rollback, save_point="dashboard")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		super().setUp()
		self.date = date(2026, 12, 2)
		self.user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"dashboard-{frappe.generate_hash(length=10)}@example.com",
				"first_name": "Dashboard",
				"send_welcome_email": 0,
				"roles": [{"role": "Accounts User"}],
			}
		).insert()
		clock = patch.object(dashboard, "now_datetime", return_value=NOW)
		self.addCleanup(clock.stop)
		clock.start()

	def test_december_two_companies_and_drill_down(self):
		old, _ = self.submit(posting_date="2026-11-30")
		older = self.log_of(old)
		older.db_set({"creation": "2026-11-30 23:59:59.999999", "status": "Cleared", "cleared_on": NOW})
		sale, _ = self.submit(rows=[{"item_code": "_Test EInv Service", "rate": 20, "qty": 5}])
		current = self.log_of(sale)
		current.db_set({"creation": "2026-12-01 00:00:00", "status": "Cleared", "cleared_on": NOW})
		credit = make_return_doc("Sales Invoice", sale.name)
		credit.uae_invoice_type = "Tax Credit Note"
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items[0].qty = -1
		credit.set_posting_time = 1
		credit.posting_date = "2026-12-05"
		with patch("frappe.enqueue"):
			credit.insert().submit()
		timeout = self.log_of(credit)
		timeout.db_set(
			{
				"creation": "2026-12-05 12:00:00",
				"status": "Rejected",
				"provider": "Microvista",
				"action_required": "Yes",
				"processing_details": "Buyer Provider Confirmation Timed Out",
			}
		)
		other = make_uae_company("_Test Dashboard B", "DBB")
		configure_vat_settings(other, append=True)
		addresses = setup_einvoice_masters(other)
		enable_einvoicing(other)
		second, _ = self.submit(
			company=other, rows=[{"item_code": "_Test EInv Service", "rate": 200}], **addresses
		)
		wait = self.log_of(second)
		wait.db_set(
			{
				"creation": "2026-12-30 00:00:00",
				"status": "Submitted",
				"last_attempt_on": NOW - timedelta(hours=25),
				"action_required": "No",
				"processing_details": "Awaiting Buyer Provider and FTA Confirmation",
			}
		)
		before = [(log.reload().modified, log.attempts) for log in (older, current, timeout, wait)]
		with self.set_user(self.user.name), patch("frappe.enqueue") as queued:
			summary = dashboard.get_summary(compare="previous")
			self.assertEqual(summary["errors"], {})
			self.assertIn(
				{"currency": "AED", "net": 294, "before": 315, "credits": -21, "count": 1}, summary["sales"]
			)
			self.assertEqual(summary["vat"], [{"currency": "AED", "amount": 14}])
			self.assertEqual(
				(summary["outbound"], summary["cleared"], summary["months"][-1]["cleared"]), (3, 1, 2)
			)
			self.assertEqual(sum(point["outbound"] for point in summary["series"]), 3)
			self.assertEqual(summary["previous"]["outbound"], 1)
			self.assertEqual(summary["waiting"]["parties"]["Both"], 1)
			self.assertEqual(summary["waiting"]["oldest_hours"], 25)
			for key, expected in (
				("action", timeout.name),
				("timeout", timeout.name),
				("over_24", wait.name),
			):
				self.assertEqual(summary["work"][key], 1)
				self.assertEqual([row["name"] for row in dashboard.get_details(key)["rows"]], [expected])
			self.assertCountEqual(
				[row["name"] for row in dashboard.get_details("month_cleared", bucket=2)["rows"]],
				[older.name, current.name],
			)
			self.assertEqual(dashboard.get_details("credits")["rows"][0]["name"], credit.name)
			self.assertEqual(dashboard.get_details("outbound", bucket=0)["rows"][0]["name"], current.name)
			self.assertEqual(
				dashboard.get_details("outbound", compare="previous", previous=1)["rows"][0]["name"],
				older.name,
			)
			one = dashboard.get_summary(company=self.company)
			self.assertEqual(one["sales"][0]["net"], 84)
			self.assertEqual(one["work"]["over_24"], 0)
			november = dashboard.get_summary(company=self.company, period="last_month")
			self.assertEqual((november["outbound"], november["work"]["timeout"]), (1, 1))
			queued.assert_not_called()
		self.assertEqual(
			before, [(log.reload().modified, log.attempts) for log in (older, current, timeout, wait)]
		)

	def test_wait_requires_active_invoice_and_saved_evidence(self):
		sale, _ = self.submit()
		log = self.log_of(sale)
		log.db_set(
			{"status": "Delivered", "processing_details": "Correction Required", "action_required": "Yes"}
		)
		for detail, age, waiting, over in (
			("Correction Required", 90000, 0, 0),
			("Review Required", 90000, 0, 0),
			("Awaiting Confirmation", 86400, 1, 0),
			("Awaiting Confirmation", 86401, 1, 1),
			("Awaiting FTA Confirmation", None, 1, 0),
			("Report Received — Awaiting Final Confirmation", 86401, 1, 1),
		):
			log.db_set(
				{
					"processing_details": detail,
					"last_attempt_on": NOW - timedelta(seconds=age) if age else None,
				}
			)
			with self.set_user(self.user.name):
				summary = dashboard.get_summary(company=self.company)
			work = summary["work"]
			self.assertEqual(
				(work["progress"], work["action"], work["waiting"], work["over_24"]), (1, 1, waiting, over)
			)
			self.assertEqual(summary["waiting"]["unknown"], int(age is None))
			if over:
				party = "Other" if detail == "Awaiting Confirmation" else "FTA"
				self.assertEqual(summary["waiting"]["parties"][party], 1)

	def test_invalid_filters_and_failed_report(self):
		with self.set_user(self.user.name):
			for filters in (
				{"period": "custom", "from_date": "2026-12-03", "to_date": "2026-12-02"},
				{"group_by": "bogus"},
			):
				with self.assertRaises(frappe.ValidationError):
					dashboard.get_summary(**filters)
			with self.assertRaises(frappe.ValidationError):
				dashboard.get_details("response")
			with patch("frappe.desk.query_report.run", side_effect=frappe.PermissionError):
				data = dashboard.get_summary(company=self.company)
			self.assertIsNone(data["work"]["action"])
			self.assertIsNone(data["vat"])
			self.assertEqual(data["outbound"], 0)
			self.assertEqual(data["sales"][0]["net"], 0)

	def prepare_inbound(self, log, payable, *, credit=False, missing=""):
		from uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice import (
			prepare_invoice,
		)

		return prepare_invoice(
			log,
			{
				"kind": "CreditNote" if credit else "Invoice",
				"type_code": "381" if credit else "380",
				"uuid": f"u-{log.document_number}",
				"number": log.document_number,
				"currency": "AED",
				"seller_name": "Test Supplier",
				"seller_tin": "1555555555",
				"seller_trn": "",
				"payable": payable,
				"tax_total": 5,
			},
			{"missing_totals": missing},
		)

	def test_unmatched_and_review_use_recovered_credit_and_only_explicit_amounts_due(self):
		expected = {}
		for number, payable, missing, credit, amount in (
			("CN-1", 0, "", True, 0),
			("INV-2", 105, "VAT", False, 105),
			("INV-3", 210, "VAT, Amount Due", False, None),
		):
			log = frappe.get_doc(
				doctype=LOG,
				company=self.company,
				direction="Inbound",
				status="Delivered",
				environment="Sandbox",
				document_type="Invoice",
				document_number=number,
				document_date=self.date,
				currency="AED",
				total_amount=900 if credit else payable,
			).insert()
			self.prepare_inbound(log, payable, credit=credit, missing=missing)
			expected[log.name] = (int(credit), amount)
			if credit:
				historical = log

		with self.set_user(self.user.name):
			for key in ("unmatched", "review"):
				with self.subTest(key=key):
					detail = dashboard.get_details(key, company=self.company)
					self.assertEqual((detail["total"], detail["missing"]), (3, 1))
					self.assertEqual(
						{
							(r.name if key == "unmatched" else r.einvoice_log): (r.is_return, r.amount)
							for r in detail["rows"]
						},
						expected,
					)
					self.assertEqual(
						[(r["is_return"], r["amount"]) for r in detail["amounts"]], [(0, 105), (1, 0)]
					)
		self.assertEqual((historical.reload().document_type, historical.total_amount), ("Invoice", 900))

	def test_shared_receipt_review_ignore_and_paging(self):
		other = make_uae_company("_Test Dashboard B", "DBB")
		enable_einvoicing(other)
		received = []
		for company, environment in ((self.company, "Production"), (other, "Sandbox")):
			log = frappe.get_doc(
				doctype=LOG,
				direction="Inbound",
				status="Delivered",
				document_type="Invoice",
				document_number="INV-9",
				document_date=self.date,
				provider_reference="shared-1",
				environment=environment,
				company=company,
				currency="AED",
				total_amount=105,
				taxable_amount=100,
				tax_amount=5,
			).insert()
			log.db_set("creation", "2026-12-31 23:59:59.999999")
			received.append(log)
		received[1].db_set("recon_action", "Ignore")
		review = self.prepare_inbound(received[0], 105)
		with self.set_user(self.user.name):
			result = dashboard.get_summary()
			self.assertEqual((result.inbound, result.months[-1]["inbound"]), (2, 2))
			self.assertEqual(result.environments, ["Production", "Sandbox"])
			self.assertEqual((result.work.review, result.work.unmatched), (1, 1))
			self.assertEqual(dashboard.get_details("unmatched")["rows"][0]["name"], received[0].name)
			row = dashboard.get_details("review")["rows"][0]
			self.assertEqual(
				(row.doctype, row.name, row.reference, row.einvoice_log),
				("UAE Inbound Invoice", review, "INV-9", received[0].name),
			)
			companies = []
			for page in (1, 2):
				detail = dashboard.get_details("inbound", page=page, page_size=1, reason="Delivered")
				self.assertEqual(
					(detail["total"], len(detail["rows"]), detail["amounts"][0]["amount"]), (2, 1, 210)
				)
				companies.append(detail["rows"][0].company)
			self.assertCountEqual(companies, [self.company, other])

	def test_missing_output_account_is_checked_for_each_sales_period(self):
		self.submit(rows=[{"item_code": "_Test EInv Service", "rate": 100}])
		other = make_uae_company("_Test Dashboard B", "DBB")
		configure_vat_settings(other, append=True)
		addresses = setup_einvoice_masters(other)
		november, _ = self.submit(company=other, posting_date="2026-11-30", **addresses)
		self.assertFalse(november.uae_einvoice_applicable)
		self.invoice(company=other, **addresses)
		cancelled, _ = self.submit(company=other, **addresses)
		cancelled.reload().cancel()
		enable_einvoicing(other)
		configure_vat_settings(self.company)  # Remove the other company's mapping.

		with self.set_user(self.user.name):
			data = dashboard.get_summary(compare="previous")
			self.assertEqual(data.vat, [{"currency": "AED", "amount": 5}])
			self.assertNotIn("vat", data.errors)
			self.assertIsNone(data.previous.vat)
			empty = dashboard.get_summary(company=other)
			self.assertEqual(empty.vat, [{"currency": "AED", "amount": 0}])
			active = dashboard.get_summary(period="last_month")
			self.assertIsNone(active.vat)
			self.assertIn("Output VAT accounts", active.errors["vat"])
			self.assertEqual(active.previous.vat, [{"currency": "AED", "amount": 0}])

	def test_output_account_follows_register_sales_when_project_limits_the_invoice_list(self):
		other = make_uae_company("_Test Dashboard B", "DBB")
		configure_vat_settings(other, append=True)
		project = frappe.get_doc(doctype="Project", project_name="_Test VAT A", company=self.company).insert()
		hidden = frappe.get_doc(doctype="Project", project_name="_Test VAT B", company=other).insert()
		for day in ("2026-11-30", self.date):
			self.submit(
				project=project.name,
				posting_date=day,
				rows=[{"item_code": "_Test EInv Service", "rate": 7933}],
			)
		sale, _ = self.submit(company=other, project=hidden.name, **setup_einvoice_masters(other))
		configure_vat_settings(self.company)
		frappe.get_doc(
			doctype="User Permission",
			user=self.user.name,
			allow="Project",
			for_value=project.name,
			apply_to_all_doctypes=0,
			applicable_for="Sales Invoice",
		).insert()

		with self.set_user(self.user.name):
			self.assertFalse(frappe.get_list("Sales Invoice", filters={"name": sale.name}))
			self.assertEqual(dashboard.get_summary().vat, [{"currency": "AED", "amount": 396.65}])

		enable_einvoicing(other)
		with self.set_user(self.user.name):
			data = dashboard.get_summary()
			self.assertIsNone(data.vat)
			self.assertIn("Output VAT accounts", data.errors["vat"])
			self.assertEqual(data.previous.vat, [{"currency": "AED", "amount": 396.65}])
			with self.assertRaisesRegex(frappe.ValidationError, "Configure the Output VAT Account"):
				uae_vat_sales_register.execute(
					{"company": other, "from_date": self.date, "to_date": self.date}
				)

	def test_group_register_requires_an_account_for_a_credit_note_but_not_an_idle_member(self):
		other = make_uae_company("_Test Dashboard B", "DBB")
		configure_vat_settings(other, append=True)
		sale, _ = self.submit(company=other, posting_date="2026-11-30", **setup_einvoice_masters(other))
		credit = make_return_doc("Sales Invoice", sale.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.set_posting_time = 1
		credit.posting_date = "2026-12-01"
		credit.insert().submit()
		self.submit(rows=[{"item_code": "_Test EInv Service", "rate": 100}])
		configure_vat_settings(self.company)
		enable_einvoicing(other)
		frappe.get_doc(
			doctype="UAE Tax Group",
			group_name="_Test Dashboard Group",
			representative_member=self.company,
			members=[{"company": self.company}, {"company": other}],
		).insert()

		with self.set_user(self.user.name):
			group = dashboard.get_summary(period="custom", from_date="2026-12-02", to_date="2026-12-02")
			self.assertEqual(group.vat_companies, [self.company])
			self.assertEqual(group.vat, [{"currency": "AED", "amount": 5}])
			self.assertIsNone(group.previous.vat)
			self.assertIsNone(dashboard.get_summary().vat)
			filters = {"company": self.company, "from_date": "2026-12-01", "to_date": "2026-12-02"}
			with self.assertRaisesRegex(frappe.ValidationError, "Configure the Output VAT Account"):
				uae_vat_sales_register.execute(filters)
			# The VAT return and purchase register still require every member's account.
			for doctype in ("Sales Invoice", "Purchase Invoice"):
				with self.assertRaisesRegex(frappe.ValidationError, "Configure the Output VAT Account"):
					get_group_rows(doctype, self.company, self.date, self.date)

	def test_tax_group_uses_one_register_and_representative_period(self):
		other = make_uae_company("_Test Dashboard B", "DBB")
		configure_vat_settings(other, append=True)
		enable_einvoicing(other)
		settings = frappe.get_doc("UAE Compliance Settings")
		for row in settings.vat_accounts:
			row.filing_frequency = (
				"Quarterly - Stagger 1 (Feb-Apr)" if row.company == self.company else "Monthly"
			)
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		with self.set_user(self.user.name):
			incompatible = dashboard.get_summary(period="current_vat_period")
			self.assertEqual(incompatible.period, "this_month")
			self.assertTrue(incompatible.warning)
			self.assertTrue(incompatible.vat_period_error)
		frappe.get_doc(
			doctype="UAE Tax Group",
			group_name="_Test Dashboard Group",
			representative_member=self.company,
			members=[{"company": self.company}, {"company": other}],
		).insert()
		self.submit(rows=[{"item_code": "_Test EInv Service", "rate": 100}])
		with self.set_user(self.user.name):
			group = dashboard.get_summary(period="current_vat_period")
			self.assertEqual(group.vat_companies, [self.company])
			self.assertEqual(group.vat, [{"currency": "AED", "amount": 5}])
			self.assertEqual((group.from_date, group.to_date), (date(2026, 11, 1), NOW.date()))
			member = dashboard.get_summary(company=other, period="previous_vat_period")
			self.assertEqual((member.from_date, member.to_date), (date(2026, 8, 1), date(2026, 10, 31)))
			self.assertIsNone(member.vat)
			self.assertIn("vat", member.errors)
			self.assertEqual(member.vat_companies, [self.company])

		for disabled in (self.company, other):
			enable_einvoicing(disabled, enabled=0)
			with self.set_user(self.user.name):
				partial = dashboard.get_summary()
				self.assertNotIn(disabled, partial.companies)
				self.assertIsNone(partial.vat)
				self.assertIn("tax group", partial.errors["vat"])
				self.assertEqual(partial.vat_companies, [])
			enable_einvoicing(disabled)

	def test_only_enabled_companies_contribute_to_totals_and_details(self):
		active, _ = self.submit(rows=[{"item_code": "_Test EInv Service", "rate": 100}])
		self.log_of(active).db_set({"creation": NOW, "status": "Cleared", "action_required": "No"})
		other = make_uae_company("_Test Dashboard B", "DBB")
		configure_vat_settings(other, append=True)
		enable_einvoicing(other)
		old, _ = self.submit(company=other, **setup_einvoice_masters(other))
		log = self.log_of(old)
		log.db_set({"creation": NOW, "status": "Rejected", "action_required": "Yes"})
		enable_einvoicing(other, enabled=0)
		for state in ("disabled", "missing"):
			if state == "missing":
				disable_einvoicing(other)
			with self.subTest(state=state), self.set_user(self.user.name):
				data = dashboard.get_summary()
				self.assertEqual(data.companies, [self.company])
				self.assertEqual([row.company for row in data.by_company], [self.company])
				self.assertEqual(data.vat_companies, [self.company])
				self.assertEqual(data.vat, [{"currency": "AED", "amount": 5}])
				self.assertEqual((data.sales[0]["net"], data.outbound, data.work.action), (105, 1, 0))
				self.assertEqual(dashboard.get_details("action")["rows"], [])
				self.assertEqual(
					[r.company for r in dashboard.get_details("activity")["rows"]], [self.company]
				)
				with self.assertRaises(frappe.ValidationError):
					dashboard.get_summary(company=other)
				with self.assertRaises(frappe.ValidationError):
					dashboard.get_details("sales", company=other)
		enable_einvoicing(other)
		with self.set_user(self.user.name):
			self.assertEqual(dashboard.get_details("action")["rows"][0].name, log.name)

	def test_eligibility_and_cancellation_are_historical(self):
		cancelled, _ = self.submit()
		log = self.log_of(cancelled)
		cancelled.reload().cancel()
		log.db_set(
			{
				"creation": NOW,
				"status": "Submitted",
				"processing_details": "Awaiting Confirmation",
				"action_required": "Yes",
			}
		)
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies = []
		settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		unlogged, _ = self.submit()
		excluded, _ = self.submit()
		unlogged.db_set("uae_einvoice_applicable", 1)
		self.assertFalse(excluded.uae_einvoice_applicable)
		with self.set_user(self.user.name):
			empty = dashboard.get_summary()
			self.assertEqual((empty.companies, empty.by_company, empty.vat_companies), ([], [], []))
			self.assertIsNone(empty.sales)
			self.assertIsNone(empty.outbound)
			self.assertEqual(dashboard.get_details("activity")["rows"], [])
		enable_einvoicing(self.company)
		with self.set_user(self.user.name):
			data = dashboard.get_summary(company=self.company)
			self.assertEqual((data.work.action, data.work.waiting, data.outbound), (0, 0, 1))
			self.assertEqual(data.sales[0]["net"], unlogged.base_grand_total)
			self.assertEqual(
				dashboard.get_details("sales", company=self.company)["rows"][0].name, unlogged.name
			)
		self.assertIsNone(self.log_of(unlogged))
		self.assertFalse(excluded.reload().uae_einvoice_applicable)

	def use_aed_default(self):
		self.addCleanup(frappe.db.set_default, "currency", frappe.db.get_default("currency"))
		frappe.db.set_default("currency", "AED")

	def test_foreign_log_with_default_currency_keeps_counts_and_base_sales(self):
		self.use_aed_default()
		rows = [{"item_code": "_Test EInv Service", "rate": 100}]
		local, _ = self.submit(rows=rows)
		customer = "_Test Dashboard USD"
		foreign, _ = self.submit(
			rows=rows,
			customer=customer,
			currency="USD",
			conversion_rate=3.6725,
			debit_to=make_usd_party_account(self.company, "Receivable"),
			**setup_einvoice_masters(self.company, customer),
		)
		log = self.log_of(foreign)
		self.assertEqual((foreign.currency, log.currency, log.total_amount), ("USD", "AED", 105))
		for rejected in (self.log_of(local), log):
			rejected.db_set({"creation": NOW, "status": "Rejected", "action_required": "Yes"})

		with self.set_user(self.user.name):
			data = dashboard.get_summary(company=self.company)
			detail = dashboard.get_details("exceptions", company=self.company)
			action = dashboard.get_details("action", company=self.company)
		self.assertEqual(data.sales[0]["net"], 490.61)
		entry = next(row for row in data.exceptions if row["status"] == "Rejected")
		self.assertEqual((entry["count"], entry["missing"]), (2, 1))
		self.assertEqual(
			entry["amounts"], [{"direction": "Outbound", "currency": "AED", "is_return": 0, "amount": 105}]
		)
		for result in (detail, action):
			self.assertEqual(result["amounts"], entry["amounts"])
			self.assertEqual(
				{row.reference: row.amount for row in result["rows"]}, {local.name: 105, foreign.name: None}
			)

		log.db_set(
			{
				"status": "Submitted",
				"processing_details": "Awaiting Confirmation",
				"last_attempt_on": NOW - timedelta(hours=25),
			}
		)
		with self.set_user(self.user.name):
			data = dashboard.get_summary(company=self.company)
			wait = dashboard.get_details("over_24", company=self.company)
		amounts = data.waiting["party_amounts"]["Other"]
		self.assertEqual((data.work.over_24, amounts["missing"], amounts["amounts"]), (1, 1, []))
		self.assertEqual((wait["rows"][0].name, wait["rows"][0].amount), (log.name, None))
		self.assertEqual((log.reload().currency, log.total_amount), ("AED", 105))

	def test_failed_build_does_not_turn_a_nonzero_sale_into_zero(self):
		self.use_aed_default()
		item = make_einvoice_item("_Test Dashboard Scrap").reload()
		item.append("barcodes", {"barcode": "4006381333931"})
		item.save()
		expected = {}
		for rate in (0, 500):
			invoice, _ = self.submit(
				rows=[{"item_code": item.name, "rate": rate, "is_free_item": rate == 0}],
				uae_is_reverse_charge=1,
				uae_reverse_charge_type="Metal Scrap",
				uae_rc_declaration=1,
				taxes=[],
			)
			log = self.log_of(invoice)
			self.assertEqual(
				(invoice.grand_total, log.status, log.currency, log.total_amount), (rate, "Invalid", "AED", 0)
			)
			expected[log.name] = None if rate else 0
		with self.set_user(self.user.name):
			data = dashboard.get_summary(company=self.company)
			detail = dashboard.get_details("action", company=self.company)
		self.assertEqual((data.work.action, detail["total"], detail["missing"]), (2, 2, 1))
		self.assertEqual({row.name: row.amount for row in detail["rows"]}, expected)
		self.assertEqual(
			detail["amounts"], [{"direction": "Outbound", "currency": "AED", "is_return": 0, "amount": 0}]
		)

	def test_mixed_exception_amounts_and_missing_currency(self):
		for i, (currency, kind, amount) in enumerate(
			(("AED", "Invoice", 75), ("USD", "Credit Note", 25), (None, "Invoice", 20))
		):
			log = frappe.get_doc(
				doctype=LOG,
				company=self.company,
				direction="Inbound",
				status="Invalid",
				document_type=kind,
				currency=currency,
				total_amount=amount,
				document_number=f"Invalid-{i}",
				response="Do not expose",
				xml="<private/>",
			).insert()
			# Frappe may default the link to the site currency on insert.
			log.db_set({"creation": NOW, "currency": currency})
		with self.set_user(self.user.name):
			data = dashboard.get_summary(company=self.company)
			detail = dashboard.get_details("exceptions", company=self.company, status="Invalid")
			entry = next(row for row in data.exceptions if row["status"] == "Invalid")
			self.assertEqual((entry["count"], entry["missing"]), (3, 1))
			self.assertEqual(entry["amounts"], detail["amounts"])
			self.assertEqual(
				[(r["currency"], r["is_return"], r["amount"]) for r in entry["amounts"]],
				[("AED", 0, 75), ("USD", 1, 25)],
			)
			for row in detail["rows"]:
				self.assertFalse({"response", "xml", "payload"} & row.keys())
