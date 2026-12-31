const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const folder = path.join(__dirname, "../page/uae_dashboard");
const read = (name) => fs.readFileSync(path.join(folder, name), "utf8");
const script = read("uae_dashboard.js").replace(
  /{% include '[^']+\/([^/]+\.js)' %}/g,
  (_, name) => read(name)
);
const tick = () => new Promise((resolve) => setImmediate(resolve));
const esc = (value) =>
  String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
const date = { from_date: "2026-12-01", to_date: "2026-12-31" };

function summary({ period = "this_month" } = {}) {
  const amounts = { amounts: [], missing: 0 };
  return {
    ...date,
    company: "",
    companies: ["A", "B"],
    period,
    group_by: "day",
    refreshed_at: "2026-12-31 14:15:00",
    timezone: "Asia/Dubai",
    providers: ["Microvista"],
    environments: ["Sandbox", "Production"],
    errors: { vat: "No VAT account" },
    outbound: 3,
    inbound: 0,
    cleared: 1,
    statuses: {
      outbound: { Cleared: 1, Rejected: 1, Submitted: 1 },
      inbound: {},
    },
    series: [{ ...date, outbound: 3, inbound: 0 }],
    sales: [{ currency: "AED", net: 294, before: 315, credits: -21, count: 1 }],
    previous: {
      from_date: "2026-11-01",
      to_date: "2026-11-30",
      outbound: 1,
      inbound: 0,
      series: [
        {
          from_date: "2026-11-01",
          to_date: "2026-11-30",
          outbound: 1,
          inbound: 0,
        },
      ],
      sales: [{ currency: "AED", net: 0 }],
    },
    credit_months: [{ ...date, count: 1 }],
    vat: null,
    vat_companies: ["A", "B"],
    exceptions: [
      { ...amounts, direction: "Outbound", status: "Rejected", count: 1 },
    ],
    year: 2025,
    year_statuses: {},
    months: [{ ...date, cleared: 2, inbound: 0 }],
    work: {
      action: 1,
      progress: 1,
      review: 0,
      unmatched: 0,
      waiting: 1,
      over_24: 1,
      timeout: 1,
    },
    waiting: {
      ages: { 1: 1, 6: 1, 12: 1, 24: 1 },
      parties: { "Buyer Provider": 0, FTA: 0, Both: 1, Other: 0 },
      party_amounts: {
        "Buyer Provider": amounts,
        FTA: amounts,
        Both: amounts,
        Other: amounts,
      },
      oldest_hours: 25,
      unknown: 0,
    },
    by_company: [
      {
        company: "A",
        net: 84,
        currency: "AED",
        action: 1,
        review: 0,
        outbound: 2,
        inbound: 0,
      },
    ],
  };
}

// Exercise the actual Page handlers and generated markup without requiring a browser or site.
function dashboard(getSummary = summary, details = {}) {
  const handlers = {},
    calls = [],
    markup = {},
    page = {};
  function node(name) {
    return {
      0: { focus() {}, scrollIntoView() {} },
      appendTo() {
        return this;
      },
      prop() {
        return this;
      },
      attr() {
        return this;
      },
      first() {
        return this;
      },
      trigger() {
        return this;
      },
      css() {
        return this;
      },
      width: () => 640,
      outerWidth: () => 100,
      closest: () => ({ length: 0 }),
      find: node,
      on(event, selector, handler) {
        handlers[event + " " + selector] = handler;
        return this;
      },
      html(html) {
        markup[name] = html;
        return this;
      },
      text() {
        return markup[name];
      },
    };
  }
  const frappe = {
    ui: { make_app_page: () => ({}) },
    pages: { "uae-dashboard": page },
    boot: { sysdefaults: {} },
    utils: { escape_html: esc },
    datetime: { str_to_user: (value) => value },
    async xcall(method, args) {
      const rpc = method.split(".").at(-1);
      calls.push({ rpc, ...args });
      if (rpc === "get_summary") return getSummary(args);
      if (rpc === "get_desktop_page") return {};
      assert.equal(rpc, "get_details");
      return {
        page: args.page,
        page_size: args.page_size,
        total: 0,
        rows: [],
        reasons: [],
        amounts: [],
        ...details,
      };
    },
  };
  vm.runInNewContext(script, {
    frappe,
    $: () => node("root"),
    __: (label, values = []) =>
      label.replace(/\{(\d+)\}/g, (_, i) => values[i]),
    get_number_format: () => "#,###.##",
    format_number: (n, _fmt, places) => n.toFixed(places ?? 2),
    moment: () => ({ format: () => "Dec" }),
  });
  page.on_page_load(page);
  return {
    calls,
    markup,
    show: () => page.on_page_show(page),
    select: (field, value) =>
      handlers["change [data-field]"].call({ dataset: { field }, value }),
    click: (attribute, value) =>
      handlers[`click [data-${attribute}]`].call({
        dataset: { [attribute]: value },
      }),
  };
}

