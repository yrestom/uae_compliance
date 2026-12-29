// The UAE tab of Sales Order, Delivery Note and Sales Invoice, shown only for a UAE company.
for (const doctype of ["Sales Order", "Delivery Note", "Sales Invoice"]) {
	frappe.ui.form.on(doctype, {
		refresh: toggle_uae_tab,
		company: toggle_uae_tab,
	});
}

async function toggle_uae_tab(frm) {
	const company = frm.doc.company;
	const country = company ? await frappe.db.get_value("Company", company, "country") : null;

	// The company may have been changed while awaiting the server round-trip.
	if (company !== frm.doc.company) return;

	const is_uae = country?.message?.country === "United Arab Emirates";
	frm.set_df_property("uae_tab", "hidden", is_uae ? 0 : 1);
	if (frm.doctype !== "Sales Invoice") return;
	frm.toggle_display(
		[
			"uae_details_section",
			"uae_period_section",
			"uae_credit_note_section",
			"uae_emirate",
			"uae_rc_section",
		],
		is_uae
	);

	const grid = frm.fields_dict.items.grid;
	let redraw = false;
	for (const name of [
		"uae_vat_category",
		"uae_exemption_reason_code",
		"uae_margin_purchase_price",
	]) {
		const hidden = !is_uae || Boolean(frappe.meta.get_docfield(grid.doctype, name).hidden);
		if (Boolean(grid.fields_map[name].hidden) !== hidden) {
			grid.update_docfield_property(name, "hidden", Number(hidden));
			redraw = true;
		}
	}
	// v15 stops after ten columns. Make room for VAT Category only on the stock grid.
	const defaults = { item_code: 4, qty: 2, rate: 2, amount: 2 };
	const standard = Object.entries(defaults).every(
		([key, width]) => frappe.meta.get_docfield(grid.doctype, key).columns === width
	);
	if (standard && !grid.user_defined_columns?.length && !grid.editable_fields) {
		const compact = is_uae && grid.fields_map.uae_vat_category.in_list_view;
		for (const name of ["item_code", "qty"]) {
			const width = defaults[name] - Number(compact);
			if (grid.fields_map[name].columns !== width) {
				grid.update_docfield_property(name, "columns", width);
				redraw = true;
			}
		}
	}
	if (redraw) grid.reset_grid();
}
