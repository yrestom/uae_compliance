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
	const frappe = {
		ui: { form: { on: (doctype, handlers) => (events[doctype] = handlers) } },
		utils: { get_form_link: (dt, name) => name, escape_html: (text) => text },
		xcall: async (method) => {
			if (method === path + ".purchase_lines") return lines;
			assert.equal(method, path + ".purchase_status");
			return { invoice_status: "Ready", receipt_status: "Ready", purchases: [], ...state };
		},
		model: { open_mapped_doc: (options) => calls.push({ ...options }) },
		set_route: (...args) => calls.push(args),
	};
	const frm = {
		queries: {},
		set_query: (field, ...args) => (frm.queries[field] = args.at(-1)),
		doc: { name: "INV-42", document_type, purchase_order: "PO-3", items: [row] },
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
	vm.runInNewContext(script, { frappe, locals: { [child]: { line: row } }, __: (text) => text });
	events["UAE Inbound Invoice"].setup(frm);
	await events["UAE Inbound Invoice"].refresh(frm);
	return { buttons, calls, frm, expand: () => events[child].form_render(frm, child, "line") };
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
			purchases: [{ doctype: "Purchase Invoice", name: "DN-42", status: "Draft", docstatus: 0 }],
		},
		"Credit Note"
	);
	await draft.buttons["Create Debit Note"]();
	assert.deepEqual(draft.calls.at(-1), ["Form", "Purchase Invoice", "DN-42"]);
	for (const invoice_status of ["Needs Review", "Submitted"]) {
		const credit = await form({ invoice_status }, "Credit Note");
		assert.deepEqual(Object.keys(credit.buttons), ["Check Readiness", "UAE Purchase Reconciliation"]);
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
	const { calls, expand } = await form();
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
