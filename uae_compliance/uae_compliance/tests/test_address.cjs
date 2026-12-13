const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const form = {
	ContactAddressQuickEntryForm: class {},
	AddressQuickEntryForm: class {
		is_new() {
			return this.doc.__islocal;
		}

		update_doc(values) {
			return Object.assign(this.doc, values);
		}
	},
};
const script = fs.readFileSync(require.resolve("../../public/js/party_quick_entry.js"), "utf8");
vm.runInNewContext(script, { frappe: { ui: { form } } });

test("switching a new Address to Oman drops Dubai and keeps State", () => {
	const entry = new form.AddressQuickEntryForm();
	entry.doc = { __islocal: 1, country: "United Arab Emirates", uae_emirate: "Abu Dhabi" };
	const doc = entry.update_doc({ country: "Oman", state: "Muscat", uae_emirate: "Dubai" });
	assert.equal(doc.country, "Oman");
	assert.equal(doc.state, "Muscat");
	assert.equal(doc.uae_emirate, "");
});

test("a new UAE Address keeps the selected Emirate", () => {
	const entry = new form.AddressQuickEntryForm();
	entry.doc = { __islocal: 1, uae_emirate: "Abu Dhabi" };
	const doc = entry.update_doc({ country: "United Arab Emirates", uae_emirate: "Dubai" });
	assert.equal(doc.uae_emirate, "Dubai");
});

test("editing a saved foreign Address preserves its existing Emirate", () => {
	const entry = new form.AddressQuickEntryForm();
	entry.doc = { name: "Existing", country: "Oman", uae_emirate: "Dubai" };
	const doc = entry.update_doc({ state: "Muscat" });
	assert.equal(doc.uae_emirate, "Dubai");
});
