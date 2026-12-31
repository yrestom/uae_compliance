// Open work is company-wide, independent of the activity period.
frappe.pages["uae-dashboard"].waiting = function (render, d) {
	const { esc, number, amounts, icon, hint, drill, unavailable } = render;
	const { waiting, work } = d;
	const title = `<div class="uae-spread"><h2>${__("Awaiting confirmation")}</h2>
		<small>${icon("clock")} ${__("All dates")}</small></div>`;
	const late = `<h2>${__("Waiting over 24h")} ${hint(
		__(
			"Only outbound logs with saved evidence of a pending confirmation. Each log belongs to one group. Rejected timeouts stay in Needs action."
		)
	)}</h2>`;
	if (!waiting) {
		const message = `<div class="uae-message">${esc(d.errors.waiting) || unavailable}</div>`;
		return `<section>${title}${message}</section><section>${late}${message}</section>`;
	}
	const thresholds = [0, 1, 6, 12, 24];
	const values = thresholds.map((h) => (h ? waiting.ages[h] : work.waiting));
	const bars = thresholds.map((h, j) => {
		const n = values[j];
		const height = work.waiting ? (100 * n) / work.waiting : 0;
		const drop = n ? 100 * (1 - (values[j + 1] || 0) / n) : 0;
		return `<button ${drill(
			h ? "over_" + h : "waiting"
		)} style="--h:${height}%;--drop:${drop}%">
			<span>${h ? __("Over {0}h", [h]) : __("Awaiting")}</span><strong>${number(
			n
		)}</strong><i></i></button>`;
	});
	const colors = ["#237b66", "#2cd6ad", "#88ecd6", "#dce2e1"];
	const parties = ["Buyer Provider", "FTA", "Both", "Other"];
	const share = parties.map(
		(p, j) => `<i style="flex:${waiting.parties[p]};background:${colors[j]}"></i>`
	);
	const groups = parties.map(
		(party, j) => `<button ${drill("over_24", { party })}>
			<span><i style="background:${colors[j]}"></i>${esc(__(party))}</span>
			<b>${number(waiting.parties[party])}</b><small>${amounts(
			waiting.party_amounts[party]
		)}</small></button>`
	);
	const oldest = waiting.oldest_hours;
	return `<section class="uae-aging">${title}
		<p>${__("Since last recorded attempt")} · ${__("Each group includes longer waits.")}
			${waiting.unknown ? __("Unknown age · {0}", [number(waiting.unknown)]) : ""}</p>
		<div class="uae-age-chart">${bars.join("")}</div>
		<button class="uae-age-foot uae-spread" ${drill("over_24")}>
			<span>${__("Review waiting over 24h")} · <b>${number(work.over_24)}</b></span>${icon(
		"right",
		17
	)}</button>
		</section>
		<section class="uae-waiting">${late}
		<button class="uae-exposure" ${drill("over_24")}><strong class="uae-number">${number(
		work.over_24
	)}</strong>
			<small>${__("of {0} awaiting replies", [number(work.waiting)])}</small></button>
		<div class="uae-share">${share.join("")}</div><div class="uae-waits">${groups.join("")}</div>
		<button class="uae-spread uae-wait-foot" ${drill("waiting")}>${__("All dates")}
			<span>${oldest == null ? "" : __("Oldest wait · {0}h", [format_number(oldest, null, 1)])} ${icon(
		"right",
		13
	)}</span></button>
		</section>`;
};

