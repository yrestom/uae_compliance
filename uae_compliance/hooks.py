app_name = "uae_compliance"
app_title = "UAE Compliance"
app_publisher = "Wahni IT Solutions Pvt Ltd"
app_description = "UAE Compliance for ERPNext"
app_email = "danyrt@wahni.com"
app_license = "agpl-3.0"

# Apps
# ------------------

required_apps = ["frappe/erpnext"]

# Each item in the list will be shown as an app in the apps page
add_to_apps_screen = [
	{
		"name": "uae_compliance",
		"logo": "/assets/uae_compliance/images/uae-compliance-logo.svg",
		"title": "UAE Compliance",
		# v15 redirects /desk to /app. Its app picker matches /app slugs against unmodified
		# workspace names, so /app/uae-compliance would open the first workspace instead.
		"route": "/desk/uae-compliance",
		"has_permission": "uae_compliance.app_permission.has_app_permission",
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/uae_compliance/css/uae_compliance.css"
app_include_js = "uae_party_quick_entry.bundle.js"

# include js, css files in header of web template
# web_include_css = "/assets/uae_compliance/css/uae_compliance.css"
# web_include_js = "/assets/uae_compliance/js/uae_compliance.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "uae_compliance/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "uae_compliance/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "uae_compliance.utils.jinja_methods",
# 	"filters": "uae_compliance.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "uae_compliance.install.before_install"
# after_install = "uae_compliance.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "uae_compliance.uninstall.before_uninstall"
# after_uninstall = "uae_compliance.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "uae_compliance.utils.before_app_install"
# after_app_install = "uae_compliance.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "uae_compliance.utils.before_app_uninstall"
# after_app_uninstall = "uae_compliance.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "uae_compliance.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["uae_compliance.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"uae_compliance.tasks.all"
# 	],
# 	"daily": [
# 		"uae_compliance.tasks.daily"
# 	],
# 	"hourly": [
# 		"uae_compliance.tasks.hourly"
# 	],
# 	"weekly": [
# 		"uae_compliance.tasks.weekly"
# 	],
# 	"monthly": [
# 		"uae_compliance.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "uae_compliance.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "uae_compliance.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
override_doctype_dashboards = {
	"Sales Invoice": "uae_compliance.uae_compliance.overrides.sales_invoice.get_dashboard_data",
}

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["uae_compliance.utils.before_request"]
# after_request = ["uae_compliance.utils.after_request"]

# Job Events
# ----------
# before_job = ["uae_compliance.utils.before_job"]
# after_job = ["uae_compliance.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"uae_compliance.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []


# Phase 0 hooks
# ------------------
before_install = "uae_compliance.patches.check_version_compatibility.execute"
after_install = "uae_compliance.install.after_install"
setup_wizard_complete = "uae_compliance.uae_compliance.setup.fill_unit_codes"
before_uninstall = "uae_compliance.uninstall.before_uninstall"
before_migrate = "uae_compliance.patches.check_version_compatibility.execute"
before_tests = "uae_compliance.tests.before_tests"

doctype_js = {
	"UOM": "public/js/uom.js",
	"Customer": ["public/js/customer_rules.js", "public/js/customer.js"],
	"Purchase Invoice": ["public/js/purchase_invoice.js", "public/js/item_tax_source.js"],
	"Item Tax Template": "uae_compliance/client_scripts/item_tax_template.js",
	"Supplier Quotation": "public/js/item_tax_source.js",
	"Purchase Order": "public/js/item_tax_source.js",
	"Purchase Receipt": "public/js/item_tax_source.js",
	"Quotation": "public/js/item_tax_source.js",
	"Sales Order": ["uae_compliance/client_scripts/transaction_tab.js", "public/js/item_tax_source.js"],
	"Delivery Note": ["uae_compliance/client_scripts/transaction_tab.js", "public/js/item_tax_source.js"],
	"Sales Invoice": [
		"uae_compliance/client_scripts/transaction_tab.js",
		"uae_compliance/client_scripts/sales_invoice.js",
		"public/js/sales_invoice.js",
		"public/js/item_tax_source.js",
	],
}

override_doctype_class = {
	"Customer": "uae_compliance.uae_compliance.overrides.address.UAECustomer",
	"Supplier": "uae_compliance.uae_compliance.overrides.address.UAESupplier",
}

doc_events = {
	(
		"Quotation",
		"Sales Order",
		"Delivery Note",
		"Supplier Quotation",
		"Purchase Order",
		"Purchase Receipt",
	): {
		"validate": "uae_compliance.uae_compliance.overrides.vat_checks.keep_item_tax_source",
	},
	"UAE Compliance Settings": {
		"on_update": "uae_compliance.uae_compliance.setup.sales_item_tax_templates.create_sales_item_tax_templates",
	},
	"Company": {
		"validate": "uae_compliance.uae_compliance.overrides.company.validate",
		"on_update": "uae_compliance.uae_compliance.overrides.company.hide_erpnext_regional_fields",
	},
	"Address": {
		"before_insert": "uae_compliance.uae_compliance.overrides.address.set_primary_address_fields",
		"validate": "uae_compliance.uae_compliance.overrides.address.validate",
	},
	("Sales Order", "Quotation", "Delivery Note"): {
		"validate": "uae_compliance.uae_compliance.overrides.transaction.set_vat_category_defaults",
	},
	("Sales Order", "Delivery Note"): {
		"validate": "uae_compliance.uae_compliance.overrides.transaction.validate_uae_fields",
	},
	"Sales Invoice": {
		"onload": "uae_compliance.uae_compliance.overrides.sales_invoice.onload",
		"validate": "uae_compliance.uae_compliance.overrides.sales_invoice.validate",
		"on_recurring": "uae_compliance.uae_compliance.overrides.sales_invoice.on_recurring",
		"before_update_after_submit": "uae_compliance.uae_compliance.overrides.sales_invoice.before_update_after_submit",
		"before_submit": [
			"uae_compliance.uae_compliance.overrides.sales_invoice.before_submit",
			"uae_compliance.uae_compliance.einvoice.pipeline.validate_before_submit",
		],
		"on_submit": "uae_compliance.uae_compliance.einvoice.pipeline.queue_einvoice",
		"before_cancel": "uae_compliance.uae_compliance.einvoice.pipeline.guard_cancellation",
	},
	"Purchase Invoice": {
		"validate": "uae_compliance.uae_compliance.overrides.purchase_invoice.validate",
		"on_cancel": "uae_compliance.uae_compliance.einvoice.reconciliation.release_cancelled_invoice",
	},
	("Purchase Invoice", "Purchase Receipt"): {
		"validate": "uae_compliance.uae_compliance.einvoice.inbound_transactions.validate_purchase",
		"on_update": "uae_compliance.uae_compliance.einvoice.inbound_transactions.refresh_status",
		"on_submit": "uae_compliance.uae_compliance.einvoice.inbound_transactions.refresh_status",
		"on_cancel": "uae_compliance.uae_compliance.einvoice.inbound_transactions.refresh_status",
		"after_delete": "uae_compliance.uae_compliance.einvoice.inbound_transactions.refresh_status",
	},
	("Customer", "Supplier"): {
		"validate": "uae_compliance.uae_compliance.overrides.party.validate_trn_and_tin",
	},
	"Item Tax Template": {
		"validate": "uae_compliance.uae_compliance.overrides.item_tax_template.validate",
	},
	"Item": {
		"on_update": "uae_compliance.uae_compliance.overrides.item.on_update",
	},
	"Product Bundle": {
		"validate": "uae_compliance.uae_compliance.overrides.product_bundle.validate",
	},
}

jinja = {
	"methods": [
		"uae_compliance.uae_compliance.utils.currency.get_exchange_rate_disclosure",
		"uae_compliance.uae_compliance.utils.qr_code.get_tax_invoice_qr_code",
		"uae_compliance.uae_compliance.utils.print_data.get_tax_invoice_data",
		"uae_compliance.uae_compliance.invoice_print.uae_invoice_print",
		"uae_compliance.uae_compliance.utils.print_data.get_print_buyer_trn",
		"uae_compliance.uae_compliance.utils.print_data.get_credit_note_values",
	]
}

scheduler_events = {
	"cron": {
		"*/5 * * * *": ["uae_compliance.uae_compliance.einvoice.pipeline.process_pending"],
	},
}
