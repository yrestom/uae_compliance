frappe.ui.form.on("UOM", {
	async refresh(frm) {
		const field = frm.fields_dict.uae_uncefact_code;
		if (!field?.set_data) return;

		// Suggest standard units without restricting locally configured codes.
		field.df.ignore_validation = true;
		if (!field.get_data().length) {
			const units = await frappe.xcall(
				"uae_compliance.uae_compliance.einvoice.unit_codes.get_unit_options"
			);
			field.set_data(units);
		}
	},
});
