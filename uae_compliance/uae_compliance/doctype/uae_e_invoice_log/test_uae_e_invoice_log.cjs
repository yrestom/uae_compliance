const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(require.resolve("./uae_e_invoice_log.js"), "utf8");
const receipt = {
	name: "LOG-1",
	direction: "Inbound",
	status: "Invalid",
	xml: "<Invoice/>",
};

function form(doc, { writable = true, isNew = false, result = "Delivered" } = {}) {
	const buttons = {};
	const events = [];
	const frm = {
		doc,
		is_new: () => isNew,
		has_perm: (permission) => writable && permission === "write",
		set_intro: (text) => events.push(text),
		add_custom_button: (label, fn) => (buttons[label] = fn),
		reload_doc: () => events.push("reload"),
	};
	const frappe = {
		ui: { form: { on: (doctype, handlers) => handlers.refresh(frm) } },
		xcall: (method, args) => {
			events.push([method, { ...args }]);
			return result;
		},
		show_alert: (alert) => events.push(alert.indicator),
	};
	vm.runInNewContext(script, { frappe, __: (text) => text });
	return { buttons, events };
}

test("Revalidate sends only the saved name and reloads both outcomes", async () => {
	for (const result of ["Delivered", "Invalid"]) {
		const { buttons, events } = form(receipt, { result });
		await buttons.Revalidate();
		assert.deepEqual(events, [
			["uae_compliance.uae_compliance.einvoice.inbound.revalidate", { name: "LOG-1" }],
			"reload",
			result === "Delivered" ? "green" : "orange",
		]);
	}
});

test("Only saved invalid inbound XML with write access offers Revalidate", () => {
	assert.deepEqual(form(receipt, { writable: false }).buttons, {});
	assert.deepEqual(form(receipt, { isNew: true }).buttons, {});
	assert.deepEqual(form({ ...receipt, xml: "" }).buttons, {});
	assert.deepEqual(form({ ...receipt, status: "Delivered" }).buttons, {});
	const outbound = {
		...receipt,
		direction: "Outbound",
		__onload: { can_retry: true },
	};
	assert.deepEqual(Object.keys(form(outbound).buttons), ["Retry"]);
	assert.deepEqual(Object.keys(form({ direction: "Outbound", status: "Submitted" }).buttons), [
		"Check Status",
	]);
});

test("Only an eligible rejected invoice offers a status check without a retry", () => {
	const rejected = { direction: "Outbound", status: "Rejected" };
	assert.deepEqual(form(rejected).buttons, {});
	const { buttons, events } = form({ ...rejected, __onload: { can_recheck_timeout: true } });
	assert.deepEqual(Object.keys(buttons), ["Check Status"]);
	assert.match(events[0], /Microvista/);
	const manual = form({
		...rejected,
		__onload: { can_recheck_timeout: true, manual_timeout_check: true },
	});
	assert.deepEqual(Object.keys(manual.buttons), ["Check Status"]);
	assert.match(manual.events[0], /manually/);
});

test("list shortcuts replace only the stage filter and include both parties when appropriate", async () => {
	const frappe = { listview_settings: {} };
	const source = fs.readFileSync(require.resolve("./uae_e_invoice_log_list.js"), "utf8");
	vm.runInNewContext(source, { frappe, __: (s) => s });
	const buttons = {};
	const list = {
		doctype: "UAE E-Invoice Log",
		start: 40,
		page: { add_inner_button: (label, action) => (buttons[label] = action) },
		filter_area: {
			remove: (field) => assert.equal(field, "processing_details"),
			add: (dt, field, op, values) => {
				assert.equal(dt, list.doctype);
				assert.equal(field, "processing_details");
				assert.equal(op, "in");
				list.stages = Array.from(values);
			},
		},
	};
	frappe.listview_settings[list.doctype].onload(list);
	const both = "Awaiting Buyer Provider and FTA Confirmation";
	await buttons["Buyer Provider"]();
	assert.equal(list.start, 0);
	assert.deepEqual(list.stages, ["Awaiting Buyer Provider Confirmation", both]);
	await buttons.FTA();
	assert.deepEqual(list.stages, [
		"Awaiting FTA Confirmation",
		both,
		"Report Received — Awaiting Final Confirmation",
	]);
	await buttons.Both();
	assert.deepEqual(list.stages, [both]);
});
