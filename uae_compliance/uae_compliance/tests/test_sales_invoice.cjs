const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

function setup() {
	const handlers = {};
	const clicks = {};
	const inline = new Set();
	function $(selector) {
		return {
			off() {
				return this;
			},
			on(event, ...args) {
				clicks[event] = args.at(-1);
			},
			html(message) {
				this.message = message;
				return this;
			},
			insertBefore() {
				inline.add(this);
				return this;
			},
			remove() {
				inline.delete(this);
			},
		};
	}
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
		meta: { get_docfield: () => ({ options: "\nMonthly\nOthers" }) },
		hide_msgprint() {},
		utils: {
			escape_html: (value) => value,
			get_form_link: (type, log, html, text) => `<a href="/${type}/${log}">${text}</a>`,
		},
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
					reply: (message) =>
						resolve({ message: typeof message === "string" ? { errors: message } : message }),
				})
			);
		},
		msgprint: (data) => dialogs.push(data),
		validated: true,
	};
	const script = fs.readFileSync(require.resolve("../../public/js/sales_invoice.js"), "utf8");
	vm.runInNewContext(script, {
		$,
		window: {},
		document: {},
		cur_frm: frm,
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
	return {
		handlers,
		inline,
		clicks,
		events: handlers["Sales Invoice"],
		frm,
		requests,
		warnings,
		dialogs,
		frappe,
		fire,
	};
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
		frm.doc.uae_einvoice_log = "UAE-EINV-00015";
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
	assert.deepEqual(calls, [
		["uae_compliance.uae_compliance.einvoice.pipeline.send_einvoice", "SINV-001"],
	]);
	assert.match(frm.headline.text, /UAE-EINV-00015">Generated<\/a>/);
	assert.equal(buttons.size, 0);
});

test("draft VAT and type warnings do not block Save", async () => {
	const { events, frm, requests, warnings, dialogs, frappe, fire } = setup();
	events.taxes_and_charges(frm);
	const preview = fire();
	await new Promise(setImmediate);
	const result = { errors: "", warnings: "Select Invoice Type. Missing VAT 25." };
	requests[0].reply(result);
	await preview;
	assert.match([...warnings][0], /Missing VAT 25/);
	const saved = events.validate(frm);
	requests[1].reply(result);
	await saved;
	assert.equal(frappe.validated, true);
	assert.equal(dialogs.length, 0);
});

function details() {
	const context = setup();
	const { frm, frappe } = context;
	const element = {
		empty() {
			return this;
		},
		find() {
			return this;
		},
		removeClass() {
			return this;
		},
		remove() {},
		attr() {},
		toggleClass() {},
	};
	frm.fields_dict = new Proxy(
		{},
		{
			get: (fields, name) =>
				(fields[name] ||= {
					df: { label: name },
					$wrapper: element,
					get_status: () => "Write",
					set_description(description) {
						this.df.description = description;
					},
				}),
		}
	);
	frm.set_df_property = (field, prop, value) => {
		frm.fields_dict[field].df[prop] = value;
	};
	frm.set_value = (changes) => Object.assign(frm.doc, changes);
	frappe.ui.form.make_control = ({ df }) => ({
		$wrapper: element,
		df,
		set_options() {
			this.options = this.df.get_data();
		},
		set_description(text) {
			this.description = text;
		},
		get_value() {
			return this.values;
		},
		set_value(values) {
			this.values = values;
			df.change.call(this);
		},
	});
	return context;
}

test("switching to a commercial type preserves conflicting flags and allows their removal", () => {
	const { events, frm } = details();
	frm.doc.uae_is_summary_invoice = 1;
	frm.doc.uae_invoice_period_start = "2026-11-01";
	frm.doc.uae_invoice_type = "Commercial Invoice";
	events.uae_invoice_type(frm);
	const control = frm.uae_transactions;
	assert.equal(control.options.length, 5);
	assert.match(control.description, /incompatible/);
	assert.equal(frm.doc.uae_is_summary_invoice, 1);
	assert.equal(frm.doc.uae_invoice_period_start, "2026-11-01");
	control.set_value(["uae_is_continuous_supply", "uae_is_free_zone_supply"]);
	assert.equal(frm.doc.uae_is_summary_invoice, 0);
	assert.equal(frm.doc.uae_is_continuous_supply, 1);
	assert.equal(frm.doc.uae_is_free_zone_supply, 1);
	assert.equal(frm.doc.uae_invoice_period_start, "2026-11-01");
	assert.equal(control.df.get_data().length, 4);
	assert.equal(control.description, "uae_is_continuous_supply, uae_is_free_zone_supply");
	control.set_value([]);
	assert.equal(control.description, "");
	assert.equal(frm.doc.uae_invoice_period_start, null);
});

test("invoice type is chosen explicitly and incompatible return selection remains visible", () => {
	const { events, frm } = details();
	events.refresh(frm);
	const type = frm.fields_dict.uae_invoice_type.df;
	assert.equal(type.options, "\nTax Invoice\nCommercial Invoice");
	assert.equal(frm.doc.uae_invoice_type, undefined);
	assert.equal(frm.uae_transactions.options.length, 7);
	frm.doc.uae_invoice_type = "Tax Invoice";
	frm.doc.is_return = 1;
	events.is_return(frm);
	assert.match(type.description, /Is Return/);
	assert.equal(frm.doc.uae_invoice_type, "Tax Invoice");
	assert.match(type.options, /Tax Credit Note\nCommercial Credit Note\nTax Invoice/);
	frm.doc.uae_invoice_type = "Tax Credit Note";
	events.uae_invoice_type(frm);
	assert.equal(type.options, "\nTax Credit Note\nCommercial Credit Note");
	assert.equal(type.description, "");
});

test("credit reason choices explain each code without assigning a default or changing the link", () => {
	const { events, frm } = details();
	frm.doc.is_return = 1;
	frm.doc.return_against = "SINV-001";
	events.refresh(frm);
	const reason = frm.fields_dict.uae_credit_note_reason_code.df;
	assert.equal(frm.doc.uae_credit_note_reason_code, undefined);
	assert.equal(reason.description, "");
	assert.equal(reason.options[0], "");
	const labels = [
		"Supply Cancellation",
		"Change in Tax Treatment",
		"Price Adjustment",
		"Goods or Services Return",
		"Tax Correction",
		"Volume Discount",
	];
	const codes = ["DL8.61.1.A", "DL8.61.1.B", "DL8.61.1.C", "DL8.61.1.D", "DL8.61.1.E", "VD"];
	const hints = new Set();
	for (const [index, code] of codes.entries()) {
		const option = reason.options[index + 1];
		assert.equal(option.label, `${labels[index]} - ${code}`);
		assert.equal(option.value, code);
		assert.equal(reason.formatter(code, reason), option.label);
		frm.doc.uae_credit_note_reason_code = code;
		events.uae_credit_note_reason_code(frm);
		assert.ok(reason.description);
		hints.add(reason.description);
	}
	assert.equal(hints.size, 6);
	events.refresh(frm);
	assert.match(reason.description, /omits the original invoice number and date/);
	assert.equal(frm.doc.return_against, "SINV-001");
	assert.equal(frm.doc.uae_credit_note_reason_code, "VD");
	frm.doc.uae_credit_note_reason_code = "";
	events.uae_credit_note_reason_code(frm);
	assert.equal(reason.description, "");
});

test("preview refreshes read-only item VAT and export and shows Microvista frequency only when supported", async () => {
	const { events, frm, requests, frappe, fire } = details();
	const refreshed = [];
	frm.doc.items = [{ name: "row1", uae_vat_category: "Standard Rated" }];
	frm.fields_dict.items.grid = {
		get_row: () => ({ refresh_field: (name) => refreshed.push(name) }),
	};
	frm.refresh_field = (name) => refreshed.push(name);

	for (const allow of [false, true]) {
		events.refresh(frm);
		const preview = fire();
		await new Promise(setImmediate);
		requests.at(-1).reply({
			applicable: true,
			export: true,
			categories: ["Zero Rated"],
			allow_other_frequency: allow,
		});
		await preview;
		assert.equal(frm.fields_dict.uae_billing_frequency.df.options.includes("Others"), allow);
	}
	assert.deepEqual(refreshed, ["uae_is_export", "uae_vat_category"]);
	assert.equal(frm.doc.uae_is_export, 1);
	assert.equal(frm.doc.items[0].uae_vat_category, "Zero Rated");
});

test("a deleted VAT row produces one linked warning at each location until corrected", async () => {
	const { events, handlers, clicks, inline, frm, requests, warnings, fire } = details();
	const targets = [];
	frm.scroll_to_field = (field) => targets.push(field);
	events.setup(frm);
	const warning = '<button data-field="taxes">Missing VAT 25</button>';
	for (const issue of [warning, warning, ""]) {
		handlers["Sales Taxes and Charges"].taxes_remove(frm);
		events.grand_total(frm);
		const preview = fire();
		await new Promise(setImmediate);
		requests.at(-1).reply({
			applicable: true,
			categories: [],
			export: false,
			warnings: issue,
			tax_warning: issue,
		});
		await preview;
		assert.equal(warnings.size, issue ? 1 : 0);
		assert.equal(inline.size, issue ? 1 : 0);
		if (issue) {
			assert.equal([...inline][0].message, issue);
			clicks["click.uae_invoice"]({ currentTarget: { dataset: { field: "taxes", row: "0" } } });
		}
	}
	assert.equal(requests.length, 3);
	assert.deepEqual(targets, ["taxes", "taxes"]);
});
