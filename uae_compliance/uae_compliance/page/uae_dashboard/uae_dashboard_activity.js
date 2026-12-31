// Activity points follow the server's calendar boundaries. Missing points remain gaps.
frappe.pages["uae-dashboard"].activity = function (render, d, filters, node, openDetail) {
	const { esc, keys, hint, number, range, dot, drill, choose, delta, unavailable } = render;
	const groups = {
		auto: __("Auto"),
		day: __("Daily"),
		week: __("Weekly"),
		month: __("Monthly"),
		quarter: __("Quarterly"),
	};
	const modes = {
		off: __("Off"),
		directions: __("Outbound vs Inbound"),
		previous: __("Previous period"),
	};
	const label =
		filters.group_by === "auto"
			? groups.auto + " · " + groups[d.group_by]
			: groups[d.group_by];
	const help = __(
		"Counts company logs by creation date. The same document can appear for several companies. Weeks start on Monday. Comparison points align by position. Use the arrow keys to explore and Enter to open records. Shift+Enter opens the second series."
	);
	const head = `<div class="uae-spread"><h2>${keys.activity} ${hint(
		help
	)}</h2><div class="uae-tools">
		${choose(
			"group_by",
			groups,
			filters.group_by,
			__("Group by"),
			"group",
			__("Group by") + " · " + label
		)}
		${choose("compare", modes, filters.compare, __("Compare"), "compare", __("Compare"))}</div></div>`;
	if (!d.series?.length) {
		node.html(head + `<div class="uae-message">${esc(d.errors.logs) || unavailable}</div>`);
		return;
	}
	const previous = d.previous;
	const compare = filters.compare === "previous";
	const directions = filters.compare === "directions";
	const total = (point) => point.outbound + point.inbound;
	const values = (key, period, prior = 0) => ({
		key,
		previous: prior,
		title: key === "activity" ? range(period) : keys[key],
		buckets: period.series,
		color: prior || key === "inbound" ? "#35bda2" : "#176e5b",
		value: (point) => (key === "activity" ? total(point) : point[key]),
		count: key === "activity" ? total(period) : period[key],
	});
	const series = directions
		? [values("outbound", d), values("inbound", d)]
		: [values("activity", d)];
	if (compare && previous?.series) series.push(values("activity", previous, 1));
	const count = Math.max(...series.map((s) => s.buckets.length));
	const max = Math.max(
		1,
		...series.map((s) => s.buckets.reduce((m, p) => Math.max(m, s.value(p)), 0))
	);
	const x = (k) => ((k + 0.5) * 100) / count;
	const height = (v) => (164 * v) / max;
	const width = Math.min(12, 86 / count);
	function line(s, index) {
		const points = s.buckets.map((p, k) => [x(k) * 6.6, 230 - height(s.value(p))]);
		if (!points.length) return "";
		if (points.length === 1)
			return `<circle cx="${points[0][0]}" cy="${points[0][1]}" r="4" fill="${s.color}"/>`;
		let path = "M" + points[0].join(" ");
		for (let k = 1; k < points.length; k++) {
			const [a, b] = points[k - 1],
				[u, v] = points[k];
			const h = 0.42 * (u - a);
			path += count > 80 ? ` L${u} ${v}` : ` C${a + h} ${b} ${u - h} ${v} ${u} ${v}`;
		}
		const single = series.length === 1;
		const area =
			single && count > 70
				? `<path d="${path} L660 230 L0 230 Z" fill="url(#uae-tint)"/>`
				: "";
		return (
			area +
			`<path d="${path}" vector-effect="non-scaling-stroke" fill="none"
			stroke="${single ? "#20ad91" : s.color}" stroke-width="${single ? 1.8 : 2}" stroke-linecap="round"
			stroke-dasharray="${count > 70 || (!index && !single) ? "none" : "1 3.5"}"/>`
		);
	}
	const legend = series
		.map(
			(s) => `<button ${drill(s.key, { previous: s.previous })}>
		${dot(s.color)}${s.title} <b>${number(s.count)}</b></button>`
		)
		.join("");
	const bars =
		series.length === 1 && count <= 70
			? d.series
					.map(
						(p, k) =>
							`<span style="height:${height(total(p))}px;width:${width}%;left:${x(
								k
							)}%">
			<i style="height:${19 + ((k * 13) % 18)}px"></i></span>`
					)
					.join("")
			: "";
	const summary =
		filters.compare === "off"
			? `<button class="uae-number" ${drill("activity")}>${number(total(d))}</button>
			${previous?.outbound != null ? delta("activity", total(d), total(previous)) : ""}`
			: legend + (compare && series.length === 1 ? unavailable : "");
	node.html(
		head +
			`<div class="uae-legend">${summary}</div>
		<div class="uae-plot" role="slider" aria-label="${
			keys.activity
		}" aria-valuemin="1" aria-valuemax="${count}" tabindex="0" dir="ltr">
			<div class="uae-bars">${bars}</div>
			<div class="uae-marker"></div>
			<svg viewBox="0 0 660 230" width="100%" height="230" preserveAspectRatio="none" aria-hidden="true">
				<defs><linearGradient id="uae-tint" x2="0" y2="1"><stop stop-color="#20ad91" stop-opacity=".19"/>
				<stop offset="1" stop-color="#20ad91" stop-opacity=".01"/></linearGradient></defs>
				${series.map(line).join("")}</svg>
			<div class="uae-values"></div><div class="uae-axis"></div>
		</div>`
	);
	const plot = node.find(".uae-plot");
	const tip = plot.find(".uae-values");
	const steps = Math.min(count, Math.max(2, Math.floor(plot.width() / 76)));
	plot.find(".uae-axis").html(
		Array.from({ length: steps }, (_, j) => {
			const k = steps === 1 ? 0 : Math.round((j * (count - 1)) / (steps - 1));
			const day = series.find((s) => s.buckets[k]).buckets[k].from_date;
			const format = { day: "D MMM", week: "D MMM", month: "MMM YY", quarter: "[Q]Q YY" }[
				d.group_by
			];
			return `<span style="left:clamp(28px,${x(k)}%,calc(100% - 28px))">${esc(
				moment(day).format(format)
			)}</span>`;
		}).join("")
	);
	let index;
	function highlight(k) {
		k = Math.min(count - 1, Math.max(0, k));
		if (index === k) return;
		index = k;
		const hi = Math.max(...series.map((s) => (s.buckets[k] ? s.value(s.buckets[k]) : 0)));
		plot.find(".uae-marker").css({ left: x(k) + "%", height: height(hi), width: width + "%" });
		tip.html(
			series
				.map((s) => {
					const p = s.buckets[k];
					const label = (directions ? s.title + " · " : "") + (p ? range(p) : "—");
					if (!p) return `<span>${label}</span>`;
					return `<button tabindex="-1" ${drill(s.key, {
						previous: s.previous,
						bucket: k,
					})}>
				${label} <b>${number(s.value(p))}</b></button>`;
				})
				.join("")
		);
		const half = Math.ceil(tip.outerWidth() / 2);
		tip.css({
			bottom: height(hi) + 7,
			left: `clamp(${half}px,${x(k)}%,calc(100% - ${half}px))`,
		});
		plot.attr({ "aria-valuenow": k + 1, "aria-valuetext": tip.text() });
	}
	function openPoint(i = 0) {
		const s = series[i]?.buckets[index] ? series[i] : series.find((s) => s.buckets[index]);
		openDetail({ key: s.key, bucket: index, previous: s.previous }, plot[0]);
	}
	plot.on("pointermove pointerdown", function (e) {
		if (tip[0].contains(e.target)) return;
		const rect = this.getBoundingClientRect();
		highlight(Math.floor(((e.clientX - rect.left) * count) / rect.width));
	})
		.on("click", (e) => {
			if (!tip[0].contains(e.target)) openPoint();
		})
		.on("keydown", (e) => {
			const k = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: count - 1 }[
				e.key
			];
			if (k !== undefined) {
				e.preventDefault();
				highlight(k);
			}
			if (e.key === "Enter" || e.key === " ") {
				e.preventDefault();
				openPoint(e.shiftKey ? 1 : 0);
			}
		});
	highlight(Math.floor((count - 1) * 0.55));
};
