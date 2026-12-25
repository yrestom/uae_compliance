// Loaded with the Customer form and also bundled for Quick Entry, which can open first.
frappe.provide("uae_compliance").customer = {
	clear_passport_default(doc) {
		// Frappe defaults Country links to the user's country, even for an overseas buyer.
		if (doc.__islocal && doc.uae_legal_registration_type !== "Passport") {
			doc.uae_passport_country = "";
		}
	},

	needs_category(doc) {
		return doc.customer_type === "Company";
	},

	business(doc) {
		return this.needs_category(doc) && ["B2B", "B2G"].includes(doc.uae_buyer_category);
	},

	needs_trn(doc) {
		return this.business(doc) && doc.uae_compliance_uae_vat_registered === "Yes";
	},

	needs_tin(doc) {
		return this.business(doc) && doc.uae_compliance_peppol_registered === "Yes";
	},

	address_details() {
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
	},

	needs_legal_id(doc, country) {
		return (
			this.business(doc) &&
			country === "United Arab Emirates" &&
			(doc.uae_compliance_uae_vat_registered === "No" ||
				doc.uae_compliance_peppol_registered === "Yes")
		);
	},
};
