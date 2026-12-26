const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(require.resolve("./uae_inbound_invoice.js"), "utf8");
const path = "uae_compliance.uae_compliance.doctype.uae_inbound_invoice.uae_inbound_invoice";

async function form(state = {}, document_type = "Invoice") {
	const buttons = {};
	const events = {};
	const calls = [];
	const row = { name: "line", item_code: "CHAIR", uom: "Nos" };
	const lines = [
		{ ...row, value: "line1", label: "#1 · CHAIR · 3 Nos" },
		{ ...row, value: "line2", label: "#2 · CHAIR · 1 Nos" },
		{ ...row, value: "line3", item_code: "TABLE" },
	];
	const visible = {};
	const entry = {
		doc: row,
		grid: { is_editable: () => true },
		toggle_display: (field, show) => (visible[field] = show),
		grid_form: {
			fields_dict: { uom_preview: { $wrapper: { html: (value) => (entry.html = value) } } },
		},
	};
	const frappe = {
		ui: {
			form: {
				get_open_grid_form: () => entry,
				on: (doctype, handlers) => (events[doctype] = handlers),
			},
		},
		utils: {
			get_form_link: (dt, name) => name,
			escape_html: (text) => text.replaceAll("<", "&lt;"),
		},
		xcall: async (method) => {
			if (method === path + ".purchase_lines") return lines;
			assert.equal(method, path + ".purchase_status");
			return { invoice_status: "Ready", receipt_status: "Ready", purchases: [], ...state };
		},
		show_alert: (text) => calls.push(text),
		model: {
			set_value: (dt, name, key, value) =>
				(frm.doc.items.find((r) => r.name === name)[key] = value),
			open_mapped_doc: (options) => calls.push({ ...options }),
		},
		set_route: (...args) => calls.push(args),
	};
	const frm = {
		queries: {},
		set_query: (field, ...args) => (frm.queries[field] = args.at(-1)),
		doc: {
			name: "INV-42",
			currency: "AED",
			document_type,
			purchase_order: "PO-3",
			items: [row],
		},
		is_new: () => false,
		is_dirty: () => frm.dirty,
		save: async () => {
			calls.push("Save");
			frm.dirty = false;
		},
		refresh_field() {},
		toggle_display() {},
		set_df_property: (...args) => calls.push(args),
		add_custom_button: (label, handler) => (buttons[label] = handler),
	};
	const child = "UAE Inbound Invoice Item";
	vm.runInNewContext(script, {
		frappe,
		locals: { [child]: { line: row } },
		format_number: String,
		__: (text, args) => text.replace(/\{(\d+)\}/g, (_, n) => args[n]),
	});
	events["UAE Inbound Invoice"].setup(frm);
	await events["UAE Inbound Invoice"].refresh(frm);
	const trigger = (event) => events[child][event](frm, child, "line");
	return {
		buttons,
		calls,
		frm,
		frappe,
		row,
		entry,
		visible,
		trigger,
		expand: () => trigger("form_render"),
	};
}

test("both actions save edits and map only the source name without a prior check", async () => {
	const { buttons, calls, frm } = await form();
	assert.deepEqual(Object.keys(buttons), [
		"Check Readiness",
		"Create Purchase Invoice",
		"Create Purchase Receipt",
	]);
	frm.dirty = true;
	await buttons["Create Purchase Invoice"]();
	await buttons["Create Purchase Receipt"]();
	assert.deepEqual(calls.slice(-3), [
		"Save",
		{ method: path + ".make_purchase_invoice", source_name: "INV-42" },
		{ method: path + ".make_purchase_receipt", source_name: "INV-42" },
	]);
});

test("credit notes only offer a debit note when ready and reopen a saved draft", async () => {
	const { buttons, calls } = await form({}, "Credit Note");
	assert.deepEqual(Object.keys(buttons), [
		"Check Readiness",
		"Create Debit Note",
		"UAE Purchase Reconciliation",
	]);
	await buttons["Create Debit Note"]();
	assert.deepEqual(calls.at(-1), { method: path + ".make_debit_note", source_name: "INV-42" });
	const draft = await form(
		{
			invoice_status: "Draft",
			purchases: [
				{ doctype: "Purchase Invoice", name: "DN-42", status: "Draft", docstatus: 0 },
			],
		},
		"Credit Note"
	);
	await draft.buttons["Create Debit Note"]();
	assert.deepEqual(draft.calls.at(-1), ["Form", "Purchase Invoice", "DN-42"]);
	for (const invoice_status of ["Needs Review", "Submitted"]) {
		const credit = await form({ invoice_status }, "Credit Note");
		assert.deepEqual(Object.keys(credit.buttons), [
			"Check Readiness",
			"UAE Purchase Reconciliation",
		]);
	}
});

test("reopen a draft and omit completed stock actions", async () => {
	const { buttons, calls } = await form({
		invoice_status: "Draft",
		purchases: [{ doctype: "Purchase Invoice", name: "PI-42", status: "Draft", docstatus: 0 }],
	});
	await buttons["Create Purchase Invoice"]();
	assert.deepEqual(calls.at(-1), ["Form", "Purchase Invoice", "PI-42"]);
	const complete = await form({ invoice_status: "Submitted", receipt_status: "Not Required" });
	assert.deepEqual(Object.keys(complete.buttons), ["Check Readiness"]);
});

