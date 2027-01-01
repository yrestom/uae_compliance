const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const customerEvents = {};
const form = {
  on(doctype, handlers) {
    assert.equal(doctype, "Customer");
    Object.assign(customerEvents, handlers);
  },
  ContactAddressQuickEntryForm: class {
    render_dialog() {
      this.dialog = {
        fields_dict: {},
        refresh_dependency() {
          this.refreshed = true;
        },
      };
      for (const df of [...this.mandatory, ...this.get_variant_fields()]) {
        // Frappe attaches Customer's original DocField in place of the dialog descriptor.
        this.dialog.fields_dict[df.fieldname] = {
          df: this.metadata[df.fieldname] || df,
        };
      }
    }
    get_variant_fields() {
      return ["address_line1", "pincode", "city", "country"].map((fieldname) => ({
        fieldname,
      }));
    }
  },
  QuickEntryForm: class {
    update_doc(values) {
      return Object.assign(this.doc, values);
    }
  },
};
const script = fs.readFileSync(
  require.resolve("../../public/js/party_quick_entry.js"),
  "utf8"
);
const requiredAddressFields = new Set();
const context = {
  uae_compliance: {},
  frappe: {
    provide: () => context.uae_compliance,
    ui: { form },
    model: { with_doctype: async () => {} },
    meta: {
      get_docfield: (doctype, fieldname) => ({
        fieldname,
        reqd: doctype === "Address" && requiredAddressFields.has(fieldname),
      }),
    },
  },
  __: (label) => label,
};
vm.runInNewContext(
  fs.readFileSync(require.resolve("../../public/js/customer_rules.js"), "utf8"),
  context
);
vm.runInNewContext(script, context);
vm.runInNewContext(
  fs.readFileSync(require.resolve("../../public/js/customer.js"), "utf8"),
  context
);

test("switching a new Address to Oman drops Dubai and keeps State", () => {
  const entry = new form.AddressQuickEntryForm();
  entry.doc = {
    __islocal: 1,
    country: "United Arab Emirates",
    uae_emirate: "Abu Dhabi",
  };
  const doc = entry.update_doc({
    country: "Oman",
    state: "Muscat",
    uae_emirate: "Dubai",
  });
  assert.equal(doc.country, "Oman");
  assert.equal(doc.state, "Muscat");
  assert.equal(doc.uae_emirate, "");
});

test("a new UAE Address keeps the selected Emirate", () => {
  const entry = new form.AddressQuickEntryForm();
  entry.doc = { __islocal: 1, uae_emirate: "Abu Dhabi" };
  const doc = entry.update_doc({
    country: "United Arab Emirates",
    uae_emirate: "Dubai",
  });
  assert.equal(doc.uae_emirate, "Dubai");
});

test("editing a saved foreign Address preserves its existing Emirate", () => {
  const entry = new form.AddressQuickEntryForm();
  entry.doc = { name: "Existing", country: "Oman", uae_emirate: "Dubai" };
  const doc = entry.update_doc({ state: "Muscat" });
  assert.equal(doc.uae_emirate, "Dubai");
});

test("a default Supplier country alone does not require an Emirate", () => {
  const entry = new form.SupplierQuickEntryForm();
  const emirate = entry.get_variant_fields().find((df) => df.fieldname === "uae_emirate");
  const doc = { country: "United Arab Emirates" };
  assert.ok(!emirate.mandatory_depends_on(doc));
  doc.address_line1 = "1 Test Street";
  assert.ok(emirate.mandatory_depends_on(doc));
  doc.country = "Oman";
  assert.ok(!emirate.depends_on(doc));
  assert.ok(!emirate.mandatory_depends_on(doc));
});

