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
	if (redraw) grid.reset_grid();
}