test("choose repeated items by row number while retaining distinct order row names", async () => {
	const { calls, expand } = await form({ uom_previews: { line: {} } });
	await expand();
	const [table, property, choices, parent, field, row] = calls.at(-1);
	assert.deepEqual(
		[table, property, parent, field, row],
		["items", "options", "INV-42", "purchase_order_item", "line"]
	);
	assert.deepEqual(
		Array.from(choices, (option) => option.value),
		[undefined, "line1", "line2"]
	);
	assert.match(choices[2].label, /^#2 · CHAIR/);
});

test("existing invoices on the same date can have different bill number punctuation", async () => {
	const { frm } = await form();
	const { filters } = frm.queries.existing_invoice({
		company: "Buyer",
		supplier: "Seller",
		currency: "AED",
		invoice_date: "2026-10-05",
		invoice_number: "INV-42",
	});
	assert.deepEqual(
		{ ...filters },
		{
			company: "Buyer",
			supplier: "Seller",
			currency: "AED",
			docstatus: 1,
			is_return: 0,
			bill_date: "2026-10-05",
		}
	);
});

test("show the stock and price effect of a conversion without changing received data", async () => {
	const line = {
		source_unit: "Box",
		uom: "Nos",
		qty: 240,
		rate: 5,
		is_stock_item: true,
		stock_qty: 240,
		stock_uom: "Nos",
	};
	const { row, expand, entry, visible, frm } = await form({ uom_previews: { line } });
	Object.assign(row, { qty: 10, source_uom: "XBX" });
	await expand();
	assert.equal(visible.supplier_uom, false);
	assert.equal(visible.uom_preview, true);
	assert.match(entry.html, /10 XBX → 240 Nos × AED 5/);
	assert.match(entry.html, /Stock quantity for this line: 240 Nos/);
	assert.equal(row.qty, 10);
	assert.equal(frm.doc.uom_previews, undefined);
	line.source_unit = "Nos";
	await expand();
	assert.equal(visible.uom_preview, false);
});

test("confirm a suggestion only for matching rows without overwriting purchase units", async () => {
	const line = {
		needs_confirmation: true,
		allowed_supplier_uoms: ["Nos"],
		suggestion: "Nos",
		issue: "Confirm the supplier unit",
	};
	const { row, frm, frappe, entry, visible, trigger, expand } = await form({
		uom_previews: { line },
	});
	frm.doc.purchase_order = null;
	Object.assign(row, {
		qty: 2,
		source_uom: "each",
		seller_item_code: "A",
		description: "Chair",
	});
	frm.doc.items.push(
		{ ...row, idx: 2, name: "same", uom: "Box" },
		{ ...row, idx: 3, name: "other", seller_item_code: "B" },
		{ ...row, idx: 4, name: "pack", description: "Chair pack" },
		{ ...row, idx: 5, name: "chosen", supplier_uom: "Unit" },
		{ ...row, idx: 6, name: "basis", price_base_qty: 2 }
	);
	await expand();
	assert.equal(visible.supplier_uom, true);
	assert.equal(visible.apply_supplier_uom, false);
	assert.match(entry.html, /Check whether 1 each equals 1 Nos/);
	assert.equal(row.supplier_uom, undefined);
	const filters = frm.queries.supplier_uom(null, null, row.name).filters;
	assert.deepEqual(Array.from(filters.name), ["in", ["Nos"]]);
	frappe.xcall = async (method, args) => {
		assert.equal(method, path + ".preview_uom");
		assert.equal(args.supplier_uom, "Nos");
		return { ...line, issue: null, uom: "Nos", qty: 2, rate: 4.5 };
	};
	row.supplier_uom = "Nos";
	await trigger("supplier_uom");
	assert.equal(visible.apply_supplier_uom, true);
	assert.doesNotMatch(entry.html, /Stock quantity/);
	await trigger("apply_supplier_uom");
	assert.deepEqual(
		frm.doc.items.map((r) => r.supplier_uom),
		["Nos", "Nos", undefined, undefined, "Unit", undefined]
	);
	assert.equal(frm.doc.items[1].uom, "Box");
	assert.equal(visible.apply_supplier_uom, false);
});

test("discard an old conversion after the user selects another item", async () => {
	const { row, frm, frappe, trigger, entry, visible } = await form();
	frm.doc.purchase_order = null;
	row.supplier_uom = "Unit";
	let finish;
	frappe.xcall = () =>
		new Promise((resolve) => {
			finish = resolve;
		});
	const old = trigger("uom");
	row.item_code = "TABLE";
	frappe.xcall = async () => ({ issue: "<Review TABLE>" });
	await trigger("item_code");
	finish({ issue: "Stale pricing" });
	await old;
	assert.equal(row.supplier_uom, null);
	assert.equal(visible.supplier_uom, false);
	assert.equal(entry.html, "&lt;Review TABLE>");
});

test("price suggestions require individual verification and update the live preview", async () => {
	const { row, frm, frappe, expand, entry, trigger } = await form({
		uom_previews: {
			line: { suggested_price_base_qty: 12, issue: "Check the original" },
		},
	});
	frm.doc.purchase_order = null;
	Object.assign(row, {
		price_base_qty_missing: 1,
		qty: 120,
		source_uom: "H87",
	});
	await expand();
	assert.match(entry.html, /Suggested Price Base Qty: 12/);
	assert.equal(row.confirmed_price_base_qty, undefined);
	frappe.xcall = async (method, args) => {
		assert.equal(method, path + ".preview_uom");
		assert.equal(args.confirmed_price_base_qty, 12);
		return { source_unit: "Nos", qty: 120, uom: "Nos", rate: 100 / 12 };
	};
	row.confirmed_price_base_qty = 12;
	await trigger("confirmed_price_base_qty");
	assert.match(entry.html, /120 Nos × AED 8.333/);
	assert.doesNotMatch(entry.html, /Suggested Price/);
	assert.equal(row.price_base_qty, undefined);
});
