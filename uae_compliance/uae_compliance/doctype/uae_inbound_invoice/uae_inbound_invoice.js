const inbound = "uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice";

frappe.ui.form.on("UAE Inbound Invoice", {
	setup(frm) {
		frm.set_query("supplier", () => ({ filters: { disabled: 0 } }));
		frm.set_query("item_code", "items", () => ({
			filters: { disabled: 0, is_purchase_item: 1, has_variants: 0 },
		}));
		frm.set_query("uom", "items", (doc, cdt, cdn) => ({
			query: "erpnext.controllers.queries.get_item_uom_query",
			filters: { item_code: locals[cdt][cdn].item_code },
		}));
		frm.set_query("supplier_uom", "items", (doc, cdt, cdn) => ({
			filters: {
				enabled: 1,
				name: ["in", frm.uom_previews[cdn]?.allowed_supplier_uoms || []],
			},
		}));
		frm.set_query("warehouse", (doc) => ({
			filters: { company: doc.company, is_group: 0, disabled: 0 },
		}));
		frm.set_query("purchase_order", (doc) => ({
			query: inbound + ".open_orders",
			filters: { company: doc.company, supplier: doc.supplier, currency: doc.currency },
		}));
		frm.set_query("existing_invoice", (doc) => ({
			filters: { ...submitted_filters(doc), bill_date: doc.invoice_date },
		}));
		frm.set_query("existing_receipt", "items", (doc) => ({
			filters: submitted_filters(doc),
		}));
		frm.set_df_property("items", "cannot_add_rows", true);
		frm.set_df_property("items", "cannot_delete_rows", true);
	},

	supplier(frm) {
		frm.uom_previews = {};
		for (const row of frm.doc.items) {
			row.supplier_uom = row.existing_receipt = row.existing_receipt_item = null;
		}
		frm.refresh_field("items");
		return frm.set_value({ purchase_order: null, existing_invoice: null });
	},

	purchase_order(frm) {
		for (const row of frm.doc.items) {
			row.purchase_order_item = null;
		}
		frm.refresh_field("items");
	},

	async refresh(frm) {
		if (frm.is_new()) return;
		frm.uom_previews = {};
		const name = frm.doc.name;
		const result = await frappe.xcall(inbound + ".purchase_status", { name });
		if (frm.doc.name !== name) return;
		const {
			purchases,
			original_inbound_invoice,
			original_purchase_invoice,
			uom_previews,
			...status
		} = result;
		if (!frm.is_dirty()) frm.uom_previews = uom_previews || {};
		frm.purchases = purchases;
		for (const [field, value] of Object.entries(status)) {
			frm.doc[field] = value;
			frm.refresh_field(field);
		}
		const credit = frm.doc.document_type === "Credit Note";
		const links = [];
		if (original_inbound_invoice) {
			const link = frappe.utils.get_form_link(
				"UAE Inbound Invoice",
				original_inbound_invoice,
				true
			);
			links.push(`<div>${__("Original Inbound Invoice")} · ${link}</div>`);
		}
		if (original_purchase_invoice) {
			const link = frappe.utils.get_form_link(
				"Purchase Invoice",
				original_purchase_invoice,
				true
			);
			links.push(`<div>${__("Original Purchase Invoice")} · ${link}</div>`);
		}
		for (const purchase of purchases) links.push(purchase_link(purchase, credit));
		frm.set_df_property("history", "options", links.join(""));
		frm.toggle_display("history", Boolean(links.length));

		frm.add_custom_button(__("Check Readiness"), () => check_readiness(frm));
		if (credit) {
			if (["Ready", "Draft"].includes(status.invoice_status)) {
				frm.add_custom_button(__("Create Debit Note"), () =>
					open_purchase(frm, "Purchase Invoice", "make_debit_note")
				);
			}
			frm.add_custom_button(__("UAE Purchase Reconciliation"), () =>
				frappe.set_route("query-report", "UAE Purchase Reconciliation", {
					company: frm.doc.company,
					from_date: frm.doc.invoice_date,
					to_date: frm.doc.invoice_date,
				})
			);
			return;
		}
		if (status.invoice_status !== "Submitted") {
			frm.add_custom_button(__("Create Purchase Invoice"), () =>
				open_purchase(frm, "Purchase Invoice", "make_purchase_invoice")
			);
		}
		if (!["Submitted", "Not Required"].includes(status.receipt_status)) {
			frm.add_custom_button(__("Create Purchase Receipt"), () =>
				open_purchase(frm, "Purchase Receipt", "make_purchase_receipt")
			);
		}
	},
});