test("log clearance, monthly events and signed eligible sales stay separate", async () => {
  const { markup, calls, show, click } = dashboard();
  await show();
  await tick();
  assert.equal(calls[0].company, "");
  assert.equal(calls[0].period, "this_month");
  assert.match(markup.root, /33\.3%/);
  assert.match(markup.root, /Cleared outbound[\s\S]+?uae-number">2</);
  assert.match(markup.root, /AED<\/small> 294\.00/);
  assert.match(markup.root, /AED<\/small> -21\.00/);
  assert.match(markup.root, /No VAT account/);
  assert.doesNotMatch(
    markup.root,
    /NaN|Infinity|undefined|VAT collected|PINT-AE/
  );
  assert.match(markup[".uae-work"], /Needs action <b>1<\/b>/);
  click("drill", JSON.stringify({ key: "over_24", party: "Both" }));
  click("period", "last_month");
  await tick();
  const last = calls.at(-1);
  assert.equal(last.key, "over_24");
  assert.equal(last.party, "Both");
  assert.equal(last.period, "last_month");
  assert.match(markup[".uae-work"], /All dates/);
});

test("no enabled companies clears the page and skips follow-up requests", async () => {
  const { show, markup, calls } = dashboard(() => ({
    ...summary(),
    companies: [],
  }));
  await show();
  assert.match(markup.root, /No companies with e-invoicing enabled/);
  assert.doesNotMatch(markup.root, /294\.00|Needs action/);
  assert.equal(calls.length, 1);
});

test("a slow response cannot restore another company's numbers or queues", async () => {
  let resolveA;
  const pending = new Promise((resolve) => {
    resolveA = resolve;
  });
  const { select, show, markup, calls } = dashboard(({ company }) =>
    company === "A"
      ? pending
      : { ...summary(), company, providers: [company || "All"] }
  );
  await show();
  select("company", "A");
  assert.doesNotMatch(markup.root, /294\.00/);
  select("company", "B");
  await tick();
  resolveA({ ...summary(), company: "A", providers: ["Older provider"] });
  await tick();
  assert.match(markup.root, /B · Sandbox/);
  assert.doesNotMatch(markup.root, /Older provider/);
  assert.equal(calls.at(-1).company, "B");
  assert.equal(calls.filter((c) => c.rpc === "get_details").length, 2);
});

test("chart grouping, comparison and point detail survive a Desk return", async () => {
  const { select, show, click, calls, markup } = dashboard();
  await show();
  select("group_by", "week");
  await tick();
  select("compare", "previous");
  await tick();
  assert.match(markup[".uae-volume"], /2026-11-01 – 2026-11-30/);
  assert.match(markup[".uae-values"], /previous&quot;:1,&quot;bucket&quot;:0/);
  click("drill", JSON.stringify({ key: "activity", previous: 1, bucket: 0 }));
  await show();
  await tick();
  const last = calls.at(-1);
  assert.equal(last.group_by, "week");
  assert.equal(last.compare, "previous");
  assert.equal(last.bucket, 0);
  assert.equal(last.previous, 1);
  assert.equal(last.key, "activity");
});

test("mixed amounts and timeout detail use the whole queue and escape document text", async () => {
  const row = {
    name: "LOG-1",
    doctype: "UAE E-Invoice Log",
    reference: "<invoice>",
    detail: "<test>",
    status: "Rejected",
    company: '"A"',
    timeout: true,
    reason: "Timeout",
    currency: "AED",
    amount: 105,
  };
  const { show, markup } = dashboard(summary, {
    rows: [row],
    total: 8,
    reasons: [{ reason: "Timeout", count: 6 }],
    missing: 1,
    missing_credits: 1,
    amounts: [
      { currency: "AED", amount: 105, direction: "Outbound" },
      { currency: "USD", amount: 50, direction: "Outbound", is_return: 1 },
    ],
  });
  await show();
  await tick();
  const rows = markup[".uae-rows"];
  assert.match(rows, /1–1 of 8/);
  assert.match(rows, /6 similar/);
  assert.match(rows, /AED<\/small> 105\.00/);
  assert.match(rows, /USD<\/small> 50\.00/);
  assert.match(rows, /Including 1 credit notes/);
  assert.match(rows, /Check Status if available\. Do not resend/);
  assert.match(rows, /&lt;invoice&gt;/);
  assert.match(rows, /&lt;test&gt;/);
  assert.doesNotMatch(rows, /<invoice>|<test>/);
});

test("status colors stay consistent across cards, company filters and rows", async () => {
  const rows = ["Submitted", "Rejected", "Invalid", "Failed"].map((status) => ({
    name: "LOG-" + status,
    company: "B",
    status,
  }));
  const { show, select, markup } = dashboard(
    ({ company }) => ({
      ...summary(),
      company,
      statuses: company
        ? { outbound: { Submitted: 1 }, inbound: {} }
        : summary().statuses,
      year_statuses: { Submitted: 1, Rejected: 1 },
    }),
    { rows, total: rows.length }
  );
  await show();
  await tick();
  const submitted = /background:#427ab9"><\/i> Submitted/g;
  assert.equal(markup.root.match(submitted).length, 3);
  assert.match(
    markup.root,
    /conic-gradient\(#427ab9 0% 50%,#d95b57 50% 100%\)/
  );
  assert.match(markup.root, /background:#d95b57"><\/i> Outbound · Rejected/);
  assert.match(markup[".uae-rows"], /background:#427ab9"><\/i>Submitted/);
  assert.match(markup[".uae-rows"], /background:#d95b57"><\/i>Rejected/);
  assert.match(markup[".uae-rows"], /background:#947ae1"><\/i>Invalid/);
  assert.match(markup[".uae-rows"], /background:#ffac62"><\/i>Failed/);
  select("company", "B");
  await tick();
  assert.equal(markup.root.match(submitted).length, 3);
});
