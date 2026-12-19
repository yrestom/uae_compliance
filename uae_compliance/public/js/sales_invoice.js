// Use the same checks as Sales Invoice.validate, including for mapped drafts.
(() => {
	function checkDraft(frm) {
		return frappe.call({
			method: "uae_compliance.uae_compliance.overrides.sales_invoice.preview",
			args: { invoice: JSON.stringify(frm.doc) },
		});
	}

	function clearWarning(frm) {
		frm.uae_warning?.remove();
		frm.uae_warning = null;
	}

	function scheduleCheck(frm) {
		if (frm.doctype !== "Sales Invoice") return;

		clearTimeout(frm.uae_check_timer);
		const doc = frm.doc;
		const revision = (frm.uae_check_revision = (frm.uae_check_revision || 0) + 1);
		if (doc.docstatus || !doc.customer || !doc.company || !doc.posting_date) {
			clearWarning(frm);
			return;
		}

		const current = () =>
			frm.doc === doc && !doc.docstatus && revision === frm.uae_check_revision;
		// Party defaults, addresses, item details and taxes can finish in separate requests.
		frm.uae_check_timer = setTimeout(async () => {
			await frappe.after_ajax();
			if (!current()) return;
			const { message } = await checkDraft(frm);
			if (!current()) return;
			clearWarning(frm);
			if (message) {
				const title = __("Complete the E-Invoice Details");
				frm.dashboard.set_headline_alert(
					`<strong>${title}</strong>${message}`,
					"orange"
				);
				// v15 appends the alert without returning it. Keep other form messages intact.
				frm.uae_warning = frm.layout.message.children().last();
			}
		}, 250);
	}

	function goToField(frm, { field, row }) {
		frappe.hide_msgprint();
		if (!Number(row)) {
			frm.scroll_to_field(field);
			return;
		}

		frm.scroll_to_field("items", false);
		const grid = frm.fields_dict.items.grid;
		const pages = grid.grid_pagination;
		const page = Math.ceil(Number(row) / pages.page_length);
		if (page !== pages.page_index) pages.go_to_page(page);
		const item = frm.doc.items[Number(row) - 1];
		const gridRow = item && grid.get_row(item.name);
		gridRow?.toggle_view(true, () => {
			const control = gridRow.grid_form.fields_dict[field];
			if (!control) return;
			control.section?.collapse(false);
			// GridRowForm focuses its first input after 500 ms. Focus the requested field next.
			setTimeout(() => {
				if (gridRow.get_open_form() !== gridRow) return;
				control.$wrapper[0].scrollIntoView({ block: "center" });
				control.set_focus();
			}, 500);
		});
	}

	frappe.ui.form.on("Sales Invoice", {
		setup(frm) {
			// A customer, address or item may have been corrected in another tab.
			$(window)
				.off("focus.uae_invoice")
				.on("focus.uae_invoice", () => {
					if (cur_frm === frm && frappe.get_route()[0] === "Form") scheduleCheck(frm);
				});
			$(document)
				.off("click.uae_invoice", ".uae-invoice-field")
				.on("click.uae_invoice", ".uae-invoice-field", (event) => {
					if (cur_frm === frm) goToField(frm, event.currentTarget.dataset);
				});
		},
		refresh: scheduleCheck,
		async validate(frm) {
			if (!frm.doc.customer || !frm.doc.company || !frm.doc.posting_date) return;
			// Show all gaps together before Desk's individual mandatory checks.
			const { message } = await checkDraft(frm);
			if (message) {
				frappe.validated = false;
				frappe.msgprint({
					title: __("Complete the E-Invoice Details"),
					message,
					indicator: "red",
				});
			}
		},
	});

	for (const field of [
		"customer",
		"customer_address",
		"shipping_address_name",
		"company_address",
		"company",
		"posting_date",
		"due_date",
		"currency",
		"conversion_rate",
		"grand_total",
		"total_advance",
		"is_return",
		"return_against",
		"uae_einvoice_exclusion",
		"uae_emirate",
		"uae_credit_note_reason",
		"uae_credit_note_reason_code",
		"uae_is_deemed_supply",
		"uae_is_free_zone_supply",
		"uae_free_zone_beneficiary_id",
		"uae_is_margin_scheme",
		"uae_is_summary_invoice",
		"uae_is_continuous_supply",
		"uae_invoice_period_start",
		"uae_invoice_period_end",
		"uae_billing_frequency",
		"uae_is_agent_billing",
		"uae_principal_trn",
		"uae_is_reverse_charge",
		"uae_reverse_charge_type",
		"uae_rc_declaration",
		"uae_tourist_refund",
		"taxes_and_charges",
	]) {
		frappe.ui.form.on("Sales Invoice", field, scheduleCheck);
	}
	for (const field of [
		"items_add",
		"items_remove",
		"items_move",
		"item_code",
		"item_name",
		"item_tax_template",
		"uom",
		"qty",
		"rate",
		"uae_vat_category",
		"uae_margin_purchase_price",
	]) {
		frappe.ui.form.on("Sales Invoice Item", field, scheduleCheck);
	}
	for (const field of ["taxes_add", "taxes_remove", "account_head", "rate", "tax_amount"]) {
		frappe.ui.form.on("Sales Taxes and Charges", field, scheduleCheck);
	}
})();