frappe.pages["uae-dashboard"].insights = function (render, d, node) {
	const { number, icon, drill } = render;
	const insights = [
		[
			"over_24",
			__("Waiting over 24h"),
			__("Review the oldest confirmations and their last recorded attempts."),
			__("Review waiting invoices"),
		],
		[
			"unmatched",
			__("Unmatched invoices"),
			__("Check incoming invoices against purchases before linking them."),
			__("Review unmatched invoices"),
		],
		[
			"timeout",
			__("C3 timeouts"),
			__("Open the log and use Check Status if available. Do not resend."),
			__("Inspect timeouts"),
		],
		[
			"review",
			__("Inbound invoices needing review"),
			__("Check supplier and item matches before preparing purchase invoices."),
			__("Review inbound invoices"),
		],
	].filter(([key]) => d.work[key] > 0);
	const heading = `<h2>${icon("star", 18)} ${__("Smart insights")}</h2>`;
	if (!insights.length) {
		const missing = ["over_24", "unmatched", "timeout", "review"].some(
			(key) => d.work[key] == null
		);
		node.html(
			heading +
				`<p>${
					missing
						? __("Some queues are unavailable.")
						: __("No alerts in the current queues.")
				}</p>`
		);
		return;
	}
	let index = 0;
	const arrows =
		insights.length === 1
			? ""
			: `<div><button data-step="-1" aria-label="${__("Previous insight")}">${icon(
					"prev"
			  )}</button>
		<button data-step="1" aria-label="${__("Next insight")}">${icon("next")}</button></div>`;
	function draw() {
		const [key, name, body, label] = insights[index];
		const stops = insights.map(
			([, title], i) =>
				`<button data-insight="${i}" aria-label="${title}" aria-pressed="${
					index === i
				}"></button>`
		);
		node.html(`<div class="uae-spread">${heading}${arrows}</div>
			<div aria-live="polite"><small>${__("All dates")}</small>
				<h3>${number(d.work[key])} · ${name}</h3><p>${body}</p></div>
			<div class="uae-spread"><button class="uae-link" ${drill(key)}>${label} ${icon("right")}</button>
				<div class="uae-stops">${stops.join("")}</div></div>`);
	}
	draw();
	node.on("click", "[data-step],[data-insight]", function () {
		const { step, insight } = this.dataset;
		index = step
			? (index + Number(step) + insights.length) % insights.length
			: Number(insight);
		draw();
		node.find(step ? `[data-step="${step}"]` : "[aria-pressed=true]").trigger("focus");
	});
};

frappe.pages["uae-dashboard"].workTab = function (key) {
	if (key === "timeout") return "action";
	if (["waiting", "over_1", "over_6", "over_12"].includes(key)) return "progress";
	return key;
};

frappe.pages["uae-dashboard"].rowsHeader = function (render, d, query, isWork) {
	const { keys, tabs, esc, number, range, drill, icon } = render;
	const { key, page_size, status, bucket, previous, party, reason } = query;
	if (!isWork) {
		let period = previous ? d.previous : d;
		let date = key === "year" ? String(d.year) : range(period);
		if (bucket != null) {
			const buckets =
				key === "credit_month"
					? d.credit_months
					: key.startsWith("month_")
					? d.months
					: period.series;
			date = range(buckets[bucket]);
		}
		return `<div class="uae-spread"><h2>${keys[key]}${
			status ? " · " + esc(__(status)) : ""
		} <small>· ${date}</small></h2>
			<button class="uae-close" aria-label="${__(
				"Close"
			)}">×</button></div><div class="uae-rows"></div>`;
	}
	const current = frappe.pages["uae-dashboard"].workTab(key);
	const buttons = Object.entries(tabs).map(
		([tab, title]) => `
		<button ${drill(tab)} aria-pressed="${current === tab}">${title} <b>${number(
			d.work[tab]
		)}</b></button>`
	);
	const label = {
		waiting: __("Awaiting confirmation"),
		over_1: __("Over 1h"),
		over_6: __("Over 6h"),
		over_12: __("Over 12h"),
		timeout: __("C3 timeouts"),
	}[key];
	const filters = [label, party && __(party), reason].filter(Boolean).map(esc).join(" · ");
	return `<div class="uae-spread"><h2>${__("Invoice follow-up")} <small>· ${__(
		"All dates"
	)}</small></h2>
		<button class="uae-size" aria-label="${
			page_size === 4 ? __("Expand table") : __("Collapse table")
		}">${icon("expand", 17)}</button></div>
		<div class="uae-queues">${buttons.join("")}</div>
		${
			filters
				? `<button class="uae-link" ${drill(current)}>${filters} · ${__(
						"Clear filter"
				  )} ×</button>`
				: ""
		}
		<div class="uae-rows"></div>`;
};