function submitted_filters(doc) {
	return {
		company: doc.company,
		supplier: doc.supplier,
		currency: doc.currency,
		docstatus: 1,
		is_return: 0,
	};
}

function purchase_link(doc, credit) {
	const link = frappe.utils.get_form_link(doc.doctype, doc.name, true);
	const stock = doc.docstatus === 1 && doc.update_stock ? " · " + __("Update Stock") : "";
	const label = credit ? __("Debit Note") : __(doc.doctype);
	return `<div>${label} · ${link} · ${frappe.utils.escape_html(__(doc.status))}${stock}</div>`;
}

async function open_purchase(frm, doctype, method) {
	if (frm.is_dirty()) await frm.save();
	if (frm.is_dirty()) return;
	const draft = frm.purchases.find((doc) => doc.doctype === doctype && doc.docstatus === 0);
	if (draft) return frappe.set_route("Form", doctype, draft.name);
	return frappe.model.open_mapped_doc({
		method: inbound + "." + method,
		source_name: frm.doc.name,
	});
}

async function check_readiness(frm) {
	if (frm.is_dirty()) await frm.save();
	if (frm.is_dirty()) return;
	const result = await frappe.xcall(inbound + ".check_readiness", { name: frm.doc.name });
	const section = (title, messages) => {
		const items = messages.map((message) => `<li>${frappe.utils.escape_html(message)}</li>`);
		return (
			`<p><strong>${title}</strong></p>` + (items.length ? `<ul>${items.join("")}</ul>` : "")
		);
	};
	const credit = frm.doc.document_type === "Credit Note";
	const label = credit ? __("Debit Note") : __("Purchase Invoice");
	let message = section(
		__("{0} · {1}", [label, __(result.invoice.status)]),
		result.invoice.issues
	);
	if (!credit) {
		message += section(
			__("Purchase Receipt · {0}", [__(result.receipt.status)]),
			result.receipt.issues
		);
	}
	if (result.warnings.length) message += section(__("Review Differences"), result.warnings);
	frappe.msgprint({ title: __("Check Readiness"), message });
}

frappe.ui.form.on("UAE Inbound Invoice Item", {
	form_render(frm, cdt, cdn) {
		return load_lines(frm, locals[cdt][cdn]);
	},

	item_code(frm, cdt, cdn) {
		locals[cdt][cdn].supplier_uom = null;
		return reset_lines(frm, locals[cdt][cdn]);
	},

	uom(frm, cdt, cdn) {
		return reset_lines(frm, locals[cdt][cdn]);
	},

	supplier_uom(frm, cdt, cdn) {
		delete frm.uom_previews[cdn];
		return show_uom(frm, locals[cdt][cdn]);
	},

	confirmed_price_base_qty(frm, cdt, cdn) {
		delete frm.uom_previews[cdn];
		return show_uom(frm, locals[cdt][cdn]);
	},

	async apply_supplier_uom(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		const matches = matching_rows(frm, row);
		for (const other of matches) {
			await frappe.model.set_value(cdt, other.name, "supplier_uom", row.supplier_uom);
		}
		frappe.show_alert(
			__("Confirmed the supplier unit on rows {0}.", [matches.map((r) => r.idx).join(", ")])
		);
		return show_uom(frm, row);
	},

	existing_receipt(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		row.existing_receipt_item = null;
		return line_options(frm, row, false);
	},
});

function reset_lines(frm, row) {
	delete frm.uom_previews[row.name];
	row.purchase_order_item = row.existing_receipt_item = null;
	return load_lines(frm, row);
}

function load_lines(frm, row) {
	return Promise.all([
		show_uom(frm, row),
		line_options(frm, row, true),
		line_options(frm, row, false),
	]);
}

