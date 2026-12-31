import json

import frappe
from frappe.modules.import_file import get_file_path, read_doc_from_file
from frappe.tests import IntegrationTestCase

from uae_compliance.patches import add_dashboard_shortcut

WORKSPACE = "UAE Compliance"
PAGE = "uae-dashboard"
LABEL = "Compliance Dashboard"


class TestDashboardWorkspace(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("dashboard_workspace")
		self.addCleanup(frappe.clear_document_cache, "Workspace", WORKSPACE)
		self.addCleanup(frappe.db.rollback, save_point="dashboard_workspace")

		# Restore the pre-upgrade layout in the transaction without exporting a Workspace.
		self.shipped = read_doc_from_file(get_file_path(WORKSPACE, "Workspace", WORKSPACE))
		frappe.db.set_value("Workspace", WORKSPACE, "content", self.shipped["content"])
		frappe.db.delete("Workspace Shortcut", {"parent": WORKSPACE, "link_to": PAGE})
		frappe.db.delete("Custom Workspace", {"workspace": WORKSPACE})
		self.workspace = frappe.get_doc("Workspace", WORKSPACE)

	def test_standard_page_and_one_shortcut_above_existing_blocks(self):
		page = frappe.get_doc("Page", PAGE)
		self.assertEqual((page.standard, page.module, page.title), ("Yes", WORKSPACE, LABEL))
		self.assertCountEqual([r.role for r in page.roles], [r["role"] for r in self.shipped["roles"]])

		before = [item.name for item in self.workspace.shortcuts]
		modified = self.workspace.modified
		add_dashboard_shortcut.execute()
		add_dashboard_shortcut.execute()
		self.workspace.reload()
		self.assertEqual(self.workspace.modified, modified)
		first, *rest = json.loads(self.workspace.content)
		self.assertEqual((first["type"], first["data"]["shortcut_name"]), ("shortcut", LABEL))
		self.assertEqual(rest, json.loads(self.shipped["content"]))
		items = self.workspace.shortcuts
		self.assertEqual([item.name for item in items[:-1]], before)
		self.assertEqual((items[-1].type, items[-1].link_to, items[-1].label), ("Page", PAGE, LABEL))

	def test_local_layout_is_unchanged(self):
		blocks = json.loads(self.workspace.content)
		blocks.reverse()
		frappe.db.set_value("Workspace", WORKSPACE, "content", json.dumps(blocks))
		add_dashboard_shortcut.execute()
		self.assertEqual(json.loads(self.workspace.reload().content), blocks)
		self.assertNotIn(PAGE, [item.link_to for item in self.workspace.shortcuts])

	def test_existing_page_with_local_label_is_kept(self):
		self.workspace.append(
			"shortcuts", {"type": "Page", "link_to": PAGE, "label": "Daily checks"}
		).db_insert()
		add_dashboard_shortcut.execute()
		self.workspace.reload()
		self.assertEqual(
			[item.label for item in self.workspace.shortcuts if item.link_to == PAGE], ["Daily checks"]
		)
		self.assertEqual(self.workspace.content, self.shipped["content"])

	def test_existing_label_for_another_target_is_kept(self):
		self.workspace.append("shortcuts", {"type": "URL", "url": "/local", "label": LABEL}).db_insert()
		add_dashboard_shortcut.execute()
		self.workspace.reload()
		self.assertEqual([item.url for item in self.workspace.shortcuts if item.label == LABEL], ["/local"])
		self.assertEqual(self.workspace.content, self.shipped["content"])

	def test_custom_workspace_keeps_its_layout(self):
		layout = json.dumps([{"id": "local", "type": "spacer", "data": {"col": 12}}])
		frappe.get_doc({"doctype": "Custom Workspace", "workspace": WORKSPACE, "content": layout}).db_insert()
		add_dashboard_shortcut.execute()
		self.assertEqual(frappe.db.get_value("Custom Workspace", WORKSPACE, "content"), layout)
		self.assertEqual(self.workspace.reload().content, self.shipped["content"])
		self.assertNotIn(PAGE, [item.link_to for item in self.workspace.shortcuts])