frappe.pages["uae-dashboard"].rows = function (render, query, result, isWork) {
	const { esc, money, amounts, icon, number, dot, drill } = render;
	const { page, page_size, total, rows, reasons } = result;
	const start = (page - 1) * page_size;
	const labels = [__("Invoice reference"), __("Company"), __("Amount"), __("Status")];
	const headings = labels.map((label) => `<span>${label}</span>`);
	function link(doctype, name) {
		if (!doctype || !name) return "";
		return `<button class="uae-link" data-doc="${esc(doctype)}" data-name="${esc(name)}">
			${esc(__(doctype))} · ${esc(name)} ${icon("out", 13)}</button>`;
	}
	function step(row) {
		if (row.timeout)
			return __("Open the log and use Check Status if available. Do not resend.");
		if (row.party)
			return __("Review the latest confirmation in the log. Use Check Status if available.");
		if (query.key === "review")
			return __("Review supplier and item matches on the inbound invoice.");
		if (query.key === "unmatched")
			return __("Review this log against incoming purchase documents.");
		if (row.doctype === "UAE E-Invoice Log")
			return __("Open the log to review details and available actions.");
		return "";
	}
	function invoice(row) {
		const similar = reasons.find((r) => r.reason === row.reason)?.count;
		const refine = isWork && !query.reason && row.reason && similar > 1;
		const filters = { ...query, page: 1, reason: row.reason };
		const info = [
			row.direction,
			row.provider,
			row.environment,
			row.date && frappe.datetime.str_to_user(row.date),
		].filter(Boolean);
		const detail = [row.processing_details, row.detail].filter(Boolean).map(esc).join(" · ");
		const age =
			row.hours == null
				? __("Unknown age")
				: __("{0}h", [format_number(row.hours, null, 1)]);
		const color = ["Rejected", "Invalid", "Failed"].includes(row.status)
			? "#e3815c"
			: "#2dac8d";
		return `<button class="uae-invoice" aria-expanded="false">
			<span><span class="uae-reference">${esc(row.reference || row.name)}</span>
				${row.is_return ? `<small>${__("Credit note")}</small>` : ""}</span>
			<span class="uae-entity"><i class="uae-face">${esc(
				row.company.slice(0, 2).toUpperCase()
			)}</i>${esc(row.company)}</span>
			<b>${money(row.amount, row.currency)}</b>
			<span><span class="uae-stamp">${dot(color)}${esc(__(row.status))}</span>
				${row.environment ? `<small>${esc(row.environment)}</small>` : ""}</span>${icon(
			"next",
			14
		)}</button>
			<div class="uae-notice" hidden><div class="uae-spread"><strong>${info
				.map(esc)
				.join(" · ")}</strong>
				<button class="uae-collapse">${__("Close")} ×</button></div>
				${detail ? `<p>${detail}</p>` : ""}
				${
					row.party
						? `<p>${esc(__(row.party))} · ${__("Since last recorded attempt")} · ${age}
					${row.last_attempt_on ? " · " + esc(frappe.datetime.str_to_user(row.last_attempt_on)) : ""}</p>`
						: ""
				}
				<p>${step(row)}</p>
				${link(row.doctype, row.name)}${link(row.reference_doctype, row.reference_name)}
				${link("UAE E-Invoice Log", row.einvoice_log)}
				${
					refine
						? `<button class="uae-refine" ${drill(query.key, filters)}>${__(
								"{0} similar",
								[number(similar)]
						  )}</button>`
						: ""
				}
			</div>`;
	}
	const summary = total
		? __("{0}–{1} of {2}", [number(start + 1), number(start + rows.length), number(total)])
		: __("No matching records.");
	return `<div class="uae-invoice uae-labels">${headings.join("")}</div>${rows
		.map(invoice)
		.join("")}
		<div class="uae-spread uae-pager"><small>${summary}</small>
		<b>${amounts(result)}</b>
		<div><button data-page="${page - 1}" aria-label="${__("Previous cases")}" ${
		page <= 1 ? "disabled" : ""
	}>${icon("prev")}</button>
			<button data-page="${page + 1}" aria-label="${__("Next cases")}" ${
		start + page_size >= total ? "disabled" : ""
	}>${icon("next")}</button></div></div>`;
};
