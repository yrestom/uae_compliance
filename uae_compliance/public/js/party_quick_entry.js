class UAEAddressQuickEntryForm extends frappe.ui.form.QuickEntryForm {
	update_doc(values) {
		const doc = super.update_doc(values);
		if (doc.__islocal && doc.country && doc.country !== "United Arab Emirates") {
			// An omitted field would get the Address default again on insert.
			doc.uae_emirate = "";
		}
		return doc;
	}
}

class UAEPartyQuickEntryForm extends frappe.ui.form.ContactAddressQuickEntryForm {
	async setup() {
		await frappe.model.with_doctype("Address");
		return super.setup();
	}

	get_variant_fields() {
		const { fieldname, fieldtype, label, options } = frappe.meta.get_docfield(
			"Address",
			"uae_emirate"
		);
		const in_uae = (doc) => doc.country === "United Arab Emirates";
		return [
			...super.get_variant_fields(),
			{
				fieldname,
				fieldtype,
				label,
				options,
				depends_on: in_uae,
				// Supplier.country can be defaulted even when no address is being created.
				mandatory_depends_on: (doc) => in_uae(doc) && Boolean(doc.address_line1),
			},
		];
	}
}

frappe.ui.form.AddressQuickEntryForm = UAEAddressQuickEntryForm;
frappe.ui.form.SupplierQuickEntryForm = UAEPartyQuickEntryForm;

class UAECustomerQuickEntryForm extends UAEPartyQuickEntryForm {
	static clear_passport_default(doc) {
		// Frappe defaults Country links to the user's country, even for an overseas buyer.
		if (doc.__islocal && doc.uae_legal_registration_type !== "Passport") {
			doc.uae_passport_country = "";
		}
	}

	static business(doc) {
		return doc.customer_type === "Company" && ["B2B", "B2G"].includes(doc.uae_buyer_category);
	}

	static address_details() {
		// ERPNext copies pincode. Keep Address email and phone separate from the primary Contact.
		const details = [];
		for (const name of ["pincode", "email_id", "phone"]) {
			const { label, fieldtype, options, reqd } = frappe.meta.get_docfield("Address", name);
			if (name !== "pincode" && !reqd) continue;
			details.push({
				fieldname: name === "pincode" ? name : `uae_compliance_address_${name}`,
				label,
				fieldtype,
				options,
				reqd,
			});
		}
		return details;
	}

	static needs_legal_id(doc, country) {
		return (
			this.business(doc) &&
			country === "United Arab Emirates" &&
			(doc.uae_compliance_uae_vat_registered === "No" ||
				doc.uae_compliance_peppol_registered === "Yes")
		);
	}

	render_dialog() {
		UAECustomerQuickEntryForm.clear_passport_default(this.doc);
		super.render_dialog();
		// Frappe reattaches Customer metadata during render. Keep these rules local to the dialog.
		const buyer = UAECustomerQuickEntryForm;
		const rules = {
			uae_buyer_category: (doc) => doc.customer_type === "Company",
			uae_trn: (doc) =>
				buyer.business(doc) && doc.uae_compliance_uae_vat_registered === "Yes",
			uae_tin: (doc) =>
				buyer.business(doc) && doc.uae_compliance_peppol_registered === "Yes",
			uae_legal_registration_id: (doc) => buyer.needs_legal_id(doc, doc.country),
		};
		for (const [name, mandatory_depends_on] of Object.entries(rules)) {
			const field = this.dialog.fields_dict[name];
			field.df = { ...field.df, mandatory_depends_on };
		}
		this.dialog.refresh_dependency();
	}

	get_variant_fields() {
		const fields = super.get_variant_fields();
		const buyer = UAECustomerQuickEntryForm;
		const details = buyer.address_details();
		const address_needed = (doc) =>
			(buyer.business(doc) && !doc.customer_primary_address) ||
			Boolean(doc.address_line1 || doc.city || doc.country) ||
			details.some(({ fieldname }) => doc[fieldname]);
		for (const field of fields) {
			if (["address_line1", "city", "country"].includes(field.fieldname)) {
				field.mandatory_depends_on = address_needed;
			}
		}
		for (const field of details) {
			if (field.reqd) {
				field.reqd = 0;
				field.mandatory_depends_on = address_needed;
			}
		}
		fields.splice(fields.findIndex((df) => df.fieldname === "pincode"), 1, ...details);

		const buyer_field = (name) => ({ ...frappe.meta.get_docfield("Customer", name) });
		const buyer_fields = [
			buyer_field("uae_buyer_category"),
			buyer_field("uae_compliance_uae_vat_registered"),
			buyer_field("uae_trn"),
			buyer_field("uae_compliance_peppol_registered"),
			buyer_field("uae_tin"),
			buyer_field("uae_compliance_einvoicing_status"),
			buyer_field("uae_compliance_non_applicability_reason"),
			buyer_field("uae_compliance_mandatory_from"),
			{ fieldtype: "Column Break" },
			buyer_field("uae_legal_registration_type"),
			buyer_field("uae_legal_registration_id"),
			buyer_field("uae_licence_authority"),
			buyer_field("uae_passport_country"),
		];
		return [
			{ fieldtype: "Section Break", label: __("UAE Compliance") },
			...buyer_fields.filter(
				(field) => !this.mandatory.some((df) => df.fieldname === field.fieldname)
			),
			...fields,
		];
	}
}

frappe.ui.form.CustomerQuickEntryForm = UAECustomerQuickEntryForm;
