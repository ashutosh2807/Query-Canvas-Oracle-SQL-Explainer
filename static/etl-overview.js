/* DATACanvas · Flow Manager overview
   KPI cards, charts and the jobs health table for the dashboard's Overview tab.
   Charts are inline SVG built from the JSON at api/overview/ so they follow
   the color theme and need no chart library. */
(() => {
    "use strict";
    const root = document.querySelector("[data-etl]");
    const panel = document.getElementById("etlOverview");
    if (!root || !panel) return;
    const base = root.dataset.base;
    const COLORS = { succeeded: "var(--etl-green)", failed: "var(--etl-red)", cancelled: "var(--etl-yellow)", unknown: "var(--etl-purple)", queued: "var(--etl-blue)", running: "var(--etl-yellow)" };
    const LABELS = { succeeded: "Succeeded", failed: "Failed", cancelled: "Cancelled", unknown: "Uncertain" };
    const state = { days: Number(panel.dataset.days) || 30, data: null, busy: false };
    const number = new Intl.NumberFormat("en-GB");
    const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });
    const clockFormat = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });

    const el = (tag, props = {}, ...children) => {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(props)) {
            if (key in node && !key.startsWith("aria")) node[key] = value;
            else node.setAttribute(key, value);
        }
        node.append(...children.filter((child) => child !== null && child !== undefined));
        return node;
    };
    const svg = (tag, attrs = {}, text) => {
        const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
        for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
        if (text !== undefined) node.textContent = text;
        return node;
    };
    // Theme colors are CSS variables, so they go in the style, not the attribute.
    const paint = (node, property, color) => { node.style[property] = color; return node; };
    const statusTag = (status, label) => el("span", { className: "etl-status", "data-status": status }, label || status.replace(/^./, (c) => c.toUpperCase()));
    const duration = (ms) => ms == null ? "—" : ms < 1000 ? `${ms} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60000)}m ${Math.floor((ms % 60000) / 1000)}s`;
    const when = (value) => value ? clockFormat.format(new Date(value)) : "—";

    async function load() {
        state.busy = true;
        try {
            const response = await fetch(`${base}api/overview/?days=${state.days}`);
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || "The overview could not be loaded.");
            state.data = data;
            render();
        } catch (error) {
            panel.replaceChildren(el("p", { className: "etl-feedback", "data-error": "true" }, error.message));
        } finally { state.busy = false; }
    }

    function card(label, value, note, tone) {
        return el("div", { className: `etl-kpi${tone ? ` etl-kpi-${tone}` : ""}` }, el("span", { className: "etl-kpi-value" }, value), el("span", { className: "etl-kpi-label" }, label), note ? el("small", {}, note) : null);
    }

    function chartCard(title, body, subtitle) {
        return el("section", { className: "etl-panel etl-chart-card" },
            el("div", { className: "etl-panel-head" }, el("h2", {}, title), subtitle ? el("span", {}, subtitle) : null), body);
    }

    // ---- charts -------------------------------------------------------------------
    function stackedBars(days) {
        const width = 720, height = 220, left = 36, bottom = 28, top = 10;
        const inner = width - left - 8, innerHeight = height - top - bottom;
        const max = Math.max(1, ...days.map((d) => d.succeeded + d.failed + d.cancelled + d.unknown));
        const step = inner / days.length;
        const chart = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "etl-chart", role: "img", "aria-label": "Runs per day" });
        const ticks = 4;
        for (let i = 0; i <= ticks; i++) {
            const value = Math.round((max / ticks) * i), y = top + innerHeight - (innerHeight / ticks) * i;
            chart.append(svg("line", { x1: left, x2: width - 8, y1: y, y2: y, class: "etl-chart-grid" }),
                svg("text", { x: left - 6, y: y + 4, class: "etl-chart-axis", "text-anchor": "end" }, number.format(value)));
        }
        const every = Math.max(1, Math.ceil(days.length / 10));
        days.forEach((day, index) => {
            const x = left + index * step + step * 0.18, barWidth = step * 0.64;
            let y = top + innerHeight;
            const total = day.succeeded + day.failed + day.cancelled + day.unknown;
            for (const status of ["succeeded", "unknown", "cancelled", "failed"]) {
                if (!day[status]) continue;
                const h = (day[status] / max) * innerHeight;
                y -= h;
                const rect = paint(svg("rect", { x, y, width: barWidth, height: h, class: "etl-chart-bar", rx: 1 }), "fill", COLORS[status]);
                rect.appendChild(svg("title", {}, `${day.date} · ${LABELS[status]} ${day[status]}`));
                chart.append(rect);
            }
            if (index % every === 0 || index === days.length - 1) {
                const label = dayFormat.format(new Date(day.date + "T00:00:00"));
                chart.append(svg("text", { x: x + barWidth / 2, y: height - 8, class: "etl-chart-axis", "text-anchor": "middle" }, label));
            }
            if (total) chart.append(svg("text", { x: x + barWidth / 2, y: y - 3, class: "etl-chart-total", "text-anchor": "middle" }, total));
        });
        const legend = el("div", { className: "etl-legend" }, ...["succeeded", "failed", "cancelled", "unknown"].map((status) =>
            el("span", { className: "etl-legend-item" }, el("i", { "data-status": status }), LABELS[status])));
        return el("div", {}, chart, legend);
    }

    function donut(kpis) {
        const total = kpis.succeeded + kpis.failed + kpis.cancelled + kpis.unknown;
        const size = 160, radius = 62, stroke = 18, center = size / 2;
        const chart = svg("svg", { viewBox: `0 0 ${size} ${size}`, class: "etl-chart etl-donut", role: "img", "aria-label": "Outcome mix" });
        chart.append(svg("circle", { cx: center, cy: center, r: radius, fill: "none", stroke: "var(--line)", "stroke-width": stroke }));
        if (!total) {
            chart.append(svg("text", { x: center, y: center + 5, class: "etl-chart-axis", "text-anchor": "middle" }, "No runs yet"));
        } else {
            let angle = -Math.PI / 2;
            for (const status of ["succeeded", "failed", "cancelled", "unknown"]) {
                const share = (kpis[status] / total) * Math.PI * 2;
                if (!share) continue;
                const x1 = center + radius * Math.cos(angle), y1 = center + radius * Math.sin(angle);
                angle += share;
                const x2 = center + radius * Math.cos(angle), y2 = center + radius * Math.sin(angle);
                const path = paint(svg("path", { d: `M ${x1} ${y1} A ${radius} ${radius} 0 ${share > Math.PI ? 1 : 0} 1 ${x2} ${y2}`, fill: "none",
                    "stroke-width": stroke, "stroke-linecap": "butt" }), "stroke", COLORS[status]);
                path.appendChild(svg("title", {}, `${LABELS[status]}: ${kpis[status]}`));
                chart.append(path);
            }
            chart.append(svg("text", { x: center, y: center - 2, class: "etl-donut-value", "text-anchor": "middle" }, number.format(total)),
                svg("text", { x: center, y: center + 16, class: "etl-chart-axis", "text-anchor": "middle" }, "runs"));
        }
        return el("div", { className: "etl-donut-wrap" }, chart, el("ul", { className: "etl-donut-legend" },
            ...["succeeded", "failed", "cancelled", "unknown"].map((status) => el("li", {}, el("i", { "data-status": status }), `${LABELS[status]} `, el("b", {}, number.format(kpis[status]))))));
    }

    function runtimeLines(runtime) {
        const width = 720, height = 200, left = 48, bottom = 26, top = 10;
        const inner = width - left - 8, innerHeight = height - top - bottom;
        const days = state.data.per_day.map((d) => d.date);
        let max = 1;
        for (const series of Object.values(runtime.points)) for (const value of Object.values(series)) max = Math.max(max, value);
        const chart = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "etl-chart", role: "img", "aria-label": "Runtime trend" });
        for (let i = 0; i <= 4; i++) {
            const value = (max / 4) * i, y = top + innerHeight - (innerHeight / 4) * i;
            chart.append(svg("line", { x1: left, x2: width - 8, y1: y, y2: y, class: "etl-chart-grid" }),
                svg("text", { x: left - 6, y: y + 4, class: "etl-chart-axis", "text-anchor": "end" }, duration(Math.round(value))));
        }
        const palette = ["--etl-blue", "--etl-teal", "--etl-purple", "--etl-yellow", "--etl-green"];
        runtime.flows.forEach((flow, index) => {
            const points = days.map((date, i) => runtime.points[flow.flow_id]?.[date]).map((value, i) => value ? [left + (i / (days.length - 1)) * inner, top + innerHeight - (value / max) * innerHeight] : null);
            let path = "", open = false;
            for (const point of points) {
                if (!point) { open = false; continue; }
                path += `${open ? "L" : "M"} ${point[0]} ${point[1]} `;
                open = true;
            }
            const color = `var(${palette[index % palette.length]})`;
            chart.append(paint(svg("path", { d: path, fill: "none", "stroke-width": 2, "stroke-linejoin": "round" }), "stroke", color));
        });
        for (let i = 0; i < days.length; i += Math.max(1, Math.ceil(days.length / 8))) {
            chart.append(svg("text", { x: left + (i / (days.length - 1)) * inner, y: height - 6, class: "etl-chart-axis", "text-anchor": "middle" }, dayFormat.format(new Date(days[i] + "T00:00:00"))));
        }
        return el("div", {}, chart, el("div", { className: "etl-legend" }, runtime.flows.map((flow, index) =>
            el("span", { className: "etl-legend-item" }, el("i", { style: `--dot: var(${palette[index % palette.length]})` }), flow.name))));
    }

    function hotspotBars(hotspots) {
        if (!hotspots.length) return el("p", { className: "etl-empty" }, "No step failed in this period.");
        const max = Math.max(...hotspots.map((h) => h.failures));
        return el("ol", { className: "etl-hotspots" }, ...hotspots.map((spot) => el("li", { title: spot.error },
            el("div", { className: "etl-hotspot-top" }, el("a", { href: `${base}designer/${spot.flow_id}/` }, spot.flow), el("span", {}, `Step ${spot.title}`)),
            el("div", { className: "etl-hotspot-bar" }, el("i", { style: `width: ${(spot.failures / max) * 100}%` })),
            el("small", {}, `${spot.failures} failure${spot.failures === 1 ? "" : "s"} · ${spot.error || "see the run"}`))));
    }

    function upcomingList(rows) {
        if (!rows.length) return el("p", { className: "etl-empty" }, "Nothing is scheduled. Enable a schedule on a job or a group.");
        const list = el("ol", { className: "etl-upcoming" });
        rows.forEach((row) => {
            const date = new Date(row.local_date + "T00:00:00");
            const note = row.holiday ? `Holiday: ${row.holiday}` : row.reason || (row.kind === "working_saturday" ? "Working Saturday" : "");
            list.append(el("li", { "data-kind": row.kind }, el("span", { className: "etl-upcoming-date" }, dayFormat.format(date), el("small", {}, row.weekday)),
                el("span", { className: "etl-upcoming-time" }, row.local_time), el("span", { className: "etl-upcoming-title" }, row.title),
                note ? el("span", { className: "etl-upcoming-note" }, note) : null));
        });
        return list;
    }

    function jobsTable(jobs) {
        const table = el("table", { className: "etl-table etl-jobs-table" });
        table.append(el("thead", {}, el("tr", {}, ...["Job", "Group", "Schedule", "Next run", "Last run", "Needs attention"].map((h) => el("th", { scope: "col" }, h)))));
        const body = el("tbody", {});
        for (const job of jobs) {
            const last = job.last;
            body.append(el("tr", { "data-state": job.needs_manual ? "attention" : last?.status || "" },
                el("td", {}, el("a", { href: `${base}designer/${job.id}/` }, job.name), el("small", {}, `v${job.revision} · order ${job.priority}`)),
                el("td", {}, job.groups.join(", ") || el("small", {}, "—")),
                el("td", {}, job.enabled ? el("span", {}, job.schedule, el("small", {}, job.next_run ? `Next ${when(job.next_run)}` : "")) : el("small", {}, "Not scheduled")),
                el("td", {}, job.next_run ? when(job.next_run) : "—"),
                last ? el("td", {}, statusTag(last.status), el("small", { className: "etl-timeline-result" },
                    `${when(last.finished_at)} · ${duration(last.runtime_ms)}${last.attempt > 1 ? ` · try ${last.attempt}` : ""}${last.failed_step ? ` · failed at ${last.failed_step}` : ""}`))
                    : el("td", {}, el("small", {}, "Never run")),
                el("td", {}, job.needs_manual ? el("span", { className: "etl-badge" }, "Manual run needed") : job.retry_pending ? el("span", { className: "etl-badge etl-badge-soft" }, "Retry queued") : el("span", { className: "etl-badge etl-badge-ok" }, "OK"),
                    job.warning ? el("small", { className: "etl-job-warning" }, job.warning) : null,
                    job.needs_manual && canManage() ? el("button", { type: "button", className: "button button-small button-outline", "data-run-now": job.id }, "Run now") : null,
                    last ? el("a", { href: last.url }, "Open run") : null)));
        }
        table.append(body);
        return el("div", { className: "etl-table-scroll" }, table);
    }

    const canManage = () => panel.dataset.canManage === "true";

    function render() {
        const data = state.data, kpis = data.kpis;
        const ranges = [7, 14, 30, 90];
        const nav = el("div", { className: "etl-subtabs", role: "group", "aria-label": "Range" }, ...ranges.map((days) =>
            el("button", { type: "button", className: "etl-text-btn", "aria-pressed": String(days === state.days), disabled: state.busy }, `${days} days`)));
        nav.addEventListener("click", (event) => {
            const button = event.target.closest("button");
            if (!button || state.busy) return;
            state.days = Number(button.textContent.split(" ")[0]);
            load();
        });
        const kpiRow = el("div", { className: "etl-kpis" },
            card("Jobs", number.format(kpis.jobs), `${kpis.scheduled} scheduled`),
            card("Job groups", number.format(kpis.groups), kpis.groups_running ? `${kpis.groups_running} running` : ""),
            card("Running now", `${kpis.running}`, `${kpis.queued} queued`, kpis.running ? "live" : ""),
            card("Success rate", kpis.success_rate == null ? "—" : `${kpis.success_rate}%`, `${number.format(kpis.succeeded)} of ${number.format(kpis.finished)} runs`, kpis.success_rate != null && kpis.success_rate < 90 ? "warn" : "ok"),
            card("Average runtime", duration(kpis.avg_runtime_ms), "successful runs"),
            card("Needs a manual run", number.format(kpis.needs_manual), "failed with no retry left", kpis.needs_manual ? "alert" : ""),
        );
        const charts = el("div", { className: "etl-charts" },
            chartCard("Runs per day", stackedBars(data.per_day), `${dayFormat.format(new Date(data.start + "T00:00:00"))} – ${dayFormat.format(new Date(data.end + "T00:00:00"))}`),
            chartCard("Outcome mix", donut(kpis)),
            chartCard("Runtime of the busiest jobs", data.runtime.flows.length ? runtimeLines(data.runtime) : el("p", { className: "etl-empty" }, "No successful runs with a runtime yet.")),
            chartCard("Where runs fail", hotspotBars(data.hotspots), "steps with the most failures"),
        );
        const upcoming = chartCard("Scheduled runs", upcomingList(data.upcoming), "next 14 days");
        const jobs = el("section", { className: "etl-panel" }, el("div", { className: "etl-panel-head" }, el("h2", {}, "Jobs"), el("span", {}, "last run, next run and retries")));
        jobs.append(jobsTable(data.jobs));
        jobs.addEventListener("click", async (event) => {
            const button = event.target.closest("[data-run-now]");
            if (!button) return;
            button.disabled = true;
            try {
                const response = await fetch(`${base}api/flows/${button.dataset.runNow}/schedule/run/`, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf || "" }, body: "{}" });
                const result = await response.json();
                if (!response.ok) throw new Error(result.error || "The job could not be started.");
                location.assign(result.url);
            } catch (error) { button.textContent = error.message; button.disabled = false; }
        });
        panel.replaceChildren(el("div", { className: "etl-overview-head" }, el("p", {}, `Generated ${when(data.generated_at)}. Graphs and retries refresh with the worker.`), nav),
            kpiRow, charts, el("div", { className: "etl-lower" }, upcoming, jobs));
    }

    load();
    window.setInterval(() => { if (!document.hidden && !state.busy) load(); }, 15000);
})();
