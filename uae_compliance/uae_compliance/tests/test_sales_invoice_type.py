"""The invoice type is a user choice checked before any accounting or ASP handoff."""

import json
from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.desk.form.load import run_onload

from uae_compliance.tests import (
	disable_einvoicing,
	enable_einvoicing,
	get_rate_template,
	make_einvoice_item,
	make_uae_company,
)
from uae_compliance.uae_compliance.einvoice.asp_clients.microvista import to_payload
from uae_compliance.uae_compliance.einvoice.exceptions import EInvoiceError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase
from uae_compliance.uae_compliance.einvoice.validators import validate_xml
from uae_compliance.uae_compliance.overrides.sales_invoice import commercial_template_query, preview


class TestSalesInvoiceType(PipelineTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("sales_invoice_type")
		self.addCleanup(frappe.clear_document_cache, "UAE Compliance Settings", "UAE Compliance Settings")
		self.addCleanup(frappe.db.rollback, save_point="sales_invoice_type")

	def microvista(self):
		enable_einvoicing(
			self.company,
			provider="Microvista",
			endpoint_url="https://asp.example/",
			client_id="test",
			client_secret="test",
		)

	def assert_not_posted(self, doc):
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "docstatus"), 0)
		self.assertFalse(
			frappe.db.exists("GL Entry", {"voucher_type": "Sales Invoice", "voucher_no": doc.name})
		)
		self.assertIsNone(self.log_of(doc))

	def assert_type_options(self, warning, selected, alternative):
		self.assertIn("Invoice Type and VAT Category mismatch.", warning)
		self.assertIn(
			f"<br>If you intended to issue a {selected}, review the Item Tax Template on each affected row.",
			warning,
		)
		self.assertIn(f"<br>If the VAT categories are correct, select {alternative}.", warning)
		self.assertNotIn("Is Return", warning)

	def test_draft_can_be_saved_but_wrong_type_cannot_post_or_send(self):
		doc = self.invoice([{"item_code": "_Test EInv Service", "rate": 500}], uae_invoice_type="")
		for selected in ("", "Commercial Invoice", "Tax Credit Note", "Commercial Credit Note"):
			with self.subTest(selected=selected), patch("frappe.enqueue") as enqueue:
				doc.uae_invoice_type = selected
				doc.save().reload()
				self.assertEqual(doc.uae_invoice_type or "", selected)
				details = preview(doc.as_json(), details=1)
				self.assertTrue(details["applicable"])
				self.assertFalse(details["errors"])
				self.assertFalse(details["tax_warning"])
				self.assertIn('data-field="uae_invoice_type"', details["warnings"])
				if selected == "Tax Credit Note":
					self.assertIn("Is Return is unchecked. Select Tax Invoice", details["warnings"])
					self.assertNotIn("Item Tax Template", details["warnings"])
				doc.flags.in_import = True
				with self.assertRaisesRegex(EInvoiceError, "Invoice Type"):
					doc.submit()
				self.assert_not_posted(doc)
				enqueue.assert_not_called()
				doc.reload()

		doc.uae_invoice_type = "Tax Invoice"
		doc.save()
		with patch("frappe.enqueue") as enqueue:
			doc.submit()
		self.assertTrue(enqueue.called)
		self.assertEqual(doc.reload().grand_total, 525)
		self.assertEqual(json.loads(self.log_of(doc).payload)["type_code"], "380")

	def test_zero_rated_warning_explains_the_type_on_draft_and_submit(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Zero", "rate": 100, "vat_rate": 0} for _ in range(2)],
			uae_invoice_type="Commercial Invoice",
		)
		self.assertEqual(doc.grand_total, 200)
		warning = preview(doc.as_json(), details=1)["warnings"]
		self.assertIn('data-field="uae_invoice_type"', warning)
		self.assertIn("Rows 1 and 2 are Zero Rated (0% VAT).", warning)
		self.assert_type_options(warning, "Commercial Invoice", "Tax Invoice")
		self.assertIn("All items must be Exempt or Out of Scope.", warning)
		with self.assertRaises(EInvoiceError) as error:
			doc.submit()
		self.assertIn(warning, str(error.exception))
		self.assert_not_posted(doc)
		doc.reload()
		doc.uae_invoice_type = "Tax Invoice"
		self.assertFalse(preview(doc.as_json(), details=1)["warnings"])

	def test_group_default_is_independent_of_electronic_scope(self):
		self.join_tax_group()
		doc = self.invoice([{"item_code": "_Test EInv Service"}], uae_invoice_type="")
		for enabled, excluded, applicable in ((1, 1, False), (1, 0, True), (0, 0, False)):
			with self.subTest(enabled=enabled, excluded=excluded):
				self.set_intra_group_exclusion(excluded, self.date)
				enable_einvoicing(self.company, enabled=enabled)
				details = preview(doc.as_json(), details=1)
				self.assertIs(details["intra_group"], True)
				self.assertIs(details["applicable"], applicable)
				if applicable:
					self.assertIn("Commercial Invoice", details["warnings"])
				self.assertTrue(details["out_of_scope_templates"][0])
				self.assertIn("Out of Scope", details["tax_warning"])
				self.assertFalse(preview(doc.as_json()))

	def test_only_a_different_member_qualifies(self):
		doc = self.invoice()
		buyer = doc.customer
		self.join_tax_group()
		for flag in (
			"is_return",
			"uae_is_margin_scheme",
			"uae_is_reverse_charge",
			"uae_is_deemed_supply",
			"uae_tourist_refund",
		):
			doc.set(flag, 1)
			self.assertFalse(preview(doc.as_json(), details=1)["intra_group"])
			doc.set(flag, 0)
		other = make_uae_company("_Test Outside Group", "TOG")
		frappe.get_doc(
			{
				"doctype": "UAE Tax Group",
				"group_name": "_Test Other Group",
				"representative_member": other,
				"members": [{"company": other}, {"company": make_uae_company("_Test Fourth", "TFTH")}],
			}
		).insert()
		for represented in (self.company, other, None):
			frappe.db.set_value(
				"Customer", buyer, {"represents_company": represented, "uae_trn": "100123456789003"}
			)
			details = preview(doc.as_json(), details=1)
			self.assertFalse(details["intra_group"])
			self.assertNotIn("out_of_scope_templates", details)
			self.assertFalse(details["tax_warning"])
		doc.customer = None
		self.assertFalse(preview(doc.as_json(), details=1)["intra_group"])

	def test_group_sale_blocks_before_gl_then_posts_two_corrected_rows(self):
		self.join_tax_group()
		frappe.db.set_value("Company", self.company, "uae_compliance_manual_einvoice_submission", 1)
		rated = get_rate_template(self.company, self.output, 5)
		second = make_einvoice_item("_Test Other Service")
		for enabled, end, applicable in (
			(0, None, False),
			(1, self.date, False),
			(1, frappe.utils.add_days(self.date, -1), True),
		):
			self.set_intra_group_exclusion(1, end)
			enable_einvoicing(self.company, enabled=enabled)
			doc = self.invoice(
				[
					{"item_code": "_Test EInv Service", "rate": 400},
					{"item_code": second.name, "rate": 600, "item_tax_template": rated},
				],
				uae_invoice_type="Commercial Invoice" if applicable else "",
			)
			details = preview(doc.as_json(), details=1)
			self.assertIs(details["applicable"], applicable)
			self.assertIn("Rows 1 and 2", details["tax_warning"])
			self.assertNotIn("select Tax Invoice", details["warnings"])
			self.assertEqual(doc.grand_total, 1050)
			doc.flags.in_import = True
			with self.assertRaisesRegex(EInvoiceError, "Out of Scope"):
				doc.submit()
			self.assert_not_posted(doc)
			doc.flags.in_import = False
			doc.reload()
			for row, template in zip(doc.items, details["out_of_scope_templates"], strict=True):
				row.item_tax_template = template
			doc.save().reload()
			self.assertEqual(doc.taxes[0].rate, 5)
			self.assertEqual(doc.grand_total, 1000)
			self.assertFalse(preview(doc.as_json(), details=1)["warnings"])
			with patch("frappe.enqueue") as enqueue:
				doc.submit().reload()
				enqueue.assert_not_called()
			self.assertEqual([row.uae_vat_category for row in doc.items], ["Out of Scope"] * 2)
			self.assertEqual((doc.total_taxes_and_charges, doc.grand_total), (0, 1000))
			self.assertFalse(frappe.db.exists("GL Entry", {"account": self.output, "voucher_no": doc.name}))
			if applicable:
				model = json.loads(self.log_of(doc).payload)
				self.assertEqual(model["type_code"], "480")
				self.assertEqual([line["category_code"] for line in model["lines"]], ["O", "O"])
			else:
				self.assertIsNone(self.log_of(doc))

	def test_group_templates_respect_item_rules_and_setup(self):
		self.join_tax_group()
		doc = self.invoice([{"item_code": "_Test EInv Zero"}, {"item_code": "_Test EInv Service"}])
		details = preview(doc.as_json(), details=1)
		self.assertIsNone(details["out_of_scope_templates"][0])
		self.assertIn("Item Group", details["tax_warning"])
		with self.assertRaisesRegex(EInvoiceError, "Out of Scope"):
			doc.submit()
		doc.reload()
		base = frappe.get_doc("Item Tax Template", details["out_of_scope_templates"][1])
		for title in ("A Second", "A First"):
			custom = frappe.copy_doc(base)
			custom.title = title
			custom.insert()
		self.assertEqual(preview(doc.as_json(), details=1)["out_of_scope_templates"], [None, custom.name])
		frappe.db.set_value(
			"Item Tax Template", {"company": self.company, "uae_vat_category": "Out of Scope"}, "disabled", 1
		)
		details = preview(doc.as_json(), details=1)
		self.assertEqual(details["out_of_scope_templates"], [None, None])
		self.assertIn(self.company, details["tax_warning"])
		frappe.db.set_value(
			"UAE Compliance VAT Account", {"company": self.company}, "output_vat_account", None
		)
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		self.assertIn("Output VAT Account", preview(doc.as_json(), details=1)["tax_warning"])

	def test_commercial_preview_recommends_a_template_without_changing_the_sale(self):
		doc = self.invoice([{"item_code": "_Test EInv Service"}, {"item_code": "_Test EInv Exempt"}])
		self.assertNotIn("out_of_scope_templates", preview(doc.as_json(), details=1))
		doc.uae_invoice_type = "Commercial Invoice"
		doc.save().reload()
		reason = doc.items[1].uae_exemption_reason_code
		self.assertTrue(reason)
		self.assertEqual(doc.grand_total, 205)
		self.assertFalse(doc.items[0].item_tax_template)
		details = preview(doc.as_json(), details=1)
		self.assertEqual(details["categories"], ["Standard Rated", "Exempt"])
		template, exempt = details["out_of_scope_templates"]
		self.assertTrue(template)
		self.assertIsNone(exempt)
		self.assertIn("Row 1 is Standard Rated", details["warnings"])

		# Apply the suggested line template as Desk would. Keep the 5% header and exemption intact.
		doc.items[0].item_tax_template = template
		doc.save().reload()
		self.assertEqual(doc.taxes[0].rate, 5)
		self.assertEqual(doc.taxes[0].tax_amount, 0)
		self.assertEqual(doc.items[1].uae_exemption_reason_code, reason)
		self.assertEqual(preview(doc.as_json(), details=1)["out_of_scope_templates"], [None, None])
		with patch("frappe.enqueue"):
			doc.submit().reload()
		self.assertEqual(doc.grand_total, 200)
		model = json.loads(self.log_of(doc).payload)
		self.assertEqual(model["type_code"], "480")
		self.assertEqual([line["category_code"] for line in model["lines"]], ["O", "E"])

	def test_commercial_template_choices_respect_item_rules_and_search(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service"}, {"item_code": "_Test EInv Zero"}],
			uae_invoice_type="Commercial Invoice",
		)
		template, restricted = preview(doc.as_json(), details=1)["out_of_scope_templates"]
		self.assertTrue(template)
		self.assertIsNone(restricted)

		def search(item_code, txt=""):
			filters = {
				"company": self.company,
				"valid_from": ["<=", self.date],
				"item_code": item_code,
				"item_group": "All Item Groups",
			}
			return [r[0] for r in commercial_template_query("Item Tax Template", txt, "name", 0, 20, filters)]

		options = search("_Test EInv Service")
		self.assertIn(template, options)
		self.assertEqual(
			{frappe.get_cached_value("Item Tax Template", name, "uae_vat_category") for name in options},
			{"Exempt", "Out of Scope"},
		)
		self.assertEqual(search("_Test EInv Zero"), [])
		self.assertEqual(search("_Test EInv Service", template), [template])
		self.assertEqual(search(None, template), [template])
		self.assertTrue(search("_Test EInv Exempt"))
		self.assertNotIn(template, search("_Test EInv Exempt"))

	def test_commercial_correction_supports_shared_vat_templates(self):
		doc = self.invoice([{"item_code": "_Test EInv Service"}], uae_invoice_type="Commercial Invoice")
		template = frappe.new_doc("Item Tax Template")
		template.title = "_Test Shared VAT"
		template.company = self.company
		template.uae_vat_category = "Standard Rated"
		for account in (self.output, self.input):
			template.append("taxes", {"tax_type": account, "tax_rate": 5})
		doc.items[0].item_tax_template = template.insert().name
		self.assertTrue(preview(doc.as_json(), details=1)["out_of_scope_templates"][0])

	def test_commercial_correction_leaves_item_charge_overrides_for_manual_review(self):
		self.join_tax_group()
		doc = self.invoice([{"item_code": "_Test EInv Service"}], uae_invoice_type="Commercial Invoice")
		freight = frappe.new_doc("Account")
		freight.company = self.company
		freight.account_name = "_Test Item Freight"
		freight.account_type = "Chargeable"
		freight.parent_account = frappe.get_cached_value(
			"Account", doc.items[0].income_account, "parent_account"
		)
		freight.insert()
		doc.append(
			"taxes",
			{
				"account_head": freight.name,
				"charge_type": "On Net Total",
				"description": "Freight",
				"rate": 0,
			},
		)
		template = frappe.new_doc("Item Tax Template")
		template.title = "_Test Freight Override"
		template.company = self.company
		template.uae_vat_category = "Standard Rated"
		template.append("taxes", {"tax_type": freight.name, "tax_rate": 10})
		template.insert()
		doc.items[0].item_tax_template = template.name
		doc.save().reload()
		self.assertEqual(doc.grand_total, 115)
		self.assertEqual(preview(doc.as_json(), details=1)["out_of_scope_templates"], [None])

		# A suitable custom commercial template retains the AED 10 freight override.
		template = frappe.copy_doc(template)
		template.title = "_Test Out of Scope with Freight"
		template.uae_vat_category = "Out of Scope"
		template.append("taxes", {"tax_type": self.output, "tax_rate": 0, "not_applicable": 1})
		doc.items[0].item_tax_template = template.insert().name
		doc.save().reload()
		self.assertEqual(doc.grand_total, 110)
		self.set_intra_group_exclusion(1, self.date)
		self.assertFalse(preview(doc.as_json(), details=1)["tax_warning"])
		with patch("frappe.enqueue"):
			doc.submit().reload()
		self.assertEqual(doc.grand_total, 110)

	def test_group_sale_warns_about_fixed_output_vat(self):
		self.join_tax_group()
		doc = self.invoice(uae_invoice_type="Commercial Invoice")
		doc.items[0].item_tax_template = preview(doc.as_json(), details=1)["out_of_scope_templates"][0]
		doc.save().reload()
		doc.taxes[0].update({"charge_type": "Actual", "tax_amount": 15})
		self.assertIn("Actual", preview(doc.as_json(), details=1)["tax_warning"])
		with self.assertRaisesRegex(EInvoiceError, "Output VAT"):
			doc.submit()
		self.assert_not_posted(doc)

	def test_commercial_credit_keeps_charges_and_rejects_fixed_output_vat(self):
		doc = self.invoice([{"item_code": "_Test EInv Service"}], uae_invoice_type="Commercial Invoice")
		doc.is_return = 1
		doc.uae_invoice_type = "Commercial Credit Note"
		doc.uae_credit_note_reason_code = "VD"
		doc.uae_credit_note_reason = "Volume discount"
		doc.items[0].qty = -1
		template = preview(doc.as_json(), details=1)["out_of_scope_templates"][0]
		self.assertTrue(template)
		doc.items[0].item_tax_template = template
		doc.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": doc.items[0].income_account,
				"description": "Freight",
				"tax_amount": -10,
			},
		)
		doc.save().reload()
		self.assertEqual(doc.grand_total, -110)
		self.assertFalse(preview(doc.as_json(), details=1)["tax_warning"])
		doc.taxes[0].charge_type = "Actual"
		doc.taxes[0].tax_amount = -5
		with self.assertRaisesRegex(EInvoiceError, "Output VAT"):
			doc.submit()
		self.assert_not_posted(doc)

	def test_mixed_invoice_identifies_each_incompatible_category(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service"}, {"item_code": "_Test EInv Zero", "vat_rate": 0}],
			uae_invoice_type="Commercial Invoice",
		)
		warning = preview(doc.as_json(), details=1)["warnings"]
		self.assert_type_options(warning, "Commercial Invoice", "Tax Invoice")
		self.assertIn("Row 1 is Standard Rated.", warning)
		self.assertIn("Row 2 is Zero Rated (0% VAT).", warning)

	def test_changing_type_preserves_and_reports_incompatible_flags(self):
		doc = self.invoice()
		doc.uae_invoice_type = "Commercial Invoice"
		doc.uae_is_deemed_supply = 1
		details = preview(doc.as_json(), details=1)
		self.assertIn('data-field="uae_transaction_type"', details["warnings"])
		self.assertIn("Deemed Supply", details["warnings"])
		doc.save().reload()
		self.assertTrue(doc.uae_is_deemed_supply)
		with self.assertRaisesRegex(EInvoiceError, "Deemed Supply"):
			doc.submit()
		self.assert_not_posted(doc)

	def test_preview_distinguishes_company_setting_from_invoice_scope(self):
		doc = self.invoice()
		doc.posting_date = "2026-12-31"
		doc.uae_invoice_type = "Commercial Invoice"
		enable_einvoicing(self.company, mandatory_from="2027-01-01")
		details = preview(doc.as_json(), details=1)
		self.assertTrue(details["einvoicing_enabled"])
		self.assertFalse(details["applicable"])

		enable_einvoicing(self.company, enabled=0)
		self.assertFalse(preview(doc.as_json(), details=1)["einvoicing_enabled"])
		disable_einvoicing(self.company)
		self.assertFalse(preview(doc.as_json(), details=1)["einvoicing_enabled"])
		doc.customer = ""
		self.assertFalse(preview(doc.as_json(), details=1)["einvoicing_enabled"])

	def test_issued_invoice_keeps_its_electronic_history_after_deactivation(self):
		sent, _ = self.submit()
		excluded, _ = self.submit(uae_einvoice_exclusion="Sovereign Activity")
		disable_einvoicing(self.company)
		ordinary, _ = self.submit(uae_invoice_type="Commercial Invoice")

		for doc, visible in ((sent, True), (excluded, True), (ordinary, False)):
			with self.subTest(invoice=doc.name):
				run_onload(doc.reload())
				self.assertIs(doc.get_onload("uae_show_einvoice_fields"), visible)
		self.assertEqual(sent.get_onload("uae_einvoice_summary").name, sent.uae_einvoice_log)
		self.assertIn("Sovereign Activity", excluded.uae_einvoice_exclusion_reason)
		self.assertEqual(ordinary.uae_invoice_type, "Commercial Invoice")

		enable_einvoicing(self.company)
		run_onload(ordinary.reload())
		self.assertTrue(ordinary.get_onload("uae_show_einvoice_fields"))
		self.assertFalse(ordinary.uae_einvoice_applicable)

	def test_vat_check_applies_even_to_excluded_sales(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Service", "rate": 500}],
			uae_invoice_type="",
			uae_einvoice_exclusion="Sovereign Activity",
		)
		doc.set("taxes", [])
		details = preview(doc.as_json(), details=1)
		self.assertFalse(details["applicable"])
		self.assertTrue(details["einvoicing_enabled"])
		self.assertFalse(details["errors"])
		self.assertEqual(details["warnings"], details["tax_warning"])
		self.assertIn('data-field="taxes"', details["tax_warning"])
		self.assertEqual(details["categories"], ["Standard Rated"])
		doc.save().reload()
		with self.assertRaisesRegex(EInvoiceError, "VAT"):
			doc.submit()
		self.assert_not_posted(doc)
		doc.reload()
		doc.append(
			"taxes",
			{"account_head": self.output, "charge_type": "On Net Total", "rate": 5, "description": "VAT"},
		)
		doc.save().submit()
		self.assertFalse(doc.reload().uae_einvoice_applicable)

	def test_auto_repeat_reuses_the_reference_choice_and_rechecks_it(self):
		original, _enqueue = self.submit()
		repeat = frappe._dict(frequency="Monthly")
		invoice = frappe.copy_doc(original, ignore_no_copy=False)
		self.assertFalse(invoice.uae_invoice_type)
		invoice.docstatus = 0
		invoice.set_posting_time = 1
		invoice.posting_date = original.posting_date
		invoice.run_method("on_recurring", reference_doc=original, auto_repeat_doc=repeat)
		self.assertEqual(invoice.uae_invoice_type, "Tax Invoice")
		with patch("frappe.enqueue"):
			invoice.insert().submit()
		self.assertEqual(json.loads(self.log_of(invoice).payload)["type_code"], "380")

		original.uae_invoice_type = ""
		legacy = frappe.copy_doc(original, ignore_no_copy=False)
		legacy.run_method("on_recurring", reference_doc=original, auto_repeat_doc=repeat)
		self.assertFalse(legacy.uae_invoice_type)

	def test_mapped_credit_requires_its_own_choice(self):
		original, _enqueue = self.submit()
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.uae_invoice_type = "Commercial Credit Note"
		credit.insert()
		warning = preview(credit.as_json(), details=1)["warnings"]
		self.assert_type_options(warning, "Commercial Credit Note", "Tax Credit Note")
		self.assertIn("All items must be Exempt or Out of Scope.", warning)
		with self.assertRaisesRegex(EInvoiceError, "Tax Credit Note"):
			credit.submit()
		self.assert_not_posted(credit)
		credit.reload()
		credit.uae_invoice_type = "Tax Credit Note"
		with patch("frappe.enqueue"):
			credit.save().submit()
		self.assertEqual(json.loads(self.log_of(credit).payload)["type_code"], "381")

	def test_legacy_fallback_only_when_no_recorded_type(self):
		doc = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 100}], uae_invoice_type="")
		self.assertEqual(build_document(doc)[2]["type_code"], "480")
		doc.uae_invoice_type = "Tax Invoice"
		with self.assertRaisesRegex(EInvoiceError, "Invoice Type"):
			build_document(doc)
		with self.assertRaises(EInvoiceError) as error:
			doc.submit()
		self.assert_type_options(str(error.exception), "Tax Invoice", "Commercial Invoice")
		self.assertIn("All items are Exempt or Out of Scope.", str(error.exception))

	def test_tax_credit_note_with_only_exempt_items_offers_both_corrections(self):
		doc = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 100}])
		doc.is_return = 1
		doc.uae_invoice_type = "Tax Credit Note"
		warning = preview(doc.as_json(), details=1)["warnings"]
		self.assert_type_options(warning, "Tax Credit Note", "Commercial Credit Note")
		self.assertIn("At least one item must be Standard Rated or Zero Rated.", warning)

	def test_microvista_uses_tin_for_a_commercial_seller_without_trn(self):
		doc = self.invoice(
			[{"item_code": "_Test EInv Exempt", "rate": 100}], uae_invoice_type="Commercial Invoice"
		)
		self.microvista()
		frappe.db.set_value("Company", self.company, "uae_trn", "")
		xml, _, model = build_document(doc)
		self.assertEqual(validate_xml(xml, provider="Microvista"), [])
		self.assertIn("TRN", " ".join(validate_xml(xml)))
		seller = to_payload(model)["seller"]
		self.assertEqual(seller["tin"], "1234567890")
		self.assertEqual(seller.get("vatIdentifier", ""), "")
		tax_xml = build_document(self.invoice())[0]
		self.assertIn("TRN", " ".join(validate_xml(tax_xml, provider="Microvista")))

	def test_others_requires_a_dedicated_invoice_note(self):
		doc = self.invoice(
			uae_is_continuous_supply=1,
			uae_invoice_period_start=self.date,
			uae_invoice_period_end=self.date,
			uae_billing_frequency="Others",
			remarks="Internal remarks",
		)
		# The invoice fixture disables real providers. Switch only after creating the draft.
		self.assertFalse(preview(doc.as_json(), details=1)["allow_other_frequency"])
		self.microvista()
		self.assertTrue(preview(doc.as_json(), details=1)["allow_other_frequency"])
		for note in ("   ", "a" * 301):
			doc.uae_invoice_note = note
			with self.assertRaisesRegex(EInvoiceError, "Invoice Note"):
				doc.submit()
			self.assert_not_posted(doc)
			doc.reload()

		doc.uae_invoice_note = "Every ten days"
		with patch("frappe.enqueue"):
			doc.save().submit()
		log = self.log_of(doc)
		self.assertIn("<cbc:Note>Every ten days</cbc:Note>", log.xml)
		invoice = to_payload(json.loads(log.payload))["invoice"]
		self.assertEqual(invoice["frequencyOfBilling"], "OTH")
		self.assertEqual(invoice["invoiceNote"], "Every ten days")
		self.assertNotIn("Internal remarks", log.payload)
