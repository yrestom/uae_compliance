class UAEPartyQuickEntryForm extends frappe.ui.form.ContactAddressQuickEntryForm {
	async setup() {
		await frappe.model.with_doctype("Address");
		return super.setup();
	}

	get_variant_fields() {
		const { fieldname, fieldtype, label, options } = frappe.meta.get_docfield("Address", "uae_emirate");
		const in_uae = (doc) => doc.country_address === "United Arab Emirates";
		return [
			...super.get_variant_fields(),
			{
				fieldname,
				fieldtype,
				label,
				options,
				depends_on: in_uae,
				mandatory_depends_on: in_uae,
			},
		];
	}
}

frappe.ui.form.CustomerQuickEntryForm = UAEPartyQuickEntryForm;
frappe.ui.form.SupplierQuickEntryForm = UAEPartyQuickEntryForm;
