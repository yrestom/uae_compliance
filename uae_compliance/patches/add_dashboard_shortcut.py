"""Add the dashboard to the original public layout without saving or exporting the Workspace."""

import json

import frappe
from frappe.desk.doctype.workspace.workspace import sanitize_content
from frappe.modules.import_file import get_file_path, read_doc_from_file

WORKSPACE = "UAE Compliance"
LABEL = "Compliance Dashboard"
PAGE = "uae-dashboard"


def execute() -> None:
	if not frappe.db.exists("Workspace", {"name": WORKSPACE, "module": WORKSPACE, "public": 1}):
		return

	if frappe.db.get_value("Custom Workspace", WORKSPACE, "content"):
		return

	workspace = frappe.get_doc("Workspace", WORKSPACE)
	if workspace.for_user or any(item.link_to == PAGE or item.label == LABEL for item in workspace.shortcuts):
		return
	if any(item.link_to == PAGE or item.label == LABEL for item in workspace.links):
		return

	shipped = read_doc_from_file(get_file_path(WORKSPACE, "Workspace", WORKSPACE))
	try:
		blocks = json.loads(workspace.content)
	except (TypeError, ValueError):
		return
	if blocks != json.loads(shipped["content"]):
		return

	# Desk joins the block to its shortcut by label. Only the block controls its position.
	blocks.insert(0, {"id": PAGE, "type": "shortcut", "data": {"shortcut_name": LABEL, "col": 12}})
	workspace.append("shortcuts", {"type": "Page", "link_to": PAGE, "label": LABEL}).db_insert()
	frappe.db.set_value(
		"Workspace", WORKSPACE, "content", sanitize_content(json.dumps(blocks)), update_modified=False
	)
