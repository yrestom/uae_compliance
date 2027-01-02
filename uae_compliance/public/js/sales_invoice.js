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

		const commercial =
			frm.uae_einvoicing_company === doc.company && doc.uae_invoice_type?.startsWith("Commercial");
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

	function isCommercial(doc) {
		return (
			!doc.docstatus &&
			doc.uae_invoice_type ===
				(doc.is_return ? "Commercial Credit Note" : "Commercial Invoice")
		);
	}

	function templateChange(row, template) {
		return { row, template, itemCode: row.item_code, previous: row.item_tax_template };
	}

	// Use the same item event as a manual selection. ERPNext loads the tax map and
	// recalculates totals without replacing the invoice's other charges.
	async function setTemplates(frm, changes) {
		const doc = frm.doc;
		for (const { row, template, itemCode, previous } of changes) {
			if (frm.doc !== doc || !isCommercial(doc)) return;
			// Each lookup can finish after the user edits another row.
			if (
				doc.items[row.idx - 1] !== row ||
				row.item_code !== itemCode ||
				row.item_tax_template !== previous
			) {
				continue;
			}
			await frappe.model.set_value(row.doctype, row.name, "item_tax_template", template);
		}
	}

	function offerCommercialCorrection(frm, result) {
		const doc = frm.doc;
		if (!result.out_of_scope_templates || !isCommercial(doc)) return;
		frm.uae_commercial_doc = doc;
		if (frm.read_only || frm.fields_dict.items.get_status() !== "Write") return;

		const changes = [];
		for (const [index, template] of result.out_of_scope_templates.entries()) {
			if (template) changes.push(templateChange(doc.items[index], template));
		}
		if (!changes.length) return;
		const revision = frm.uae_check_revision;
		frm.add_custom_button(__("Apply Out of Scope"), () => {
			frappe.confirm(
				__(
					"Apply Out of Scope to rows {0}? This replaces their Item Tax Templates and recalculates VAT. Continue only if these supplies are outside the scope of VAT.",
					[changes.map(({ row }) => row.idx).join(", ")]
				),
				() => {
					if (frm.doc === doc && revision === frm.uae_check_revision) {
						return setTemplates(frm, changes);
					}
				}
			);
		});
	}

	function showEinvoiceFields(frm, show, applicable) {
		frm.set_df_property("uae_einvoice_exclusion", "hidden", !show);
		// The section includes E-Invoice Applicable and Why Not Applicable.
		frm.set_df_property("uae_einvoice_section", "hidden", !show);
		frm.set_df_property(
			"uae_invoice_type",
			"hidden",
			!show || (applicable === false && !frm.doc.uae_invoice_type)
		);
	}

	// Frappe evaluates mandatory_depends_on again on refresh and Save. A false
	// condition also clears the required marker left by the previous company.
	const optional = () => false;

	function applyRequirements(frm, { applicable, vat_registered: vat }) {
		function scope(name, flag, active) {
			// Only replace this app's default dependency on the current document.
			const original = frappe.meta.get_docfield(frm.doctype, name);
			if (original?.mandatory_depends_on !== flag || original.reqd) return;
			const current = frm.fields_dict[name].df.mandatory_depends_on;
			if (current !== flag && current !== optional) return;
			const editable = !frm.doc.docstatus || original.allow_on_submit;
			frm.set_df_property(name, "mandatory_depends_on", active && editable ? flag : optional);
		}

		scope("uae_free_zone_beneficiary_id", "uae_is_free_zone_supply", applicable);
		scope("uae_principal_trn", "uae_is_agent_billing", applicable);
		scope("uae_invoice_period_start", "uae_is_summary_invoice", applicable);
		scope("uae_invoice_period_end", "uae_is_summary_invoice", applicable);
		scope("uae_billing_frequency", "uae_is_summary_invoice", applicable);
		scope("uae_reverse_charge_type", "uae_is_reverse_charge", applicable || vat);
		scope("uae_rc_declaration", "uae_is_reverse_charge", applicable || vat);
		scope("uae_tourist_passport", "uae_tourist_refund", vat);
		scope("uae_tourist_departure_date", "uae_tourist_refund", vat);
	}

	function applyPreview(frm, result) {
		const doc = frm.doc;
		// An excluded sale can still belong to a company that uses e-invoicing.
		const company = result.einvoicing_enabled ? doc.company : null;
		if (frm.uae_einvoicing_company !== company) {
			frm.uae_einvoicing_company = company;
			if (doc.uae_invoice_type?.startsWith("Commercial")) renderTransactions(frm);
		}
		showEinvoiceFields(frm, result.einvoicing_enabled, result.applicable);
		applyRequirements(frm, result);
		if (result.applicable === undefined) return;
		frm.fields_dict.uae_invoice_type.$wrapper
			.find(".control-label")
			.toggleClass("reqd", result.applicable);
		showOtherFrequency(frm, result.allow_other_frequency);
		offerCommercialCorrection(frm, result);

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

	function preview(frm) {
		return frappe.call({
			method: "uae_compliance.uae_compliance.overrides.sales_invoice.preview",
			args: { invoice: JSON.stringify(frm.doc), details: 1 },
		});
	}

	async function checkDraft(frm, saving = false) {
		const doc = frm.doc;
		const revision = frm.uae_check_revision;
		const response = await preview(frm);
		if (frm.doc !== doc || revision !== frm.uae_check_revision) return response;
		const pending = frm.uae_template_defaults;
		frm.uae_template_defaults = null;
		const templates = response.message.out_of_scope_templates;
		if (!pending || !templates || !isCommercial(doc) || frm.read_only) return response;

		// Only newly selected items default. Switching the type of an existing
		// invoice must leave its rows alone until the user confirms a correction.
		const changes = [];
		for (const [index, row] of doc.items.entries()) {
			const entry = pending.get(row.name);
			if (!entry || entry.item_code !== row.item_code || row.item_tax_template) continue;
			const template = entry.template || templates[index];
			if (template) changes.push(templateChange(row, template));
		}
		if (changes.length) {
			await setTemplates(frm, changes);
			// The new template event queues another preview. Save needs its errors now.
			if (saving) return preview(frm);
		}
		return response;
	}

	function clearWarning(frm) {
		if (frm.uae_commercial_doc) {
			frm.remove_custom_button(__("Apply Out of Scope"));
			frm.uae_commercial_doc = null;
		}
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
		const incomplete = !doc.customer || !doc.posting_date;
		if (doc.docstatus || !doc.company || incomplete) clearWarning(frm);
		if (doc.docstatus || !doc.company) return;

		const current = () =>
			frm.doc === doc && !doc.docstatus && revision === frm.uae_check_revision;
		// Party defaults, addresses, item details and taxes can finish in separate requests.
		frm.uae_check_timer = setTimeout(async () => {
			await frappe.after_ajax();
			if (!current()) return;
			const { message: result } = await (incomplete ? preview(frm) : checkDraft(frm));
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
		onload_post_render(frm) {
			// ERPNext registers its per-item query in onload. Keep its original
			// company, item, date and rate filters for both kinds of invoice.
			const original = frm.fields_dict.items.grid.get_field("item_tax_template").get_query;
			frm.set_query("item_tax_template", "items", (doc, cdt, cdn) => {
				const options = original(doc, cdt, cdn);
				if (frm.uae_commercial_doc !== doc || !isCommercial(doc)) return options;
				return {
					...options,
					query: "uae_compliance.uae_compliance.overrides.sales_invoice.commercial_template_query",
				};
			});
		},
		refresh(frm) {
			frm.uae_template_defaults = null;
			showOtherFrequency(frm, false);
			if (frm.doc.docstatus) {
				showEinvoiceFields(frm, frm.doc.__onload?.uae_show_einvoice_fields);
				// Update checks mandatory fields without running the draft preview.
				applyRequirements(frm, { applicable: frm.doc.uae_einvoice_applicable });
			}
			refreshTypes(frm);
			scheduleCheck(frm);
		},
		company(frm) {
			if (frm.uae_transactions) renderTransactions(frm);
			scheduleCheck(frm);
		},
		uae_credit_note_reason_code(frm) {
			describeCreditReason(frm);
			scheduleCheck(frm);
		},
		async validate(frm) {
			if (!frm.doc.customer || !frm.doc.company || !frm.doc.posting_date) return;
			// Show all gaps together before Desk's individual mandatory checks.
			const { message: result } = await checkDraft(frm, true);
			applyRequirements(frm, result);
			const message = result.errors;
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
			frm.uae_template_defaults = null;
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
		// A rate lookup with no matching item rule returns undefined. Respect
		// explicit selections and a user clearing the Link instead.
		if (item?.item_tax_template !== undefined) frm.uae_template_defaults?.delete(cdn);
		if (item && !item.item_tax_template) {
			item.uae_vat_category = "";
			item.uae_exemption_reason_code = "";
		}
		scheduleCheck(frm);
	});
	for (const field of ["item_code", "item_name", "rate"]) {
		frappe.ui.form.on("Sales Invoice Item", field, (frm, cdt, cdn) => {
			const row = frappe.get_doc(cdt, cdn);
			if (row && isCommercial(frm.doc)) {
				// Rate changes can clear a manually selected template when the
				// Item and its group have no rule. Keep it if ERPNext returns none.
				const newItem = field === "item_code" || (field === "item_name" && !row.item_code);
				if (newItem || (field === "rate" && row.item_tax_template)) {
					frm.uae_template_defaults ||= new Map();
					frm.uae_template_defaults.set(cdn, {
						item_code: row.item_code,
						template: newItem ? null : row.item_tax_template,
					});
				}
			}
			scheduleCheck(frm);
		});
	}
	for (const field of [
		"items_add",
		"items_remove",
		"items_move",
		"uom",
		"qty",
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
