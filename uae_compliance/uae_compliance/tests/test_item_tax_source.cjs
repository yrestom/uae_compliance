const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(
  require.resolve("../../public/js/item_tax_source.js"),
  "utf8"
);

for (const type of ["Sales", "Purchase"]) {
  test(
    type + " marks only automatic VAT rows and clears the source on edit",
    () => {
      const manual = { account_head: "Manual VAT", rate: 0 };
      const frm = { doctype: type + " Invoice", doc: { taxes: [manual] } };
      frm.cscript = {
        frm,
        add_taxes_from_item_tax_template(rates) {
          for (const account_head of Object.keys(rates)) {
            if (
              !this.frm.doc.taxes.some(
                (row) => row.account_head === account_head
              )
            ) {
              this.frm.doc.taxes.push({ account_head, rate: 0 });
            }
          }
        },
      };
      let handlers;
      const table = type + " Taxes and Charges";
      const frappe = {
        meta: { get_docfield: () => ({ options: table }) },
        ui: {
          form: {
            on(dt, events) {
              assert.equal(dt, table);
              handlers = events;
            },
          },
        },
        get_doc: () => frm.doc.taxes[1],
      };
      vm.runInNewContext(script, { frappe, cur_frm: frm });
      frm.cscript.add_taxes_from_item_tax_template({ "Manual VAT": 5, VAT: 5 });
      const auto = frm.doc.taxes[1];
      assert.equal(manual.set_by_item_tax_template, undefined);
      assert.equal(auto.set_by_item_tax_template, 1);
      for (const field of ["account_head", "rate", "charge_type"]) {
        auto.uae_compliance_from_item_tax_template = 1;
        handlers[field](frm, table, "row");
        assert.equal(auto.uae_compliance_from_item_tax_template, 0);
        assert.equal(auto.set_by_item_tax_template, 0);
      }
    }
  );
}