async function line_options(frm, row, is_order) {
	const field = is_order ? "purchase_order_item" : "existing_receipt_item";
	const source = () => (is_order ? frm.doc.purchase_order : row.existing_receipt);
	const name = source();
	if (!name) return;
	const lines = await frappe.xcall(inbound + ".purchase_lines", { name, is_order });
	if (name !== source()) return;
	const choices = lines
		.filter(
			(line) =>
				(!row.item_code || row.item_code === line.item_code) &&
				(!row.uom || row.uom === line.uom)
		)
		.map((line) => ({ label: frappe.utils.escape_html(line.label), value: line.value }));
	frm.set_df_property("items", "options", ["", ...choices], frm.doc.name, field, row.name);
}

function matching_rows(frm, row) {
	if (
		!row.supplier_uom ||
		!row.item_code ||
		!row.source_uom ||
		!(row.seller_item_code || row.description)
	)
		return [];
	const fields = [
		"item_code",
		"seller_item_code",
		"buyer_item_code",
		"description",
		"source_uom",
		"price_base_uom",
		"price_base_qty",
		"price_base_qty_missing",
		"confirmed_price_base_qty",
	];
	return frm.doc.items.filter(
		(other) => !other.supplier_uom && fields.every((key) => other[key] === row[key])
	);
}

function preview_lines(row, view, currency) {
	if (!view) return [];
	const lines = [];
	if (view.suggestion && !row.supplier_uom && view.needs_confirmation) {
		lines.push(__("Check whether 1 {0} equals 1 {1}.", [row.source_uom, view.suggestion]));
	}
	if (view.suggested_price_base_qty) {
		lines.push(
			__("Suggested Price Base Qty: {0}. Verify it against the original e-invoice.", [
				view.suggested_price_base_qty,
			])
		);
	}
	if (view.issue) {
		lines.push(view.issue);
	} else if (
		view.qty != null &&
		(row.price_base_qty_missing ||
			view.needs_confirmation ||
			view.source_unit !== view.uom ||
			(view.is_stock_item && view.stock_uom !== view.uom))
	) {
		const number = (value) => {
			const decimals = Number(value).toFixed(9).split(".")[1].replace(/0+$/, "");
			return format_number(value, null, decimals.length);
		};
		lines.push(
			__("{0} {1} → {2} {3} × {4} {5}", [
				number(row.qty),
				row.source_uom,
				number(view.qty),
				view.uom,
				currency,
				number(view.rate),
			])
		);
		if (view.is_stock_item) {
			lines.push(
				__("Stock quantity for this line: {0} {1}", [
					number(view.stock_qty),
					view.stock_uom,
				])
			);
		}
	}
	return lines;
}

async function show_uom(frm, row) {
	const entry = frappe.ui.form.get_open_grid_form();
	if (entry?.doc !== row) return;
	let view = row.item_code && frm.uom_previews[row.name];
	if (row.item_code && !view) {
		const args = {
			name: frm.doc.name,
			row_name: row.name,
			item_code: row.item_code,
			uom: row.uom || null,
			supplier_uom: row.supplier_uom || null,
			confirmed_price_base_qty: row.confirmed_price_base_qty || 0,
		};
		if (!row.supplier_uom) entry.toggle_display("supplier_uom", false);
		entry.toggle_display("uom_preview", false);
		entry.toggle_display("apply_supplier_uom", false);
		view = await frappe.xcall(inbound + ".preview_uom", args);
		if (
			frm.doc.name !== args.name ||
			row.item_code !== args.item_code ||
			(row.uom || null) !== args.uom ||
			(row.supplier_uom || null) !== args.supplier_uom ||
			(row.confirmed_price_base_qty || 0) !== args.confirmed_price_base_qty
		)
			return;
		frm.uom_previews[row.name] = view;
	}
	if (entry !== frappe.ui.form.get_open_grid_form()) return;
	const lines = preview_lines(row, view, frm.doc.currency);
	entry.toggle_display(
		"supplier_uom",
		Boolean(
			(view?.needs_confirmation && view.allowed_supplier_uoms.length) || row.supplier_uom
		)
	);
	entry.toggle_display("uom_preview", Boolean(lines.length));
	entry.grid_form.fields_dict.uom_preview.$wrapper.html(
		lines.map((line) => frappe.utils.escape_html(line)).join("<br>")
	);
	entry.toggle_display(
		"apply_supplier_uom",
		Boolean(
			entry.grid.is_editable() &&
				view?.needs_confirmation &&
				!view.issue &&
				matching_rows(frm, row).length
		)
	);
}