test("Customer Quick Entry follows the buyer category, country and registration answers", () => {
  const entry = new form.CustomerQuickEntryForm();
  entry.doc = { __islocal: 1, uae_passport_country: "United Arab Emirates" };
  entry.metadata = Object.fromEntries(
    [
      "uae_buyer_category",
      "uae_trn",
      "uae_tin",
      "uae_legal_registration_id",
    ].map((fieldname) => [fieldname, Object.freeze({ fieldname })])
  );
  entry.mandatory = [entry.metadata.uae_buyer_category];
  entry.render_dialog();
  assert.ok(entry.dialog.refreshed);
  assert.equal(entry.doc.uae_passport_country, "");
  const fields = entry.dialog.fields_dict;
  const buyer = {
    customer_type: "Company",
    uae_buyer_category: "B2B",
    country: "Oman",
    uae_compliance_uae_vat_registered: "No",
    uae_compliance_peppol_registered: "No",
  };
  const required = (name) => fields[name].df.mandatory_depends_on(buyer);
  assert.ok(required("uae_buyer_category"));
  assert.ok(required("address_line1"));
  assert.ok(fields.uae_compliance_einvoicing_status);
  assert.ok(fields.uae_compliance_non_applicability_reason);
  assert.ok(fields.uae_compliance_mandatory_from);
  assert.ok(fields.uae_compliance_legal_registered_name);
  assert.ok(!required("uae_legal_registration_id"));
  buyer.country = "United Arab Emirates";
  assert.ok(required("uae_legal_registration_id"));
  buyer.uae_compliance_uae_vat_registered = "Yes";
  assert.ok(required("uae_trn"));
  assert.ok(!required("uae_legal_registration_id"));
  buyer.uae_compliance_peppol_registered = "Yes";
  assert.ok(required("uae_tin"));
  assert.ok(required("uae_legal_registration_id"));
  buyer.uae_buyer_category = "B2C";
  buyer.country = "";
  assert.ok(!required("address_line1"));
  assert.ok(!required("uae_trn"));
  assert.ok(!required("uae_tin"));
});

test("a new Customer clears only the passport default before Link triggers", () => {
  const doc = {
    __islocal: 1,
    country: "Oman",
    uae_passport_country: "United Arab Emirates",
  };
  customerEvents.before_load?.({ doc });
  assert.equal(doc.uae_passport_country, "");
  assert.equal(doc.country, "Oman");
});

test("opening the full form preserves entered and saved passport countries", () => {
  for (const country of ["Oman", "United Arab Emirates"]) {
    const doc = {
      __islocal: 1,
      uae_legal_registration_type: "Passport",
      uae_passport_country: country,
    };
    customerEvents.before_load({ doc });
    assert.equal(doc.uae_passport_country, country);
  }
  const saved = { uae_passport_country: "Oman" };
  customerEvents.before_load({ doc: saved });
  assert.equal(saved.uae_passport_country, "Oman");
});

test("new Customers use the address button until the primary lookups are available after save", async () => {
  const visible = {};
  const buttons = new Map();
  const frm = {
    doc: { __islocal: 1, customer_type: "Company", uae_buyer_category: "B2B" },
    is_new: () => Boolean(frm.doc.__islocal),
    trigger: (event) => customerEvents[event](frm),
    toggle_display: (name, show) => (visible[name] = show),
    toggle_reqd() {},
    add_custom_button: (label, action) => buttons.set(label, action),
    remove_custom_button: (label) => buttons.delete(label),
  };

  await customerEvents.refresh(frm);
  assert.equal(visible.customer_primary_address, false);
  assert.equal(visible.customer_primary_contact, false);
  assert.ok(buttons.has("Customer Primary Address"));

  frm.doc.__islocal = 0;
  await customerEvents.refresh(frm);
  assert.equal(visible.customer_primary_address, true);
  assert.equal(visible.customer_primary_contact, true);
  assert.ok(!buttons.has("Customer Primary Address"));
});

