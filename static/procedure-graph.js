(() => {
    "use strict";

    const cardWidth = 210;
    const cardHeight = 72;
    const columnStep = 306;
    const rowStep = 98;
    const initialReadableZoom = .84;
    const fontFamily = "system-ui, sans-serif";
    const fontSize = 13;
    const fontWeight = 650;

    function theme(container) {
        const style = getComputedStyle(container);
        const token = (name) => style.getPropertyValue(name).trim();
        const dark = document.documentElement.dataset.theme === "dark";
        return {
            ink: token("--ink"), muted: token("--muted"), surface: token("--surface"),
            border: token("--line"), accent: token("--blue"),
            read: token("--procedure-graph-read") || (dark ? "#81a9d4" : "#486a91"),
            write: token("--procedure-graph-write") || (dark ? "#e1ae65" : "#9a641e"),
            foreign: token("--procedure-graph-foreign") || (dark ? "#b8a6e6" : "#6f56a0"),
            cycle: token("--procedure-graph-cycle") || (dark ? "#de8eaa" : "#9d3d63"),
            target: token("--procedure-graph-target") || (dark ? "#83d6c1" : "#21796b"),
            tableFill: dark ? "#203248" : "#ecf3fa",
            writeFill: dark ? "#352a20" : "#fbf2e4",
            foreignFill: dark ? "#29223c" : "#f4effb",
            targetFill: dark ? "#173a38" : "#e4f5ee",
        };
    }

    function styles(color) {
        return [
            { selector: "node", style: {
                shape: "round-rectangle", width: cardWidth, height: cardHeight, label: "data(displayLabel)",
                "font-family": fontFamily, "font-size": fontSize, "font-weight": fontWeight,
                "text-wrap": "wrap", "text-max-width": cardWidth - 26,
                "text-valign": "center", "text-halign": "center", "text-justification": "center",
                color: color.ink, "background-color": color.surface,
                "border-width": 1, "border-color": color.border, "overlay-opacity": 0,
            } },
            { selector: 'node[type = "table"]', style: { "background-color": color.tableFill, "border-color": color.read } },
            { selector: 'node[objectType = "VIEW"], node[objectType = "MATERIALIZED VIEW"]',
                style: { "background-color": color.targetFill, "border-color": color.target } },
            { selector: 'node[objectType = "SYNONYM"]', style: { "border-style": "dashed", "border-color": color.target } },
            { selector: 'node[type = "routine"]', style: { "background-color": color.foreignFill, "border-color": color.foreign } },
            { selector: 'node[type = "step"][?writesData]', style: { "background-color": color.writeFill, "border-color": color.write } },
            { selector: 'node[type = "step"][?partial]', style: { "border-style": "dashed", "border-width": 2 } },
            { selector: 'node[type = "external"]', style: { "border-style": "dashed", "border-color": color.muted } },
            { selector: 'node[type = "oracle"], node[boundary = "Oracle row source"]', style: {
                "background-color": color.surface, "border-style": "dotted", "border-color": color.muted,
            } },
            { selector: 'node[boundary = "No writer found"]', style: {
                "background-color": color.surface, "border-style": "dashed", "border-color": color.muted,
            } },
            { selector: 'node[boundary = "Foreign schema"], node[boundary = "Database link"]', style: {
                "background-color": color.foreignFill, "border-color": color.foreign, "border-style": "dashed",
            } },
            { selector: 'node[boundary = "Database link"]', style: { "border-style": "dotted", "border-width": 2 } },
            { selector: 'node[type = "table"].graph-focus', style: {
                "background-color": color.targetFill, "border-color": color.target,
            } },
            { selector: "node.graph-focus", style: { "border-width": 2 } },
            { selector: "node.lane-heading", style: {
                "background-opacity": 0, "border-width": 0, height: 30,
                label: "data(label)", "font-size": 12, "text-transform": "uppercase", color: color.muted,
            } },
            { selector: "edge", style: {
                width: 1.5, "curve-style": "bezier", "target-arrow-shape": "triangle", "arrow-scale": .9,
                "line-color": color.muted, "target-arrow-color": color.muted, color: color.ink, label: "data(displayLabel)",
                "font-family": fontFamily, "font-size": 11, "text-background-color": color.surface,
                "text-background-opacity": .95, "text-background-padding": 3,
                "text-background-shape": "round-rectangle", "overlay-opacity": 0,
            } },
            ...[["read", color.read], ["read-target", color.read], ["object", color.target], ["write", color.write], ["call", color.foreign], ["cycle", color.cycle]]
                .map(([type, value]) => ({
                    selector: 'edge[type = "' + type + '"]', style: { "line-color": value, "target-arrow-color": value },
                })),
            { selector: 'edge[type = "cycle"], edge[type = "unresolved"], edge[type = "filter"], edge[type = "read-target"]',
                style: { "line-style": "dashed" } },
            { selector: 'edge[type = "cycle"]', style: { label: "data(label)", width: 2 } },
            { selector: "node.highlighted", style: { "border-width": 2 } },
            { selector: "node.picked", style: { "border-width": 3, "outline-color": color.accent,
                "outline-opacity": .45, "outline-width": 1, "outline-offset": 2 } },
            { selector: "edge.relationship-focus, edge.picked", style: { label: "data(label)" } },
            { selector: "edge.picked", style: { width: 3, "line-color": color.accent, "target-arrow-color": color.accent } },
            { selector: ".dimmed", style: { opacity: .38 } },
        ];
    }

    function labelFormatter() {
        const measure = document.createElement("canvas").getContext("2d");
        const cache = new Map();
        if (measure) measure.font = fontWeight + " " + fontSize + "px " + fontFamily;
        function shorten(label) {
            if (cache.has(label)) return cache.get(label);
            let result = label;
            if (measure && measure.measureText(label).width > cardWidth - 30) {
                const letters = Array.from(label);
                let left = 0;
                let right = letters.length;
                while (left < right) {
                    const count = Math.ceil((left + right) / 2);
                    if (measure.measureText(letters.slice(0, count).join("") + "…").width <= cardWidth - 30) left = count;
                    else right = count - 1;
                }
                result = letters.slice(0, left).join("") + "…";
            }
            cache.set(label, result);
            return result;
        }
        return (node) => {
            const label = node.label;
            const parts = label.match(/"(?:[^"]|"")*"|[.@]|[^."@]+/g) || [label];
            const link = parts.indexOf("@");
            const names = link === -1 ? parts : parts.slice(0, link);
            const lastDot = names.lastIndexOf(".");
            const title = node.compactLabel || names.slice(lastDot + 1).join("");
            const scope = link === -1 ? names.slice(0, Math.max(0, lastDot)).join("") : parts.slice(link).join("");
            const detail = node.type === "step" && (node.compactLabel || node.dynamic) ? node.caption :
                [scope, node.caption].filter(Boolean).join(" · ");
            return [title, detail].filter(Boolean).map(shorten).join("\n");
        };
    }

    function elementsFor(model, compactEdges) {
        const lanes = new Map(model.lanes.map((name) => [name, []]));
        const formatLabel = labelFormatter();
        for (const node of model.nodes) {
            if (!lanes.has(node.lane)) lanes.set(node.lane, []);
            lanes.get(node.lane).push(node);
        }
        const tallest = Math.max(1, ...Array.from(lanes.values(), (nodes) => nodes.length));
        const elements = [];
        let column = 0;
        for (const [name, nodes] of lanes) {
            if (!nodes.length) continue;
            const x = column * columnStep;
            elements.push({
                data: { id: "lane-heading-" + column, label: name }, classes: "lane-heading",
                position: { x, y: 0 }, selectable: false, grabbable: false,
            });
            const top = 72 + (tallest - nodes.length) * rowStep / 2;
            nodes.forEach((node, index) => elements.push({
                data: { ...node, displayLabel: formatLabel(node) },
                position: { x, y: top + index * rowStep }, classes: node.focus ? "graph-focus" : "", selectable: false,
            }));
            column += 1;
        }
        model.edges.forEach((edge, index) => elements.push({
            data: { ...edge, id: "relationship-" + index, displayLabel: compactEdges ? "" : edge.label },
            selectable: false,
        }));
        return elements;
    }

    function mount(container, model, onPick, { compactEdges = false } = {}) {
        const cy = window.cytoscape({
            container, elements: elementsFor(model, compactEdges), style: styles(theme(container)),
            layout: { name: "preset", fit: false }, minZoom: .0005, maxZoom: 2.5,
            boxSelectionEnabled: false, autoungrabify: true, wheelSensitivity: .26,
        });
        const nodes = cy.nodes().not(".lane-heading");
        const graph = nodes.union(cy.edges());
        let selected = null;
        let initial = true;
        let resizeFrame = 0;

        function zoom(factor) {
            cy.zoom({
                level: Math.max(cy.minZoom(), Math.min(cy.maxZoom(), cy.zoom() * factor)),
                renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
            });
        }

        function fit() {
            if (!nodes.length || !container.clientWidth || !container.clientHeight) return;
            cy.resize();
            cy.fit(cy.elements(), 24);
            if (cy.zoom() > 1.22) zoom(1.22 / cy.zoom());
        }

        function reveal(item, readable = false, showUpstream = false) {
            const width = cy.width();
            const height = cy.height();
            if (!width || !height || !item?.length) return;
            const pad = Math.min(22, width / 5, height / 5);
            const bounds = item.boundingBox({ includeLabels: false, includeOverlays: false });
            const maxZoom = Math.min(cy.maxZoom(), (width - pad * 2) / bounds.w, (height - pad * 2) / bounds.h);
            const minZoom = readable ? Math.min(initialReadableZoom, maxZoom) : cy.minZoom();
            const scale = Math.max(minZoom, Math.min(cy.zoom(), maxZoom));
            if (scale !== cy.zoom() || showUpstream) {
                const x = showUpstream ? width - pad - bounds.w * scale / 2 : width / 2;
                cy.viewport({
                    zoom: scale,
                    pan: { x: x - (bounds.x1 + bounds.x2) * scale / 2, y: height / 2 - (bounds.y1 + bounds.y2) * scale / 2 },
                });
                return;
            }
            const shown = item.renderedBoundingBox({ includeLabels: false, includeOverlays: false });
            const delta = (start, end, size) => start < pad ? pad - start : Math.min(0, size - pad - end);
            const x = delta(shown.x1, shown.x2, width);
            const y = delta(shown.y1, shown.y2, height);
            if (x || y) cy.panBy({ x, y });
        }

        function select(item) {
            const valid = item?.length && !item.hasClass("lane-heading");
            selected = valid && item.isNode() ? item : null;
            cy.batch(() => {
                graph.removeClass("picked highlighted dimmed relationship-focus");
                if (!valid) return;
                const context = item.isNode() ? item.closedNeighborhood() : item.connectedNodes().union(item);
                if (!item.hasClass("graph-focus")) {
                    graph.not(context).addClass("dimmed");
                    context.edges().addClass("relationship-focus");
                }
                item.addClass("picked");
                context.nodes().not(item).addClass("highlighted");
            });
            if (valid) onPick(item.data(), item.isEdge());
            else onPick(null);
        }

        const first = model.nodes.find((node) => node.focus) || model.nodes[0];
        function initialView() {
            if (!initial || !container.clientWidth || !container.clientHeight) return;
            initial = false;
            fit();
            if (first && cy.zoom() < initialReadableZoom) {
                reveal(cy.getElementById(first.id), true, Boolean(first.tableName && first.focus && model.lanes.length > 1));
            }
        }
        const observer = new ResizeObserver(() => {
            cancelAnimationFrame(resizeFrame);
            resizeFrame = requestAnimationFrame(() => {
                const shown = selected?.renderedBoundingBox({ includeLabels: false });
                const wasVisible = shown && shown.x1 >= 0 && shown.y1 >= 0 && shown.x2 <= cy.width() && shown.y2 <= cy.height();
                cy.resize();
                if (initial) initialView();
                else if (wasVisible) reveal(selected);
            });
        });
        const themeObserver = new MutationObserver(() => cy.style(styles(theme(container))));
        observer.observe(container);
        themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
        cy.on("tap", (event) => select(event.target === cy ? null : event.target));
        initialView();
        if (first) select(cy.getElementById(first.id));
        return {
            fit,
            zoom,
            select(id) {
                const item = id ? cy.getElementById(id) : null;
                select(item);
                reveal(selected, true);
            },
            destroy() {
                cancelAnimationFrame(resizeFrame);
                observer.disconnect();
                themeObserver.disconnect();
                cy.destroy();
            },
        };
    }

    window.QueryCanvasProcedureGraph = { mount };
})();
