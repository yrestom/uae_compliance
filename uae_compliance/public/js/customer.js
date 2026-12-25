/* global uae_compliance */
frappe.ui.form.on("Customer", {
	before_load(frm) {
		// Frappe waits for before_load before triggering default Link values.
		uae_compliance.customer.clear_passport_default(frm.doc);
	},
	refresh(frm) {
		// ERPNext searches these links using the saved Customer name.
		for (const fieldname of ["customer_primary_address", "customer_primary_contact"]) {
			if (!frappe.meta.get_docfield("Customer", fieldname).hidden) {
				frm.toggle_display(fieldname, !frm.is_new());
			}
		}
		return frm.trigger("uae_buyer_requirements");
	},
	customer_type: (frm) => frm.trigger("uae_buyer_requirements"),
	uae_buyer_category: (frm) => frm.trigger("uae_buyer_requirements"),
	uae_compliance_uae_vat_registered: (frm) => frm.trigger("uae_buyer_requirements"),
	uae_compliance_peppol_registered: (frm) => frm.trigger("uae_buyer_requirements"),
	customer_primary_address: (frm) => frm.trigger("uae_buyer_requirements"),

	async uae_buyer_requirements(frm) {
		const doc = frm.doc;
		const buyer = uae_compliance.customer;
		const business = buyer.business(doc);
		frm.toggle_reqd("uae_buyer_category", buyer.needs_category(doc));
		frm.toggle_reqd("uae_trn", buyer.needs_trn(doc));
		frm.toggle_reqd("uae_tin", buyer.needs_tin(doc));
		frm.toggle_reqd("customer_primary_address", business && !frm.is_new());
		if (!frm.is_new() && business) {
			frm.toggle_display("primary_address_and_contact_detail", true);
		}

		const label = __("Customer Primary Address");
		frm.remove_custom_button(label);
		if (frm.is_new() && business && !doc.customer_primary_address) {
			frm.add_custom_button(label, () => frm.trigger("uae_enter_primary_address"));
		}

		const address = doc.customer_primary_address;
		let country = doc.country;
		if (business && address) {
			const { message } = await frappe.db.get_value("Address", address, "country");
			if (frm.doc !== doc || doc.customer_primary_address !== address) return;
			country = message?.country;
		}
		frm.toggle_reqd("uae_legal_registration_id", buyer.needs_legal_id(doc, country));
	},

	async validate(frm) {
		const doc = frm.doc;
		if (
			!frm.is_new() ||
			doc.customer_primary_address ||
			!uae_compliance.customer.business(doc)
		) {
			return;
		}
		await frappe.model.with_doctype("Address");
		const details = uae_compliance.customer.address_details();
		const address_ready = () =>
			details.every((df) => !df.reqd || doc[df.fieldname]) &&
			doc.address_line1 &&
			doc.city &&
			doc.country &&
			(doc.country !== "United Arab Emirates" || doc.uae_emirate);
		if (!address_ready()) {
			await frm.trigger("uae_enter_primary_address");
			if (!address_ready()) frappe.validated = false;
		}
	},

	async uae_enter_primary_address(frm) {
		await frappe.model.with_doctype("Address");
		const fields = [
			"address_line1",
			"address_line2",
			"city",
			"country",
			"state",
			"uae_emirate",
		].map((fieldname) => {
			const { label, fieldtype, options } = frappe.meta.get_docfield("Address", fieldname);
			return {
				fieldname,
				label,
				fieldtype,
				options,
				reqd: ["address_line1", "city", "country"].includes(fieldname),
				...(fieldname === "uae_emirate" && {
					depends_on: "eval:doc.country=='United Arab Emirates'",
					mandatory_depends_on: "eval:doc.country=='United Arab Emirates'",
				}),
			};
		});
		fields.push(...uae_compliance.customer.address_details());
		// Send the same temporary fields as Quick Entry. ERPNext creates and links the Address on insert.
		return new Promise((resolve) => {
			const dialog = new frappe.ui.Dialog({
				title: __("Customer Primary Address"),
				fields: fields.map((field) => ({ ...field, default: frm.doc[field.fieldname] })),
				primary_action_label: __("Use Address"),
				primary_action(values) {
					for (const { fieldname } of fields) {
						frm.doc[fieldname] = values[fieldname] || "";
					}
					frm.dirty();
					frm.trigger("uae_buyer_requirements");
					dialog.hide();
				},
				onhide: resolve,
			});
			dialog.show();
		});
	},
});
