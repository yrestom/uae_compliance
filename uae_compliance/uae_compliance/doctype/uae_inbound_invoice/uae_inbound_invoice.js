frappe.ui.form.on("UAE Inbound Invoice", {
	setup(frm) {
		frm.set_query("supplier", () => ({ filters: { disabled: 0 } }));
		frm.set_query("item_code", "items", () => ({
			filters: { disabled: 0, is_purchase_item: 1, has_variants: 0 },
		}));
		frm.set_query("uom", "items", (doc, cdt, cdn) => ({
			query: "erpnext.controllers.queries.get_item_uom_query",
			filters: { item_code: locals[cdt][cdn].item_code },
		}));
		frm.set_df_property("items", "cannot_add_rows", true);
		frm.set_df_property("items", "cannot_delete_rows", true);
	},
});
