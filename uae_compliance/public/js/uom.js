frappe.ui.form.on("UOM", {
	async refresh(frm) {
		const field = frm.fields_dict.uae_uncefact_code;
		if (!field?.set_data) return;

		// Suggest standard units without restricting locally configured codes.
		field.df.ignore_validation = true;
		if (field.get_data().length) return;

		const units = await frappe.xcall(
			"uae_compliance.uae_compliance.einvoice.unit_codes.get_unit_options"
		);
		field.set_data(units);

		// Enter picks the first suggestion. Keep catalogue order for partial matches and ties.
		const names = new Map(units.map((unit) => [unit.value, unit.description.toLowerCase()]));
		const rank = ({ value }, query) => {
			if (value.toLowerCase() === query) return 0;
			return names.get(value) === query ? 1 : 2;
		};
		if (field.combobox) {
			field.combobox.set_options((query) => {
				const text = query.trim().toLowerCase();
				return field.to_options(units).sort((a, b) => rank(a, text) - rank(b, text));
			});
		} else if (field.awesomplete) {
			field.awesomplete.sort = (a, b) => {
				const text = field.input.value.trim().toLowerCase();
				return rank(a, text) - rank(b, text);
			};
		}
	},
});
