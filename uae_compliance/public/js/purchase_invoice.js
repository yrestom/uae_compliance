frappe.ui.form.on("Purchase Invoice", {
	onload_post_render(frm) {
		// BuyingController.onload applies the site default to every new bill, including mapped returns.
		if (frm.is_new() && frm.doc.is_return && frm.doc.uae_inbound_invoice) {
			return frm.set_value("disable_rounded_total", 1);
		}
	},
});
