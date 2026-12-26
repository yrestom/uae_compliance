// Use the same checks as Sales Invoice.validate, including for mapped drafts.
(() => {
	// One Desk control edits the same seven flags used by imports, printing and PINT.
	const transactionFlags = [
		"uae_is_free_zone_supply",
		"uae_is_ecommerce_supply",
		"uae_is_continuous_supply",
		"uae_is_agent_billing",
		"uae_is_summary_invoice",
		"uae_is_margin_scheme",
		"uae_is_deemed_supply",
	];
	const taxOnly = new Set([
		"uae_is_summary_invoice",
		"uae_is_margin_scheme",
		"uae_is_deemed_supply",
	]);

	const creditReasons = [
		{
			value: "DL8.61.1.A",
			label: __("Supply Cancellation"),
			description: __("The supply was cancelled after invoicing."),
		},
		{
			value: "DL8.61.1.B",
			label: __("Change in Tax Treatment"),
			description: __("The nature of the supply changed, so its VAT treatment changed too."),
		},
		{
			value: "DL8.61.1.C",
			label: __("Price Adjustment"),
			description: __("The agreed price changed after invoicing."),
		},
		{
			value: "DL8.61.1.D",
			label: __("Goods or Services Return"),
			description: __(
				"The customer returned all or part of the supply and received a full or partial refund."
			),
		},
		{
			value: "DL8.61.1.E",
			label: __("Tax Correction"),
			description: __(
				"The original invoice charged VAT or applied a VAT treatment in error."
			),
		},
		{
			value: "VD",
			label: __("Volume Discount"),
			description: __(
				"The customer earned a discount based on purchase volume. The e-invoice omits the original invoice number and date."
			),
		},
	];

	function describeCreditReason(frm) {
		const selected = creditReasons.find(
			(option) => option.value === frm.doc.uae_credit_note_reason_code
		);
		frm.fields_dict.uae_credit_note_reason_code.set_description(selected?.description || "");
	}

	function refreshTypes(frm) {
		const doc = frm.doc;
		if (doc.is_return) {
			frm.set_df_property("uae_credit_note_reason_code", "options", [
				"",
				...creditReasons.map(({ value, label }) => ({
					value,
					label: `${label} - ${value}`,
				})),
			]);
			// v15 formats a read-only Select as its raw value, even when options have labels.
			frm.set_df_property("uae_credit_note_reason_code", "formatter", (value, df) => {
				const option = df.options.find((entry) => entry.value === value);
				return frappe.utils.escape_html(option?.label || value || "");
			});
			describeCreditReason(frm);
		}
		const options = doc.is_return
			? ["Tax Credit Note", "Commercial Credit Note"]
			: ["Tax Invoice", "Commercial Invoice"];
		// A Select resets a missing option. Keep a conflicting value visible until corrected.
		const conflict = doc.uae_invoice_type && !options.includes(doc.uae_invoice_type);
		if (conflict) options.push(doc.uae_invoice_type);
		frm.set_df_property("uae_invoice_type", "options", ["", ...options].join("\n"));
		frm.fields_dict.uae_invoice_type.set_description(
			conflict ? __("Choose an Invoice Type that matches Is Return.") : ""
		);
		renderTransactions(frm);
	}

	function renderTransactions(frm) {
		const doc = frm.doc;
		const field = frm.fields_dict.uae_transaction_type;
		const parent = field.$wrapper.empty();
		const selected = transactionFlags.filter((key) => doc[key]);
		const label = (key) => __(frm.fields_dict[key].df.label);
		const editable = !doc.docstatus && !frm.read_only && field.get_status() === "Write";
		if (!editable) {
			frm.uae_transactions = null;
			if (selected.length) {
				$("<label class='control-label'>").text(__(field.df.label)).appendTo(parent);
				$("<div class='like-disabled-input'>")
					.text(selected.map(label).join(", "))
					.appendTo(parent);
			}
			return;
		}

		const commercial = doc.uae_invoice_type?.startsWith("Commercial");
		const allowed = (key) => !commercial || !taxOnly.has(key);
		const describe = (values) => {
			// MultiSelectList shows a count for multiple choices. Keep their names visible.
			const names =
				values.length > 1 ? frappe.utils.escape_html(values.map(label).join(", ")) : "";
			const conflict = values.some((key) => !allowed(key))
				? __("Remove the incompatible transaction types or change Invoice Type.")
				: "";
			return [names, conflict].filter(Boolean).join("<br>");
		};
		const control = frappe.ui.form.make_control({
			parent,
			render_input: true,
			df: {
				fieldname: "transaction_flags",
				fieldtype: "MultiSelectList",
				label: field.df.label,
				placeholder: __("Select if applicable"),
				get_data: () =>
					transactionFlags
						.filter((key) => allowed(key) || doc[key])
						.map((key) => ({
							value: key,
							label: frappe.utils.escape_html(label(key)),
							description: allowed(key) ? "" : __("Remove for commercial documents"),
						})),
				change() {
					if (frm.doc !== doc || doc.docstatus) return;
					const values = this.get_value();
					this.set_description(describe(values));
					const changes = {};
					for (const key of transactionFlags) {
						if (Boolean(doc[key]) !== values.includes(key)) {
							changes[key] = Number(values.includes(key));
						}
					}
					// Clear dependent values only when their option is explicitly deselected.
					if (changes.uae_is_agent_billing === 0) changes.uae_principal_trn = "";
					if (changes.uae_is_free_zone_supply === 0)
						changes.uae_free_zone_beneficiary_id = "";
					if (
						(changes.uae_is_summary_invoice === 0 ||
							changes.uae_is_continuous_supply === 0) &&
						!values.includes("uae_is_summary_invoice") &&
						!values.includes("uae_is_continuous_supply")
					) {
						changes.uae_invoice_period_start = null;
						changes.uae_invoice_period_end = null;
						changes.uae_billing_frequency = "";
						changes.uae_invoice_note = "";
					}
					if (Object.keys(changes).length) return frm.set_value(changes);
				},
			},
		});
		frm.uae_transactions = control;
		control.set_options();
		control.set_value(selected);
		// Selecting all seven together is never an ordinary transaction.
		control.$wrapper.find(".select-all-options").remove();
		control.$wrapper
			.find("[data-toggle='dropdown']")
			.removeClass("input-xs")
			.attr("aria-label", __(field.df.label));
		control.set_description(describe(selected));
	}

	function showOtherFrequency(frm, allow) {
		const frequencies = frappe.meta.get_docfield(
			"Sales Invoice",
			"uae_billing_frequency"
		).options;
		frm.set_df_property(
			"uae_billing_frequency",
			"options",
			allow || frm.doc.uae_billing_frequency === "Others"
				? frequencies
				: frequencies.replace("\nOthers", "")
		);
	}

	function applyPreview(frm, result) {
		if (result.applicable === undefined) return;
		const doc = frm.doc;
		frm.set_df_property(
			"uae_invoice_type",
			"hidden",
			!result.applicable && !doc.uae_invoice_type
		);
		frm.fields_dict.uae_invoice_type.$wrapper
			.find(".control-label")
			.toggleClass("reqd", result.applicable);
		showOtherFrequency(frm, result.allow_other_frequency);

		// Refresh derived read-only displays without making a saved invoice dirty.
		if (Boolean(doc.uae_is_export) !== Boolean(result.export)) {
			doc.uae_is_export = Number(result.export);
			frm.refresh_field("uae_is_export");
		}
		for (const [index, category] of result.categories.entries()) {
			const row = doc.items[index];
			if (row && row.uae_vat_category !== category) {
				row.uae_vat_category = category;
				frm.fields_dict.items.grid.get_row(row.name)?.refresh_field("uae_vat_category");
			}
		}
		if (result.tax_warning) {
			frm.uae_tax_warning = $("<div class='alert alert-warning'>")
				.html(result.tax_warning)
				.insertBefore(frm.fields_dict.taxes.$wrapper);
		}
	}

	function checkDraft(frm) {
		return frappe.call({
			method: "uae_compliance.uae_compliance.overrides.sales_invoice.preview",
			args: { invoice: JSON.stringify(frm.doc), details: 1 },
		});
	}

	function clearWarning(frm) {
		frm.uae_warning?.remove();
		frm.uae_warning = null;
		frm.uae_tax_warning?.remove();
		frm.uae_tax_warning = null;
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
			const { message: result } = await checkDraft(frm);
			if (!current()) return;
			clearWarning(frm);
			applyPreview(frm, result);
			const message = (result.errors || "") + (result.warnings || "");
			if (message) {
				const title =
					result.applicable === false
						? __("Check Sales VAT")
						: __("Complete the E-Invoice Details");
				frm.dashboard.set_headline_alert(`<strong>${title}</strong>${message}`, "orange");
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
		refresh(frm) {
			showOtherFrequency(frm, false);
			refreshTypes(frm);
			scheduleCheck(frm);
		},
		uae_credit_note_reason_code(frm) {
			describeCreditReason(frm);
			scheduleCheck(frm);
		},
		async validate(frm) {
			if (!frm.doc.customer || !frm.doc.company || !frm.doc.posting_date) return;
			// Show all gaps together before Desk's individual mandatory checks.
			const {
				message: { errors: message },
			} = await checkDraft(frm);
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

	for (const field of ["uae_invoice_type", "is_return"]) {
		frappe.ui.form.on("Sales Invoice", field, (frm) => {
			refreshTypes(frm);
			scheduleCheck(frm);
		});
	}
	for (const field of transactionFlags) {
		frappe.ui.form.on("Sales Invoice", field, (frm) => {
			// Imports, mapped invoices and other app scripts can also change these flags.
			if (frm.uae_transactions?.get_value().includes(field) !== Boolean(frm.doc[field])) {
				renderTransactions(frm);
			}
			scheduleCheck(frm);
		});
	}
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
		"discount_amount",
		"additional_discount_percentage",
		"total_advance",
		"return_against",
		"uae_einvoice_exclusion",
		"uae_emirate",
		"uae_credit_note_reason",
		"uae_free_zone_beneficiary_id",
		"uae_invoice_period_start",
		"uae_invoice_period_end",
		"uae_billing_frequency",
		"uae_invoice_note",
		"uae_principal_trn",
		"uae_is_reverse_charge",
		"uae_reverse_charge_type",
		"uae_rc_declaration",
		"uae_tourist_refund",
		"taxes_and_charges",
	]) {
		frappe.ui.form.on("Sales Invoice", field, scheduleCheck);
	}
	frappe.ui.form.on("Sales Invoice Item", "item_tax_template", (frm, cdt, cdn) => {
		const item = frappe.get_doc(cdt, cdn);
		if (item && !item.item_tax_template) {
			item.uae_vat_category = "";
			item.uae_exemption_reason_code = "";
		}
		scheduleCheck(frm);
	});
	for (const field of [
		"items_add",
		"items_remove",
		"items_move",
		"item_code",
		"item_name",
		"uom",
		"qty",
		"rate",
		"uae_vat_category",
		"uae_margin_purchase_price",
	]) {
		frappe.ui.form.on("Sales Invoice Item", field, scheduleCheck);
	}
	for (const field of [
		"taxes_add",
		"taxes_remove",
		"account_head",
		"charge_type",
		"included_in_print_rate",
		"rate",
		"tax_amount",
	]) {
		frappe.ui.form.on("Sales Taxes and Charges", field, scheduleCheck);
	}
})();
