(() => {
    "use strict";

    const changesPerPage = 40;
    const statuses = { added: "Added", removed: "Removed", changed: "Modified" };
    const colors = { added: "#269965", removed: "#d15758", changed: "#bf8128" };
    const kinds = { node: "Node", group: "Layout", edge: "Connector" };

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function button(text, action, className = "button button-outline button-small") {
        const control = element("button", className, text);
        control.type = "button";
        control.addEventListener("click", action);
        return control;
    }

    function scene(board) {
        const columns = Math.max(1, Math.ceil(Math.sqrt(board.nodes.length)));
        const byId = new Map(board.nodes.map((node, index) => {
            const w = Math.min(1e6, Math.max(32, Number(node.width) || (node.isGroup ? 230 : 160)));
            const h = Math.min(1e6, Math.max(24, Number(node.height) || (node.isGroup ? 126 : 68)));
            const x = Number.isFinite(node.x) ? Math.max(-1e8, Math.min(1e8, node.x)) : index % columns * 205;
            const y = Number.isFinite(node.y) ? Math.max(-1e8, Math.min(1e8, node.y)) : Math.floor(index / columns) * 105;
            return [node.id, { ...node, x, y, w, h }];
        }));
        const edges = new Map(board.edges.map((edge) => [edge.id, edge]));
        const nodes = [...byId.values()];
        const ordered = nodes.filter((node) => node.isGroup).concat(nodes.filter((node) => !node.isGroup));
        return { byId, edges, nodes: ordered };
    }

    function fit(scenes, change) {
        let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
        for (const graph of scenes) {
            const edge = change?.kind === "edge" ? graph.edges.get(change.id) : null;
            const ids = change?.kind === "edge" ? [edge?.from, edge?.to] : [change?.id];
            const nodes = change ? ids.map((id) => graph.byId.get(id)).filter(Boolean) : graph.nodes;
            for (const node of nodes) {
                left = Math.min(left, node.x);
                top = Math.min(top, node.y);
                right = Math.max(right, node.x + node.w);
                bottom = Math.max(bottom, node.y + node.h);
            }
        }
        if (!Number.isFinite(left)) return { left: 0, top: 0, width: 400, height: 190 };
        const margin = change ? 84 : 28;
        return { left: left - margin, top: top - margin, width: right - left + 2 * margin, height: bottom - top + 2 * margin };
    }

    function draw(canvas, graph, bounds, nodeStates, edgeStates, selected) {
        const ctx = canvas.getContext("2d");
        const computed = getComputedStyle(canvas);
        const palette = {
            ink: computed.getPropertyValue("--ink").trim() || "#243247",
            node: computed.getPropertyValue("--surface-soft").trim() || "#eef3fa",
            line: computed.getPropertyValue("--muted").trim() || "#64748b",
        };
        const scale = Math.min(canvas.width / bounds.width, canvas.height / bounds.height, 2.8);
        const marginX = (canvas.width - bounds.width * scale) / 2;
        const marginY = (canvas.height - bounds.height * scale) / 2;
        ctx.setTransform(scale, 0, 0, scale, marginX - bounds.left * scale, marginY - bounds.top * scale);

        function drawNode(node) {
            const status = nodeStates.get(node.id);
            const accent = colors[status];
            const { x, y, w, h } = node;
            const active = node.id === selected?.id && selected.kind !== "edge";
            if (x + w < bounds.left || x > bounds.left + bounds.width ||
                y + h < bounds.top || y > bounds.top + bounds.height) return;
            ctx.beginPath();
            if (/^(decision|relationship|identifying-relationship)$/.test(node.shape)) {
                ctx.moveTo(x + w / 2, y);
                ctx.lineTo(x + w, y + h / 2);
                ctx.lineTo(x + w / 2, y + h);
                ctx.lineTo(x, y + h / 2);
                ctx.closePath();
            } else if (/^ellipse$|attribute$/.test(node.shape)) {
                ctx.ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
            } else {
                ctx.roundRect(x, y, w, h, 7);
            }
            ctx.fillStyle = accent ? accent + "20" : palette.node;
            if (node.isGroup) ctx.fillStyle = accent ? accent + "15" : palette.line + "12";
            ctx.fill();
            ctx.strokeStyle = accent || palette.line;
            ctx.lineWidth = Math.max(active ? 4 : 1.2, (accent ? 2 : 0.85) / scale);
            ctx.setLineDash(node.isGroup ? [6, 4] : []);
            ctx.stroke();
            ctx.setLineDash([]);
            if (scale * w < 56) return;
            ctx.fillStyle = palette.ink;
            ctx.font = "600 14px system-ui, sans-serif";
            ctx.textAlign = node.isGroup ? "left" : "center";
            ctx.textBaseline = node.isGroup ? "top" : "middle";
            ctx.fillText(node.label.slice(0, 80), node.isGroup ? x + 10 : x + w / 2,
                node.isGroup ? y + 9 : y + h / 2, w - 20);
        }

        function drawEdge(edge) {
            const from = graph.byId.get(edge.from);
            const to = graph.byId.get(edge.to);
            if (!from || !to) return;
            const accent = colors[edgeStates.get(edge.id)];
            const active = edge.id === selected?.id && selected.kind === "edge";
            const x1 = from.x + from.w / 2;
            const y1 = from.y + from.h / 2;
            const x2 = to.x + to.w / 2;
            const y2 = to.y + to.h / 2;
            if (Math.max(x1, x2) < bounds.left || Math.min(x1, x2) > bounds.left + bounds.width ||
                Math.max(y1, y2) < bounds.top || Math.min(y1, y2) > bounds.top + bounds.height) return;
            if (x1 === x2 && y1 === y2 && from.id !== to.id) return;
            ctx.beginPath();
            if (from.id === to.id) {
                ctx.arc(from.x + from.w / 2, from.y, 14, Math.PI, Math.PI * 2);
            } else {
                const tx = x2 - x1;
                const ty = y2 - y1;
                const first = Math.min(0.5, 0.5 / Math.max(Math.abs(tx / from.w), Math.abs(ty / from.h)));
                const last = Math.min(0.5, 0.5 / Math.max(Math.abs(tx / to.w), Math.abs(ty / to.h)));
                ctx.moveTo(x1 + tx * first, y1 + ty * first);
                ctx.lineTo(x2 - tx * last, y2 - ty * last);
            }
            ctx.strokeStyle = accent || palette.line;
            ctx.lineWidth = Math.max(active ? 4 : 1.4, (accent ? 2.1 : 0.65) / scale);
            ctx.globalAlpha = accent ? 1 : 0.55;
            if (edge.lineStyle === "dashed" || edge.type === "SUBQUERY") ctx.setLineDash([7, 4]);
            if (edge.lineStyle === "dotted") ctx.setLineDash([2, 4]);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.globalAlpha = 1;
        }

        for (const node of graph.nodes) if (node.isGroup) drawNode(node);
        for (const edge of graph.edges.values()) drawEdge(edge);
        for (const node of graph.nodes) if (!node.isGroup) drawNode(node);
    }

    function visual(label, graph, bounds, nodeStates, edgeStates, selected) {
        const figure = element("figure", "graph-comparison-pane");
        const canvas = element("canvas");
        canvas.width = 840;
        canvas.height = 390;
        canvas.setAttribute("role", "img");
        canvas.setAttribute("aria-label", `${label} diagram. The change list describes each difference.`);
        figure.append(element("figcaption", "", label), canvas);
        requestAnimationFrame(() => {
            if (canvas.isConnected) draw(canvas, graph, bounds, nodeStates, edgeStates, selected);
        });
        return figure;
    }

    function fieldText(value) {
        if (value == null || value === "") return "—";
        if (typeof value === "boolean") return value ? "On" : "Off";
        if (typeof value === "object") return JSON.stringify(value);
        return String(value);
    }

    function fieldTable(change, before, after) {
        const details = element("div", "graph-comparison-fields");
        if (!change) return details;
        details.append(element("h3", "", `${statuses[change.status]} ${kinds[change.kind].toLowerCase()} · ${change.label}`));
        if (change.kind === "edge") {
            for (const [value, graph, side] of [[change.before, before, "Before"], [change.after, after, "After"]]) {
                if (!value) continue;
                const labelFor = (id) => graph.byId.get(id)?.label || id;
                details.append(element("p", "", `${side} · ${labelFor(value.from)} → ${labelFor(value.to)}`));
            }
        }
        if (!change.fields.length) return details;
        const table = element("table");
        const header = table.createTHead().insertRow();
        for (const label of ["Property", "Before", "After"]) {
            const cell = element("th", "", label);
            cell.scope = "col";
            header.append(cell);
        }
        const body = table.createTBody();
        for (const field of change.fields) {
            const row = body.insertRow();
            row.insertCell().textContent = field.label;
            for (const [value, graph] of [[field.before, before], [field.after, after]]) {
                const cell = row.insertCell();
                cell.textContent = graph.byId.has(value) && ["from", "to", "parentGroupId", "entityId"].includes(field.key)
                    ? graph.byId.get(value).label : fieldText(value);
            }
        }
        details.append(table);
        return details;
    }

    function render(beforeBoard, afterBoard, { beforeLabel = "Before", afterLabel = "After" } = {}) {
        const core = window.QueryCanvasGraphDiff;
        const { diff: result, before: earlier, after: later } = core.inspect(beforeBoard, afterBoard);
        const before = scene(earlier);
        const after = scene(later);
        const panel = element("section", "graph-comparison");
        panel.setAttribute("aria-label", "Graph comparison");
        const filter = element("div", "graph-comparison-filters");
        filter.setAttribute("role", "group");
        filter.setAttribute("aria-label", "Filter changes");
        const listing = element("div", "graph-comparison-list");
        const images = element("div", "graph-comparison-images");
        const details = element("div");
        const snapshots = [before, after];
        const nodeStates = new Map();
        const edgeStates = new Map();
        for (const change of result.changes) {
            (change.kind === "edge" ? edgeStates : nodeStates).set(change.id, change.status);
        }
        let activeStatus = "all";
        let page = 0;
        let selected = null;

        function display(change) {
            selected = change;
            const bounds = fit(snapshots, selected);
            images.replaceChildren(visual(beforeLabel, before, bounds, nodeStates, edgeStates, selected),
                visual(afterLabel, after, bounds, nodeStates, edgeStates, selected));
            details.replaceChildren(fieldTable(selected, before, after));
            const overview = listing.querySelector(".graph-comparison-overview");
            if (overview) overview.setAttribute("aria-pressed", String(!selected));
        }

        function list() {
            const all = activeStatus === "all" ? result.changes : result.changes.filter((change) => change.status === activeStatus);
            const totalPages = Math.max(1, Math.ceil(all.length / changesPerPage));
            const rows = element("div", "graph-comparison-items");
            rows.setAttribute("aria-label", "Changed graph objects");
            for (const change of all.slice(page * changesPerPage, (page + 1) * changesPerPage)) {
                const control = button("", () => {
                    rows.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
                    control.setAttribute("aria-pressed", "true");
                    display(change);
                }, "graph-comparison-item");
                control.dataset.change = change.status;
                control.setAttribute("aria-pressed", String(selected === change));
                control.append(element("span", "graph-comparison-chip", statuses[change.status]),
                    element("strong", "", change.label), element("small", "", kinds[change.kind]));
                rows.append(control);
            }
            if (!all.length) rows.append(element("p", "graph-comparison-note",
                result.identical ? "No graph changes between these versions." : "No changes in this filter."));
            const overview = button("Show full graphs", () => {
                display(null);
                rows.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
            }, "button button-outline button-small graph-comparison-overview");
            overview.setAttribute("aria-pressed", String(!selected));
            const paging = element("div", "graph-comparison-paging");
            if (totalPages > 1) {
                const previous = button("Previous", () => { page--; list(); listing.querySelector(".graph-comparison-overview").focus(); });
                const next = button("Next", () => { page++; list(); listing.querySelector(".graph-comparison-overview").focus(); });
                previous.disabled = page === 0;
                next.disabled = page >= totalPages - 1;
                paging.append(previous, element("span", "", `Page ${page + 1} of ${totalPages}`), next);
            }
            listing.replaceChildren(overview, rows, paging);
        }

        for (const [key, label] of Object.entries({ all: "All changes", ...statuses })) {
            const control = button(key === "all" ? label : `${label} ${result.counts[key]}`, () => {
                filter.querySelector('[aria-pressed="true"]').setAttribute("aria-pressed", "false");
                control.setAttribute("aria-pressed", "true");
                activeStatus = key;
                page = 0;
                display(null);
                list();
            });
            control.setAttribute("aria-pressed", String(key === activeStatus));
            control.dataset.filter = key;
            filter.append(control);
        }
        const work = element("div", "graph-comparison-work");
        work.append(images, details);
        panel.append(filter, work, listing);
        if (result.truncated) panel.append(element("p", "graph-comparison-note", "The change list shows the first changes in this large comparison."));
        display(null);
        list();
        return panel;
    }

    window.QueryCanvasGraphComparison = { render };
})();
