const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(
  path.join(__dirname, "../../public/js/uom.js"),
  "utf8"
);
const units = [
  { value: "A9", description: "rate" },
  { value: "H87", description: "piece" },
  { value: "M4", description: "monetary value" },
  { value: "EA", description: "each" },
  { value: "C62", description: "one" },
  { value: "XPP", description: "Piece" },
  { value: "XBR", description: "Bar" },
  { value: "BAR", description: "bar [unit of pressure]" },
];

for (const widget of ["awesomplete", "combobox"]) {
  test(`UOM ${widget} puts exact matches first without restricting free text`, async () => {
    let handlers;
    const frappe = {
      ui: { form: { on: (doctype, events) => (handlers = events) } },
      xcall: async () => units,
    };
    vm.runInNewContext(script, { frappe });
    const field = {
      df: {},
      input: {},
      get_data: () => field.data || [],
      set_data: (data) => (field.data = data),
      to_options: (data) => data.slice(),
      [widget]: { set_options: (fn) => (field.options = fn) },
    };
    await handlers.refresh({ fields_dict: { uae_uncefact_code: field } });
    assert.equal(field.df.ignore_validation, true);
    for (const [query, code] of [
      ["ea", "EA"],
      ["ONE", "C62"],
      ["piece", "H87"],
      ["bar", "BAR"],
    ]) {
      field.input.value = query;
      const rows = field.options
        ? field.options(query)
        : field.data
            .map(({ value }) => ({ value }))
            .sort(field.awesomplete?.sort);
      assert.equal(rows[0].value, code);
    }
  });
}
