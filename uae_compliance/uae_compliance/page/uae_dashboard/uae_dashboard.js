// Frappe expands these Page includes before delivering the script.
// {% include 'uae_compliance/uae_compliance/page/uae_dashboard/uae_dashboard_activity.js' %}
// {% include 'uae_compliance/uae_compliance/page/uae_dashboard/uae_dashboard_cards.js' %}
// {% include 'uae_compliance/uae_compliance/page/uae_dashboard/uae_dashboard_work.js' %}

frappe.pages["uae-dashboard"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Compliance Dashboard"),
		single_column: true,
	});
	const root = $('<div class="uae-dashboard">').appendTo(page.main);
	const ui = frappe.pages["uae-dashboard"];
	const api = "uae_compliance.uae_compliance.page.uae_dashboard.uae_dashboard.";
	const esc = frappe.utils.escape_html;
	const unavailable = __("Unavailable");
	const loading = `<div class="uae-message" role="status">${__("Loading…")}</div>`;
	const keys = {
		activity: __("Invoice activity"),
		outbound: __("Outbound"),
		inbound: __("Inbound"),
		cleared: __("Outbound cleared"),
		sales: __("Net invoiced sales"),
		before: __("Before credits"),
		credits: __("Credit notes"),
		credit_month: __("Credit notes"),
		year: __("Outbound status"),
		month_cleared: __("Cleared outbound"),
		month_inbound: __("Received inbound"),
		exceptions: __("Exceptions"),
		vat: __("Output VAT"),
	};
	const tabs = {
		action: __("Needs action"),
		progress: __("In progress"),
		review: __("Needs review"),
		unmatched: __("Unmatched"),
		over_24: __("Over 24h"),
	};
	const periods = {
		today: __("Today"),
		yesterday: __("Yesterday"),
		last_7_days: __("Last 7 Days"),
		last_30_days: __("Last 30 Days"),
		this_month: __("This Month"),
		last_month: __("Last Month"),
		this_quarter: __("This Quarter"),
		last_quarter: __("Last Quarter"),
		this_year: __("This Year"),
		last_year: __("Last Year"),
		year_to_date: __("Year to Date"),
		current_vat_period: __("Current VAT Period"),
		previous_vat_period: __("Previous VAT Period"),
		custom: __("Custom Date Range"),
	};

	const filters = { company: "", period: "this_month", group_by: "auto", compare: "off" };
	let sequence = 0;
	let companies = [],
		data,
		workspace;
	let work = { key: "action", page: 1, page_size: 4 };
	let detail;
	let returnTo;

	const paths = {
		out: "M5 19 19 5M6 5h13v13",
		down: "M19 5 5 19M18 19H5V6",
		next: "m9 6 6 6-6 6",
		prev: "m15 6-6 6 6 6",
		chev: "m6 9 6 6 6-6",
		cal: "M3 6q0-2 2-2h14q2 0 2 2v13q0 2-2 2H5q-2 0-2-2zM3 10h18M8 2v5M16 2v5",
		company:
			"M2 21h20M4 21V4q0-2 2-2h8q2 0 2 2v17m0-13h4v13M8 7h.5m3.5 0h.5M8 11h.5m3.5 0h.5M8 15h.5m3.5 0h.5",
		file: "M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6",
		vat: "M5 19 19 5M10 7a3 3 0 1 0-6 0 3 3 0 1 0 6 0M20 17a3 3 0 1 0-6 0 3 3 0 1 0 6 0",
		return: "m9 4-6 6 6 6M3 10h11q7 0 7 7v3",
		right: "M3 12h18m-7-7 7 7-7 7",
		clock: "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M12 6v6l4 2",
		info: "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M12 11v5m0-9v.5",
		star: "M10 3h4l1 4 4-1 2 4-3 2 3 3-2 3-4-1-1 4h-4l-1-4-4 1-2-3 3-3-3-2 2-4 4 1z",
		chart: "M5 19v-6m7 6V4m7 15V9",
		check: "M3 12l6 6L21 6",
		up: "m6 12 6-6 6 6m-12 6 6-6 6 6",
		dn: "m6 6 6 6 6-6M6 12l6 6 6-6",
		expand: "M3 9V4h6m6 0h6v5M3 15v5h6m6 0h6v-5",
		more: "M5 12h.2m6.8 0h.2m6.8 0h.2",
		refresh: "M20 10A8 8 0 1 0 19 16M20 4v6h-6",
		compare: "M3 6h17l-4-4m5 16H4l4 4",
		group: "M4 4h16v4H4zM4 12h7v8H4zM15 12h5v8h-5z",
	};
	function icon(name, size = 15) {
		return `<svg class="uae-icon" width="${size}" height="${size}" viewBox="0 0 24 24"
			stroke="currentColor" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.75"
			fill="none" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
	}
	function hint(text) {
		return `<button class="uae-hint" aria-label="${esc(text)}">${icon("info")}</button>`;
	}
	function dot(color) {
		return `<i class="uae-dot" style="background:${color}"></i>`;
	}
	function number(n) {
		return n == null ? unavailable : format_number(n, null, 0);
	}
	function percent(n, total) {
		return total ? format_number((n / total) * 100, null, 1) + "%" : "—";
	}
	function money(value, currency) {
		if (value == null || !currency) return unavailable;
		const amount = format_number(
			value,
			get_number_format(currency),
			frappe.boot.sysdefaults.currency_precision || null
		);
		return `<span class="uae-money"><small>${esc(currency)}</small> ${amount}</span>`;
	}
	function amounts(group) {
		if (!group) return unavailable;
		const lines = group.amounts.map((row) =>
			[
				row.direction && esc(__(row.direction)),
				row.is_return && __("Credit note"),
				money(row.amount, row.currency),
			]
				.filter(Boolean)
				.join(" · ")
		);
		if (group.missing) {
			lines.push(__("Amounts unavailable · {0}", [number(group.missing)]));
			if (group.missing_credits)
				lines.push(__("Including {0} credit notes", [number(group.missing_credits)]));
		}
		return lines.join("<br>");
	}
	function range(d) {
		const date = frappe.datetime.str_to_user;
		return d.from_date === d.to_date
			? date(d.from_date)
			: date(d.from_date) + " – " + date(d.to_date);
	}
	function drill(key, options = {}) {
		return `data-drill="${esc(JSON.stringify({ key, ...options }))}"`;
	}
	function choose(field, values, value, label, iconName, display) {
		const options = Object.entries(values).map(
			([k, v]) =>
				`<option value="${esc(k)}" ${k === value ? "selected" : ""}>${esc(v)}</option>`
		);
		return `<label class="uae-select ${field}">${icon(iconName)}
			<span>${esc(display || values[value])}</span>${icon("chev", 12)}
			<select aria-label="${label}" data-field="${field}">${options.join("")}</select></label>`;
	}
	function delta(key, n, old, currency) {
		if (n == null || old == null) return "";
		const diff = n - old;
		const value =
			old > 0
				? percent(Math.abs(diff), old)
				: currency
				? money(Math.abs(diff), currency)
				: number(Math.abs(diff));
		return `<button class="uae-delta" ${drill(key, { previous: 1 })}>
			<span class="uae-change ${diff < 0 ? "negative" : diff === 0 ? "neutral" : ""}">
			${diff ? icon(diff > 0 ? "up" : "dn", 14) : ""}${value}</span>
			<small>${__("vs {0}", [range(data.previous)])}</small></button>`;
	}
	const statusColors = {
		Cleared: "#237b66",
		Rejected: "#d95b57",
		Failed: "#ffac62",
		Invalid: "#947ae1",
		Pending: "#e5ac31",
		"Pending Submission": "#bd791e",
		Generated: "#8599bc",
		Submitted: "#427ab9",
		Delivered: "#146e82",
		"Needs Review": "#df8a37",
		Paid: "#237b66",
		Unpaid: "#df8a37",
		"Partly Paid": "#e5ac31",
		Overdue: "#d95b57",
	};
	const render = {
		esc,
		icon,
		hint,
		dot,
		statusColor: (status) => statusColors[status] || "#8a9d9b",
		number,
		percent,
		money,
		amounts,
		range,
		drill,
		choose,
		delta,
		keys,
		tabs,
		unavailable,
	};
	const find = (selector) => root.find(selector);

	function header(d) {
		const options = Object.fromEntries(companies.map((c) => [c, c]));
		const providers = d ? [...d.providers, ...d.environments].map(esc).join(" · ") : "";
		const date = d?.refreshed_at.split(" ");
		return `<div class="uae-header">
			<div class="uae-brand"><span>${icon("star", 23)}</span>
				<div><h1>${__("UAE Compliance")}</h1><small>${providers}</small></div></div>
			<div>
				<div class="uae-pickers">
					${choose(
						"company",
						{ "": __("All Companies"), ...options },
						filters.company,
						__("Company"),
						"company"
					)}
					<button class="uae-select dates" aria-expanded="false" aria-controls="uae-dates">
						${icon("cal")}${periods[filters.period]}${icon("chev", 13)}</button>
					<button class="uae-refresh">${icon("refresh", 16)}${__("Refresh")}</button>
				</div>
				${
					d
						? `<div class="uae-asof"><span>${range(d)}</span>
					<span>${icon("clock", 13)}${__("Updated {0}", [
								frappe.datetime.str_to_user(date[0]) +
									" " +
									esc(date[1].split(".")[0]),
						  ])} · ${esc(d.timezone)}</span></div>`
						: ""
				}
			</div>
			<div id="uae-dates" role="dialog" aria-label="${__("Date range")}" hidden></div>
		</div>`;
	}

	function closeDates() {
		find("#uae-dates").prop("hidden", true);
		find(".dates").attr("aria-expanded", "false");
	}
	function openDates() {
		const error = data?.vat_period_error;
		function choices(title, start, end) {
			const buttons = Object.entries(periods)
				.slice(start, end)
				.map(([key, label]) => {
					const disabled = key.includes("vat") && (!data || error);
					return `<button data-period="${key}" aria-pressed="${
						key === filters.period
					}" ${disabled ? "disabled" : ""}>
					${label}${key === filters.period ? icon("check") : ""}</button>`;
				});
			return `<div class="uae-choices"><b>${title}</b>${buttons.join("")}</div>`;
		}
		find(".dates").attr("aria-expanded", "true");
		find("#uae-dates").prop("hidden", false).html(`
			<div class="uae-spread"><strong>${__("Date range")}</strong>
				<button class="uae-close" aria-label="${__("Close date picker")}">×</button></div>
			<div class="uae-periods">
				<div>${choices(__("Days"), 0, 4)}${choices(__("Months"), 4, 6)}${choices(
			__("Quarters"),
			6,
			8
		)}</div>
				<div>${choices(__("Years"), 8, 11)}${choices(__("VAT periods"), 11, 13)}
				<small>${esc(error)}</small>${choices(__("Custom"), 13, 14)}</div>
			</div>
			<form ${filters.period === "custom" ? "" : "hidden"}>
				<div class="uae-custom">
					<label>${__("From")}<input type="date" required name="from_date" value="${esc(
			data?.from_date
		)}"></label>
					<label>${__("To")}<input type="date" required name="to_date" value="${esc(data?.to_date)}"></label>
				</div>
				<div class="uae-spread"><small role="alert"></small>
					<button class="uae-refresh" type="submit">${__("Apply range")}</button></div>
			</form>`);
		find("#uae-dates [aria-pressed=true]").trigger("focus");
	}
	root.on("click", ".dates", () => {
		if (find("#uae-dates").prop("hidden")) openDates();
		else closeDates();
	})
		.on("click", "#uae-dates .uae-close", () => {
			closeDates();
			find(".dates").trigger("focus");
		})
		.on("click", "[data-period]", function () {
			const period = this.dataset.period;
			if (period === "custom") {
				find("[data-period]").attr("aria-pressed", "false");
				$(this).attr("aria-pressed", "true");
				find("#uae-dates form")
					.prop("hidden", false)
					.find("input")
					.first()
					.trigger("focus");
				return;
			}
			setPeriod(period);
		})
		.on("submit", "#uae-dates form", function (e) {
			e.preventDefault();
			const { from_date, to_date } = Object.fromEntries(new FormData(this));
			if (from_date > to_date) {
				find("#uae-dates [role=alert]").text(
					__("From date must be on or before To date.")
				);
				return;
			}
			setPeriod("custom", from_date, to_date);
		});
	function setPeriod(period, from_date, to_date) {
		Object.assign(filters, { period, from_date, to_date, group_by: "auto" });
		load(".dates");
	}
	root.on("mousedown focusin", (e) => {
		if (!$(e.target).closest("#uae-dates,.dates").length) closeDates();
	})
		.on("keydown", (e) => {
			if (e.key === "Escape") {
				find(".uae-tip").remove();
				if (!find("#uae-dates").prop("hidden")) {
					closeDates();
					find(".dates").trigger("focus");
				}
			}
		})
		.on("mouseenter focusin", ".uae-hint", function () {
			find(".uae-tip").remove();
			const rect = this.getBoundingClientRect();
			const tip = $('<div role="tooltip" class="uae-tip">')
				.text(this.getAttribute("aria-label"))
				.appendTo(root);
			tip.css({
				left: Math.min(rect.left, window.innerWidth - tip.outerWidth() - 12),
				top:
					rect.bottom + tip.outerHeight() + 12 < window.innerHeight
						? rect.bottom + 8
						: rect.top - tip.outerHeight() - 8,
			});
		})
		.on("mouseleave focusout", ".uae-hint", () => find(".uae-tip").remove());

	function company(name) {
		filters.company = name;
		work = { key: "action", page: 1, page_size: work.page_size };
		load(".company select");
	}
	root.on("change", "[data-field]", function () {
		const key = this.dataset.field;
		if (key === "company") return company(this.value);
		filters[key] = this.value;
		load(`[data-field="${key}"]`);
	})
		.on("click", "[data-company]", function () {
			root[0].scrollIntoView({ block: "start" });
			company(this.dataset.company);
		})
		.on("click", "button.uae-refresh:not([type=submit])", () => load(".uae-refresh"))
		.on("click", ".uae-top", () => root[0].scrollIntoView({ block: "start" }));

	async function load(focus) {
		const request = ++sequence;
		const resume = !focus && detail && data ? { query: detail, dates: range(data) } : null;
		data = null;
		detail = null;
		root.html(header() + loading);
		let d;
		try {
			d = await frappe.xcall(api + "get_summary", { ...filters });
		} catch {
			if (request !== sequence) return;
			companies = [];
			filters.company = "";
			root.html(
				header() +
					`<div class="uae-message" role="alert">${__(
						"Could not load the dashboard. Select Refresh to try again."
					)}</div>`
			);
			return;
		}
		if (request !== sequence) return;
		data = d;
		filters.period = d.period;
		companies = d.companies;
		if (!companies.length) {
			root.html(
				header(d) +
					`<div class="uae-message" role="status">${__(
						"No companies with e-invoicing enabled are available. Check E-Invoice Companies in UAE Compliance Settings."
					)}</div>`
			);
			return;
		}
		root.html(
			header(d) +
				(d.warning
					? `<div class="uae-notice" role="status">${esc(d.warning)}</div>`
					: "") +
				ui.cards(render, d) +
				`<section class="uae-workspace"></section>
			<div class="uae-spread uae-footer">${__("Open queues may overlap")}
				<button class="uae-top">${__("Back to top")} ↑</button></div>`
		);
		ui.activity(render, d, filters, find(".uae-volume"), openDetail);
		ui.insights(render, d, find(".uae-insights"));
		showWorkspace();
		showRows(work);
		if (resume && resume.dates === range(d)) {
			detail = resume.query;
			showRows(detail);
		}
		if (focus) find(focus)[0]?.focus({ preventScroll: true });
	}
	wrapper.refresh_dashboard = () => load();

	async function showWorkspace() {
		const node = find(".uae-workspace");
		const name = "UAE Compliance";
		try {
			workspace ||= await frappe.xcall(
				"frappe.desk.desktop.get_desktop_page",
				{ page: { name, title: name, public: 1 } },
				"GET"
			);
		} catch {
			node.text(__("Workspace links unavailable."));
			return;
		}
		const links = [
			[__("Shortcuts"), workspace.shortcuts?.items || []],
			...(workspace.cards?.items || [])
				.filter((card) => !card.hidden)
				.map((card) => [card.label, card.links]),
		];
		const groups = links
			.map(([label, items]) => [
				label,
				items.filter(
					(item) =>
						!item.hidden && ["DocType", "Report"].includes(item.link_type || item.type)
				),
			])
			.filter(([, items]) => items.length);
		const buttons = groups.map(
			([label], i) => `<button data-group="${i}">${esc(label)}</button>`
		);
		node.html(`<div class="uae-spread"><h2>${__("Workspace")}</h2>
			<div class="uae-seg">${buttons.join("")}</div></div><div class="uae-links"></div>`);
		node.on("click", "[data-group]", function () {
			node.find("[data-group]").attr("aria-pressed", "false");
			$(this).attr("aria-pressed", "true");
			const items = groups[this.dataset.group][1];
			node.find(".uae-links").html(
				items
					.map((item) => {
						const route = frappe.utils.generate_route({
							...item,
							type: item.link_type || item.type,
							doctype: item.ref_doctype || item.dependencies,
							name: item.link_to,
						});
						return `<a href="${esc(route)}"><i class="uae-box">${icon(
							item.is_query_report ? "chart" : "file",
							16
						)}</i>
					${esc(item.label)}${icon("out", 13)}</a>`;
					})
					.join("")
			);
		})
			.find("[data-group]")
			.first()
			.trigger("click");
	}

	function openDetail(query, origin) {
		detail = { page: 1, page_size: 8, ...query };
		returnTo = origin;
		showRows(detail);
		find(".uae-detail")[0].scrollIntoView({ block: "start" });
		find(".uae-detail .uae-close").trigger("focus");
	}

	function follow(query, jump) {
		work = { page: 1, page_size: work.page_size, ...query };
		showRows(work);
		if (jump) find(".uae-work")[0].scrollIntoView({ block: "start" });
		find(".uae-work [aria-pressed=true]")[0]?.focus({ preventScroll: true });
	}

	async function showRows(query) {
		const isWork = query === work;
		const node = find(isWork ? ".uae-work" : ".uae-detail");
		const current = sequence;
		const { key, previous } = query;
		const period = previous ? data.previous : data;
		if (key === "vat") {
			const links = data.vat_companies.map(
				(c) => `<button class="uae-link" data-vat="${esc(c)}">
				${esc(c)} ${icon("out")}</button>`
			);
			node.prop("hidden", false).html(`<div class="uae-spread"><h2>${__(
				"UAE VAT Sales Register"
			)} · ${range(period)}</h2>
				<button class="uae-close" aria-label="${__("Close")}">×</button></div>
				<p>${esc(data.errors.vat) || __("Choose a filing company to open its register.")}</p>${links.join(
				""
			)}`);
			return;
		}
		node.prop("hidden", false).html(ui.rowsHeader(render, data, query, isWork));
		const body = node.find(".uae-rows");
		const tab = ui.workTab(key);
		if (isWork && data.work[tab] == null) {
			body.text(data.errors[tab] || unavailable);
			return;
		}
		body.html(loading);
		let result;
		try {
			result = await frappe.xcall(api + "get_details", { ...filters, ...query });
		} catch {
			body.text(__("Could not load records. Select Refresh to try again."));
			return;
		}
		if (current !== sequence || query !== (isWork ? work : detail)) return;
		body.html(ui.rows(render, query, result, isWork));
	}
	root.on("click", "[data-drill]", function () {
		const query = JSON.parse(this.dataset.drill);
		if (keys[query.key]) openDetail(query, this);
		else follow(query, !$(this).closest(".uae-work").length);
	})
		.on("click", ".uae-detail .uae-close", () => {
			detail = null;
			find(".uae-detail").empty().prop("hidden", true);
			returnTo?.focus();
		})
		.on("click", "[data-vat]", function () {
			const { from_date, to_date } = detail.previous ? data.previous : data;
			frappe.set_route("query-report", "UAE VAT Sales Register", {
				company: this.dataset.vat,
				from_date,
				to_date,
			});
		})
		.on("click", ".uae-size", () => {
			follow({ ...work, page: 1, page_size: work.page_size === 4 ? 8 : 4 });
		})
		.on("click", "[data-page]", function () {
			if ($(this).closest(".uae-work").length) {
				follow({ ...work, page: Number(this.dataset.page) });
			} else openDetail({ ...detail, page: Number(this.dataset.page) }, returnTo);
		})
		.on("click", ".uae-invoice", function () {
			const open = this.getAttribute("aria-expanded") === "true";
			const rows = $(this).closest(".uae-rows");
			rows.find(".uae-invoice").attr("aria-expanded", "false");
			rows.find(".uae-notice").prop("hidden", true);
			$(this).attr("aria-expanded", String(!open)).next().prop("hidden", open);
		})
		.on("click", ".uae-collapse", function () {
			$(this).closest(".uae-notice").prev().trigger("click").trigger("focus");
		})
		.on("click", "[data-doc]", function () {
			frappe.set_route("Form", this.dataset.doc, this.dataset.name);
		});
};

frappe.pages["uae-dashboard"].on_page_show = function (wrapper) {
	return wrapper.refresh_dashboard();
};
