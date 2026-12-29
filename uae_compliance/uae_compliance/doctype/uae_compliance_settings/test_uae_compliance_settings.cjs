const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const table = require("../uae_e_invoice_company_setting/uae_e_invoice_company_setting.json");
const script = fs.readFileSync(
  require.resolve("./uae_compliance_settings.js"),
  "utf8"
);
const settings =
  "uae_compliance.uae_compliance.doctype.uae_compliance_settings.uae_compliance_settings";

function form() {
  const handlers = {};
  const calls = [];
  const messages = [];
  const row = {
    name: "second",
    enabled: 1,
    company: "Demo",
    provider: "Microvista",
    environment: "Sandbox",
    client_id: "private",
    client_secret: "private",
    extra_config: "{}",
  };
  const locals = {
    [table.name]: {
      first: { ...row, company: "Other", name: "first" },
      second: row,
    },
  };
  const frappe = {
    ui: {
      form: {
        on(doctype, event, fn) {
          if (doctype !== table.name) return;
          if (fn) handlers[event] = fn;
          else Object.assign(handlers, event);
        },
      },
    },
    call: (request) => calls.push(request),
    msgprint: (text) => messages.push(text),
    utils: { escape_html: (text) => text.replaceAll("&", "&amp;") },
  };
  vm.runInNewContext(script, { frappe, locals, __: (text) => text });
  const click = (action, dirty = false) =>
    handlers[action]({ is_dirty: () => dirty }, table.name, row.name);
  return { calls, messages, click, row };
}

for (const action of [
  "test_connection",
  "fetch_purchase_invoices",
  "sync_invoice_status",
]) {
  test(`${action} uses only the selected row's identity and displays the response as text`, () => {
    const { calls, messages, click } = form();
    assert.equal(
      table.fields.find((field) => field.fieldname === action)?.fieldtype,
      "Button"
    );
    click(action);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, `${settings}.${action}`);
    assert.deepEqual(
      { ...calls[0].args },
      {
        setting: "second",
        company: "Demo",
        provider: "Microvista",
        environment: "Sandbox",
      }
    );
    calls[0].callback({ message: "Demo & Co." });
    assert.deepEqual(messages, ["Demo &amp; Co."]);
  });
}

test("new, disabled and edited rows do not send requests", () => {
  const { calls, messages, click, row } = form();
  click("test_connection", true);
  assert.match(messages[0], /Save/);
  row.__islocal = 1;
  click("sync_invoice_status");
  row.__islocal = 0;
  row.enabled = 0;
  click("fetch_purchase_invoices");
  assert.equal(calls.length, 0);
});

test("Register Webhook only uses a saved, enabled row", () => {
  const { calls, messages, click, row } = form();
  row.provider = "Tronstride";
  click("register_webhook", true);
  assert.match(messages[0], /Save UAE Compliance Settings/);
  row.__islocal = 1;
  click("register_webhook");
  row.__islocal = 0;
  row.enabled = 0;
  click("register_webhook");
  assert.equal(calls.length, 0);

  row.enabled = 1;
  click("register_webhook");
  assert.equal(calls.length, 1);
  assert.match(calls[0].method, /tronstride_webhook\.register_webhook$/);
  assert.deepEqual({ ...calls[0].args }, { setting: "second" });
});
