frappe.ui.form.on("UAE Party Information Request", {
	refresh(frm) {
		if (frm.doc.status !== "Submitted" || !frm.perm[0].write) return;

		frm.add_custom_button(__("Approve"), () => {
			frappe.confirm(
				__("Save these details and update the customer, its address and its contact?"),
				() => frm.call("approve").then(() => frm.reload_doc())
			);
		}).addClass("btn-primary");

		frm.add_custom_button(__("Reject"), () => {
			frappe.prompt(
				{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 },
				({ reason }) => frm.call("reject", { reason }).then(() => frm.reload_doc()),
				__("Reject Request")
			);
		});
	},
});
