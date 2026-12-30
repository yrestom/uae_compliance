frappe.ui.form.on("UAE E-Invoice Log", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.direction === "Inbound") {
			if (frm.doc.status === "Invalid" && frm.doc.xml && frm.has_perm("write")) {
				frm.add_custom_button(__("Revalidate"), async () => {
					const status = await frappe.xcall(
						"uae_compliance.uae_compliance.einvoice.inbound.revalidate",
						{
							name: frm.doc.name,
						}
					);
					await frm.reload_doc();
					const valid = status === "Delivered";
					frappe.show_alert({
						message: valid
							? __("Revalidated. See Status Detail.")
							: __("Still invalid. Review Errors."),
						indicator: valid ? "green" : "orange",
					});
				});
			}
			return;
		}
		if (frm.doc.direction !== "Outbound") return;

		if (frm.doc.__onload?.can_retry) {
			frm.add_custom_button(__("Retry"), () => {
				frm.call("retry").then(() => frm.reload_doc());
			});
		}

		const timeout = frm.doc.__onload?.can_recheck_timeout;
		if (timeout) {
			const message = frm.doc.__onload.manual_timeout_check
				? __(
						"Microvista timed out waiting for delivery confirmation. No automatic check is due. Use Check Status to check manually without resending."
				  )
				: __(
						"Microvista timed out waiting for delivery confirmation. Use Check Status to check this invoice again without resending it."
				  );
			frm.set_intro(message, "orange");
		}

		if (timeout || ["Submitted", "Delivered"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Check Status"), () => {
				frm.call("check_status").then(() => frm.reload_doc());
			});
		}
	},
});
