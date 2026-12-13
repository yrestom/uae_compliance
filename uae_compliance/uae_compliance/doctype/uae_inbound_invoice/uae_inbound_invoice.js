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
		for (const row of frm.doc.items) {
			row.existing_receipt = row.existing_receipt_item = null;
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
		const name = frm.doc.name;
		const result = await frappe.xcall(inbound + ".purchase_status", { name });
		if (frm.doc.name !== name) return;
		const { purchases, ...status } = result;
		frm.purchases = purchases;
		for (const [field, value] of Object.entries(status)) {
			frm.doc[field] = value;
			frm.refresh_field(field);
		}
		frm.set_df_property("history", "options", purchases.map(purchase_link).join(""));
		frm.toggle_display("history", Boolean(purchases.length));

		frm.add_custom_button(__("Check Readiness"), () => check_readiness(frm));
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

function purchase_link(doc) {
	const link = frappe.utils.get_form_link(doc.doctype, doc.name, true);
	const stock = doc.docstatus === 1 && doc.update_stock ? " · " + __("Update Stock") : "";
	return `<div>${__(doc.doctype)} · ${link} · ${frappe.utils.escape_html(__(doc.status))}${stock}</div>`;
}

async function open_purchase(frm, doctype, method) {
	if (frm.is_dirty()) await frm.save();
	if (frm.is_dirty()) return;
	const draft = frm.purchases.find((doc) => doc.doctype === doctype && doc.docstatus === 0);
	if (draft) return frappe.set_route("Form", doctype, draft.name);
	return frappe.model.open_mapped_doc({ method: inbound + "." + method, source_name: frm.doc.name });
}

async function check_readiness(frm) {
	if (frm.is_dirty()) await frm.save();
	if (frm.is_dirty()) return;
	const result = await frappe.xcall(inbound + ".check_readiness", { name: frm.doc.name });
	const section = (title, messages) => {
		const items = messages.map((message) => `<li>${frappe.utils.escape_html(message)}</li>`);
		return `<p><strong>${title}</strong></p>` + (items.length ? `<ul>${items.join("")}</ul>` : "");
	};
	let message = section(__("Purchase Invoice · {0}", [__(result.invoice.status)]), result.invoice.issues);
	message += section(__("Purchase Receipt · {0}", [__(result.receipt.status)]), result.receipt.issues);
	if (result.warnings.length) message += section(__("Review Differences"), result.warnings);
	frappe.msgprint({ title: __("Check Readiness"), message });
}

frappe.ui.form.on("UAE Inbound Invoice Item", {
	form_render(frm, cdt, cdn) {
		return load_lines(frm, locals[cdt][cdn]);
	},

	item_code(frm, cdt, cdn) {
		return reset_lines(frm, locals[cdt][cdn]);
	},

	uom(frm, cdt, cdn) {
		return reset_lines(frm, locals[cdt][cdn]);
	},

	existing_receipt(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		row.existing_receipt_item = null;
		return line_options(frm, row, false);
	},
});

function reset_lines(frm, row) {
	row.purchase_order_item = row.existing_receipt_item = null;
	return load_lines(frm, row);
}

function load_lines(frm, row) {
	return Promise.all([line_options(frm, row, true), line_options(frm, row, false)]);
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
				(!row.item_code || row.item_code === line.item_code) && (!row.uom || row.uom === line.uom)
		)
		.map((line) => ({ label: frappe.utils.escape_html(line.label), value: line.value }));
	frm.set_df_property("items", "options", ["", ...choices], frm.doc.name, field, row.name);
}
