import frappe
from erpnext.stock.get_item_details import NOT_APPLICABLE_TAX, get_item_tax_map
from frappe.tests.utils import FrappeTestCase

from uae_compliance.patches import add_sales_item_tax_templates
from uae_compliance.tests import get_vat_accounts, make_uae_company
from uae_compliance.uae_compliance.doctype.uae_compliance_settings.test_company_actions import make_manager

SETTINGS = "UAE Compliance Settings"
TEMPLATE = "Item Tax Template"


class TestSalesItemTaxTemplates(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = make_uae_company("_Test UAE Sales Templates", "TUST")
		cls.output, cls.input = get_vat_accounts(cls.company)
		cls.manager = make_manager()

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("before_sales_templates")
		self.addCleanup(frappe.clear_document_cache, SETTINGS, SETTINGS)
		self.addCleanup(frappe.db.rollback, save_point="before_sales_templates")
		self.settings = frappe.get_doc(SETTINGS)
		self.settings.set("vat_accounts", [{"company": self.company, "output_vat_account": self.output}])

	def test_no_templates_for_non_uae_company(self):
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)
		frappe.db.set_value("Company", self.company, "country", "Oman")
		before = frappe.db.count(TEMPLATE, {"company": self.company})
		with self.set_user(self.manager):
			self.settings.save()
		self.assertEqual(frappe.db.count(TEMPLATE, {"company": self.company}), before)

	def test_settings_save_creates_output_only_templates_once(self):
		before = frappe.db.count(TEMPLATE, {"company": self.company})
		with self.set_user(self.manager):
			self.settings.save()
			self.settings.save()
			self.assertEqual(frappe.db.count(TEMPLATE, {"company": self.company}), before + 4)
			for category in ("Standard Rated", "Zero Rated", "Exempt", "Out of Scope"):
				template = frappe.get_doc(TEMPLATE, f"UAE {category} - TUST")
				self.assertEqual(template.uae_vat_category, category)
				self.assertFalse(template.uae_exemption_reason_code)
				self.assertFalse(frappe.db.exists("Item Tax", {"item_tax_template": template.name}))
				# ERPNext only excludes NOT_APPLICABLE_TAX from fixed Actual allocations.
				rates = get_item_tax_map(
					doc={"company": self.company}, tax_template=template.name, as_json=False
				)
				self.assertEqual(
					rates, {self.output: 5 if category == "Standard Rated" else NOT_APPLICABLE_TAX}
				)

	def test_upgrade_reuses_equivalent_and_preserves_local_templates(self):
		# The site already had an account mapping before the upgrade.
		self.settings.vat_accounts[0].db_insert()
		for title, category, account, rate, excluded, disabled in (
			("Local Zero", "Zero Rated", self.output, 0, 1, 0),
			("UAE Exempt", "Exempt", self.output, 0, 0, 0),
			("UAE Out of Scope", "Out of Scope", self.input, 0, 1, 0),
			("UAE Standard Rated", "Standard Rated", self.output, 5, 0, 1),
		):
			frappe.get_doc(
				{
					"doctype": TEMPLATE,
					"title": title,
					"company": self.company,
					"uae_vat_category": category,
					"disabled": disabled,
					"taxes": [{"tax_type": account, "tax_rate": rate, "not_applicable": excluded}],
				}
			).insert()

		before = frappe.db.count(TEMPLATE, {"company": self.company})
		add_sales_item_tax_templates.execute()
		add_sales_item_tax_templates.execute()
		self.assertEqual(frappe.db.count(TEMPLATE, {"company": self.company}), before + 3)
		self.assertFalse(frappe.db.exists(TEMPLATE, "UAE Zero Rated - TUST"))
		self.assertFalse(frappe.get_doc(TEMPLATE, "UAE Exempt - TUST").taxes[0].not_applicable)
		self.assertEqual(frappe.get_doc(TEMPLATE, "UAE Out of Scope - TUST").taxes[0].tax_type, self.input)
		self.assertTrue(frappe.get_doc(TEMPLATE, "UAE Standard Rated - TUST").disabled)

	def test_switching_output_account_keeps_original_templates(self):
		with self.set_user(self.manager):
			self.settings.save()
			self.settings.vat_accounts[0].output_vat_account = self.input
			self.settings.save()
		self.assertEqual(frappe.get_doc(TEMPLATE, "UAE Exempt - TUST").taxes[0].tax_type, self.output)
		self.assertEqual(frappe.get_doc(TEMPLATE, "UAE Exempt 2 - TUST").taxes[0].tax_type, self.input)
