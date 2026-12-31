// Period measures, the company switcher and the two fixed calendar panels.
frappe.pages["uae-dashboard"].cards = function (render, d) {
	const {
		esc,
		number,
		percent,
		money,
		amounts,
		hint,
		icon,
		drill,
		delta,
		dot,
		range,
		keys,
		unavailable,
	} = render;
	const previous = d.previous;
	const green = "#237b66",
		mint = "#2ac6a3";
	const colors = ["#d95b57", "#ffac62", "#947ae1", mint, "#8fd6c3", "#8a9d9b"];
	const statusColor = (s, i) => (s === "Cleared" ? green : colors[i % colors.length]);
	const count = d.sales?.reduce((sum, s) => sum + s.count, 0);
	const total = d.outbound == null ? null : d.outbound + d.inbound;
	const period = `<small>${range(d)}</small>`;
	const value = (rows, field) =>
		rows?.map((row) => money(row[field], row.currency)).join("<br>") || unavailable;
	const cards = {
		sales: value(d.sales, "net"),
		before: value(d.sales, "before"),
		credits: value(d.sales, "credits"),
		vat: value(d.vat, "amount"),
		outbound: number(d.outbound),
		inbound: number(d.inbound),
	};
	function change(key, rows, old, field) {
		return (
			rows
				?.map((row) =>
					delta(
						key,
						row[field],
						old?.find((p) => p.currency === row.currency)?.[field],
						row.currency
					)
				)
				.join("") || ""
		);
	}
	function warning(key) {
		return `<div class="uae-message">${esc(d.errors[key]) || unavailable}</div>`;
	}
	function ribbon() {
		const strands = Array.from({ length: 85 }, (_, j) => {
			const t = j / 84;
			return `<path d="M ${-28 + 30 * t} ${197 + 86 * t} C ${300 - 160 * t} ${
				194 - 98 * t
			} ${325 + 95 * t} ${137 + 68 * t} ${421 - 52 * t} -34"/>`;
		}).join("");
		return `<svg class="uae-ribbon" viewBox="0 0 406 202" aria-hidden="true" preserveAspectRatio="none"><defs>
			<linearGradient id="uae-veil" x1="0" x2="1" y1=".7" y2=".23">
				<stop stop-color="#85fbb9" stop-opacity=".1"/><stop offset=".4" stop-color="#e6ffd7" stop-opacity=".42"/>
				<stop offset=".86" stop-color="#bffde3" stop-opacity=".66"/><stop offset="1" stop-color="#ffffb8" stop-opacity=".8"/>
			</linearGradient>
			<linearGradient id="uae-sea"><stop stop-color="#00715d"/><stop offset=".67" stop-color="#20d3aa"/>
				<stop offset="1" stop-color="#e5ffa6"/></linearGradient></defs>
			<path fill="url(#uae-sea)" opacity=".48" d="M50 210Q300 110 308 110T427 -10V210Z"/>
			<path d="M70 217C260 147 279 250 427 49V212Z" fill="#003331" opacity=".32"/>
			<g stroke="url(#uae-veil)" stroke-width=".84" fill="none">${strands}</g>
			<g transform="translate(40 40) rotate(-11 385 170)" stroke="#95ffbd" stroke-opacity=".14" stroke-width=".5" fill="none">${strands}</g>
		</svg>`;
	}
	function sales() {
		const help = __(
			"Submitted eligible sales by posting date, including VAT and signed credit notes, in each company’s base currency."
		);
		const book = [
			["before", "file"],
			["credits", "return"],
			["vat", "vat"],
		]
			.map(([key, path]) => {
				const disabled = key === "vat" ? !d.vat_companies?.length : !d.sales;
				return `<button class="uae-spread uae-book-line" ${drill(key)} ${
					disabled ? "disabled" : ""
				}>
				<span><i class="uae-box">${icon(path)}</i>${keys[key]}${
					key === "credits" && d.sales ? " · " + number(count) : ""
				}</span>
				<strong>${cards[key]}</strong></button>`;
			})
			.join("");
		return `<section class="uae-sales"><div class="uae-surface">${ribbon()}
			<h2>${keys.sales} ${hint(help)}</h2>
			<button class="uae-cash" ${drill("sales")} ${d.sales ? "" : "disabled"}>${cards.sales}</button>
			${change("sales", d.sales, previous?.sales, "net")}</div>
			<div class="uae-book">${book}<small>${
			esc(d.errors.vat) || __("VAT register scope may include other sales.")
		}</small></div></section>`;
	}
	function spark() {
		if (!d.credit_months?.length) return "";
		const max = Math.max(1, ...d.credit_months.map((m) => m.count));
		return `<div class="uae-spark">${d.credit_months
			.map((m, bucket) => {
				const label = range(m) + " · " + number(m.count);
				return `<button ${drill("credit_month", {
					bucket,
				})} title="${label}" aria-label="${label}">
				<i style="height:${(100 * m.count) / max}%"></i><small>${esc(
					moment(m.from_date).format("MMM")
				)}</small></button>`;
			})
			.join("")}</div>`;
	}
	function kpi(key, path) {
		const vat = key === "vat",
			credits = key === "credits";
		const disabled = vat ? !d.vat_companies?.length : credits ? !d.sales : d[key] == null;
		let sub;
		if (credits) sub = `<small>${cards.credits}</small>`;
		else if (vat) sub = change(key, d.vat, previous?.vat, "amount");
		else sub = delta(key, d[key], previous?.[key]);
		return `<section class="uae-kpi"><button ${drill(key)} ${disabled ? "disabled" : ""}>
			<span>${icon(path, 18)}${keys[key]}${icon("more", 17)}</span>
			<strong>${credits ? number(count) : cards[key]}</strong></button>
			${credits ? spark() : ""}${sub}</section>`;
	}
	function ring() {
		const { outbound, cleared } = d;
		const lines = Array.from({ length: 72 }, (_, j) => {
			const stroke =
				j < Math.round((72 * cleared) / outbound)
					? `hsl(${157 + (25 * j) / 72} 63% ${36 + (13 * j) / 72}%)`
					: "#e0e5e4";
			return `<path d="M90 7V31" transform="rotate(${
				j * 5
			} 90 90)" stroke="${stroke}" stroke-width="2"/>`;
		});
		const other = Object.entries(d.statuses?.outbound || {}).filter(([s]) => s !== "Cleared");
		const help = __(
			"Current status of outbound logs created in the selected period, including logs cleared later. This does not establish FTA approval."
		);
		return `<section class="uae-clear"><h2>${keys.cleared} ${hint(help)}</h2>
			${
				outbound == null
					? warning("logs")
					: `<div class="uae-ring">
				<svg viewBox="0 0 180 180" aria-hidden="true">${lines.join("")}</svg>
				<div><button ${drill("cleared")}>${percent(cleared, outbound)}</button>
					<small><button ${drill("cleared")}>${number(cleared)}</button> ${__("of")}
					<button ${drill("outbound")}>${number(outbound)}</button></small></div>
			</div>${other
				.map(
					([status, n], i) => `<button class="uae-spread uae-line" ${drill("outbound", {
						status,
					})}>
				<span>${dot(statusColor(status, i))} ${esc(__(status))}</span><b>${number(n)}</b></button>`
				)
				.join("")}`
			}</section>`;
	}
	function companies() {
		const names = [
			__("Company"),
			__("Net sales"),
			keys.outbound,
			keys.inbound,
			__("Open work"),
		];
		const rows = d.by_company
			.map((row, j) => {
				const { company, currency, net, outbound, inbound, action, review, share } = row;
				const pct = share == null || d.company ? "" : percent(share, 100);
				return `<button class="uae-firm" data-company="${d.company ? "" : esc(company)}">
				<span class="uae-entity"><i class="uae-face">${esc(company.slice(0, 2).toUpperCase())}</i>
				<span>${esc(company)}${pct ? `<small>${__("{0} of sales", [pct])}</small>` : ""}</span></span>
				<span>${money(net, currency)}${
					pct
						? `<span class="uae-track"><i style="width:${share}%;background:${
								j % 2 ? mint : green
						  }"></i></span>`
						: ""
				}</span>
				<span>${number(outbound)}</span><span>${number(inbound)}</span>
				<span class="uae-issues"><span>${__("{0} action", [number(action)])}</span>
					<span>${__("{0} review", [number(review)])}</span></span>${icon("next", 14)}</button>`;
			})
			.join("");
		return `<section class="uae-firms"><div class="uae-spread">
			<h2>${d.company ? __("Company summary") : __("By company")}</h2>${period}</div>
			<div class="uae-firm uae-labels">${names
				.map(
					(s, i) =>
						`<span>${s}${i === 4 ? `<small>${__("All dates")}</small>` : ""}</span>`
				)
				.join("")}</div>
			${rows || __("No companies to show.")}
			${
				d.company
					? `<button class="uae-link" data-company="">${icon("prev")}${__(
							"Show all companies"
					  )}</button>`
					: ""
			}</section>`;
	}
	function direction(key, color) {
		const n = d[key];
		const statuses = Object.entries(d.statuses[key]);
		const label = key === "outbound" ? "Cleared" : "Delivered";
		const done = d.statuses[key][label] || 0;
		return `<div><button ${drill(key)}>${dot(color)} ${keys[key]}
				<span class="uae-number">${number(n)}</span></button>
				<button class="uae-tag" ${drill(key, { status: label })}>${percent(done, n)} ${esc(
			__(label)
		)}</button>
				<div class="uae-track"><i style="width:${n ? (100 * done) / n : 0}%;background:${color}"></i></div>
				${
					key === "outbound" && d.sales
						? `<button class="uae-line uae-spread" ${drill("sales")}><span>${__(
								"Net sales"
						  )}</span>
				<b>${cards.sales}</b></button>`
						: ""
				}
				${statuses
					.map(
						([status, count]) => `<button class="uae-spread uae-line" ${drill(key, {
							status,
						})}>
					<span>${esc(__(status))}</span><b>${number(count)} <small>· ${percent(
							count,
							n
						)}</small></b></button>`
					)
					.join("")}</div>`;
	}
	function exceptions() {
		if (!d.exceptions) return warning("logs");
		const sum = d.exceptions.reduce((n, r) => n + r.count, 0);
		const bars = d.exceptions.map(
			(row, i) => `<i style="flex:${row.count};background:${colors[i]}"></i>`
		);
		const rows = d.exceptions.map(
			({ status, direction, count, ...rest }, i) => `
			<button class="uae-line uae-spread" ${drill("exceptions", { status })}>
				<span>${dot(colors[i])} ${esc(__(direction))} · ${esc(__(status))} (${number(count)})</span>
				<b>${amounts(rest)}</b></button>`
		);
		return `<div class="uae-exposure"><button ${drill(
			"exceptions"
		)} class="uae-number">${number(sum)}</button>
			<button ${drill("activity")}>${__("{0} of {1} logs", [
			percent(sum, total),
			number(total),
		])}</button></div>
			<div class="uae-share">${bars.join("")}</div>${rows.join("")}`;
	}
	function monthly() {
		if (!d.months?.length) return warning("logs");
		const latest = d.months.at(-1);
		const lines = ["cleared", "inbound"].map((key, i) => {
			const max = Math.max(1, ...d.months.map((m) => m[key]));
			const columns = d.months.map((m, bucket) => {
				const label = range(m) + " · " + number(m[key]);
				return `<button title="${label}" aria-label="${label}" ${drill("month_" + key, {
					bucket,
				})}>
					<i style="height:${(100 * m[key]) / max}%;background-color:${i ? mint : green}"></i>
					<small>${esc(moment(m.from_date).format("MMM"))}</small></button>`;
			});
			return `<div class="uae-spread uae-moment">
				<button ${drill("month_" + key, { bucket: d.months.length - 1 })}>
					<small>${dot(i ? mint : green)} ${keys["month_" + key]}</small><span class="uae-number">${number(
				latest[key]
			)}</span>
					<small>${i ? __("By log creation") : __("By clearance date")}</small></button>
				<div class="uae-columns">${columns.join("")}</div></div>`;
		});
		return `<div class="uae-spread"><h2>${__("This month")}</h2><small>${esc(
			moment(latest.from_date).format("MMM YYYY")
		)}</small></div>${lines.join("")}`;
	}
	function annual() {
		if (!d.year_statuses) return warning("logs");
		const entries = Object.entries(d.year_statuses);
		const sum = entries.reduce((n, [, v]) => n + v, 0);
		let start = 0;
		const gradient = entries.map(([s, n], i) => {
			const part = `${statusColor(s, i)} ${start}% ${(start += (100 * n) / sum)}%`;
			return part;
		});
		const rows = entries.map(
			([status, n], i) => `<button class="uae-spread uae-line" ${drill("year", { status })}>
			<span>${dot(statusColor(status, i))} ${esc(__(status))}</span><b>${number(n)}</b></button>`
		);
		return `<div class="uae-spread"><h2>${keys.year}</h2><small>${__("{0} logs", [
			d.year,
		])}</small></div>
			<div class="uae-annual-chart"><button class="uae-donut" ${drill("year", { status: "Cleared" })}
				style="background:${sum ? "conic-gradient(" + gradient.join(",") + ")" : "#e1e8e6"}">
				<span>${percent(d.year_statuses.Cleared || 0, sum)}<small>${__("Cleared")}</small></span></button>
				<div>${rows.join("")}</div></div>
			<button class="uae-spread uae-year-total" ${drill("year")}>${__("Total outbound")}<b>${number(
			sum
		)}</b></button>`;
	}

	const work = frappe.pages["uae-dashboard"].waiting(render, d);
	return `<div class="uae-duo"><section class="uae-volume"></section>${sales()}</div>
		<div class="uae-kpis">${kpi("outbound", "out")}${kpi("inbound", "down")}${kpi("vat", "vat")}${kpi(
		"credits",
		"return"
	)}</div>
		<section class="uae-detail" hidden></section>
		<div class="uae-invoice-grid">${ring()}<section class="uae-work"></section></div>
		<div class="uae-duo">
			${work}${companies()}<section class="uae-insights"></section>
			<section><div class="uae-spread"><h2>${__("Invoice breakdown")} ${hint(
		__(
			"Inbound receipt does not establish purchase posting. Net sales use the invoice posting date."
		)
	)}</h2>${period}</div>
				${
					d.statuses
						? `<div class="uae-directions">${direction("outbound", green)}${direction(
								"inbound",
								mint
						  )}</div>`
						: warning("logs")
				}</section>
			<section><div class="uae-spread"><h2>${keys.exceptions} ${hint(
		__(
			"Amounts are separate by currency and direction. Inbound figures are amounts due as received."
		)
	)}</h2>${period}</div>${exceptions()}</section>
		</div>
		<div class="uae-pair"><section>${monthly()}</section><section>${annual()}</section></div>`;
};
