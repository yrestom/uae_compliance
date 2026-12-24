const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

function setup() {
	const handlers = {};
	const requests = [];
	const timers = new Map();
	const warnings = new Set();
	const dialogs = [];
	const frm = {
		doctype: "Sales Invoice",
		doc: { customer: "Muscat", company: "Seller", posting_date: "2026-12-01", docstatus: 0 },
		dashboard: {
			set_headline_alert(message, color) {
				assert.equal(color, "orange");
				warnings.add(message);
			},
		},
		layout: {
			message: {
				children: () => ({
					last() {
						const message = [...warnings].at(-1);
						return { remove: () => warnings.delete(message) };
					},
				}),
			},
		},
	};
	const frappe = {
		ui: {
			form: {
				on(doctype, field, handler) {
					const events = (handlers[doctype] ||= {});
					if (typeof field === "string") events[field] = handler;
					else Object.assign(events, field);
				},
			},
		},
		after_ajax: () => Promise.resolve(),
		call({ args }) {
			return new Promise((resolve) =>
				requests.push({
					doc: JSON.parse(args.invoice),
					reply: (message) => resolve({ message }),
				})
			);
		},
		msgprint: (data) => dialogs.push(data),
		validated: true,
	};
	const script = fs.readFileSync(require.resolve("../../public/js/sales_invoice.js"), "utf8");
	vm.runInNewContext(script, {
		frappe,
		__: (s) => s,
		setTimeout: (fn) => timers.set(fn, fn).get(fn),
		clearTimeout: (id) => timers.delete(id),
	});
	function fire() {
		assert.equal(timers.size, 1);
		const [fn] = timers.values();
		timers.clear();
		return fn();
	}
	return { events: handlers["Sales Invoice"], frm, requests, warnings, dialogs, frappe, fire };
}

test("one warning after defaults load, stale delivery replies cannot replace corrections", async () => {
	const { events, frm, requests, warnings, fire } = setup();
	events.customer(frm);
	frm.doc.customer_address = "Oman";
	events.customer_address(frm);
	frm.doc.shipping_address_name = "Dubai";
	events.shipping_address_name(frm);
	const domestic = fire();
	await new Promise(setImmediate);
	assert.equal(requests[0].doc.shipping_address_name, "Dubai");

	frm.doc.shipping_address_name = "Muscat";
	events.shipping_address_name(frm);
	const exported = fire();
	await new Promise(setImmediate);
	requests[1].reply("State/Province");
	await exported;
	requests[0].reply("Missing TRN");
	await domestic;
	assert.equal(warnings.size, 1);
	assert.match([...warnings][0], /State\/Province/);

	warnings.add("Unrelated invoice message");
	frm.doc.uae_einvoice_exclusion = "Sovereign Activity";
	events.uae_einvoice_exclusion(frm);
	const excluded = fire();
	await new Promise(setImmediate);
	requests[2].reply("");
	await excluded;
	assert.deepEqual([...warnings], ["Unrelated invoice message"]);
});

test("date changes recheck eligibility and Save presents all current issues", async () => {
	const { events, frm, requests, warnings, dialogs, frappe, fire } = setup();
	events.posting_date(frm);
	const refresh = fire();
	await new Promise(setImmediate);
	requests[0].reply("Peppol");
	await refresh;
	assert.equal(warnings.size, 1);
	const save = events.validate(frm);
	requests[1].reply("Peppol, Reverse Charge Type, GTIN");
	await save;
	assert.equal(frappe.validated, false);
	assert.equal(dialogs.length, 1);
	assert.match(dialogs[0].message, /Peppol, Reverse Charge Type, GTIN/);

	frm.doc.customer = "";
	events.customer(frm);
	assert.equal(warnings.size, 0);
});

test("Send E-Invoice is available only while a submitted invoice awaits its first send", async () => {
	const { events, frm, frappe } = setup();
	const script = fs.readFileSync(require.resolve("../client_scripts/sales_invoice.js"), "utf8");
	vm.runInNewContext(script, { frappe, __: (s) => s });

	const calls = [];
	const buttons = new Map();
	frm.doc.name = "SINV-001";
	frm.is_new = () => false;
	frm.has_perm = (permission) => permission === "submit";
	frm.add_custom_button = (label, action) => buttons.set(label, action);
	frm.dashboard.clear_headline = () => {};
	frm.dashboard.set_headline_alert = (text, color) => {
		frm.headline = { text, color };
	};
	frappe.call = ({ method, args }) => calls.push([method, args.invoice]);
	frm.reload_doc = () => {
		frm.doc.uae_einvoice_status = "Generated";
		buttons.clear();
		events.refresh(frm);
	};

	frm.doc.uae_einvoice_status = "Pending Submission";
	for (const docstatus of [0, 2]) {
		frm.doc.docstatus = docstatus;
		events.refresh(frm);
		assert.equal(buttons.size, 0);
	}

	frm.doc.docstatus = 1;
	events.refresh(frm);
	assert.match(frm.headline.text, /Pending Submission/);
	assert.equal(frm.headline.color, "orange");
	assert.equal(calls.length, 0);
	await buttons.get("Send E-Invoice")();
	assert.deepEqual(calls, [["uae_compliance.uae_compliance.einvoice.pipeline.send_einvoice", "SINV-001"]]);
	assert.match(frm.headline.text, /Generated/);
	assert.equal(buttons.size, 0);
});