test("Customer dialogs collect required Address data only when adding an address", async (t) => {
  const entry = new form.CustomerQuickEntryForm();
  entry.mandatory = [];
  const quickFields = () =>
    Object.fromEntries(entry.get_variant_fields().map((df) => [df.fieldname, df]));
  const optional = quickFields();
  assert.ok(!optional.pincode.reqd);
  assert.ok(!optional.uae_compliance_address_email_id);
  assert.ok(!optional.uae_compliance_address_phone);

  t.after(() => requiredAddressFields.clear());
  for (const name of ["pincode", "email_id", "phone"]) requiredAddressFields.add(name);
  const fields = quickFields();
  const doc = { customer_type: "Company", uae_buyer_category: "B2B" };
  const details = {
    pincode: "12345",
    uae_compliance_address_email_id: "office@example.com",
    uae_compliance_address_phone: "+97141234567",
  };
  const individual = {
    customer_type: "Individual",
    email_address: "contact@example.com",
    mobile_number: "+971501234567",
  };
  const needsLine = fields.address_line1.mandatory_depends_on;
  assert.ok(!needsLine(individual));
  for (const [name, value] of Object.entries(details)) {
    assert.ok(needsLine({ ...individual, [name]: value }));
    assert.ok(!needsLine({ ...individual, [name]: "" }));
    const required = fields[name].mandatory_depends_on;
    assert.ok(required(doc));
    assert.ok(!required({ customer_type: "Individual" }));
    assert.ok(required({ customer_type: "Individual", city: "Dubai" }));
  }

  Object.assign(doc, {
    address_line1: "1 Test Street",
    city: "Dubai",
    country: "United Arab Emirates",
    uae_emirate: "Dubai",
    email_id: "contact@example.com",
  });
  let opened = 0;
  context.frappe.ui.Dialog = class {
    constructor(options) {
      this.options = options;
    }
    show() {
      opened++;
      for (const name of Object.keys(details)) {
        assert.ok(this.options.fields.find((df) => df.fieldname === name).reqd);
      }
      this.options.primary_action({ ...doc, ...details });
    }
    hide() {
      this.options.onhide();
    }
  };
  t.after(() => delete context.frappe.ui.Dialog);
  const frm = {
    doc,
    is_new: () => true,
    dirty() {},
    trigger(name) {
      if (name === "uae_enter_primary_address") return customerEvents[name](frm);
    },
  };
  await customerEvents.validate(frm);
  assert.equal(opened, 1);
  for (const [name, value] of Object.entries(details)) assert.equal(doc[name], value);
  assert.equal(doc.email_id, "contact@example.com");
  await customerEvents.validate(frm);
  assert.equal(opened, 1);
});

test("the full Customer form works without a Customer Quick Entry controller", async (t) => {
  const original = form.CustomerQuickEntryForm;
  delete form.CustomerQuickEntryForm;
  t.after(() => {
    form.CustomerQuickEntryForm = original;
    delete context.frappe.validated;
    delete context.frappe.ui.Dialog;
  });
  const required = {};
  const frm = {
    doc: {
      __islocal: 1,
      customer_type: "Company",
      uae_buyer_category: "B2G",
      uae_compliance_uae_vat_registered: "Yes",
      uae_compliance_peppol_registered: "Yes",
      country: "United Arab Emirates",
    },
    is_new: () => true,
    toggle_reqd: (name, value) => (required[name] = value),
    add_custom_button() {},
    remove_custom_button() {},
    trigger: (name) => customerEvents[name](frm),
  };
  customerEvents.before_load(frm);
  await customerEvents.uae_buyer_requirements(frm);
  assert.ok(required.uae_trn && required.uae_tin && required.uae_legal_registration_id);
  context.frappe.ui.Dialog = class {
    constructor(options) {
      this.options = options;
    }
    show() {
      assert.equal(this.options.title, "Customer Primary Address");
      this.options.onhide();
    }
  };
  context.frappe.validated = true;
  await customerEvents.validate(frm);
  assert.equal(context.frappe.validated, false);
});
