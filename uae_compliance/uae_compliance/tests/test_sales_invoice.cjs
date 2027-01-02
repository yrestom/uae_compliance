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
			text() {
				return this;
			},
			appendTo() {},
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
		set_df_property() {},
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
		frm.doc.__onload = { uae_einvoice_summary: { name: frm.doc.uae_einvoice_log } };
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

test("switching to a commercial type preserves conflicting flags and allows their removal", async () => {
	const { events, frm, preview } = commercial([]);
	frm.doc.uae_invoice_type = "Tax Invoice";
	events.refresh(frm);
	await preview([]);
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

function assertEinvoiceVisibility(frm, visible) {
	for (const field of ["uae_invoice_type", "uae_einvoice_exclusion", "uae_einvoice_section"]) {
		assert.equal(frm.fields_dict[field].df.hidden, !visible, field);
	}
}

test("a blank draft follows company settings before choosing a customer", async () => {
	const { events, frm, fire, requests } = details();
	frm.doc.customer = "";
	events.refresh(frm);
	for (const enabled of [false, true]) {
		const task = fire();
		await new Promise(setImmediate);
		requests.at(-1).reply({ einvoicing_enabled: enabled });
		await task;
		assertEinvoiceVisibility(frm, enabled);
		if (!enabled) {
			frm.doc.company = "Enabled";
			events.company(frm);
		}
	}
});

function specialFields() {
	const context = details();
	const { frm, frappe } = context;
	const conditions = {
		uae_free_zone_beneficiary_id: "uae_is_free_zone_supply",
		uae_principal_trn: "uae_is_agent_billing",
		uae_invoice_period_start: "uae_is_summary_invoice",
		uae_invoice_period_end: "uae_is_summary_invoice",
		uae_billing_frequency: "uae_is_summary_invoice",
		uae_reverse_charge_type: "uae_is_reverse_charge",
		uae_rc_declaration: "uae_is_reverse_charge",
		uae_tourist_passport: "uae_tourist_refund",
		uae_tourist_departure_date: "uae_tourist_refund",
	};
	const original = frappe.meta.get_docfield;
	frappe.meta.get_docfield = (type, name) => ({
		...original(type, name),
		mandatory_depends_on: conditions[name],
		allow_on_submit: name === "uae_billing_frequency",
	});
	for (const [name, flag] of Object.entries(conditions)) {
		frm.fields_dict[name].df.mandatory_depends_on = flag;
		frm.doc[flag] = 1;
	}
	function required(name) {
		const condition = frm.fields_dict[name].df.mandatory_depends_on;
		return Boolean(typeof condition === "function" ? condition(frm.doc) : frm.doc[condition]);
	}
	return { ...context, conditions, required };
}

test("Update uses the posted e-invoice decision and never requires locked details", () => {
	for (const applicable of [0, 1]) {
		const { events, frm, requests, conditions, required } = specialFields();
		frm.doc.docstatus = 1;
		frm.doc.uae_einvoice_applicable = applicable;
		frm.doc.__onload = { uae_show_einvoice_fields: true };
		events.refresh(frm);
		for (const name of Object.keys(conditions)) {
			assert.equal(required(name), Boolean(applicable) && name === "uae_billing_frequency", name);
		}
		assert.equal(requests.length, 0);
	}
});

test("special fields follow invoice scope and seller VAT registration, including immediate Save", async () => {
	const { events, frm, requests, fire, conditions, required } = specialFields();
	frm.doc.uae_invoice_period_start = "2026-12-01";
	function check(electronic, vat) {
		for (const [name, flag] of Object.entries(conditions)) {
			let expected = electronic;
			if (flag === "uae_is_reverse_charge") expected = electronic || vat;
			if (flag === "uae_tourist_refund") expected = vat;
			assert.equal(required(name), expected, name);
		}
		assert.equal(frm.doc.uae_invoice_period_start, "2026-12-01");
	}

	frm.doc.customer = "";
	events.refresh(frm);
	const incomplete = fire();
	await new Promise(setImmediate);
	requests.at(-1).reply({ einvoicing_enabled: true, vat_registered: true });
	await incomplete;
	check(false, true);

	frm.doc.customer = "Muscat";
	for (const [company, enabled, applicable, vat] of [
		["Seller", true, true, true],
		["Seller", true, false, true],
		["No registration", false, false, false],
		["Commercial seller", true, true, false],
		["VAT seller", false, false, true],
	]) {
		frm.doc.company = company;
		events.company(frm);
		const save = events.validate(frm);
		requests.at(-1).reply({ einvoicing_enabled: enabled, applicable, vat_registered: vat });
		await save;
		check(applicable, vat);
	}
});

test("the invoice scope does not replace a site's own mandatory conditions", async () => {
	const { events, frm, frappe, requests } = details();
	const agent = frm.fields_dict.uae_principal_trn.df;
	const zone = frm.fields_dict.uae_free_zone_beneficiary_id.df;
	agent.mandatory_depends_on = "custom_agent";
	zone.mandatory_depends_on = "custom_zone";
	frappe.meta.get_docfield = (type, name) =>
		name === "uae_principal_trn"
			? { ...agent }
			: { mandatory_depends_on: "uae_is_free_zone_supply" };
	const save = events.validate(frm);
	requests.at(-1).reply({ applicable: false, vat_registered: false });
	await save;
	assert.equal(agent.mandatory_depends_on, "custom_agent");
	assert.equal(zone.mandatory_depends_on, "custom_zone");
});

test("issued sales show the fields for a saved decision or an enabled company", () => {
	const { events, frm, requests } = details();
	frm.doc.docstatus = 1;
	frm.doc.uae_invoice_type = "Tax Invoice";
	for (const show of [false, true]) {
		frm.doc.__onload = { uae_show_einvoice_fields: show };
		events.refresh(frm);
		assertEinvoiceVisibility(frm, show);
		assert.equal(frm.doc.uae_invoice_type, "Tax Invoice");
	}
	assert.equal(requests.length, 0);
});

test("commercial choices follow the current company through a switch and reload", async () => {
	const { events, frm, fire, requests } = details();
	async function reply(result) {
		const task = fire();
		await new Promise(setImmediate);
		requests.at(-1).reply(result);
		await task;
	}

	frm.doc.uae_invoice_type = "Commercial Invoice";
	events.refresh(frm);
	await reply({ einvoicing_enabled: true, applicable: true, categories: [] });
	assert.equal(frm.uae_transactions.options.length, 4);

	frm.doc.customer = "";
	frm.doc.uae_einvoice_exclusion = "Sovereign Activity";
	frm.doc.company = "Unconfigured";
	events.company(frm);
	await reply({ einvoicing_enabled: false });
	assertEinvoiceVisibility(frm, false);
	assert.equal(frm.uae_transactions.options.length, 7);
	frm.uae_transactions.set_value(["uae_is_summary_invoice"]);
	assert.equal(frm.uae_transactions.description, "");

	frm.doc = { ...frm.doc, customer: "Muscat" };
	events.refresh(frm);
	await reply({ einvoicing_enabled: false, applicable: false, categories: [] });
	assertEinvoiceVisibility(frm, false);
	assert.equal(frm.uae_transactions.options.length, 7);
	assert.equal(frm.doc.uae_invoice_type, "Commercial Invoice");
	assert.equal(frm.doc.uae_is_summary_invoice, 1);
	assert.equal(frm.uae_transactions.description, "");

	frm.doc.company = "Seller";
	events.company(frm);
	await reply({ einvoicing_enabled: true, applicable: false, categories: [] });
	assertEinvoiceVisibility(frm, true);
	assert.equal(frm.doc.uae_einvoice_exclusion, "Sovereign Activity");
	assert.equal(frm.uae_transactions.options.length, 5);
	assert.match(frm.uae_transactions.description, /incompatible/);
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

function commercial(rows, credit = false) {
	const context = details();
	const { frm, frappe, handlers, events, requests, fire } = context;
	const item = handlers["Sales Invoice Item"];
	const buttons = new Map();
	const changes = [];
	const link = {
		get_query: (doc, cdt, cdn) => ({
			query: "erpnext.controllers.queries.get_tax_template",
			filters: { company: doc.company, item_code: frappe.get_doc(cdt, cdn).item_code },
		}),
	};
	frm.fields_dict.items.grid = {
		get_field: () => link,
		get_row: () => ({ refresh_field() {} }),
	};
	frm.set_query = (field, table, query) => {
		assert.equal(field, "item_tax_template");
		assert.equal(table, "items");
		link.get_query = query;
	};
	frm.add_custom_button = (name, callback) => buttons.set(name, callback);
	frm.remove_custom_button = (name) => buttons.delete(name);
	frm.doc.is_return = Number(credit);
	frm.doc.uae_invoice_type = credit ? "Commercial Credit Note" : "Commercial Invoice";
	frm.doc.items = rows.map((template, index) => ({
		doctype: "Sales Invoice Item",
		idx: index + 1,
		name: "row" + index,
		item_code: "item" + index,
		item_tax_template: template,
	}));
	frappe.get_doc = (cdt, cdn) => frm.doc.items.find((row) => row.name === cdn);
	frappe.model = {
		async set_value(cdt, cdn, field, value) {
			assert.equal(cdt, "Sales Invoice Item");
			assert.equal(field, "item_tax_template");
			changes.push([cdn, value]);
			frappe.get_doc(cdt, cdn)[field] = value;
			item[field](frm, cdt, cdn);
		},
	};
	const edit = (field, index = 0) => item[field](frm, "Sales Invoice Item", "row" + index);
	async function preview(templates) {
		const task = fire();
		await new Promise(setImmediate);
		requests.at(-1).reply({
			applicable: Boolean(templates),
			einvoicing_enabled: Boolean(templates),
			categories: [],
			out_of_scope_templates: templates,
		});
		await task;
	}
	events.onload_post_render(frm);
	return { ...context, buttons, changes, link, edit, preview };
}

test("checking the company before choosing a customer preserves pending item defaults", async () => {
	const { events, frm, edit, fire, requests, preview, changes } = commercial([""]);
	frm.doc.customer = "";
	edit("item_code");
	const check = fire();
	await new Promise(setImmediate);
	requests[0].reply({ einvoicing_enabled: true });
	await check;
	assert.equal(frm.uae_transactions.options.length, 4);
	assert.deepEqual(changes, []);

	frm.doc.customer = "Muscat";
	events.customer(frm);
	await preview(["Outside"]);
	assert.deepEqual(changes, [["row0", "Outside"]]);
});

test("new commercial items default only after native item rules have settled", async () => {
	for (const credit of [false, true]) {
		const { frm, changes, edit, preview } = commercial(["", "", "", "", ""], credit);
		for (const row of frm.doc.items) edit("item_code", row.idx - 1);
		frm.doc.items[1].item_tax_template = "Exempt";
		frm.doc.items[2].item_tax_template = "Standard";
		frm.doc.items[3].item_tax_template = "Zero";
		await preview(["Outside", null, "Outside", "Outside", null]);
		assert.deepEqual(changes, [["row0", "Outside"]]);
		assert.equal(frm.doc.items[1].item_tax_template, "Exempt");
		assert.equal(frm.doc.items[2].item_tax_template, "Standard");
		assert.equal(frm.doc.items[3].item_tax_template, "Zero");
	}
});

test("existing commercial conflicts require confirmation, retaining exempt and outside rows", async () => {
	const { events, frm, frappe, preview, changes, buttons, link } = commercial([
		"",
		"Zero",
		"Exempt",
		"Outside",
	]);
	events.uae_invoice_type(frm);
	await preview(["Outside", "Outside", null, null]);
	const query = link.get_query(frm.doc, "Sales Invoice Item", "row1");
	assert.match(query.query, /commercial_template_query$/);
	assert.deepEqual(query.filters, { company: "Seller", item_code: "item1" });
	let confirm;
	frappe.confirm = (message, callback) => {
		assert.match(message, /recalculates VAT/);
		confirm = callback;
	};
	buttons.get("Apply Out of Scope")();
	assert.equal(changes.length, 0);
	await confirm();
	assert.deepEqual(changes, [
		["row0", "Outside"],
		["row1", "Outside"],
	]);
	await preview([null, null, null, null]);
	assert.equal(buttons.size, 0);
	frm.doc.uae_invoice_type = "Tax Invoice";
	assert.equal(
		link.get_query(frm.doc, "Sales Invoice Item", "row1").query,
		"erpnext.controllers.queries.get_tax_template"
	);
});

test("corrections and defaults skip items edited or removed during a tax lookup", async () => {
	for (const bulk of [true, false]) {
		const rows = Array(5).fill(bulk ? "Standard" : "");
		const { frm, frappe, edit, changes, preview, events, buttons } = commercial(rows);
		const suggestions = rows.map(() => "Outside");
		const write = frappe.model.set_value;
		let resume;
		frappe.model.set_value = async (...args) => {
			await write(...args);
			if (args[1] === "row0") await new Promise((resolve) => (resume = resolve));
		};

		let task;
		if (bulk) {
			events.uae_invoice_type(frm);
			await preview(suggestions);
			frappe.confirm = (_, confirm) => (task = confirm());
			buttons.get("Apply Out of Scope")();
		} else {
			rows.forEach((_, index) => edit("item_code", index));
			task = preview(suggestions);
		}

		await new Promise(setImmediate);
		frm.doc.items[1].item_tax_template = "Exempt";
		edit("item_tax_template", 1);
		frm.doc.items[2].item_code = "Different";
		edit("item_code", 2);
		frm.doc.items.pop();
		resume();
		await task;
		assert.equal(frm.doc.items[1].item_tax_template, "Exempt");
		assert.deepEqual(changes, [
			["row0", "Outside"],
			["row3", "Outside"],
		]);
	}
});

test("rate lookup without a rule retains a selection but respects manual clearing", async () => {
	const { edit, preview, changes, frm } = commercial(["Exempt", "Outside"]);
	for (const row of frm.doc.items) {
		edit("rate", row.idx - 1);
		row.item_tax_template = row.idx === 1 ? undefined : "";
		edit("item_tax_template", row.idx - 1);
	}
	await preview(["Outside", "Outside"]);
	assert.deepEqual(changes, [["row0", "Exempt"]]);
});

test("commercial defaults ignore stale, excluded and submitted drafts", async () => {
	for (const action of ["switch", "replace", "exclude", "submit", "reload"]) {
		const { events, frm, edit, fire, requests, changes } = commercial([""]);
		edit("item_code");
		const task = fire();
		await new Promise(setImmediate);
		if (action === "switch") {
			frm.doc.uae_invoice_type = "Tax Invoice";
			events.uae_invoice_type(frm);
		}
		if (action === "replace") frm.doc.items[0].item_code = "Other";
		if (action === "submit") frm.doc.docstatus = 1;
		if (action === "reload") frm.doc = { ...frm.doc };
		requests[0].reply(action === "exclude" ? {} : { out_of_scope_templates: ["Outside"] });
		await task;
		assert.deepEqual(changes, []);
	}
});

test("immediate Save applies new row defaults before checking the final draft", async () => {
	const { events, frm, edit, requests, frappe } = commercial([""]);
	edit("item_code");
	const task = events.validate(frm);
	requests[0].reply({ errors: "Old error", out_of_scope_templates: ["Outside"] });
	await new Promise(setImmediate);
	assert.equal(requests[1].doc.items[0].item_tax_template, "Outside");
	requests[1].reply({ errors: "" });
	await task;
	assert.equal(frappe.validated, true);
});

test("outbound status links to the current log with an escaped stage and a separate action", () => {
	const { events, frm, frappe } = setup();
	const script = fs.readFileSync(require.resolve("../client_scripts/sales_invoice.js"), "utf8");
	vm.runInNewContext(script, { frappe, __: (s) => s });
	frm.is_new = () => false;
	frm.dashboard.clear_headline = () => {};
	frm.dashboard.set_headline_alert = (message) => (frm.headline = message);
	frappe.utils.escape_html = (s) => s.replaceAll("<", "&lt;");
	frm.doc.docstatus = 1;
	frm.doc.uae_einvoice_status = "Submitted";
	frm.doc.uae_einvoice_log = "UAE-EINV-00015";
	const summary = {
		name: frm.doc.uae_einvoice_log,
		processing_details: "Awaiting FTA Confirmation",
		action_required: "Yes",
	};
	frm.doc.__onload = { uae_einvoice_summary: summary };
	events.refresh(frm);
	assert.match(frm.headline, /UAE-EINV-00015">Submitted — Awaiting FTA Confirmation/);
	assert.match(frm.headline, /Action Required/);

	summary.action_required = "No";
	summary.processing_details = "<unsafe>";
	events.refresh(frm);
	assert.doesNotMatch(frm.headline, /<unsafe>|Action Required/);
	assert.match(frm.headline, /&lt;unsafe/);

	frm.doc.__onload = {};
	events.refresh(frm);
	assert.match(frm.headline, /Submitted/);
	assert.doesNotMatch(frm.headline, /href|Awaiting|Action Required/);
});
