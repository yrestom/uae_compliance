// ERPNext 15's form adds the same zero-rate placeholders as AccountsController,
// but only the Python controller marks their origin. Mark just the rows it adds.
(() => {
	const controller = cur_frm.cscript;
	const appendTaxes = controller.add_taxes_from_item_tax_template;
	controller.add_taxes_from_item_tax_template = function (itemTaxMap) {
		const start = this.frm.doc.taxes?.length || 0;
		appendTaxes.call(this, itemTaxMap);
		for (const row of (this.frm.doc.taxes || []).slice(start)) {
			row.set_by_item_tax_template = 1;
		}
	};

	function clearSource(frm, doctype, name) {
		const row = frappe.get_doc(doctype, name);
		row.set_by_item_tax_template = 0;
		row.uae_compliance_from_item_tax_template = 0;
	}

	frappe.ui.form.on(frappe.meta.get_docfield(cur_frm.doctype, "taxes").options, {
		account_head: clearSource,
		charge_type: clearSource,
		rate: clearSource,
	});
})();
