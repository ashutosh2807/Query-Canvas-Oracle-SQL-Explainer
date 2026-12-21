(() => {
    const dataElement = document.getElementById("analysisData");
    const canvas = document.getElementById("graphCanvas");
    const canvasFrame = document.getElementById("graphMap");
    if (!dataElement || !canvas || !canvasFrame) return;

    const viewport = document.getElementById("graphScroller");
    const images = window.QueryCanvasImages;
    viewport.tabIndex = -1;
    const reportData = document.getElementById("detailContent");
    const detailTitle = document.getElementById("detailTitle");
    const diagramCard = document.querySelector(".diagram-card");
    const reportShell = document.getElementById("reportShell");
    const customEmpty = document.getElementById("customEmpty");
    const queryEmpty = document.getElementById("queryEmpty");
    const graphHelp = document.getElementById("graphHelp");
    const selectionHint = document.getElementById("selectionHint");
    const toggleLineageButton = document.getElementById("toggleLineageButton");
    const lineageToolbar = document.getElementById("lineageToolbar");
    const lineageTable = document.getElementById("lineageTable");
    const lineageColumn = document.getElementById("lineageColumn");
    const lineageStatus = document.getElementById("lineageStatus");
    const nextLineageButton = document.getElementById("nextLineageButton");
    const expandTraceMatchesButton = document.getElementById("expandTraceMatchesButton");
    const clearLineageButton = document.getElementById("clearLineageButton");
    const contextMenu = document.getElementById("diagramContextMenu");
    const runtimeError = document.getElementById("graphRuntimeError");
    const manualPage = reportShell?.dataset.pageMode === "manual";
    const drive = manualPage ? window.QueryCanvasDrive : null;
    const initialDriveFile = reportShell.dataset.driveFile || "";
    let driveBoardFile = null;
    let driveBoard = Boolean(initialDriveFile);
    let driveBoardDirty = false;
    const canEditDriveBoard = () => !driveBoardFile || driveBoardFile.permissions?.includes("edit");
    const canDownloadDriveBoard = () => !driveBoardFile || driveBoardFile.permissions?.includes("download");
    const boardKey = reportShell?.dataset.boardKey || "manual";
    const storageKey = `querycanvas.board.v2.${boardKey}`;
    const editorViewKind = (view) => view === "flow-edit" ? "flow" : view === "er-edit" ? "er" : "";
    const isEditorView = (view = activeView) => Boolean(editorViewKind(view));
    const isEditableView = (view = activeView) => (view === "custom" && canEditDriveBoard()) || isEditorView(view);
    const isErView = (view = activeView) => view === "er" || view === "er-edit";
    const boardStorageKey = (view = activeView) => {
        const kind = editorViewKind(view);
        return kind ? `querycanvas.editor.v1.${boardKey}.${kind}` : storageKey;
    };
    const publishedStorageKey = (view) => `querycanvas.view.v2.${boardKey}.${view}`;
    const graphHistory = window.QueryCanvasGraphHistory;
    const graphHistoryWrites = new Map();
    const ER_LAYOUT_VERSION = 1;
    let analysis = null;
    let reportError = "";
    let activeView = manualPage ? "custom" : "flow";
    let customNodes = [];
    let customEdges = [];
    const savedViewOverrides = { flow: null, er: null };
    const arrangedViewPositions = new Map();
    let selectedNodeIds = [];
    let selectedEdgeId = null;
    let columnTrace = null;
    const expandedFlowNodes = new Set();
    const traceRowsByCard = new WeakMap();
    let inspectionLayout = false;
    let flowBaseNodes = [];
    let layoutSpacingScale = 1;
    let activeNodes = [];
    let activeNodeById = new Map();
    let activeEdges = [];
    let positions = new Map();
    let nodeElements = new Map();
    let nodeRenderOrder = [];
    let nodeMeasurements = new Map();
    let createActiveNodeElement = null;
    let visibleNodeIds = new Set();
    let visibleEdgeVisuals = new Set();
    let selectionVisualState = null;
    let viewportFrame = 0;
    let viewportGeometryDirty = false;
    let windowedCanvas = false;
    let edgeLayer = null;
    let edgeVisuals = [];
    let edgeVisualsByNode = new Map();
    let initializeEdgeVisual = null;
    let activeEdgeById = new Map();
    let activeOutgoingEdges = new Map();
    let activeChildrenByGroup = new Map();
    let activeGroupMeta = new Map();
    let minimapVisualLayer = null;
    let minimapNodeVisuals = new Map();
    let minimapBitmap = null;
    let minimapFrame = 0;
    let minimapGraphDirty = false;
    const minimapMovedNodes = new Set();
    let dragState = null;
    let paletteDrag = null;
    let dropFeedbackTarget = null;
    let dropFeedbackLane = null;
    const dropFeedback = document.createElement("div");
    dropFeedback.className = "diagram-drop-feedback";
    dropFeedback.setAttribute("role", "status");
    dropFeedback.hidden = true;
    document.body.append(dropFeedback);
    let marqueeState = null;
    let selectionMarqueeElement = null;
    let diagramClipboard = null;
    let pasteSequence = 0;
    let spacePanPressed = false;
    let connectMode = false;
    let editingNodeId = null;
    let editingEdgeId = null;
    let zoom = 1;
    let canvasSize = { width: 1280, height: 850 };
    let panExtent = { width: 0, height: 0 };
    let panState = null;
    let minimapCollapsed = false;
    let flowOrientation = "horizontal";
    const canvasHistoryByBoard = new Map();
    const canvasOriginsByBoard = new Map();
    const namedDraftsKey = `querycanvas.named-drafts.v1.${boardKey}`;
    const reusableLayoutsKey = "querycanvas.layout-library.v1";

    const SVG_NS = "http://www.w3.org/2000/svg";
    const freeformShapes = new Set(["process", "decision", "data", "terminator", "ellipse", "database", "document", "text", "image", "frame"]);
    const supportedShapes = new Set(["strong-entity", "weak-entity", "view", "relationship", "identifying-relationship", "attribute", "key-attribute", "multivalued-attribute", "derived-attribute", "operation", "cte", "note", ...freeformShapes]);
    const queryNodeTypes = new Set(["CTE", "INLINE VIEW", "LATERAL INLINE VIEW", "ROW SOURCE", "QUERY RESULT", "EXISTING ROWS"]);
    const nodeTypes = new Set(["TABLE", "VIEW", "OPERATION", "NOTE", "SHAPE", ...queryNodeTypes]);
    const legacyQueryDetails = new Set([
        "Derived query source", "Final result", "Rows before the write",
        "Oracle's built-in one-row source; not a business entity."
    ]);
    const nodeColors = new Set(["blue", "teal", "violet", "amber", "rose", "gray"]);
    const layoutModes = new Set(["free", "horizontal", "vertical", "grid", "dynamic", "steps"]);
    const groupHeaderHeight = 50;
    const stepHeaderHeight = 40;
    const groupSize = (value, minimum) => Number.isFinite(value) && value >= minimum ? value : null;
    const isHexColor = (value) => typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value);
    const safeFontFamily = (value) => typeof value === "string" && value.trim().length <= 80 && /^[A-Za-z0-9 _,'"-]*$/.test(value.trim()) ? value.trim() : "";
    const appearanceNumber = (value, min, max) => Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : null;
    const cornerRadiusShapes = new Set(["process", "terminator", "strong-entity", "weak-entity", "view", "operation", "cte", "note", "text", "image", "frame"]);
    const angularShapePaths = {
        decision: ["M 50 0 L 100 50 L 50 100 L 0 50 Z"],
        data: ["M 13 0 H 100 L 87 100 H 0 Z"],
        document: ["M 0 0 H 92 L 100 18 V 100 H 0 Z", "M 92 0 V 18 H 100"]
    };
    const defaultShape = { TABLE: "strong-entity", VIEW: "view", OPERATION: "operation", SHAPE: "process", NOTE: "note" };
    const freeformShapeSizes = {
        process: { width: 224, height: 96 },
        decision: { width: 210, height: 150 },
        data: { width: 236, height: 96 },
        terminator: { width: 190, height: 78 },
        ellipse: { width: 190, height: 102 },
        database: { width: 185, height: 118 },
        document: { width: 224, height: 102 },
        text: { width: 215, height: 64 },
        image: { width: 240, height: 160 },
        frame: { width: 510, height: 300 }
    };
    const ER_ATTRIBUTE_SHAPES = new Set(["attribute", "key-attribute", "multivalued-attribute", "derived-attribute"]);
    const ER_RELATIONSHIP_SHAPES = new Set(["relationship", "identifying-relationship"]);
    const ER_OWNER_SHAPES = new Set(["strong-entity", "weak-entity", "view", "relationship", "identifying-relationship"]);
    const isErSpecificShape = (shape) => !["strong-entity", "view"].includes(shape) && (ER_OWNER_SHAPES.has(shape) || ER_ATTRIBUTE_SHAPES.has(shape));
    const safeShape = (shape, type) => supportedShapes.has(shape) ? shape : (nodeTypes.has(type) ? (defaultShape[type] || "cte") : "note");
    const tableKey = (value) => String(value || "").replace(/["`\[\]]/g, "").trim().toLocaleLowerCase();
    const shapeLabels = { "strong-entity": "STRONG ENTITY", "weak-entity": "WEAK ENTITY", view: "VIEW", relationship: "RELATIONSHIP", "identifying-relationship": "IDENTIFYING RELATIONSHIP", attribute: "ATTRIBUTE", "key-attribute": "KEY ATTRIBUTE", "multivalued-attribute": "MULTIVALUED", "derived-attribute": "DERIVED ATTRIBUTE", operation: "OPERATION", cte: "CTE / QUERY", note: "NOTE", process: "PROCESS", decision: "DECISION", data: "DATA", terminator: "START / END", ellipse: "ELLIPSE", database: "DATABASE", document: "DOCUMENT", text: "TEXT", frame: "FRAME" };
    shapeLabels.image = "IMAGE";
    const originLabels = { database: "IN DATABASE", query: "QUERY ONLY", "metadata-unavailable": "METADATA UNAVAILABLE", unverified: "" };
    const originDescriptions = {
        database: "Confirmed by the selected Oracle catalog.",
        query: "Defined or produced by this SQL query.",
        "metadata-unavailable": "Oracle column metadata is unavailable for this source."
    };
    const isReferencedOrigin = (origin) => origin === "unverified" || origin === "metadata-unavailable";
    const nodeWidth = (value) => Number.isFinite(value) && value >= 100 && value <= 16000 ? value : null;
    const nodeHeight = (value) => Number.isFinite(value) && value >= 48 && value <= 16000 ? value : null;
    const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[character]);
    const clippedText = (value, limit) => {
        const text = String(value ?? "");
        return text.length > limit ? `${text.slice(0, limit).trimEnd()}…` : text;
    };

    try {
        const parsed = JSON.parse(dataElement.textContent || "{}");
        analysis = parsed.analysis || null;
        reportError = parsed.error || "";
    } catch (error) {
        reportError = "The analysis response could not be read. Reanalyze the query to try again.";
    }
    for (const view of ["flow", "er"]) savedViewOverrides[view] = readPublishedView(view);

    window.addEventListener("error", (event) => {
        if (!runtimeError) return;
        runtimeError.hidden = false;
        runtimeError.textContent = `The diagram could not render${event.message ? `: ${event.message}` : ". Refresh the page and try again."}`;
    });

    function listBlock(title, rows, limit = 8) {
        if (!rows.length) return "";
        const items = rows.slice(0, limit).map((row) => `<span class="detail-chip" title="${escapeHTML(row)}">${escapeHTML(row)}</span>`).join("");
        const more = rows.length > limit ? `<span class="detail-chip">+${rows.length - limit} more</span>` : "";
        return `<div class="detail-block"><h3>${escapeHTML(title)}</h3><div class="detail-list">${items}${more}</div></div>`;
    }

    function overviewSection(title, rows) {
        if (!rows.length) return "";
        const items = rows.slice(0, 60).map((row) => `<span class="detail-chip" title="${escapeHTML(row)}">${escapeHTML(row)}</span>`).join("");
        const more = rows.length > 60 ? `<span class="detail-chip">+${rows.length - 60} more</span>` : "";
        return `<details class="inspector-section"><summary>${escapeHTML(title)}<span>${rows.length}</span></summary><div class="inspector-section-items">${items}${more}</div></details>`;
    }

    function showOverview() {
        if (activeView === "custom") {
            detailTitle.textContent = "Manual diagram";
            reportData.innerHTML = `<div class="overview-metrics"><span><strong>${customNodes.length}</strong> objects</span><span><strong>${customEdges.length}</strong> links</span></div>
                <p class="detail-lead">Drag an object onto the map. Ctrl-click several objects to move them together or group them; groups can be nested.</p>
                <details class="inspector-section"><summary>Using the canvas<span>8</span></summary><div class="inspector-section-items"><span class="detail-chip">Drag empty canvas to pan</span><span class="detail-chip">Ctrl + drag to select a rectangle of items</span><span class="detail-chip">Ctrl + click to add or remove one item</span><span class="detail-chip">Drag a selected node to move the selection</span><span class="detail-chip">Drag a group title or border to move it</span><span class="detail-chip">Grouped children are locked to their group</span><span class="detail-chip">Group selected items to lock them together; groups can nest</span><span class="detail-chip">Scroll or zoom to navigate</span></div></details>
                <details class="inspector-section"><summary>Saving<span>JSON</span></summary><div class="inspector-section-items"><span class="detail-chip">Auto-saved in this browser</span><span class="detail-chip">Export a JSON backup to share</span></div></details>`;
            return;
        }
        if (isEditorView()) {
            const kind = editorViewKind(activeView);
            detailTitle.textContent = kind === "er" ? "ER editor" : "Flow editor";
            reportData.innerHTML = `<div class="overview-metrics"><span><strong>${customNodes.length}</strong> objects</span><span><strong>${customEdges.length}</strong> links</span></div>
                <p class="detail-lead">${kind === "er" ? "Select an entity or relationship to link a new attribute, or use Connector. Save ER updates the ER diagram." : "Build a diagram with shapes and SQL blocks. Drag empty canvas to pan; Ctrl-drag a rectangle or Ctrl-click nodes to multi-select, then drag to move them together or group them into nested steps. Save flow updates Query Flow."}</p>`;
            return;
        }
        if (!analysis) {
            detailTitle.textContent = "No query graph";
            reportData.innerHTML = `<p class="detail-lead">${escapeHTML(reportError || "This manual canvas is ready. Add your first node to begin.")}</p>`;
            return;
        }
        detailTitle.textContent = activeView === "er" ? "Entity relationships" : "Graph overview";
        const tables = [...new Set([...(analysis.source_tables || []), ...(analysis.target_tables || [])])];
        const joins = analysis.relationships || [];
        const usedColumns = analysis.dialect === "Oracle"
            ? [...new Set((analysis.nodes || []).filter((node) => ["TABLE", "VIEW"].includes(node.type))
                .flatMap((node) => (node.used_columns || []).map((column) => `${node.label}.${column}`)))]
            : Object.entries(analysis.table_columns || {}).flatMap(([table, columns]) => columns.map((column) => `${table}.${column}`));
        const operations = analysis.operations || [];
        const outputLineage = (analysis.column_lineage || []).map((item) => {
            const sources = (item.base_sources || []).map((source) => source.label).filter(Boolean);
            return `${item.output} ← ${sources.length ? sources.join(", ") : "no resolved base source"}`;
        });
        const parserNotes = (analysis.warnings || []).map((warning) => typeof warning === "string" ? warning : warning.message || JSON.stringify(warning));
        reportData.innerHTML = `<p class="detail-lead">Select a map item to inspect its SQL details.</p>
            ${overviewSection("Tables", tables)}
            ${overviewSection("Columns used", usedColumns)}
            ${overviewSection("Output lineage", outputLineage)}
            ${overviewSection("Unqualified references", analysis.unqualified_columns || [])}
            ${overviewSection("Operations", operations)}
            ${overviewSection("Bind variables", analysis.bind_variables || [])}
            ${overviewSection("Parser notes", parserNotes)}
            <details class="inspector-section"><summary>Join relationships<span>${joins.length}</span></summary><div class="inspector-section-items">${joins.length ? joins.slice(0, 40).map((join) => `<span class="detail-chip" title="${escapeHTML(join.detail || join.label)}">${escapeHTML(`${join.from} → ${join.to} · ${join.label || join.join || "JOIN"}`)}</span>`).join("") : '<span class="inspector-empty">No explicit table join detected.</span>'}</div></details>`;
    }

    function normalizedSteps(steps) {
        if (!Array.isArray(steps) || !steps.length) {
            return [1, 2, 3].map((number) => ({ id: `step-${number}`, label: `Step ${number}` }));
        }
        const ids = new Set();
        return steps.map((step, index) => {
            const fallback = `Step ${index + 1}`;
            let id = String(step?.id || `step-${index + 1}`);
            while (ids.has(id)) id += "_";
            ids.add(id);
            return { id, label: String(step?.label || "").trim().slice(0, 80) || fallback };
        });
    }

    function normalizeLineageSources(sources) {
        if (!Array.isArray(sources)) return [];
        return sources.filter((source) => source && typeof source.label === "string")
            .map((source) => ({
                table: String(source.table || ""),
                alias: String(source.alias || ""),
                column: String(source.column || ""),
                label: String(source.label)
            }));
    }

    function normalizeColumnMappings(mappings) {
        if (!Array.isArray(mappings)) return [];
        return mappings.filter((mapping) => mapping && typeof mapping.output === "string")
            .map((mapping) => ({
                output: String(mapping.output),
                expression: String(mapping.expression || ""),
                sources: normalizeLineageSources(mapping.sources)
            }));
    }

    function normalizeBoardGraph(board) {
        if (!Array.isArray(board?.nodes) || !Array.isArray(board?.edges)) return null;
        const nodes = board.nodes.map((node) => node?.data ? {
            ...node.data, x: node.position?.x ?? node.data.x, y: node.position?.y ?? node.data.y
        } : node).filter((node) => (node?.id || node?.id === 0) && node.label).map((node) => ({
            id: String(node.id), label: String(node.label),
            type: nodeTypes.has(node.type) ? node.type : "NOTE",
            shape: safeShape(node.shape, node.type), detail: String(node.detail || ""),
            ...(node.shape === "image" ? images.normalized(node) : {}),
            ...(Object.hasOwn(originLabels, node.origin) ? { origin: node.origin } : {}),
            ...(Array.isArray(node.catalog_columns) ? {
                catalog_columns: node.catalog_columns.filter((column) => typeof column === "string")
            } : {}),
            ...(Array.isArray(node.used_columns) ? {
                used_columns: node.used_columns.filter((column) => typeof column === "string")
            } : {}),
            ...(Array.isArray(node.column_inputs) ? {
                column_inputs: normalizeLineageSources(node.column_inputs)
            } : {}),
            ...(Array.isArray(node.column_mappings) ? {
                column_mappings: normalizeColumnMappings(node.column_mappings)
            } : {}),
            ...(node.type === "OPERATION" && typeof node.projection_group === "string" && node.projection_group.length <= 128
                ? { projection_group: node.projection_group } : {}),
            ...(node.type === "OPERATION" && Array.isArray(node.projection_fields) ? {
                projection_fields: node.projection_fields.filter((field) =>
                    typeof field?.name === "string" && typeof field.expression === "string")
                    .map((field) => ({ ...field, ...(Array.isArray(field.sources)
                        ? { sources: normalizeLineageSources(field.sources) } : {}) }))
            } : {}),
            columns: Array.isArray(node.columns) ? node.columns.map(String) : [],
            legend: String(node.legend || "").slice(0, 180),
            textItalic: Boolean(node.textItalic),
            textUnderline: Boolean(node.textUnderline),
            textStrike: Boolean(node.textStrike),
            borderStyle: ["solid", "dashed", "dotted", "none"].includes(node.borderStyle) ? node.borderStyle : "",
            borderWidth: appearanceNumber(node.borderWidth, 1, 24),
            borderRadius: appearanceNumber(node.borderRadius, 0, 240),
            shadow: ["none", "soft", "strong"].includes(node.shadow) ? node.shadow : "",
            transparentFill: Boolean(node.transparentFill),
            textVertical: ["top", "middle", "bottom"].includes(node.textVertical) ? node.textVertical : "",
            letterSpacing: appearanceNumber(node.letterSpacing, -2, 16),
            lineHeight: appearanceNumber(node.lineHeight, 0.8, 3),
            typeLabel: ["show", "hide"].includes(node.typeLabel) ? node.typeLabel : "",
            detailLabel: ["show", "hide"].includes(node.detailLabel) ? node.detailLabel : "",
            contentPadding: appearanceNumber(node.contentPadding, 0, 64),
            opacity: Number.isFinite(node.opacity) ? Math.max(10, Math.min(100, node.opacity)) : 100,
            entityId: String(node.entityId || ""),
            isGroup: Boolean(node.isGroup),
            parentGroupId: String(node.parentGroupId || ""),
            parentStepId: String(node.parentStepId || ""),
            layoutMode: layoutModes.has(node.layoutMode) ? node.layoutMode : "free",
            ...(node.isGroup && node.layoutMode === "steps" ? { layoutSteps: normalizedSteps(node.layoutSteps) } : {}),
            ...(node.isGroup ? {
                layoutDividers: normalizeDividerMode(node.layoutDividers, node.layoutMode),
                layoutDividerStyle: ["dashed", "dotted"].includes(node.layoutDividerStyle) ? node.layoutDividerStyle : "solid",
                layoutDividerWidth: appearanceNumber(node.layoutDividerWidth, 1, 12) ?? 1,
                layoutDividerColor: isHexColor(node.layoutDividerColor) ? node.layoutDividerColor.toLowerCase() : null,
                ...(node.layoutDividerLines ? { layoutDividerLines: normalizeDividerLines(node.layoutDividerLines) } : {}),
                layoutMinWidth: nodeWidth(Object.hasOwn(node, "layoutMinWidth") ? node.layoutMinWidth : node.width),
                layoutMinHeight: nodeHeight(Object.hasOwn(node, "layoutMinHeight") ? node.layoutMinHeight : node.height)
            } : {}),
            layoutColumns: Number.isInteger(node.layoutColumns) ? Math.max(1, Math.min(16, node.layoutColumns)) : 2,
            layoutGap: Number.isFinite(node.layoutGap) ? Math.max(0, Math.min(200, node.layoutGap)) : 24,
            layoutPadding: Number.isFinite(node.layoutPadding) ? Math.max(0, Math.min(240, node.layoutPadding)) : 28,
            fontFamily: safeFontFamily(node.fontFamily),
            fontSize: Number.isFinite(node.fontSize) ? Math.max(8, Math.min(48, node.fontSize)) : null,
            fontWeight: ["400", "500", "600", "700"].includes(String(node.fontWeight)) ? String(node.fontWeight) : "",
            textAlign: ["left", "center", "right"].includes(node.textAlign) ? node.textAlign : "",
            ...(isHexColor(node.fillColor) ? { fillColor: node.fillColor.toLowerCase() } : {}),
            ...(isHexColor(node.strokeColor) ? { strokeColor: node.strokeColor.toLowerCase() } : {}),
            ...(isHexColor(node.textColor) ? { textColor: node.textColor.toLowerCase() } : {}),
            ...((node.isGroup ? groupSize(node.width, 100) : nodeWidth(node.width)) ? { width: node.width } : {}),
            ...((node.isGroup ? groupSize(node.height, 48) : nodeHeight(node.height)) ? { height: node.height } : {}),
            ...(nodeColors.has(node.color) ? { color: node.color } : {}),
            x: Number.isFinite(node.x) ? node.x : null, y: Number.isFinite(node.y) ? node.y : null
        }));
        const ids = new Set(nodes.map((node) => node.id));
        const nodesById = new Map(nodes.map((node) => [node.id, node]));
        for (const node of nodes) {
            let parent = nodesById.get(node.parentGroupId);
            if (!parent?.isGroup || parent.id === node.id) {
                node.parentGroupId = "";
                node.parentStepId = "";
                continue;
            }
            const visited = new Set([node.id]);
            let cursor = parent;
            while (cursor) {
                if (visited.has(cursor.id)) {
                    node.parentGroupId = "";
                    break;
                }
                visited.add(cursor.id);
                cursor = nodesById.get(cursor.parentGroupId);
            }
            const steps = node.parentGroupId ? parent.layoutSteps : null;
            node.parentStepId = steps?.some((step) => step.id === node.parentStepId)
                ? node.parentStepId : steps?.[0]?.id || "";
        }
        const edges = board.edges.map((edge) => edge?.data ? {
            ...edge.data, from: edge.data.from ?? edge.data.source, to: edge.data.to ?? edge.data.target
        } : edge).filter((edge) => edge && ids.has(String(edge.from)) && ids.has(String(edge.to))).map((edge, index) => ({
            id: String(edge.id === 0 ? 0 : edge.id || `custom-link-${index}`), from: String(edge.from), to: String(edge.to),
            label: String(edge.label || ""), detail: String(edge.detail || edge.label || ""),
            type: ["FLOW", "SUBQUERY", "OUTPUT", "RELATIONSHIP", "LINE"].includes(edge.type) ? edge.type : "FLOW",
            cardinality: ["1:1", "1:N", "N:1", "M:N"].includes(edge.cardinality) ? edge.cardinality : "",
            ...( ["solid", "dashed", "dotted"].includes(edge.lineStyle) ? { lineStyle: edge.lineStyle } : {}),
            ...(isHexColor(edge.lineColor) ? { lineColor: edge.lineColor.toLowerCase() } : {}),
            lineWidth: appearanceNumber(edge.lineWidth, 1, 24),
            lineRoute: ["straight", "curved", "orthogonal"].includes(edge.lineRoute) ? edge.lineRoute : "",
            lineCap: ["butt", "round", "square"].includes(edge.lineCap) ? edge.lineCap : "",
            lineOpacity: appearanceNumber(edge.lineOpacity, 10, 100),
            markerShape: ["open", "diamond", "circle", "bar"].includes(edge.markerShape) ? edge.markerShape : "",
            markerSize: appearanceNumber(edge.markerSize, 25, 250),
            ...(isHexColor(edge.labelColor) ? { labelColor: edge.labelColor.toLowerCase() } : {}),
            labelFontFamily: safeFontFamily(edge.labelFontFamily),
            labelFontSize: Number.isFinite(edge.labelFontSize) ? Math.max(8, Math.min(32, edge.labelFontSize)) : null,
            labelFontWeight: ["400", "500", "600", "700"].includes(String(edge.labelFontWeight)) ? String(edge.labelFontWeight) : "",
            labelItalic: Boolean(edge.labelItalic),
            labelUnderline: Boolean(edge.labelUnderline),
            labelStrike: Boolean(edge.labelStrike),
            labelPosition: appearanceNumber(edge.labelPosition, 0, 100),
            labelOffset: appearanceNumber(edge.labelOffset, -100, 100),
            labelHalo: appearanceNumber(edge.labelHalo, 0, 12),
            ...(typeof edge.arrowStart === "boolean" ? { arrowStart: edge.arrowStart } : {}),
            ...(typeof edge.arrowEnd === "boolean" ? { arrowEnd: edge.arrowEnd } : {})
        }));
        return { nodes, edges };
    }

    function groupMembersByParent(nodes) {
        const members = new Map();
        for (const node of nodes) {
            const parentId = node.parentGroupId;
            if (!parentId) continue;
            if (!members.has(parentId)) members.set(parentId, []);
            members.get(parentId).push(node);
        }
        return members;
    }

    function groupDescendantIds(groupId, nodes = customNodes, members = nodes === activeNodes ? activeChildrenByGroup : groupMembersByParent(nodes)) {
        const descendants = [];
        const visited = new Set([groupId]);
        const queue = [groupId];
        for (let index = 0; index < queue.length; index += 1) {
            for (const node of members.get(queue[index]) || []) {
                if (visited.has(node.id)) continue;
                visited.add(node.id);
                descendants.push(node.id);
                if (node.isGroup) queue.push(node.id);
            }
        }
        return descendants;
    }

    function outerGroupId(nodeId, byId) {
        let node = byId.get(nodeId);
        const visited = new Set();
        while (node?.parentGroupId && !visited.has(node.id)) {
            visited.add(node.id);
            node = byId.get(node.parentGroupId);
        }
        return node?.id || nodeId;
    }

    function groupDepth(node, nodes = activeNodes) {
        if (nodes === activeNodes && activeGroupMeta.has(node.id)) return activeGroupMeta.get(node.id).depth;
        const byId = new Map(nodes.map((item) => [item.id, item]));
        let depth = 0;
        let parentId = node.parentGroupId;
        const visited = new Set([node.id]);
        while (parentId && !visited.has(parentId)) {
            visited.add(parentId);
            depth += 1;
            parentId = byId.get(parentId)?.parentGroupId;
        }
        return depth;
    }

    function isGroupInteriorPointer(element, event) {
        if (!element?.classList.contains("is-group")) return false;
        const rect = element.getBoundingClientRect();
        const grip = Math.max(5, 12 * zoom);
        return event.clientX > rect.left + grip && event.clientX < rect.right - grip &&
            event.clientY > rect.top + groupHeaderHeight * zoom && event.clientY < rect.bottom - grip;
    }

    function groupCandidates(nodeIds = selectedNodeIds) {
        const byId = new Map(customNodes.map((node) => [node.id, node]));
        const picked = [...new Set(nodeIds)].map((id) => byId.get(id)).filter(Boolean);
        if (!picked.length) return [];
        const parentIds = new Set(picked.map((node) => node.parentGroupId || ""));
        let candidates = parentIds.size === 1
            ? picked
            : [...new Set(picked.map((node) => outerGroupId(node.id, byId)))].map((id) => byId.get(id)).filter(Boolean);
        const candidateIds = new Set(candidates.map((node) => node.id));
        candidates = candidates.filter((node) => {
            let parent = byId.get(node.parentGroupId);
            while (parent) {
                if (candidateIds.has(parent.id)) return false;
                parent = byId.get(parent.parentGroupId);
            }
            return true;
        });
        return candidates;
    }

    function collapseSelectedGroupMembers(ids, nodes = activeNodes) {
        const selected = new Set(ids);
        const byId = new Map(nodes.map((node) => [node.id, node]));
        return ids.filter((id) => {
            let parent = byId.get(id)?.parentGroupId;
            const visited = new Set();
            while (parent && !visited.has(parent)) {
                if (selected.has(parent)) return false;
                visited.add(parent);
                parent = byId.get(parent)?.parentGroupId;
            }
            return true;
        });
    }

    function selectedMovableNodeIds(primaryId) {
        const graphNodes = isEditableView() ? customNodes : activeNodes;
        const selection = selectedNodeIds.includes(primaryId) ? selectedNodeIds : [primaryId];
        const byId = new Map(graphNodes.map((node) => [node.id, node]));
        const members = groupMembersByParent(graphNodes);
        const roots = collapseSelectedGroupMembers(selection, graphNodes).map((id) => byId.get(id)).filter(Boolean);
        const result = new Set();
        for (const node of roots) {
            result.add(node.id);
            if (node.isGroup) groupDescendantIds(node.id, graphNodes, members).forEach((id) => result.add(id));
        }
        return [...result];
    }

    function readStorage(key) {
        try {
            return JSON.parse(localStorage.getItem(key));
        } catch (_) {
            return null;
        }
    }

    function namedDrafts() {
        const library = readStorage(namedDraftsKey);
        return Array.isArray(library) ? library.filter((draft) => typeof draft?.name === "string" && draft.name) : [];
    }

    function refreshNamedDrafts(selectedName = "") {
        const select = document.getElementById("savedDrafts");
        const drafts = namedDrafts();
        select.replaceChildren(...drafts.map(({ name }) => new Option(name, name)));
        if (!drafts.length) select.add(new Option("No saved drafts", ""));
        else if (selectedName) select.value = selectedName;
        select.disabled = !drafts.length;
        document.getElementById("openDraftButton").disabled = !drafts.length;
    }

    function reusableLayouts() {
        const library = readStorage(reusableLayoutsKey);
        return Array.isArray(library) ? library.filter((item) => typeof item?.name === "string" && item.name && item.graph) : [];
    }

    function refreshReusableLayouts(selectedName = "") {
        const select = document.getElementById("savedLayoutTemplates");
        const preferredName = selectedName || select.value;
        const items = reusableLayouts();
        select.replaceChildren(...items.map(({ name }) => new Option(name, name)));
        if (!items.length) select.add(new Option("No saved layouts", ""));
        else if (items.some((item) => item.name === preferredName)) select.value = preferredName;
        select.disabled = !items.length;
        document.getElementById("insertLayoutTemplateButton").disabled = !isEditableView() || !items.some((item) => item.name === select.value);
        const roots = collapseSelectedGroupMembers(selectedNodeIds, customNodes)
            .map((id) => customNodes.find((node) => node.id === id)).filter((node) => node?.isGroup);
        document.getElementById("saveLayoutTemplateButton").disabled = !isEditableView() || roots.length !== 1;
    }

    function saveSelectedLayoutTemplate() {
        const roots = collapseSelectedGroupMembers(selectedNodeIds, customNodes)
            .map((id) => customNodes.find((node) => node.id === id)).filter((node) => node?.isGroup);
        if (!isEditableView() || roots.length !== 1) return false;
        const root = roots[0];
        const name = window.prompt("Name this reusable layout", root.label || "Reusable layout")?.trim().slice(0, 80);
        if (!name) return false;
        const included = new Set([root.id, ...groupDescendantIds(root.id, customNodes)]);
        const graph = normalizeBoardGraph({
            nodes: customNodes.filter((node) => included.has(node.id)).map((node) => ({ ...node, ...(positions.get(node.id) || {}) })),
            edges: customEdges.filter((edge) => included.has(edge.from) && included.has(edge.to))
        });
        if (!graph) return false;
        try {
            const library = reusableLayouts().filter((item) => item.name.toLocaleLowerCase() !== name.toLocaleLowerCase());
            library.unshift({ name, rootId: root.id, graph });
            localStorage.setItem(reusableLayoutsKey, JSON.stringify(library));
            refreshReusableLayouts(name);
            selectionHint.textContent = `Saved “${name}” as a reusable layout.`;
            return true;
        } catch (_) {
            selectionHint.textContent = "Browser storage could not save this layout.";
            return false;
        }
    }

    function insertReusableLayout() {
        const name = document.getElementById("savedLayoutTemplates").value;
        const template = reusableLayouts().find((item) => item.name === name);
        const graph = normalizeBoardGraph(template?.graph);
        if (!graph || !isEditableView()) return false;
        const rootId = graph.nodes.some((node) => node.id === template.rootId && node.isGroup)
            ? template.rootId : graph.nodes.find((node) => node.isGroup)?.id;
        if (!rootId) return false;
        diagramClipboard = { nodes: graph.nodes, edges: graph.edges, rootIds: [rootId], pasteMode: "viewport" };
        pasteSequence = 0;
        updateCustomButtons();
        return pasteCopiedObjects();
    }

    function readPublishedView(view) {
        const key = publishedStorageKey(view);
        const stored = readStorage(key);
        const current = normalizeBoardGraph(stored);
        if (current) {
            const restored = view === "er" ? restoreErBoard(stored, current, key) : restoreFlowQueryTypes(current);
            restored.canvasOrigin = storedGraphOrigin(stored);
            return restored;
        }
        const legacySource = readStorage(`querycanvas.views.v1.${boardKey}`)?.[view];
        const legacy = restoreFlowQueryTypes(normalizeBoardGraph(legacySource), view);
        if (!legacy) return null;
        if (analysis?.dialect?.toLowerCase() !== "oracle") {
            return view === "er" ? restoreErBoard(legacySource, legacy, key) : legacy;
        }
        const dual = legacy.nodes.filter((node) => node.type === "TABLE" && tableKey(node.label) === "dual");
        if (view === "flow" && dual.length <= 1) return legacy;
        const removed = new Set(dual.map((node) => node.id));
        const pruned = normalizeBoardGraph({ nodes: legacy.nodes.filter((node) => !removed.has(node.id)), edges: legacy.edges });
        if (view === "er" && !pruned.nodes.length && removed.size) return null;
        return view === "er" ? restoreErBoard(legacySource, pruned, key) : pruned;
    }

    function restoreNodeOrigin(node, match) {
        if (!match.origin || node.shape !== match.shape) return;
        if (node.label === match.label && (!node.origin || isReferencedOrigin(node.origin) || match.origin === "metadata-unavailable")) {
            node.origin = match.origin;
        } else if (!node.origin) {
            node.origin = match.origin === "query" ? "query" : "unverified";
        }
    }

    function restoreFlowQueryTypes(graph, view = "flow") {
        if (view !== "flow" || !graph || !analysis?.nodes?.length) return graph;
        const generated = new Map(analysis.nodes.map((node) => [node.id, node]));
        for (const node of graph.nodes) {
            const match = generated.get(node.id);
            if (!match) continue;
            // Match old CTE-shaped snapshots to their generated SQL identity even when a user renamed the card.
            if (node.type === "CTE" && node.shape === "cte" && legacyQueryDetails.has(node.detail)
                && match.type !== "CTE" && queryNodeTypes.has(match.type)) {
                node.type = match.type;
                node.detail = match.detail || node.detail;
            }
            if (match.type !== node.type) continue;
            restoreNodeOrigin(node, match);
            const sameLabel = match.label === node.label;
            if (!sameLabel) continue;
            if (!node.catalog_columns?.length && match.catalog_columns?.length) {
                node.catalog_columns = [...match.catalog_columns];
            }
            // A generated ID can be reused after changes to the analyzer. Match the SQL detail
            // before adding lineage to an old snapshot, and leave its layout and styling intact.
            if (match.detail !== node.detail) continue;
            for (const key of ["used_columns", "column_inputs", "column_mappings"]) {
                if (!node[key] && Array.isArray(match[key])) node[key] = match[key];
            }
            if (!match.projection_fields?.length) continue;
            if (!node.projection_fields?.length) {
                node.projection_fields = match.projection_fields;
            } else if (node.projection_fields.some((field) => !field.sources)) {
                const fieldKey = ({ name, expression }) => JSON.stringify([name, expression]);
                const generatedFields = new Map(match.projection_fields.map((field) => [fieldKey(field), field]));
                node.projection_fields = node.projection_fields.map((field) => {
                    const sources = generatedFields.get(fieldKey(field))?.sources;
                    return !field.sources && sources ? { ...field, sources } : field;
                });
            }
        }
        return graph;
    }

    function restoreGraphProvenance(graph, view) {
        if (!graph || !analysis?.nodes?.length) return graph;
        const generated = new Map(generatedGraphForView(view).nodes.map((node) => [node.id, node]));
        for (const node of graph.nodes) {
            const match = generated.get(node.id);
            if (!match || match.type !== node.type || match.shape !== node.shape) continue;
            restoreNodeOrigin(node, match);
            if (match.label === node.label && !node.catalog_columns?.length && match.catalog_columns?.length) {
                node.catalog_columns = [...match.catalog_columns];
            }
        }
        return graph;
    }

    function flowColumnsDisplay(node, { showAll = false } = {}) {
        if (!node.columns?.length || !(node.type === "TABLE" || node.type === "VIEW" || queryNodeTypes.has(node.type))) return null;
        const isCatalogTable = node.origin === "database" && node.catalog_columns?.length;
        const primaryColumns = isCatalogTable ? node.catalog_columns : node.columns;
        const visibleColumns = isCatalogTable || showAll ? primaryColumns : primaryColumns.slice(0, 5);
        const usedColumns = (node.used_columns || []).filter((column) => column !== "*");
        const usedSet = new Set(usedColumns);
        const list = visibleColumns.includes("*") ? "all columns (*)" : visibleColumns.map((column) =>
            `${column}${isCatalogTable && usedSet.has(column) ? " ✓" : ""}`).join(", ");
        const columnLabel = node.origin === "database" ? "Oracle columns"
            : node.origin === "query" ? "Query columns" : isReferencedOrigin(node.origin) ? "Referenced columns" : "Columns";
        let summary = `${columnLabel}: ${list}${!isCatalogTable && primaryColumns.length > visibleColumns.length ? `, +${primaryColumns.length - visibleColumns.length}` : ""}`;
        const usageLabel = node.origin === "query" ? "Used downstream" : "Columns used";
        const usedCount = isCatalogTable ? primaryColumns.filter((column) => usedSet.has(column)).length : usedColumns.length;
        const usageTitle = usedColumns.length || (isCatalogTable && Array.isArray(node.used_columns))
            ? `${usageLabel} · ${isCatalogTable ? `${usedCount} of ${primaryColumns.length}` : usedCount}` : "";
        const shownUsed = usedColumns.slice(0, 5);
        const usageRows = usageTitle ? [usageTitle, ...shownUsed] : [];
        if (usedColumns.length > shownUsed.length) usageRows.push(`+${usedColumns.length - shownUsed.length} more`);
        if (isCatalogTable) {
            const catalogSet = new Set(primaryColumns.map(tableKey));
            const unmatched = node.columns.filter((column) => column !== "*" && !catalogSet.has(tableKey(column)));
            if (unmatched.length) summary += ` · SQL references not in catalog: ${unmatched.slice(0, 2).join(", ")}${unmatched.length > 2 ? `, +${unmatched.length - 2}` : ""}`;
        }
        return { summary, usageRows };
    }

    function lineageMappings(node) {
        return node.projection_fields?.length
            ? node.projection_fields.map((field) => ({ output: field.name, sources: field.sources || [] }))
            : node.column_mappings || [];
    }

    function flowColumnLineageDisplay(node) {
        const mappings = lineageMappings(node).filter((mapping) => mapping.sources?.length);
        const inputs = node.column_inputs || [];
        const rows = mappings.length
            ? mappings.slice(0, 4).map(({ output, sources }) => `${output} ← ${[...new Set(sources.map(({ label }) => label))].join(", ")}`)
            : [...new Set(inputs.map(({ label }) => label))].slice(0, 4);
        if (!rows.length) return null;
        const total = mappings.length || new Set(inputs.map(({ label }) => label)).size;
        return {
            title: mappings.length ? "Output ← source columns" : "Source columns used here",
            rows,
            more: total > rows.length ? `+${total - rows.length} more in Inspector` : ""
        };
    }

    function sizeOracleFlowNode(node) {
        const display = flowColumnsDisplay(node);
        const lineage = flowColumnLineageDisplay(node);
        if (!display?.usageRows.length && !lineage && !node.catalog_columns?.length) return node;
        const width = node.width || 300;
        const fontSize = node.fontSize || 12;
        const charactersPerLine = Math.max(12, Math.floor((width - 48) / (fontSize * 0.66)));
        const lineCount = (text) => Math.max(1, Math.ceil([...text].length / charactersPerLine));
        const highlightedRows = [...(display?.usageRows || []), ...(lineage ? [lineage.title, ...lineage.rows.map((row) => clippedText(row, 150)), lineage.more].filter(Boolean) : [])];
        const rowHeight = highlightedRows.reduce((total, row) => total + lineCount(row) * fontSize * 1.45 + 11, 0);
        const summaryHeight = display ? lineCount(display.summary) * fontSize * 1.6 + 18 : 0;
        const baseHeight = node.type === "OPERATION" || node.origin ? 123 : 100;
        const height = Math.min(16000, Math.max(node.height || 0, Math.ceil(baseHeight + summaryHeight + rowHeight)));
        return { ...node, width, height };
    }

    function isFlowCard(node, view) {
        return view === "flow" && !node.isGroup && ["strong-entity", "weak-entity", "view", "operation", "cte", "note"].includes(node.shape);
    }

    function flowCardSize(node, expanded = expandedFlowNodes.has(node.id)) {
        const width = node.width || 300;
        if (!expanded) return { width, height: node.origin ? 144 : 124 };
        const rowCount = (node.used_columns?.length || 0) + (node.projection_fields?.length || node.column_mappings?.length || node.column_inputs?.length || 0);
        const detailLines = Math.ceil(String(node.detail || "").length / 60);
        const catalogLines = Math.ceil((node.catalog_columns || []).join(", ").length / 52);
        return { width: Math.max(width, 360), height: Math.min(420, 168 + rowCount * 22 + (detailLines + catalogLines) * 17) };
    }

    function populateFlowNodeExtra(node, extra, card) {
        const traceRows = [];
        traceRowsByCard.set(card, traceRows);
        const add = (text, className, sources = []) => {
            const row = document.createElement("span");
            row.className = className;
            row.textContent = text;
            extra.append(row);
            if (sources.length) traceRows.push({ row, sources });
        };
        const columns = flowColumnsDisplay(node, { showAll: true });
        const used = (node.used_columns || []).filter((column) => column !== "*");
        for (const column of used) {
            const sources = ["TABLE", "VIEW"].includes(node.type) ? [{ table: node.label, column }] : [];
            add(column, "flow-used-column", sources);
        }
        if (columns?.summary && (!isReferencedOrigin(node.origin) || !used.length)) add(columns.summary, "flow-columns");
        const mappings = lineageMappings(node);
        if (mappings.length) {
            add("Output ← source columns", "flow-column-heading");
            for (const { output, sources } of mappings) {
                const labels = [...new Set(sources.map(({ label }) => label))];
                add(`${output} ← ${labels.join(", ") || "No resolved source"}`, "flow-column-lineage", sources);
            }
        } else if (node.column_inputs?.length) {
            add("Source columns used here", "flow-column-heading");
            const byLabel = new Map();
            for (const source of node.column_inputs) {
                if (!byLabel.has(source.label)) byLabel.set(source.label, []);
                byLabel.get(source.label).push(source);
            }
            for (const [label, sources] of byLabel) add(label, "flow-column-lineage", sources);
        }
        if (node.detail) {
            add(node.type === "OPERATION" ? "Step details" : "Details", "flow-column-heading");
            add(clippedText(node.detail, 12000), "flow-node-sql");
        }
        if (!extra.childElementCount) add("No additional SQL details", "flow-lineage-more");
    }

    function updateFlowDisclosure(node, extra, card, toggle) {
        const expanded = expandedFlowNodes.has(node.id);
        if (expanded && !extra.firstChild) populateFlowNodeExtra(node, extra, card);
        extra.hidden = !expanded;
        toggle.textContent = expanded ? "−" : "+";
        toggle.setAttribute("aria-expanded", String(expanded));
        toggle.setAttribute("aria-label", `${expanded ? "Collapse" : "Expand"} details for ${node.label}`);
        toggle.title = expanded ? "Collapse details" : "Expand details";
    }

    function refreshInspectionLayout() {
        if (activeView === "flow" && inspectionLayout !== Boolean(columnTrace || expandedFlowNodes.size)) {
            renderGraph("flow", { preserveInteraction: true });
        }
    }

    function setLineagePanelOpen(open) {
        const expanded = open && !toggleLineageButton.hidden;
        toggleLineageButton.setAttribute("aria-expanded", String(expanded));
        lineageToolbar.hidden = !expanded;
    }

    function resetLineageToolbar() {
        if (!lineageToolbar) return;
        const sources = activeView === "flow" && analysis?.dialect === "Oracle"
            ? activeNodes.filter((node) => ["TABLE", "VIEW"].includes(node.type)) : [];
        const tables = sources.filter((node) => node.used_columns?.some((column) => column !== "*"));
        toggleLineageButton.hidden = !sources.length;
        setLineagePanelOpen(toggleLineageButton.getAttribute("aria-expanded") === "true");
        lineageTable.disabled = !tables.length;
        lineageTable.replaceChildren(new Option("Choose a source", ""), ...tables.map((node) => new Option(node.label, node.id)));
        if (tables.length === 1) lineageTable.value = tables[0].id;
        updateLineageColumns();
    }

    function updateLineageColumns() {
        const table = activeNodeById.get(lineageTable.value);
        const columns = [...new Set(table?.used_columns || [])].filter((column) => column !== "*");
        lineageColumn.replaceChildren(new Option("Choose a column", ""), ...columns.map((column) => new Option(column, column)));
        lineageColumn.disabled = !columns.length;
        columnTrace = null;
        nextLineageButton.disabled = true;
        updateTraceExpansionButton();
        clearLineageButton.disabled = true;
        const unresolvedStar = activeNodes.some((node) => node.type === "QUERY RESULT" && node.columns?.includes("*"));
        lineageStatus.textContent = lineageTable.disabled
            ? (unresolvedStar ? "Analyze with Oracle metadata to see the individual columns in *." : "No source columns resolved for this query.")
            : "Choose a source column to highlight its uses.";
    }

    function sourceMatchesTrace(source, table, column) {
        return source.table === table && source.column === column;
    }

    function expandableTraceSteps() {
        return (columnTrace?.stepIds || []).filter((id) => isFlowCard(activeNodeById.get(id), activeView));
    }

    function updateTraceExpansionButton() {
        if (!expandTraceMatchesButton) return;
        const steps = expandableTraceSteps();
        expandTraceMatchesButton.disabled = !steps.length;
        expandTraceMatchesButton.textContent = steps.length && steps.every((id) => expandedFlowNodes.has(id))
            ? "Collapse matches" : "Expand matches";
    }

    function startColumnTrace() {
        const table = activeNodeById.get(lineageTable.value);
        const column = lineageColumn.value;
        if (!table || !column) {
            updateLineageColumns();
            clearGraphSelection();
            return;
        }
        const matches = (source) => sourceMatchesTrace(source, table.label, column);
        const stepIds = activeNodes.filter((node) => node.id !== table.id && (
            node.column_inputs?.some(matches) || lineageMappings(node).some((mapping) => mapping.sources?.some(matches))
        )).map((node) => node.id);
        columnTrace = { tableId: table.id, table: table.label, column, stepIds, nodeIds: new Set([table.id, ...stepIds]), index: -1 };
        nextLineageButton.disabled = !stepIds.length;
        clearLineageButton.disabled = false;
        lineageStatus.textContent = stepIds.length
            ? `${table.label}.${column} · ${stepIds.length} ${stepIds.length === 1 ? "step" : "steps"}`
            : `${table.label}.${column} · No resolved successor uses`;
        refreshInspectionLayout();
        sortTraceSteps();
        updateTraceExpansionButton();
        revealLineageNode(table.id);
    }

    function sortTraceSteps() {
        if (!columnTrace) return;
        const { stepIds, index } = columnTrace;
        const currentId = stepIds[index];
        stepIds.sort((left, right) => {
            const a = positions.get(left), b = positions.get(right);
            return flowOrientation === "vertical" ? a.y - b.y || a.x - b.x : a.x - b.x || a.y - b.y;
        });
        columnTrace.index = stepIds.indexOf(currentId);
        if (currentId) showTraceStep(currentId);
    }

    function showTraceStep(id) {
        const { table, column, index, stepIds } = columnTrace;
        lineageStatus.textContent = `${table}.${column} · Use ${index + 1} of ${stepIds.length} · ${activeNodeById.get(id).label}`;
    }

    function revealLineageNode(id) {
        const node = activeNodeById.get(id);
        focusFlowCard(id);
        if (node) selectNode(node, null, { focus: false });
        revealTracedRow(id);
    }

    function focusFlowCard(id) {
        const point = positions.get(id);
        if (!point) return;
        if (!minimapCollapsed) document.getElementById("minimapToggle").click();
        if (zoom < 0.8) setCanvasZoom(0.8);
        const { width, height } = canvasNodeDimensions(id);
        viewport.scrollTo({
            left: point.x * zoom - Math.max(16, (viewport.clientWidth - width * zoom) / 2),
            top: point.y * zoom - Math.max(16, (viewport.clientHeight - height * zoom) / 2)
        });
        drawCanvasWindow();
    }

    function revealTracedRow(id) {
        const details = nodeElements.get(id)?.querySelector(".diagram-node-extra:not([hidden])");
        const row = details?.querySelector(".is-traced-column");
        if (!row) return;
        const detailBounds = details.getBoundingClientRect();
        const rowBounds = row.getBoundingClientRect();
        if (rowBounds.top < detailBounds.top || rowBounds.bottom > detailBounds.bottom) {
            details.scrollTop += (rowBounds.top - detailBounds.top) / zoom;
        }
    }

    function setCustomBoard(graph) {
        customNodes = graph?.nodes || [];
        customEdges = graph?.edges || [];
    }

    function stringifyBoardStorage(board, imageSources = null) {
        const defaults = { opacity: 100, layoutMode: "free", layoutColumns: 2, layoutGap: 24, layoutPadding: 28 };
        const compact = (record, isEdge) => {
            const result = {};
            for (const key of Object.keys(record)) {
                const value = record[key];
                // Undo can retain immutable strings by reference. Files and saved
                // drafts still embed every image so they can be reopened anywhere.
                if (imageSources && !isEdge && key === "imageSrc" && value) {
                    imageSources.set(record.id, value);
                    continue;
                }
                // Explicit null means automatic sizing. Missing fields denote legacy frames.
                if (key === "layoutMinWidth" || key === "layoutMinHeight") {
                    result[key] = value;
                    continue;
                }
                if (value == null || value === "" || value === defaults[key]) continue;
                if (value === false && key !== "arrowStart" && key !== "arrowEnd") continue;
                if (key === "columns" && !value.length) continue;
                if (isEdge && key === "detail" && value === record.label) continue;
                result[key] = value;
            }
            return result;
        };
        return JSON.stringify({
            ...board,
            nodes: board.nodes.map((node) => compact(node, false)),
            edges: board.edges.map((edge) => compact(edge, true))
        });
    }

    function currentCanvasSnapshot() {
        return stringifyBoardStorage({ nodes: customNodes, edges: customEdges });
    }

    function canvasOriginForBoard(key = boardStorageKey()) {
        if (!canvasOriginsByBoard.has(key)) {
            const origin = { x: 0, y: 0 };
            canvasOriginsByBoard.set(key, { current: origin, saved: origin });
        }
        return canvasOriginsByBoard.get(key);
    }

    function storedGraphOrigin(graph) {
        const { x, y } = graph?.canvasOrigin || {};
        return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : { x: 0, y: 0 };
    }

    function stringifyGraphRevision(graph) {
        const origin = storedGraphOrigin(graph);
        const position = (value, offset) => Number.isFinite(value) ? Math.round((value - offset) * 10000) / 10000 : value;
        return stringifyBoardStorage({
            ...graph,
            canvasOrigin: undefined,
            nodes: graph.nodes.map((node) => ({ ...node, x: position(node.x, origin.x), y: position(node.y, origin.y) })),
        });
    }

    function canvasHistoryEntry() {
        const sources = new Map();
        const snapshot = stringifyBoardStorage({ nodes: customNodes, edges: customEdges }, sources);
        return { snapshot, sources, origin: canvasOriginForBoard().current };
    }

    function rememberCanvasChange() {
        const key = boardStorageKey();
        if (!canvasHistoryByBoard.has(key)) canvasHistoryByBoard.set(key, { undo: [], redo: [] });
        const history = canvasHistoryByBoard.get(key);
        const entry = canvasHistoryEntry();
        const previous = history.undo.at(-1);
        if (previous?.snapshot !== entry.snapshot || previous.origin !== entry.origin
            || previous.sources.size !== entry.sources.size
            || [...entry.sources].some(([id, src]) => previous.sources.get(id) !== src)) {
            history.undo.push(entry);
        }
        if (history.undo.length > 40) history.undo.shift();
        history.redo.length = 0;
    }

    function restoreCanvasHistory(action) {
        if (!isEditableView()) return;
        const history = canvasHistoryByBoard.get(boardStorageKey());
        const entry = history?.[action].pop();
        if (!entry) return;
        const origin = canvasOriginForBoard().current;
        history[action === "undo" ? "redo" : "undo"].push(canvasHistoryEntry());
        const board = JSON.parse(entry.snapshot);
        if (entry.sources.size) {
            for (const node of board.nodes) if (entry.sources.has(node.id)) node.imageSrc = entry.sources.get(node.id);
        }
        const graph = normalizeBoardGraph(board);
        const dx = origin.x - entry.origin.x;
        const dy = origin.y - entry.origin.y;
        if (dx || dy) {
            for (const node of graph.nodes) {
                if (Number.isFinite(node.x)) node.x += dx;
                if (Number.isFinite(node.y)) node.y += dy;
            }
        }
        setCustomBoard(graph);
        saveCustomBoard();
        refreshCanvasAtCurrentScroll();
    }

    function loadManualBoard() {
        if (driveBoard) return;
        const origin = canvasOriginForBoard(storageKey);
        origin.current = origin.saved;
        setCustomBoard(normalizeBoardGraph(readStorage(storageKey))
            || normalizeBoardGraph(readStorage("querycanvas.custom-board.v1")));
    }

    function saveCustomBoard({ refreshUi = true } = {}) {
        let saved = false;
        if (driveBoard) {
            driveBoardDirty = true;
            selectionHint.textContent = "Changes pending · Save to Drive";
            if (refreshUi) {
                showOverview();
                updateCustomButtons();
                updateEmptyState();
            }
            return false;
        }
        if (activeView === "er-edit") syncErAttributeOwners();
        try {
            const graph = { format: "querycanvas-board-v2", nodes: customNodes, edges: customEdges };
            const origin = canvasOriginForBoard();
            if (activeView === "er-edit") graph.erLayoutVersion = ER_LAYOUT_VERSION;
            if (isEditorView()) graph.canvasOrigin = origin.current;
            localStorage.setItem(boardStorageKey(), stringifyBoardStorage(graph));
            origin.saved = origin.current;
            saved = true;
            selectionHint.textContent = isEditorView() ? "Draft saved in this browser" : "Saved in this browser";
        } catch (error) {
            selectionHint.textContent = error.name === "QuotaExceededError"
                ? "This diagram exceeds browser storage. Export JSON to save a copy."
                : "Browser storage is unavailable";
        }
        if (refreshUi) {
            showOverview();
            updateCustomButtons();
            updateEmptyState();
        }
        return saved;
    }

    function saveAndSyncDiagram() {
        const kind = editorViewKind(activeView);
        const draftSaved = saveCustomBoard();
        if (!kind) return;
        const previous = savedViewOverrides[kind];
        const snapshot = normalizeBoardGraph({ nodes: customNodes.map((node) => ({ ...node, ...positions.get(node.id) })), edges: customEdges });
        if (kind === "er") snapshot.erLayoutVersion = ER_LAYOUT_VERSION;
        snapshot.canvasOrigin = canvasOriginForBoard().current;
        try {
            const serialized = stringifyBoardStorage(snapshot);
            localStorage.setItem(publishedStorageKey(kind), serialized);
            savedViewOverrides[kind] = snapshot;
            arrangedViewPositions.delete(kind);
            const status = kind === "er" ? "Saved · ER diagram updated" : "Saved · Query Flow updated";
            selectionHint.textContent = status;
            if (graphHistory) {
                const baseline = previous || boardWithLayout(generatedGraphForView(kind), kind);
                if (kind === "er" && !previous) baseline.erLayoutVersion = ER_LAYOUT_VERSION;
                const write = graphHistory.record({
                    boardKey, view: kind, snapshot: stringifyGraphRevision(snapshot), previous: stringifyGraphRevision(baseline),
                    author: reportShell.dataset.graphAuthor || null,
                }).catch(() => {
                    if (selectionHint.textContent === status && savedViewOverrides[kind] === snapshot) {
                        selectionHint.textContent = `${status} · Version history could not be saved`;
                    }
                });
                graphHistoryWrites.set(kind, write);
            }
        } catch (_) {
            selectionHint.textContent = draftSaved ? "Draft saved. Publishing failed in browser storage." : "Browser storage could not save these changes";
        }
        updateCustomButtons();
    }

    function setupGraphHistory() {
        const dialog = document.getElementById("graphHistoryDialog");
        if (!dialog) return;
        const open = document.getElementById("graphHistoryButton");
        const before = document.getElementById("graphHistoryBefore");
        const after = document.getElementById("graphHistoryAfter");
        const versions = document.getElementById("graphHistoryVersions");
        const output = document.getElementById("graphHistoryOutput");
        const title = document.getElementById("graphHistoryTitle");
        const formatDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
        let view;
        let request = 0;

        function versionOption(version) {
            const author = version.author || "Author unavailable";
            const time = formatDate.format(new Date(version.created_at));
            return new Option(`Version ${version.number} · ${author} · ${time}`, version.id);
        }

        async function compare() {
            const attempt = ++request;
            output.textContent = "Comparing saved diagrams…";
            try {
                const [earlier, later] = await Promise.all([
                    graphHistory.get(boardKey, view, before.value),
                    graphHistory.get(boardKey, view, after.value),
                ]);
                if (!dialog.open || attempt !== request) return;
                if (!earlier || !later) {
                    output.textContent = "One of these versions has expired. Reopen Graph history to refresh the list.";
                    return;
                }
                output.replaceChildren(window.QueryCanvasGraphComparison.render(earlier.snapshot, later.snapshot, {
                    beforeLabel: `Version ${earlier.number}`, afterLabel: `Version ${later.number}`,
                }));
            } catch (_) {
                if (dialog.open && attempt === request) output.textContent = "These versions could not be compared.";
            }
        }

        open.addEventListener("click", async () => {
            const attempt = ++request;
            view = editorViewKind(activeView) || activeView;
            title.textContent = `${view === "er" ? "ER diagram" : "Query flow"} history`;
            versions.hidden = true;
            output.textContent = "Loading saved versions…";
            dialog.showModal();
            try {
                await graphHistoryWrites.get(view);
                const rows = await graphHistory.list(boardKey, view);
                if (!dialog.open || attempt !== request) return;
                if (rows.length < 2) {
                    output.textContent = `Save changes in ${view === "er" ? "Edit ER" : "Edit flow"} to compare saved versions.`;
                    return;
                }
                before.replaceChildren(...rows.map(versionOption));
                after.replaceChildren(...rows.map(versionOption));
                before.value = rows[1].id;
                versions.hidden = false;
                compare();
            } catch (_) {
                if (dialog.open && attempt === request) output.textContent = "Saved diagram history could not be opened in this browser.";
            }
        });
        before.addEventListener("change", compare);
        after.addEventListener("change", compare);
        dialog.addEventListener("close", () => { request++; output.replaceChildren(); });
    }

    function graphForView(view) {
        if (view === "custom" || isEditableView(view)) {
            return {
                nodes: customNodes.map((node) => ({ ...node })),
                edges: customEdges.map((edge) => ({ ...edge }))
            };
        }
        if (savedViewOverrides[view]) {
            return {
                nodes: savedViewOverrides[view].nodes.map((node) => ({ ...node })),
                edges: savedViewOverrides[view].edges.map((edge) => ({ ...edge }))
            };
        }
        if (!analysis) return { nodes: [], edges: [] };

        if (view === "er") {
            const relationships = analysis.relationships || [];
            const tableColumns = analysis.table_columns || {};
            const relationOrigins = new Map(Object.entries(analysis.relation_origins || {}).map(([name, origin]) => [tableKey(name), origin]));
            const catalogColumns = new Map(Object.entries(analysis.catalog_columns || {}).map(([name, columns]) => [tableKey(name), columns]));
            const tableNames = [...new Set([
                ...(analysis.source_tables || []),
                ...(analysis.target_tables || []),
                ...relationships.flatMap((edge) => [edge.from, edge.to])
            ])];
            const tables = [...new Map(tableNames.map((name) => [tableKey(name), name])).values()];
            const idByName = new Map(tables.map((name, index) => [tableKey(name), `er-table-${index}`]));
            const columnLookup = new Map(Object.entries(tableColumns).map(([name, columns]) => [tableKey(name), columns]));
            const columnsForTable = (name) => {
                const referenced = columnLookup.get(tableKey(name)) || [];
                const catalog = relationOrigins.get(tableKey(name)) === "database"
                    ? catalogColumns.get(tableKey(name)) || [] : [];
                if (!catalog.length) return referenced;
                const catalogKeys = new Set(catalog.map(tableKey));
                return [...catalog, ...referenced.filter((column) => column !== "*" && !catalogKeys.has(tableKey(column)))];
            };
            const originForColumn = (name, column) => {
                const origin = relationOrigins.get(tableKey(name));
                if (origin !== "database") return origin === "query" ? "query" : "unverified";
                return (catalogColumns.get(tableKey(name)) || []).some((known) => tableKey(known) === tableKey(column))
                    ? "database" : "unverified";
            };
            const nodes = tables.map((name) => ({
                id: idByName.get(tableKey(name)), label: name, type: "TABLE", shape: "strong-entity",
                origin: relationOrigins.get(tableKey(name)) || "unverified",
                ...(catalogColumns.has(tableKey(name)) ? { catalog_columns: catalogColumns.get(tableKey(name)) } : {}),
                detail: (analysis.target_tables || []).includes(name)
                    ? "Target table"
                    : ({ cte: "Common table expression", subquery: "Inline view", lateral_subquery: "Lateral inline view",
                        source_expression: "Table expression", join_operand: "Combined join input" }[analysis.relation_kinds?.[name]] || "Source table"),
                columns: columnsForTable(name)
            }));
            const edges = [];
            for (const [name, info] of Object.entries(analysis.relation_details || {})) {
                const target = idByName.get(tableKey(name));
                if (!target || !Array.isArray(info.members)) continue;
                const memberNames = info.members.map((member) => member.alias || member.name).join(", ");
                const combined = nodes.find((node) => node.id === target);
                combined.detail = `Combined join input: ${memberNames}`;
                const sources = new Set(info.members.map((member) => idByName.get(tableKey(member.name))));
                for (const [index, source] of [...sources].entries()) {
                    if (source && source !== target) edges.push({
                        id: `er-operand-${target}-${index}`, from: source, to: target,
                        label: "input", type: "RELATIONSHIP", detail: combined.detail
                    });
                }
            }
            const relationshipCounts = new Map();
            for (const [tableIndex, name] of tables.entries()) {
                const entityId = idByName.get(tableKey(name));
                const columns = columnsForTable(name);
                for (const [columnIndex, column] of columns.entries()) {
                    const attributeId = `er-attribute-${tableIndex}-${columnIndex}`;
                    const isCatalogColumn = relationOrigins.get(tableKey(name)) === "database"
                        && (catalogColumns.get(tableKey(name)) || []).some((known) => tableKey(known) === tableKey(column));
                    nodes.push({
                        id: attributeId, label: column === "*" ? "All columns" : column, type: "NOTE",
                        shape: "attribute", entityId, origin: originForColumn(name, column),
                        ...(relationOrigins.get(tableKey(name)) === "database"
                            ? { catalog_columns: catalogColumns.get(tableKey(name)) || [] } : {}),
                        detail: `${isCatalogColumn ? "Oracle catalog column" : "Referenced column"} on ${name}`
                    });
                    edges.push({ id: `er-has-${tableIndex}-${columnIndex}`, from: entityId, to: attributeId, label: "has", type: "RELATIONSHIP", detail: `${name}.${column}` });
                }
            }
            relationships.forEach((edge, index) => {
                const fromId = idByName.get(tableKey(edge.from));
                const toId = idByName.get(tableKey(edge.to));
                if (!fromId || !toId) return;
                const signature = `${tableKey(edge.from)}|${tableKey(edge.to)}|${edge.join || "JOIN"}|${edge.label || edge.detail || ""}`;
                const occurrence = relationshipCounts.get(signature) || 0;
                relationshipCounts.set(signature, occurrence + 1);
                const relationId = `er-relationship-${index}-${occurrence}`;
                const joinKind = String(edge.join || "").trim().toUpperCase() || "JOIN";
                const isMerge = joinKind === "MERGE MATCH";
                const selfJoin = fromId === toId;
                const joinLabel = isMerge || /\b(JOIN|APPLY)$/.test(joinKind) ? joinKind : `${joinKind} JOIN`;
                const roles = selfJoin && edge.from_alias && edge.to_alias ? `${edge.from_alias} ↔ ${edge.to_alias}` : "";
                const conditionType = isMerge ? "Match condition" : edge.relationship_kind === "structural" ? "SQL join" : "Join condition";
                nodes.push({
                    id: relationId, label: selfJoin ? `SELF · ${joinLabel}` : joinLabel, type: "OPERATION", shape: "relationship",
                    detail: `${conditionType}\n${edge.detail || edge.label || "No condition supplied"}`
                });
                edges.push({ id: `er-rel-from-${index}`, from: fromId, to: relationId, label: roles || edge.label || "participates", type: "RELATIONSHIP", detail: edge.label || edge.detail || "Join endpoint" });
                if (!selfJoin) edges.push({ id: `er-rel-to-${index}`, from: toId, to: relationId, label: "participates", type: "RELATIONSHIP", detail: edge.label || edge.detail || "Join endpoint" });
            });
            return {
                nodes,
                edges
            };
        }

        const columnsByTable = new Map(Object.entries(analysis.table_columns || {}).map(([name, columns]) => [tableKey(name), columns]));
        return {
            nodes: (analysis.nodes || []).map((node) => sizeOracleFlowNode({
                ...node,
                shape: safeShape(node.shape, node.type),
                columns: node.columns?.length ? node.columns : node.type === "TABLE" ? (columnsByTable.get(tableKey(node.label)) || []) : []
            })),
            edges: (analysis.edges || []).map((edge, index) => ({
                id: `flow-${index}`, from: edge.from, to: edge.to,
                label: edge.label || "", type: edge.type || "FLOW", detail: edge.label || edge.type || "Data flows to the next step"
            }))
        };
    }

    function generatedGraphForView(view) {
        const saved = savedViewOverrides[view];
        savedViewOverrides[view] = null;
        try {
            return graphForView(view);
        } finally {
            savedViewOverrides[view] = saved;
        }
    }

    function erNodeSize(node) {
        return { width: Math.max(300, node.width || 0), height: Math.max(185, node.height || 0) };
    }

    function arrangeErGraph(nodes, edges, spacing = 1) {
        const entityShape = (node) => ["strong-entity", "weak-entity", "view"].includes(node.shape);
        const relationShape = (node) => ["relationship", "identifying-relationship"].includes(node.shape);
        const entities = nodes.filter(entityShape);
        const relationships = nodes.filter(relationShape);
        const placed = new Map();
        const ownerByAttribute = new Map();
        const byId = new Map(nodes.map((node) => [node.id, node]));
        for (const edge of edges) {
            const a = byId.get(edge.from);
            const b = byId.get(edge.to);
            if (!a || !b) continue;
            if (entityShape(a) && ER_ATTRIBUTE_SHAPES.has(b.shape)) ownerByAttribute.set(b.id, a.id);
            if (entityShape(b) && ER_ATTRIBUTE_SHAPES.has(a.shape)) ownerByAttribute.set(a.id, b.id);
        }
        const attributes = new Map();
        for (const node of nodes) {
            if (!ER_ATTRIBUTE_SHAPES.has(node.shape)) continue;
            const owner = ownerByAttribute.get(node.id) || node.entityId;
            if (!entityShape(byId.get(owner) || {})) continue;
            if (!attributes.has(owner)) attributes.set(owner, []);
            attributes.get(owner).push(node);
        }
        const place = (node, x, y) => placed.set(node.id, { ...node, x, y });
        const gap = 42 * spacing;
        const lanes = new Map();
        let x = 60;
        let entityBottom = 65;
        for (const entity of entities) {
            const owned = attributes.get(entity.id) || [];
            const width = Math.max(erNodeSize(entity).width, ...owned.map((node) => erNodeSize(node).width));
            lanes.set(entity.id, { x, width });
            place(entity, x + (width - erNodeSize(entity).width) / 2, 65);
            entityBottom = Math.max(entityBottom, 65 + erNodeSize(entity).height);
            x += width + 2 * gap;
        }
        const relationshipTop = entityBottom + gap;
        const relationshipRows = [];
        const parents = new Map();
        for (const edge of edges) {
            if (!placed.has(edge.from)) continue;
            if (!parents.has(edge.to)) parents.set(edge.to, []);
            parents.get(edge.to).push(placed.get(edge.from));
        }
        for (const node of relationships) {
            const inputs = parents.get(node.id) || [];
            const width = erNodeSize(node).width;
            const center = inputs.length
                ? inputs.reduce((sum, point) => sum + point.x + erNodeSize(point).width / 2, 0) / inputs.length
                : 60 + width / 2;
            const left = Math.max(60, center - width / 2);
            let row = relationshipRows.find((item) => item.items.every(({ x, width }) =>
                x + width + gap <= left || left + erNodeSize(node).width + gap <= x));
            if (!row) {
                row = { height: 0, items: [] };
                relationshipRows.push(row);
            }
            row.height = Math.max(row.height, erNodeSize(node).height);
            row.items.push({ node, x: left, width });
        }
        let attributesTop = relationshipTop;
        for (const row of relationshipRows) {
            for (const item of row.items) place(item.node, item.x, attributesTop);
            attributesTop += row.height + gap;
        }
        let bottom = attributesTop;
        for (const [owner, owned] of attributes) {
            let y = attributesTop;
            const lane = lanes.get(owner);
            for (const node of owned) {
                place(node, lane.x + (lane.width - erNodeSize(node).width) / 2, y);
                y += erNodeSize(node).height + 24 * spacing;
            }
            bottom = Math.max(bottom, y);
        }
        const extras = nodes.filter((node) => !placed.has(node.id));
        for (let index = 0; index < extras.length; index += 3) {
            let left = 60;
            const row = extras.slice(index, index + 3);
            for (const node of row) {
                place(node, left, bottom);
                left += erNodeSize(node).width + gap;
            }
            bottom += Math.max(...row.map((node) => erNodeSize(node).height)) + gap;
        }
        const result = nodes.map((node) => placed.get(node.id));
        return {
            nodes: result,
            width: Math.max(1120, ...result.map((node) => node.x + erNodeSize(node).width + 60)),
            height: Math.max(720, bottom + 60)
        };
    }

    function mergeGeneratedErJoins(board, generated) {
        const nodes = [...board.nodes];
        const edges = [...board.edges];
        const nodeIds = new Set(nodes.map((node) => node.id));
        const edgeIds = new Set(edges.map((edge) => edge.id));
        const existing = new Map(nodes.filter((node) => ["TABLE", "VIEW"].includes(node.type)).map((node) => [tableKey(node.label), node.id]));
        const modelNodes = new Map(generated.nodes.map((node) => [node.id, node]));
        if (!generated.nodes.some((node) => node.type === "TABLE" && existing.has(tableKey(node.label)))) return board;
        function relationEndpoints(graph) {
            const byId = new Map(graph.nodes.map((node) => [node.id, node]));
            const endpoints = new Map();
            for (const edge of graph.edges) {
                for (const [entity, other] of [[byId.get(edge.from), edge.to], [byId.get(edge.to), edge.from]]) {
                    if (!["TABLE", "VIEW"].includes(entity?.type)) continue;
                    if (!endpoints.has(other)) endpoints.set(other, new Set());
                    endpoints.get(other).add(tableKey(entity.label));
                }
            }
            return endpoints;
        }
        const savedEndpoints = relationEndpoints(board);
        const modelEndpoints = relationEndpoints(generated);
        const savedJoins = nodes.filter((node) => ["relationship", "identifying-relationship"].includes(node.shape));
        const usedJoins = new Set();
        function matchedJoin(node) {
            const expected = modelEndpoints.get(node.id) || new Set();
            const match = savedJoins.find((candidate) => {
                if (candidate.detail !== node.detail || usedJoins.has(candidate.id)) return false;
                const actual = savedEndpoints.get(candidate.id) || new Set();
                return (candidate.id === node.id || actual.size === expected.size) &&
                    [...actual].every((entity) => expected.has(entity));
            });
            if (match) usedJoins.add(match.id);
            return match?.id;
        }
        const mapped = new Map();
        const availableId = (ids, proposed) => {
            let id = proposed;
            for (let suffix = 2; ids.has(id); suffix++) id = `${proposed}-restored-${suffix}`;
            ids.add(id);
            return id;
        };
        const appendNode = (node) => {
            const id = availableId(nodeIds, node.id);
            nodes.push({ ...node, id });
            return id;
        };
        for (const node of generated.nodes) {
            if (node.type === "TABLE" && existing.has(tableKey(node.label))) mapped.set(node.id, existing.get(tableKey(node.label)));
            if (node.shape === "relationship") mapped.set(node.id, matchedJoin(node) || appendNode(node));
        }
        const joinLinks = generated.edges.filter((edge) => modelNodes.get(edge.to)?.shape === "relationship");
        const operandIds = new Set(joinLinks.map((edge) => edge.from));
        const operandLinks = generated.edges.filter((edge) => operandIds.has(edge.to) && edge.id.startsWith("er-operand-"));
        for (const edge of operandLinks) operandIds.add(edge.from);
        const existingLinks = new Set(edges.map((edge) => JSON.stringify([edge.from, edge.to])));
        for (const edge of [...joinLinks, ...operandLinks]) {
            if (!mapped.has(edge.from)) mapped.set(edge.from, appendNode(modelNodes.get(edge.from)));
            const from = mapped.get(edge.from);
            const to = mapped.get(edge.to);
            const key = JSON.stringify([from, to]);
            if (!to || existingLinks.has(key)) continue;
            existingLinks.add(key);
            edges.push({ ...edge, id: availableId(edgeIds, edge.id), from, to });
        }
        // Populate columns only for entities introduced by this repair.
        for (const edge of generated.edges) {
            const from = mapped.get(edge.from);
            const node = modelNodes.get(edge.to);
            if (!from || !operandIds.has(edge.from) || !ER_ATTRIBUTE_SHAPES.has(node?.shape)) continue;
            if (existing.has(tableKey(modelNodes.get(edge.from).label))) continue;
            const to = appendNode({ ...node, entityId: from });
            edges.push({ ...edge, id: availableId(edgeIds, edge.id), from, to });
        }
        return nodes.length === board.nodes.length && edges.length === board.edges.length ? board : { nodes, edges };
    }

    function restoreErBoard(stored, graph, key) {
        if (!analysis || !graph.nodes.length) return graph;
        graph = restoreGraphProvenance(graph, "er");
        if (stored?.erLayoutVersion === ER_LAYOUT_VERSION) return graph;
        const joined = mergeGeneratedErJoins(graph, generatedGraphForView("er"));
        const bounds = graph.nodes.map((node) => ({ x: node.x, y: node.y, ...erNodeSize(node) }));
        const overlaps = bounds.some(({ x, y, width, height }, index) =>
            !Number.isFinite(x) || !Number.isFinite(y) || bounds.slice(0, index).some((other) =>
                x < other.x + other.width && x + width > other.x &&
                y < other.y + other.height && y + height > other.y));
        let restored = joined;
        if (overlaps) {
            restored = { nodes: arrangeErGraph(joined.nodes, joined.edges).nodes, edges: joined.edges };
        } else if (joined.nodes.length > graph.nodes.length) {
            const left = Math.max(...bounds.map((box) => box.x + box.width));
            const added = arrangeErGraph(joined.nodes.slice(graph.nodes.length), joined.edges).nodes;
            restored = { nodes: graph.nodes.concat(added.map((node) => ({ ...node, x: node.x + left }))), edges: joined.edges };
        }
        try {
            localStorage.setItem(key, stringifyBoardStorage({ ...restored, erLayoutVersion: ER_LAYOUT_VERSION }));
        } catch (_) {
            // The repaired graph can still be used when browser storage is unavailable.
        }
        return restored;
    }

    function flowLevels(keyByNode, edges) {
        const keys = [...new Set(keyByNode.values())];
        const incoming = new Map(keys.map((key) => [key, 0]));
        const outgoing = new Map(keys.map((key) => [key, []]));
        let internalDependency = false;
        for (const edge of edges) {
            const from = keyByNode.get(edge.from);
            const to = keyByNode.get(edge.to);
            if (from === undefined || to === undefined || edge.from === edge.to) continue;
            if (from === to) {
                internalDependency = true;
                continue;
            }
            outgoing.get(from).push(to);
            incoming.set(to, incoming.get(to) + 1);
        }
        const levels = new Map(keys.map((key) => [key, 0]));
        const queue = keys.filter((key) => incoming.get(key) === 0);
        let cursor = 0;
        while (cursor < queue.length) {
            const source = queue[cursor++];
            for (const target of outgoing.get(source)) {
                levels.set(target, Math.max(levels.get(target), levels.get(source) + 1));
                incoming.set(target, incoming.get(target) - 1);
                if (incoming.get(target) === 0) queue.push(target);
            }
        }
        const cyclic = queue.length !== keys.length;
        if (cyclic) {
            const remainingLevel = Math.max(0, ...levels.values()) + 1;
            for (const key of keys) {
                if (incoming.get(key) > 0) levels.set(key, remainingLevel);
            }
        }
        return { levels, conflicts: cyclic || internalDependency };
    }

    function arrangeFlowGraph(nodes, edges, orientation, spacing = 1) {
        // Sibling SELECT expression cards share the level required by their
        // longest input, including subqueries that feed only one of the cards.
        const keysByProjection = new Map();
        let keyByNode = new Map(nodes.map((node) => {
            const group = node.projection_group;
            if (!group) return [node.id, node.id];
            if (!keysByProjection.has(group)) keysByProjection.set(group, Symbol());
            return [node.id, keysByProjection.get(group)];
        }));
        let { levels, conflicts } = flowLevels(keyByNode, edges);
        if (keysByProjection.size && conflicts) {
            // Authored links can turn original siblings into dependent cards.
            keyByNode = new Map(nodes.map((node) => [node.id, node.id]));
            ({ levels } = flowLevels(keyByNode, edges));
        }
        const grouped = new Map();
        for (const node of nodes) {
            const level = levels.get(keyByNode.get(node.id)) || 0;
            if (!grouped.has(level)) grouped.set(level, []);
            grouped.get(level).push(node);
        }
        const levelsInOrder = [...grouped.keys()].sort((a, b) => a - b);
        const vertical = orientation === "vertical";
        const laidOut = [];
        let primary = vertical ? 65 : 70;
        let width = 1120;
        let height = 620;
        for (const level of levelsInOrder) {
            let crossAxis = vertical ? 70 : 65;
            let levelSize = 0;
            for (const node of grouped.get(level)) {
                const nodeWidth = node.width || 300;
                const nodeHeight = node.height || 145;
                const x = vertical ? crossAxis : primary;
                const y = vertical ? primary : crossAxis;
                laidOut.push({ ...node, x, y });
                width = Math.max(width, x + nodeWidth + 70);
                height = Math.max(height, y + nodeHeight + 65);
                levelSize = Math.max(levelSize, vertical ? nodeHeight : nodeWidth);
                crossAxis += vertical ? nodeWidth + 65 * spacing : nodeHeight + 40 * spacing;
            }
            primary += levelSize + (vertical ? 60 : 90) * spacing;
        }
        return { nodes: laidOut, width, height };
    }

    function layoutGraph(nodes, edges, view, orientation = "horizontal", spacing = 1) {
        if (isEditableView(view)) {
            const layoutNodes = nodes.map((node, index) => ({
                ...node,
                x: Number.isFinite(node.x) ? node.x : 70 + (index % 3) * 330,
                y: Number.isFinite(node.y) ? node.y : 65 + Math.floor(index / 3) * 145
            }));
            return { nodes: layoutNodes, width: Math.max(1120, ...layoutNodes.map((node) => node.x + 330)), height: Math.max(680, ...layoutNodes.map((node) => node.y + 170)) };
        }
        if (isErView(view)) return arrangeErGraph(nodes, edges, spacing);
        return arrangeFlowGraph(nodes, edges, orientation, spacing);
    }

    function applyNodeAppearance(element, node, content) {
        const style = element.style;
        const fontFamily = safeFontFamily(node.fontFamily);
        const shape = element.dataset.shape;
        const svgOutline = ER_RELATIONSHIP_SHAPES.has(shape) || Object.hasOwn(angularShapePaths, shape);
        const fill = node.transparentFill ? "transparent" : node.fillColor;
        if (fill) {
            style.setProperty("--shape-fill", fill);
            style.setProperty("--relationship-fill", fill);
            element.dataset.customFill = "true";
        }
        if (node.strokeColor) {
            style.setProperty("--shape-stroke", node.strokeColor);
            style.setProperty("--relationship-stroke", node.strokeColor);
            element.dataset.customStroke = "true";
            if (!svgOutline) style.borderColor = node.strokeColor;
        }
        if (node.borderStyle) {
            style.setProperty("--shape-border-style", node.borderStyle);
            style.setProperty("--shape-stroke-dash", node.borderStyle === "dotted" ? "1 5" : node.borderStyle === "dashed" ? "7 5" : "none");
            element.dataset.borderStyle = node.borderStyle;
            if (!svgOutline) {
                style.borderStyle = node.borderStyle;
                if (shape === "text" && !node.strokeColor) style.borderColor = "var(--shape-stroke)";
            }
        }
        if (Number.isFinite(node.borderWidth)) {
            style.setProperty("--shape-stroke-width", `${node.borderWidth}px`);
            style.setProperty("--relationship-stroke-width", `${node.borderWidth}px`);
            style.setProperty("--shape-inner-stroke-width", `${Math.max(1, node.borderWidth * .6)}px`);
            if (!svgOutline) style.borderWidth = `${node.borderWidth}px`;
        }
        if (Number.isFinite(node.borderRadius) && cornerRadiusShapes.has(shape)) {
            style.borderRadius = `${node.borderRadius}px`;
            style.setProperty("--shape-inner-radius", `${Math.max(0, node.borderRadius - 5)}px`);
        }
        if (node.shadow) element.dataset.shadow = node.shadow;
        if (Number.isFinite(node.contentPadding)) style.padding = `${node.contentPadding}px`;
        style.setProperty("--node-opacity", String((node.opacity ?? 100) / 100));
        if (node.textVertical && !node.isGroup) {
            if (ER_RELATIONSHIP_SHAPES.has(shape)) {
                style.alignItems = { top: "start", middle: "center", bottom: "end" }[node.textVertical];
            } else {
                style.justifyContent = { top: "flex-start", middle: "center", bottom: "flex-end" }[node.textVertical];
            }
            content.style.marginBlock = "0";
        }
        if (node.textColor) element.dataset.customText = "true";
        if (fontFamily) content.style.fontFamily = fontFamily;
        if (node.textAlign) {
            content.style.textAlign = node.textAlign;
            content.style.alignItems = node.textAlign === "center" ? "center" : node.textAlign === "right" ? "flex-end" : "flex-start";
        }
        const decoration = [
            node.textUnderline || node.shape === "key-attribute" ? "underline" : "",
            node.textStrike ? "line-through" : ""
        ].filter(Boolean).join(" ");
        for (const label of content.children) {
            if (node.textColor) label.style.color = node.textColor;
            if (fontFamily) label.style.fontFamily = fontFamily;
            if (node.fontSize) label.style.fontSize = `${node.fontSize}px`;
            if (node.fontWeight) label.style.fontWeight = node.fontWeight;
            if (Number.isFinite(node.letterSpacing)) label.style.letterSpacing = `${node.letterSpacing}px`;
            if (Number.isFinite(node.lineHeight)) label.style.lineHeight = node.lineHeight;
            if (node.textItalic) label.style.fontStyle = "italic";
            if (decoration) label.style.textDecorationLine = decoration;
            if (node.textAlign) label.style.textAlign = node.textAlign;
        }
    }

    function createSvgElement(name, attrs = {}) {
        const element = document.createElementNS(SVG_NS, name);
        for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
        return element;
    }

    function createRelationshipOutline(shape) {
        const outline = createSvgElement("svg", {
            class: "relationship-outline", viewBox: "0 0 100 100", preserveAspectRatio: "none", "aria-hidden": "true"
        });
        outline.appendChild(createSvgElement("polygon", {
            points: "50,0 100,50 50,100 0,50", "vector-effect": "non-scaling-stroke"
        }));
        if (shape === "identifying-relationship") {
            outline.appendChild(createSvgElement("polygon", {
                points: "50,7 93,50 50,93 7,50", fill: "none", "vector-effect": "non-scaling-stroke"
            }));
        }
        return outline;
    }

    function createAngularOutline(shape) {
        const outline = createSvgElement("svg", {
            class: "angular-outline", viewBox: "0 0 100 100", preserveAspectRatio: "none", "aria-hidden": "true"
        });
        for (const [index, path] of angularShapePaths[shape].entries()) {
            outline.appendChild(createSvgElement("path", {
                d: path, "vector-effect": "non-scaling-stroke", ...(index ? { fill: "none" } : {})
            }));
        }
        return outline;
    }

    function edgeRoute(edge, source, target, sourceSize, targetSize) {
        const { width: sourceWidth, height: sourceHeight } = sourceSize;
        const { width: targetWidth, height: targetHeight } = targetSize;
        const deltaX = (target.x + targetWidth / 2) - (source.x + sourceWidth / 2);
        const deltaY = (target.y + targetHeight / 2) - (source.y + sourceHeight / 2);
        const flexible = edge.lineRoute || isEditableView() || isErView() || edge.type === "RELATIONSHIP"
            || (activeView === "flow" && (savedViewOverrides.flow || arrangedViewPositions.has("flow") || flowOrientation === "vertical"));
        if (flexible && Math.abs(deltaY) > Math.abs(deltaX) * 0.72) {
            const sx = source.x + sourceWidth / 2;
            const sy = source.y + (deltaY >= 0 ? sourceHeight : 0);
            const tx = target.x + targetWidth / 2;
            const ty = target.y + (deltaY >= 0 ? 0 : targetHeight);
            if (edge.lineRoute === "straight") return { sx, sy, tx, ty, path: `M ${sx} ${sy} L ${tx} ${ty}` };
            if (edge.lineRoute === "orthogonal") return { sx, sy, tx, ty, path: `M ${sx} ${sy} V ${(sy + ty) / 2} H ${tx} V ${ty}` };
            const bend = Math.max(45, Math.abs(ty - sy) * 0.42) * (deltaY >= 0 ? 1 : -1);
            return { sx, sy, tx, ty, path: `M ${sx} ${sy} C ${sx} ${sy + bend}, ${tx} ${ty - bend}, ${tx} ${ty}` };
        }
        const sourceInset = sourceSize.shape === "data" ? sourceWidth * 0.065 : 0;
        const targetInset = targetSize.shape === "data" ? targetWidth * 0.065 : 0;
        const sx = source.x + (deltaX >= 0 ? sourceWidth - sourceInset : sourceInset);
        const sy = source.y + sourceHeight / 2;
        const tx = target.x + (deltaX >= 0 ? targetInset : targetWidth - targetInset);
        const ty = target.y + targetHeight / 2;
        if (edge.lineRoute === "straight") return { sx, sy, tx, ty, path: `M ${sx} ${sy} L ${tx} ${ty}` };
        if (edge.lineRoute === "orthogonal") return { sx, sy, tx, ty, path: `M ${sx} ${sy} H ${(sx + tx) / 2} V ${ty} H ${tx}` };
        const bend = Math.max(55, Math.abs(tx - sx) * 0.42) * (deltaX >= 0 ? 1 : -1);
        return { sx, sy, tx, ty, path: `M ${sx} ${sy} C ${sx + bend} ${sy}, ${tx - bend} ${ty}, ${tx} ${ty}` };
    }

    const edgeHasArrow = (edge) => typeof edge.arrowEnd === "boolean" ? edge.arrowEnd : !isErView() && !["RELATIONSHIP", "LINE"].includes(edge.type);
    const edgeHasStartArrow = (edge) => edge.arrowStart === true;

    function createConnectorMarker(edge, id, color) {
        const scale = (edge.markerSize ?? 100) / 100;
        const marker = createSvgElement("marker", {
            id, markerWidth: 10 * scale, markerHeight: 8 * scale, viewBox: "0 0 10 8",
            refX: 9, refY: 4, orient: "auto-start-reverse", markerUnits: "strokeWidth", overflow: "visible"
        });
        const paths = {
            open: "M 1 1 L 9 4 L 1 7",
            diamond: "M 0 4 L 4.5 0 L 9 4 L 4.5 8 Z",
            circle: "M 9 4 A 4 4 0 1 1 1 4 A 4 4 0 1 1 9 4 Z",
            bar: "M 9 0 V 8"
        };
        const open = edge.markerShape === "open" || edge.markerShape === "bar";
        const markerPath = createSvgElement("path", {
            d: paths[edge.markerShape] || "M 0 0 L 9 4 L 0 8 Z",
            fill: open ? "none" : color,
            stroke: open ? color : "none",
            "stroke-width": 1.4, "stroke-linecap": "round", "stroke-linejoin": "round",
            opacity: (edge.lineOpacity ?? 100) / 100
        });
        marker.appendChild(markerPath);
        return marker;
    }

    function edgeStrokeOverrides(edge) {
        const pattern = { solid: "none", dashed: "9 6", dotted: "2 6" }[edge.lineStyle];
        const cap = edge.lineCap || (edge.lineStyle === "dotted" ? "round" : "");
        return {
            ...(pattern ? { "stroke-dasharray": pattern } : {}),
            ...(cap ? { "stroke-linecap": cap } : {}),
            ...(Number.isFinite(edge.lineOpacity) ? { "stroke-opacity": edge.lineOpacity / 100 } : {})
        };
    }

    function buildEdgeVisuals() {
        edgeVisuals = [];
        edgeVisualsByNode = new Map();
        visibleEdgeVisuals = new Set();
        const defs = createSvgElement("defs");
        const fragment = document.createDocumentFragment();
        fragment.appendChild(defs);
        const dark = document.documentElement.dataset.theme === "dark";
        const markers = new Map();

        initializeEdgeVisual = (visual) => {
            const { index: edgeIndex, edge } = visual;
            const arrowColor = edge.lineColor || (edge.type === "RELATIONSHIP" ? (dark ? "#d2aa68" : "#ac7a35") : dark ? "#788ba8" : "#91a4c2");
            const markerKey = JSON.stringify([arrowColor, edge.markerShape, edge.markerSize, edge.lineOpacity]);
            let arrowId = markers.get(markerKey);
            if (!arrowId && (edgeHasArrow(edge) || edgeHasStartArrow(edge))) {
                arrowId = `edgeArrow${edgeIndex}`;
                defs.append(createConnectorMarker(edge, arrowId, arrowColor));
                markers.set(markerKey, arrowId);
            }
            const path = createSvgElement("path", {
                class: `graph-edge${edge.type === "SUBQUERY" ? " edge-subquery" : ""}${edge.type === "OUTPUT" ? " edge-output" : ""}${edge.type === "RELATIONSHIP" ? " edge-relationship" : ""}`,
                "data-edge-id": edge.id || "",
                "pointer-events": "stroke",
                ...(edgeHasArrow(edge) ? { "marker-end": `url(#${arrowId})` } : {}),
                ...(edgeHasStartArrow(edge) ? { "marker-start": `url(#${arrowId})` } : {})
            });
            if (edge.lineColor) path.style.stroke = edge.lineColor;
            if (Number.isFinite(edge.lineWidth)) path.style.strokeWidth = `${edge.lineWidth}px`;
            for (const [property, value] of Object.entries(edgeStrokeOverrides(edge))) path.style.setProperty(property, value);
            path.addEventListener("click", (event) => {
                event.stopPropagation();
                selectEdge(edge);
            });
            if (isEditableView()) {
                path.addEventListener("dblclick", (event) => {
                    event.stopPropagation();
                    openEdgeDialog(edge);
                });
            }
            const visibleEdgeLabel = [edge.label, edge.cardinality].filter(Boolean).join(" · ");
            let label = null;
            if (visibleEdgeLabel) {
                label = createSvgElement("text", { class: "edge-label", "data-edge-id": edge.id || "", "pointer-events": "none" });
                label.textContent = visibleEdgeLabel.length > 32 ? `${visibleEdgeLabel.slice(0, 30)}…` : visibleEdgeLabel;
                if (edge.labelColor) label.style.fill = edge.labelColor;
                if (edge.labelFontFamily) label.style.fontFamily = edge.labelFontFamily;
                if (edge.labelFontSize) label.style.fontSize = `${edge.labelFontSize}px`;
                if (edge.labelFontWeight) label.style.fontWeight = edge.labelFontWeight;
                if (edge.labelItalic) label.style.fontStyle = "italic";
                label.style.textDecorationLine = [edge.labelUnderline ? "underline" : "", edge.labelStrike ? "line-through" : ""].filter(Boolean).join(" ");
                if (Number.isFinite(edge.labelHalo)) label.style.strokeWidth = `${edge.labelHalo}px`;
            }
            Object.assign(visual, { path, label });
        };
        for (const [index, edge] of activeEdges.entries()) {
            if (!positions.has(edge.from) || !positions.has(edge.to)) continue;
            const visual = { index, edge, path: null, label: null, minimapLine: null };
            edgeVisuals.push(visual);
            if (!windowedCanvas) {
                initializeEdgeVisual(visual);
                fragment.appendChild(visual.path);
                if (visual.label) fragment.appendChild(visual.label);
                visibleEdgeVisuals.add(visual);
            }
            for (const id of new Set([edge.from, edge.to])) {
                if (!edgeVisualsByNode.has(id)) edgeVisualsByNode.set(id, []);
                edgeVisualsByNode.get(id).push(visual);
            }
        }
        edgeLayer.replaceChildren(fragment);
        updateSelectionHighlight();
    }

    function canvasNodeDimensions(id, fallbackWidth = 250, fallbackHeight = 100) {
        const cached = nodeMeasurements.get(id);
        if (cached?.width && cached.height) return cached;
        const element = nodeElements.get(id);
        return {
            width: cached?.width || element?.offsetWidth || fallbackWidth,
            height: cached?.height || element?.offsetHeight || fallbackHeight,
            shape: element?.dataset.shape
        };
    }

    function scheduleViewportDraw(refreshGeometry = false) {
        if (!windowedCanvas) return;
        viewportGeometryDirty ||= refreshGeometry;
        if (!viewportFrame) viewportFrame = window.requestAnimationFrame(() => {
            viewportFrame = 0;
            const refresh = viewportGeometryDirty;
            viewportGeometryDirty = false;
            drawCanvasWindow(false, refresh);
        });
    }

    function drawCanvasWindow(showAll = false, refreshGeometry = showAll) {
        if (!windowedCanvas) return;
        const overscan = 180 / zoom;
        const left = viewport.scrollLeft / zoom - overscan;
        const top = viewport.scrollTop / zoom - overscan;
        const right = left + viewport.clientWidth / zoom + overscan * 2;
        const bottom = top + viewport.clientHeight / zoom + overscan * 2;
        const active = document.activeElement;
        const next = new Set();
        for (const id of nodeRenderOrder) {
            const { x, y } = positions.get(id);
            const { width, height } = canvasNodeDimensions(id);
            if (showAll || (x <= right && y <= bottom && x + width >= left && y + height >= top)
                || nodeMount(nodeElements.get(id))?.contains(active) || dragState?.id === id) next.add(id);
        }
        for (const id of visibleNodeIds) {
            if (!next.has(id)) nodeMount(nodeElements.get(id)).remove();
        }
        let previous = edgeLayer;
        for (const id of next) {
            const element = nodeElements.get(id) || createActiveNodeElement(activeNodeById.get(id));
            const mount = nodeMount(element);
            if (!visibleNodeIds.has(id)) {
                const point = positions.get(id);
                mount.style.left = `${point.x}px`;
                mount.style.top = `${point.y}px`;
                applyNodeSelectionState(id, element);
            }
            if (previous.nextElementSibling !== mount) canvas.insertBefore(mount, previous.nextElementSibling);
            previous = mount;
        }
        visibleNodeIds = next;

        const candidates = [];
        for (const visual of edgeVisuals) {
            const { from, to } = visual.edge;
            const a = positions.get(from);
            const b = positions.get(to);
            const as = canvasNodeDimensions(from);
            const bs = canvasNodeDimensions(to);
            const inWindow = showAll || (Math.min(a.x, b.x) <= right && Math.min(a.y, b.y) <= bottom
                && Math.max(a.x + as.width, b.x + bs.width) >= left && Math.max(a.y + as.height, b.y + bs.height) >= top);
            if (inWindow) candidates.push(visual);
        }
        // A hub can bring thousands of distant paths into a single view.
        // Prioritize links with nearby endpoints so the visible graph stays interactive.
        if (!showAll && candidates.length > 96) {
            const centerX = (left + right) / 2;
            const centerY = (top + bottom) / 2;
            const distance = (id) => {
                const { x, y } = positions.get(id);
                return Math.abs(centerX - x) + Math.abs(centerY - y);
            };
            const nearby = [];
            const crossing = [];
            for (const visual of candidates) {
                const { edge } = visual;
                if (edge.id === selectedEdgeId || (next.has(edge.from) && next.has(edge.to))) nearby.push(visual);
                else crossing.push(visual);
            }
            const closest = (items, limit) => {
                if (items.length <= limit) return items;
                const score = ({ edge }) => edge.id === selectedEdgeId ? -1 : distance(edge.from) + distance(edge.to);
                return items.map((visual) => ({ visual, score: score(visual) }))
                    .sort((a, b) => a.score - b.score || a.visual.index - b.visual.index)
                    .slice(0, limit).map(({ visual }) => visual);
            };
            candidates.splice(0, candidates.length, ...closest(nearby, 512), ...closest(crossing, 64));
        }
        const nextEdges = new Set(candidates);
        for (const visual of visibleEdgeVisuals) {
            if (!nextEdges.has(visual)) {
                visibleEdgeVisuals.delete(visual);
                visual.path.remove();
                visual.label?.remove();
            }
        }
        const entering = [];
        for (const visual of candidates) {
            if (!visibleEdgeVisuals.has(visual)) {
                visibleEdgeVisuals.add(visual);
                if (!visual.path) initializeEdgeVisual(visual);
                applyEdgeSelectionState(visual);
                edgeLayer.append(visual.path);
                if (visual.label) edgeLayer.append(visual.label);
                entering.push(visual);
            }
        }
        const clipLeft = showAll ? 0 : Math.max(0, Math.floor(left));
        const clipTop = showAll ? 0 : Math.max(0, Math.floor(top));
        const width = showAll ? canvasSize.width : Math.max(1, Math.ceil(right - clipLeft));
        const height = showAll ? canvasSize.height : Math.max(1, Math.ceil(bottom - clipTop));
        edgeLayer.style.inset = `${clipTop}px auto auto ${clipLeft}px`;
        edgeLayer.style.overflow = showAll ? "visible" : "hidden";
        edgeLayer.setAttribute("width", width);
        edgeLayer.setAttribute("height", height);
        edgeLayer.setAttribute("viewBox", `${clipLeft} ${clipTop} ${width} ${height}`);
        updateEdgeGeometry(refreshGeometry ? candidates : entering);
    }

    function revealCanvasNode(id) {
        if (windowedCanvas && !nodeElements.get(id)?.isConnected) {
            const point = positions.get(id);
            if (!point) return;
            const size = canvasNodeDimensions(id);
            viewport.scrollTo({
                left: (point.x + size.width / 2) * zoom - viewport.clientWidth / 2,
                top: (point.y + size.height / 2) * zoom - viewport.clientHeight / 2
            });
            drawCanvasWindow();
        }
        nodeElements.get(id)?.scrollIntoView({ block: "nearest", inline: "nearest" });
    }

    function visualEdgesForNodes(ids) {
        const visuals = new Set();
        for (const id of ids) {
            for (const visual of edgeVisualsByNode.get(id) || []) visuals.add(visual);
        }
        return visuals;
    }

    function updateEdges() {
        let visuals = visibleEdgeVisuals;
        if (dragState?.moved) {
            if (dragState.moveIds.length > visibleEdgeVisuals.size) {
                const moving = dragState.moving || new Set(dragState.moveIds);
                visuals = [...visibleEdgeVisuals].filter(({ edge }) => moving.has(edge.from) || moving.has(edge.to));
            } else {
                visuals = [...visualEdgesForNodes(dragState.moveIds)].filter((visual) => visibleEdgeVisuals.has(visual));
            }
        }
        updateEdgeGeometry(visuals);
        scheduleViewportDraw();
    }

    function updateEdgeGeometry(visuals) {
        const measured = new Map();
        const dimensions = (id) => {
            if (!measured.has(id)) measured.set(id, canvasNodeDimensions(id));
            return measured.get(id);
        };
        for (const { edge } of visuals) {
            dimensions(edge.from);
            dimensions(edge.to);
        }
        for (const { edge, path, label } of visuals) {
            const source = positions.get(edge.from);
            const target = positions.get(edge.to);
            if (!source || !target) continue;
            const { sx, sy, tx, ty, path: pathData } = edgeRoute(edge, source, target, measured.get(edge.from), measured.get(edge.to));
            path.setAttribute("d", pathData);
            if (label) {
                const anchor = Number.isFinite(edge.labelPosition)
                    ? path.getPointAtLength(path.getTotalLength() * edge.labelPosition / 100)
                    : { x: (sx + tx) / 2, y: (sy + ty) / 2 };
                label.setAttribute("x", anchor.x);
                label.setAttribute("y", anchor.y + (edge.labelOffset ?? -7));
            }
        }
    }

    function applyCanvasZoom() {
        if (!Number.isFinite(zoom) || zoom <= 0) zoom = 1;
        canvas.style.transform = `scale(${zoom})`;
        sizePanSurface();
        const level = document.getElementById("zoomLevel");
        if (level) level.textContent = `${Math.round(zoom * 100)}%`;
        scheduleMiniMapDraw();
        scheduleViewportDraw();
    }

    function sizePanSurface() {
        canvasFrame.style.width = `${Math.ceil(Math.max(canvasSize.width, panExtent.width) * zoom)}px`;
        canvasFrame.style.height = `${Math.ceil(Math.max(canvasSize.height, panExtent.height) * zoom)}px`;
    }

    function panCanvasTo(left, top) {
        const shiftX = left < 0 ? Math.ceil((viewport.clientWidth - left) / zoom) : 0;
        const shiftY = top < 0 ? Math.ceil((viewport.clientHeight - top) / zoom) : 0;
        if (shiftX || shiftY) {
            for (const [id, point] of positions) {
                positionCanvasNode(id, { x: point.x + shiftX, y: point.y + shiftY });
            }
            if (isEditableView()) {
                for (const node of customNodes) Object.assign(node, positions.get(node.id));
                const origin = canvasOriginForBoard();
                origin.current = { x: origin.current.x + shiftX, y: origin.current.y + shiftY };
            } else if (!inspectionLayout) {
                arrangedViewPositions.set(activeView, new Map(positions));
            }
            left += shiftX * zoom;
            top += shiftY * zoom;
            panState.left += shiftX * zoom;
            panState.top += shiftY * zoom;
            resizeCanvasToContents();
            updateEdges();
            updateMiniMap();
        }
        scrollCanvasTo(left, top, true);
    }

    function scrollCanvasTo(left, top, allowPanRoom = false) {
        const visibleWidth = viewport.clientWidth / zoom;
        const visibleHeight = viewport.clientHeight / zoom;
        const neededWidth = left / zoom + visibleWidth;
        const neededHeight = top / zoom + visibleHeight;
        let grew = false;
        if (neededWidth > Math.max(canvasSize.width, panExtent.width) - (allowPanRoom ? 1 : 0)) {
            panExtent.width = neededWidth + (allowPanRoom ? visibleWidth : 1);
            grew = true;
        }
        if (neededHeight > Math.max(canvasSize.height, panExtent.height) - (allowPanRoom ? 1 : 0)) {
            panExtent.height = neededHeight + (allowPanRoom ? visibleHeight : 1);
            grew = true;
        }
        if (grew) sizePanSurface();
        viewport.scrollTo({ left, top, behavior: "instant" });
    }

    function setCanvasZoom(nextZoom, focusX = viewport.clientWidth / 2, focusY = viewport.clientHeight / 2) {
        if (!Number.isFinite(zoom) || zoom <= 0) zoom = 1;
        const bounded = Number.isFinite(nextZoom) ? Math.max(0.25, Math.min(2.5, nextZoom)) : zoom;
        const worldX = (viewport.scrollLeft + focusX) / zoom;
        const worldY = (viewport.scrollTop + focusY) / zoom;
        zoom = bounded;
        applyCanvasZoom();
        viewport.scrollTo({ left: worldX * zoom - focusX, top: worldY * zoom - focusY });
    }

    function fitCanvasToView(minZoom = 0.25) {
        if (!activeNodes.length) {
            zoom = 1;
            applyCanvasZoom();
            viewport.scrollTo({ left: 0, top: 0 });
            return;
        }
        let left = Infinity, top = Infinity, right = 0, bottom = 0;
        for (const node of activeNodes) {
            const point = positions.get(node.id) || node;
            const { width, height } = canvasNodeDimensions(node.id);
            left = Math.min(left, point.x);
            top = Math.min(top, point.y);
            right = Math.max(right, point.x + width);
            bottom = Math.max(bottom, point.y + height);
        }
        const padding = 72;
        const availableWidth = Math.max(200, viewport.clientWidth - padding * 2);
        const availableHeight = Math.max(180, viewport.clientHeight - padding * 2);
        const minimumZoom = Number.isFinite(minZoom) ? Math.max(0.25, Math.min(1.35, minZoom)) : 0.25;
        const fittedZoom = Math.min(1.35, availableWidth / Math.max(1, right - left), availableHeight / Math.max(1, bottom - top));
        zoom = Number.isFinite(fittedZoom) ? Math.max(minimumZoom, fittedZoom) : 1;
        applyCanvasZoom();
        const contentWidth = (right - left) * zoom;
        const contentHeight = (bottom - top) * zoom;
        viewport.scrollTo({
            left: Math.max(0, left * zoom - (viewport.clientWidth - contentWidth) / 2),
            top: Math.max(0, top * zoom - (viewport.clientHeight - contentHeight) / 2),
            behavior: "smooth"
        });
    }

    function scheduleMiniMapDraw() {
        if (!minimapFrame) minimapFrame = window.requestAnimationFrame(drawMiniMap);
    }

    function updateMiniMap() {
        if (dragState?.moved) {
            if (windowedCanvas) minimapMovedNodes.add(dragState.id);
            else for (const id of dragState.moveIds) minimapMovedNodes.add(id);
        } else {
            minimapGraphDirty = true;
        }
        scheduleMiniMapDraw();
    }

    function buildMiniMapVisuals(edgesGroup, nodesGroup) {
        const edgeFragment = document.createDocumentFragment();
        const nodeFragment = document.createDocumentFragment();
        minimapNodeVisuals = new Map();
        if (windowedCanvas) {
            if (!minimapBitmap) {
                minimapBitmap = document.createElement("canvas");
                minimapBitmap.className = "minimap-raster";
                minimapBitmap.setAttribute("aria-hidden", "true");
                document.getElementById("minimapContent").prepend(minimapBitmap);
            }
            minimapBitmap.hidden = false;
            edgesGroup.replaceChildren();
            nodesGroup.replaceChildren();
            minimapVisualLayer = edgeLayer;
            return;
        }
        if (minimapBitmap) minimapBitmap.hidden = true;
        for (const visual of edgeVisuals) {
            visual.minimapLine = createSvgElement("line", {
                class: visual.edge.type === "RELATIONSHIP" ? "minimap-edge minimap-edge-er" : "minimap-edge"
            });
            edgeFragment.appendChild(visual.minimapLine);
        }
        for (const node of activeNodes) {
            const shape = node.shape || "";
            const color = miniMapNodeColor(node);
            let marker;
            let kind;
            if (shape.includes("attribute") || shape === "ellipse") {
                kind = "ellipse";
                marker = createSvgElement("ellipse", { rx: 5.5, ry: 3.5, fill: color });
            } else if (shape.includes("relationship") || shape === "decision") {
                kind = "diamond";
                marker = createSvgElement("polygon", { fill: color });
            } else if (shape === "frame") {
                kind = "frame";
                marker = createSvgElement("rect", { rx: 4, fill: "none", stroke: color, "stroke-width": 4, "stroke-dasharray": "10 8" });
            } else {
                kind = "node";
                marker = createSvgElement("rect", { width: 13, height: 7, rx: 2, fill: color });
            }
            minimapNodeVisuals.set(node.id, { marker, kind });
            nodeFragment.appendChild(marker);
        }
        edgesGroup.replaceChildren(edgeFragment);
        nodesGroup.replaceChildren(nodeFragment);
        minimapVisualLayer = edgeLayer;
    }

    function drawMiniMap() {
        minimapFrame = 0;
        const svg = document.getElementById("minimapSvg");
        const edgesGroup = document.getElementById("minimapEdges");
        const nodesGroup = document.getElementById("minimapNodes");
        const windowRect = document.getElementById("minimapWindow");
        if (!svg || !edgesGroup || !nodesGroup || !windowRect) return;
        if (minimapVisualLayer !== edgeLayer) {
            buildMiniMapVisuals(edgesGroup, nodesGroup);
            minimapGraphDirty = true;
        }
        if (windowedCanvas) {
            if (minimapGraphDirty && !dragState?.moved) {
                drawMiniMapBitmap(svg);
                minimapGraphDirty = false;
                minimapMovedNodes.clear();
            }
        } else if (minimapGraphDirty || minimapMovedNodes.size) {
            const ids = minimapGraphDirty ? [...minimapNodeVisuals.keys()] : minimapMovedNodes;
            const visuals = minimapGraphDirty ? edgeVisuals : visualEdgesForNodes(minimapMovedNodes);
            updateMiniMapGeometry(ids, visuals);
            minimapGraphDirty = false;
            minimapMovedNodes.clear();
        }
        const viewBox = `0 0 ${canvasSize.width} ${canvasSize.height}`;
        if (svg.getAttribute("viewBox") !== viewBox) svg.setAttribute("viewBox", viewBox);
        const viewWidth = Math.min(canvasSize.width, viewport.clientWidth / zoom);
        const viewHeight = Math.min(canvasSize.height, viewport.clientHeight / zoom);
        windowRect.setAttribute("x", String(Math.max(0, viewport.scrollLeft / zoom)));
        windowRect.setAttribute("y", String(Math.max(0, viewport.scrollTop / zoom)));
        windowRect.setAttribute("width", String(viewWidth));
        windowRect.setAttribute("height", String(viewHeight));
    }

    function miniMapNodeColor(node) {
        const shape = node.shape || "";
        if (shape.includes("attribute")) return "#50a69b";
        if (shape.includes("relationship")) return "#d5a644";
        if (node.type === "OPERATION") return "#8d72ca";
        return queryNodeTypes.has(node.type) ? "#65ac91" : "#7092d5";
    }

    function drawMiniMapBitmap(svg) {
        const width = Math.max(1, Math.round((svg.clientWidth || 200) * 2));
        const height = Math.max(1, Math.round((svg.clientHeight || 104) * 2));
        if (minimapBitmap.width !== width) minimapBitmap.width = width;
        if (minimapBitmap.height !== height) minimapBitmap.height = height;
        const ctx = minimapBitmap.getContext("2d");
        const sx = width / canvasSize.width;
        const sy = height / canvasSize.height;
        ctx.clearRect(0, 0, width, height);
        for (const kind of ["flow", "relation"]) {
            ctx.beginPath();
            ctx.strokeStyle = kind === "relation" ? "#b18a42" : "#8297ba";
            ctx.lineWidth = 1;
            for (const edge of activeEdges) {
                if ((edge.type === "RELATIONSHIP") !== (kind === "relation")) continue;
                const a = positions.get(edge.from);
                const b = positions.get(edge.to);
                if (!a || !b) continue;
                const as = canvasNodeDimensions(edge.from);
                const bs = canvasNodeDimensions(edge.to);
                ctx.moveTo((a.x + as.width / 2) * sx, (a.y + as.height / 2) * sy);
                ctx.lineTo((b.x + bs.width / 2) * sx, (b.y + bs.height / 2) * sy);
            }
            ctx.stroke();
        }
        for (const node of activeNodes) {
            const point = positions.get(node.id);
            if (!point) continue;
            const { width, height } = canvasNodeDimensions(node.id);
            const x = point.x * sx;
            const y = point.y * sy;
            if (node.isGroup) {
                ctx.strokeStyle = miniMapNodeColor(node);
                ctx.strokeRect(x, y, width * sx, height * sy);
            } else {
                ctx.fillStyle = miniMapNodeColor(node);
                ctx.fillRect(x, y, Math.max(1, 13 * sx), Math.max(1, 7 * sy));
            }
        }
    }

    function updateMiniMapGeometry(ids, visuals) {
        const nodeBoxes = new Map();
        const boxFor = (id) => {
            if (!nodeBoxes.has(id)) {
                const point = positions.get(id);
                if (!point) return null;
                const { width, height } = canvasNodeDimensions(id);
                nodeBoxes.set(id, { ...point, width, height, cx: point.x + width / 2, cy: point.y + height / 2 });
            }
            return nodeBoxes.get(id);
        };
        for (const { edge } of visuals) {
            boxFor(edge.from);
            boxFor(edge.to);
        }
        for (const id of ids) boxFor(id);
        for (const { edge, minimapLine } of visuals) {
            const a = nodeBoxes.get(edge.from);
            const b = nodeBoxes.get(edge.to);
            if (!a || !b || !minimapLine) continue;
            minimapLine.setAttribute("x1", a.cx);
            minimapLine.setAttribute("y1", a.cy);
            minimapLine.setAttribute("x2", b.cx);
            minimapLine.setAttribute("y2", b.cy);
        }
        for (const id of ids) {
            const visual = minimapNodeVisuals.get(id);
            const box = nodeBoxes.get(id);
            if (!visual || !box) continue;
            const { marker, kind } = visual;
            const { x, y, cx, cy, width, height } = box;
            if (kind === "ellipse") {
                marker.setAttribute("cx", cx);
                marker.setAttribute("cy", cy);
            } else if (kind === "diamond") {
                marker.setAttribute("points", `${cx},${cy - 6} ${cx + 7},${cy} ${cx},${cy + 6} ${cx - 7},${cy}`);
            } else {
                marker.setAttribute("x", x);
                marker.setAttribute("y", y);
                if (kind === "frame") {
                    marker.setAttribute("width", width);
                    marker.setAttribute("height", height);
                }
            }
        }
    }

    function centerMapAtPointer(event) {
        const svg = document.getElementById("minimapSvg");
        if (!svg) return;
        const rect = svg.getBoundingClientRect();
        const x = (event.clientX - rect.left) / rect.width * canvasSize.width;
        const y = (event.clientY - rect.top) / rect.height * canvasSize.height;
        viewport.scrollTo({
            left: x * zoom - viewport.clientWidth / 2,
            top: y * zoom - viewport.clientHeight / 2
        });
    }

    function canvasBoundsForNodes(ids, base = { width: 1120, height: 680 }) {
        let { width, height } = base;
        for (const id of ids) {
            const point = positions.get(id);
            if (!point) continue;
            const size = canvasNodeDimensions(id, 300, 120);
            width = Math.max(width, point.x + size.width + 36);
            height = Math.max(height, point.y + size.height + 40);
        }
        return { width, height };
    }

    function resizeCanvasToContents() {
        const moving = dragState?.moved ? dragState : null;
        if (moving && !moving.fixedBounds) {
            const movingIds = new Set(moving.moveIds);
            moving.fixedBounds = canvasBoundsForNodes([...positions.keys()].filter((id) => !movingIds.has(id)));
        }
        let { width, height } = canvasBoundsForNodes(moving?.moveIds || positions.keys(), moving?.fixedBounds);
        // Keep the scrollable area stable during a drag. Grow it in chunks and
        // measure its exact bounds when the pointer is released.
        if (moving) {
            width = width > canvasSize.width ? Math.ceil(width / 256) * 256 : canvasSize.width;
            height = height > canvasSize.height ? Math.ceil(height / 256) * 256 : canvasSize.height;
        }
        if (width === canvasSize.width && height === canvasSize.height) return;
        canvasSize = { width, height };
        canvas.style.width = `${width}px`;
        canvas.style.height = `${height}px`;
        if (edgeLayer && !windowedCanvas) {
            edgeLayer.setAttribute("width", String(width));
            edgeLayer.setAttribute("height", String(height));
            edgeLayer.setAttribute("viewBox", `0 0 ${width} ${height}`);
        }
        applyCanvasZoom();
    }

    function projectionDetails(fields) {
        if (!fields?.length) return "";
        const rows = fields.map(({ name, expression, sources }) => {
            const title = `<strong class="projection-field-name">${escapeHTML(name)}</strong>`;
            const sql = `<code class="projection-field-expression">${escapeHTML(clippedText(expression, 12000))}</code>`;
            const sourceLabels = normalizeLineageSources(sources).map((source) =>
                `${source.label}${source.alias ? ` (${source.alias})` : ""}`);
            const lineage = sourceLabels.length
                ? `<span class="projection-field-lineage">From ${escapeHTML(sourceLabels.join(", "))}</span>`
                : "";
            const longExpression = expression.length > 120 || expression.includes("\n");
            return `<li class="projection-field">${longExpression
                ? `<details><summary>${title}</summary>${sql}${lineage}</details>`
                : title + sql + lineage}</li>`;
        }).join("");
        return `<div class="detail-block"><h3>Output columns</h3><ul class="projection-fields" role="list">${rows}</ul></div>`;
    }

    function columnMappingDetails(mappings, title = "COLUMN LINEAGE") {
        if (!mappings?.length) return "";
        const rows = mappings.map((mapping) => {
            const sources = normalizeLineageSources(mapping.sources);
            const sourceText = sources.length ? sources.map((source) =>
                `${source.label}${source.alias ? ` (${source.alias})` : ""}`).join(", ") : "Constant or unresolved input";
            return `<li class="column-lineage-row"><strong>${escapeHTML(mapping.output)}</strong><span aria-hidden="true">←</span><span>${escapeHTML(sourceText)}</span></li>`;
        }).join("");
        return `<div class="detail-block"><h3>${escapeHTML(title)}</h3><ul class="column-lineage-list" role="list">${rows}</ul></div>`;
    }

    function showNodeDetails(node) {
        detailTitle.textContent = clippedText(node.label || "Graph node", 180);
        const nodeDetail = String(node.detail || "");
        const detailLimit = 12000;
        const detailNote = nodeDetail.length > detailLimit
            ? `<p class="detail-lead">Showing the first ${detailLimit.toLocaleString()} characters. The full expression remains in the analyzed SQL below.</p>`
            : "";
        const related = (edgeVisualsByNode.get(node.id) || []).map(({ edge }) => {
            const otherId = edge.from === node.id ? edge.to : edge.from;
            const other = activeNodeById.get(otherId);
            const direction = edge.from === node.id ? "→" : "←";
            return `${direction} ${other?.label || otherId}${edge.label ? ` · ${edge.label}` : ""}`;
        });
        const groupMembers = node.isGroup
            ? customNodes.filter((candidate) => candidate.parentGroupId === node.id).map((candidate) => `${candidate.isGroup ? "▣ " : ""}${candidate.label}`)
            : [];
        const outputColumns = projectionDetails(node.projection_fields);
        const columnMappings = !outputColumns ? columnMappingDetails(node.column_mappings) : "";
        const columnInputs = listBlock("SOURCE COLUMNS USED", (node.column_inputs || []).map((source) =>
            `${source.label}${source.alias ? ` (${source.alias})` : ""}`), Infinity);
        const origin = originLabels[node.origin] ? `<div class="detail-block"><h3>DATA SOURCE</h3><span class="diagram-origin-badge" data-origin="${escapeHTML(node.origin)}">${originLabels[node.origin]}</span><p class="detail-lead">${originDescriptions[node.origin]}</p></div>` : "";
        const catalogColumns = Array.isArray(node.catalog_columns) ? node.catalog_columns : [];
        const catalogSet = new Set(catalogColumns.map(tableKey));
        const queryOnlyColumns = (node.columns || []).filter((column) => !catalogSet.has(tableKey(column)));
        const columnDetails = node.origin === "database"
            ? `${listBlock("ORACLE COLUMNS", catalogColumns, Infinity)}${listBlock("SQL REFERENCES NOT IN CATALOG", queryOnlyColumns, Infinity)}`
            : node.origin === "query" ? listBlock("QUERY COLUMNS", node.columns || [])
                : node.columns?.length ? listBlock("REFERENCED COLUMNS", node.columns) : "";
        const canTrace = activeView === "flow" && toggleLineageButton && !toggleLineageButton.hidden && ["TABLE", "VIEW"].includes(node.type);
        const columns = (node.used_columns || []).filter((column) => column !== "*");
        const usedColumns = canTrace && columns.length
            ? `<div class="detail-block"><h3>Columns used · ${columns.length}</h3><div class="lineage-inspector-columns">${columns.map((column) =>
                `<button class="tool-button" type="button" data-trace-column="${escapeHTML(column)}" title="Trace ${escapeHTML(column)}">${escapeHTML(column)} ↗</button>`).join("")}</div></div>`
            : listBlock(node.origin === "query" ? "COLUMNS USED DOWNSTREAM" : "COLUMNS USED IN THIS QUERY", columns, Infinity);
        const tracedMappings = columnTrace && columnTrace.nodeIds.has(node.id) && columnTrace.tableId !== node.id
            ? lineageMappings(node).filter((mapping) => mapping.sources?.some((source) =>
                sourceMatchesTrace(source, columnTrace.table, columnTrace.column))) : [];
        const traceDetails = columnMappingDetails(tracedMappings, "OUTPUTS USING THE TRACED COLUMN");
        const tableKeyPrefix = `${String(node.label || "").toLocaleLowerCase()}.`;
        const derivedOutputs = node.origin === "database" && analysis?.column_lineage
            ? analysis.column_lineage.filter((item) => (item.base_sources || []).some((source) =>
                String(source.label || "").toLocaleLowerCase().startsWith(tableKeyPrefix)))
                .map((item) => `${item.output} ← ${(item.base_sources || []).map((source) => source.label).filter(Boolean).join(", ")}`)
            : [];
        const outputsFromTable = listBlock("FINAL OUTPUTS FROM THIS TABLE", derivedOutputs);
        reportData.innerHTML = `${usedColumns}${traceDetails}${outputColumns}${columnMappings}${columnInputs}<div class="detail-block"><h3>NODE TYPE</h3><span class="detail-chip">${escapeHTML(node.type || "NODE")}</span></div>${origin}
            <div class="detail-block"><h3>DIAGRAM SYMBOL</h3><span class="detail-shape-chip">${escapeHTML((node.shape || "standard card").replaceAll("-", " "))}</span></div>
            ${!outputColumns && nodeDetail ? `<div class="detail-block"><h3>DETAIL</h3><div class="detail-code">${escapeHTML(clippedText(nodeDetail, detailLimit))}</div>${detailNote}</div>` : ""}
            ${node.isGroup ? `<p class="detail-lead">${activeGroupMeta.get(node.id)?.count || 0} objects move with this group. Layout: ${escapeHTML(node.layoutMode || "free")}; ${Number(node.layoutGap) || 0}px gap. Double-click the frame to change its layout.</p>${listBlock("DIRECT GROUP MEMBERS", groupMembers)}` : ""}
            ${outputsFromTable}
            ${columnDetails}
            ${listBlock("CONNECTED TO", related)}
            ${isEditableView() ? `<button class="tool-button" type="button" id="editSelectedNode">${node.layoutMode === "steps" ? "Edit steps" : "Edit element"}</button>` : ""}`;
        document.getElementById("editSelectedNode")?.addEventListener("click", () => openNodeDialog(node));
        reportData.querySelectorAll("[data-trace-column]").forEach((button) => button.addEventListener("click", () => {
            setLineagePanelOpen(true);
            lineageTable.value = node.id;
            updateLineageColumns();
            lineageColumn.value = button.dataset.traceColumn;
            startColumnTrace();
            nextLineageButton.disabled ? lineageColumn.focus() : nextLineageButton.focus();
        }));
    }

    function updateCustomButtons() {
        const connect = document.getElementById("connectButton");
        const remove = document.getElementById("deleteButton");
        const group = document.getElementById("groupSelectedButton");
        const ungroup = document.getElementById("ungroupSelectedButton");
        const copy = document.getElementById("copySelectionButton");
        const paste = document.getElementById("pasteSelectionButton");
        const edit = document.getElementById("editSelectedButton");
        if (connect) connect.disabled = selectedNodeIds.length !== 2;
        if (remove) remove.disabled = selectedNodeIds.length === 0 && !selectedEdgeId;
        const candidates = groupCandidates();
        if (group) group.disabled = !isEditableView() || candidates.length < 2;
        if (ungroup) ungroup.disabled = !isEditableView() || !selectedNodeIds.some((id) => customNodes.find((node) => node.id === id)?.isGroup);
        if (copy) copy.disabled = !isEditableView() || (!selectedNodeIds.length && !selectedEdgeId);
        if (paste) paste.disabled = !isEditableView() || !diagramClipboard?.nodes?.length;
        if (edit) edit.disabled = !isEditableView() || (selectedNodeIds.length !== 1 && !selectedEdgeId);
        if (typeof refreshReusableLayouts === "function" && document.getElementById("savedLayoutTemplates")) refreshReusableLayouts();
        const history = canvasHistoryByBoard.get(boardStorageKey());
        document.getElementById("undoButton").disabled = !isEditableView() || !history?.undo.length;
        document.getElementById("redoButton").disabled = !isEditableView() || !history?.redo.length;
    }

    function updateLegend(view) {
        const legend = document.querySelector(".node-legend");
        if (!legend) return;
        if (isErView(view)) {
            legend.innerHTML = '<span><i class="legend-dot legend-table"></i>Entity</span><span><i class="legend-dot legend-relationship"></i>Relationship</span><span><i class="legend-dot legend-attribute"></i>Attribute</span>';
        } else if (view === "custom") {
            legend.innerHTML = '<span><i class="legend-dot legend-table"></i>Entity / table</span><span><i class="legend-dot legend-relationship"></i>Relationship</span><span><i class="legend-dot legend-attribute"></i>Attribute</span><span><i class="legend-dot legend-operation"></i>Operation</span>';
        } else {
            legend.innerHTML = '<span><i class="legend-dot legend-table"></i>Table</span><span><i class="legend-dot legend-operation"></i>Operation</span><span><i class="legend-dot legend-cte"></i>Query nodes</span>';
        }
    }

    function updateEmptyState() {
        const isEmpty = isEditableView() && customNodes.length === 0;
        const queryHasNoNodes = !isEditableView() && activeNodes.length === 0;
        customEmpty.hidden = !isEmpty;
        queryEmpty.hidden = !queryHasNoNodes;
        graphHelp.hidden = isEmpty || queryHasNoNodes;
        if (isEmpty) {
            const message = customEmpty.querySelector("p");
            const title = customEmpty.querySelector("strong");
            if (analysis) {
                const kind = editorViewKind(activeView);
                title.textContent = kind === "er" ? "Start from the ER diagram" : kind === "flow" ? "Start from the query flow" : "Start from your SQL map";
                message.innerHTML = kind === "er"
                    ? "Load the generated ER diagram or add entities, relationships, and attributes. Save ER updates the ER diagram."
                    : kind === "flow"
                        ? "Start with shapes and SQL blocks, or load the analyzed query flow."
                        : "Load the analyzed query to edit its nodes, or drag objects from the Elements panel to start fresh.<br>Your changes are saved in this browser.";
            } else {
                title.textContent = "Your canvas is ready";
                message.innerHTML = "Drag a shape from the left, or click a shape to add it here.<br>Everything saves automatically in this browser.";
            }
        }
        if (queryHasNoNodes) {
            document.getElementById("queryEmptyTitle").textContent = reportError ? "This query could not be mapped" : "No query map yet";
            document.getElementById("queryEmptyMessage").textContent = reportError || "Return to the workspace and submit a SQL statement to build a map.";
        }
    }

    function indexActiveGraph() {
        activeNodeById = new Map(activeNodes.map((node) => [node.id, node]));
        activeEdgeById = new Map(activeEdges.map((edge) => [edge.id, edge]));
        activeOutgoingEdges = new Map();
        activeChildrenByGroup = groupMembersByParent(activeNodes);
        for (const edge of activeEdges) {
            if (!activeOutgoingEdges.has(edge.from)) activeOutgoingEdges.set(edge.from, []);
            activeOutgoingEdges.get(edge.from).push(edge);
        }
        const groupIds = new Set(activeNodes.filter((node) => node.isGroup).map((node) => node.id));
        const groupOrder = activeNodes.filter((node) => node.isGroup && !groupIds.has(node.parentGroupId));
        activeGroupMeta = new Map(groupOrder.map((group) => [group.id, { depth: 0, count: 0 }]));
        for (let index = 0; index < groupOrder.length; index += 1) {
            const group = groupOrder[index];
            const { depth } = activeGroupMeta.get(group.id);
            for (const child of activeChildrenByGroup.get(group.id) || []) {
                if (!child.isGroup || activeGroupMeta.has(child.id)) continue;
                activeGroupMeta.set(child.id, { depth: depth + 1, count: 0 });
                groupOrder.push(child);
            }
        }
        for (let index = groupOrder.length - 1; index >= 0; index -= 1) {
            const group = groupOrder[index];
            const children = activeChildrenByGroup.get(group.id) || [];
            const count = children.reduce((total, child) => total + 1 + (activeGroupMeta.get(child.id)?.count || 0), 0);
            activeGroupMeta.get(group.id).count = count;
        }
    }

    function updateSelectionHighlight() {
        const selectedNodes = new Set(selectedNodeIds);
        const focusedNodes = new Set(selectedNodes);
        const focusedEdges = new Set();
        const chosenEdge = activeEdgeById.get(selectedEdgeId);
        const queue = columnTrace ? [] : [...selectedNodes];
        for (let index = 0; index < queue.length; index += 1) {
            for (const child of activeChildrenByGroup.get(queue[index]) || []) {
                if (focusedNodes.has(child.id)) continue;
                focusedNodes.add(child.id);
                queue.push(child.id);
            }
        }
        if (chosenEdge) {
            focusedEdges.add(chosenEdge.id);
            if (!columnTrace && chosenEdge.to) queue.push(chosenEdge.to);
        }
        const visited = new Set(queue);
        // Follow data flow forward so selecting a step reveals everything it feeds.
        for (let index = 0; index < queue.length; index += 1) {
            for (const edge of activeOutgoingEdges.get(queue[index]) || []) {
                if (focusedEdges.has(edge.id)) continue;
                focusedEdges.add(edge.id);
                focusedNodes.add(edge.from);
                focusedNodes.add(edge.to);
                if (!visited.has(edge.to)) {
                    visited.add(edge.to);
                    queue.push(edge.to);
                }
            }
        }
        if (chosenEdge) {
            focusedNodes.add(chosenEdge.from);
            focusedNodes.add(chosenEdge.to);
        }
        const hasSelection = selectedNodes.size > 0 || Boolean(chosenEdge);
        selectionVisualState = { selectedNodes, focusedNodes, focusedEdges, hasSelection };
        const shown = windowedCanvas ? visibleNodeIds : nodeElements.keys();
        for (const id of shown) applyNodeSelectionState(id, nodeElements.get(id));
        for (const visual of visibleEdgeVisuals) applyEdgeSelectionState(visual);
    }

    function applyNodeSelectionState(id, element) {
        if (!selectionVisualState) return;
        const { selectedNodes, focusedNodes, hasSelection } = selectionVisualState;
        const lineageMatch = Boolean(columnTrace?.nodeIds.has(id));
        element.classList.toggle("selected", selectedNodes.has(id));
        element.classList.toggle("is-highlighted", !columnTrace && focusedNodes.has(id));
        element.classList.toggle("is-dimmed", !columnTrace && hasSelection && !focusedNodes.has(id));
        element.classList.toggle("is-lineage-match", lineageMatch);
        element.classList.toggle("is-lineage-muted", Boolean(columnTrace) && !lineageMatch);
        for (const { row, sources } of traceRowsByCard.get(element) || []) {
            row.classList.toggle("is-traced-column", lineageMatch && sources.some((source) =>
                sourceMatchesTrace(source, columnTrace.table, columnTrace.column)));
        }
    }

    function applyEdgeSelectionState({ edge, path, label }) {
        if (!selectionVisualState) return;
        const { focusedEdges, hasSelection } = selectionVisualState;
        const focused = !columnTrace && focusedEdges.has(edge.id);
        path.classList.toggle("selected", edge.id === selectedEdgeId);
        path.classList.toggle("is-highlighted", focused);
        path.classList.toggle("is-dimmed", !columnTrace && hasSelection && !focused);
        label?.classList.toggle("is-highlighted", focused);
        label?.classList.toggle("is-dimmed", !columnTrace && hasSelection && !focused);
    }

    function clearGraphSelection() {
        selectedNodeIds = [];
        selectedEdgeId = null;
        refreshInspectionLayout();
        updateSelectionHighlight();
        if (connectMode && isEditableView()) {
            selectionHint.textContent = "Select a source, then a target";
        } else {
            selectionHint.textContent = isEditableView() ? "Draft auto-saves in this browser" : "Select a node to inspect it";
            showOverview();
        }
        updateCustomButtons();
    }

    function marqueePoint(clientX, clientY) {
        const rect = canvas.getBoundingClientRect();
        return { x: (clientX - rect.left) / zoom, y: (clientY - rect.top) / zoom };
    }

    function beginSelectionMarquee(event, captureElement = viewport) {
        if (marqueeState?.pointerId === event.pointerId) return;
        const start = marqueePoint(event.clientX, event.clientY);
        marqueeState = {
            pointerId: event.pointerId,
            start,
            captureElement,
            moved: false,
            baseSelection: [...selectedNodeIds],
            originNodeId: event.target.closest?.(".diagram-node")?.dataset.id || ""
        };
        selectionMarqueeElement.hidden = false;
        Object.assign(selectionMarqueeElement.style, {
            left: `${start.x}px`, top: `${start.y}px`, width: "0px", height: "0px"
        });
        viewport.classList.add("is-marquee-selecting");
        if (!marqueeState.originNodeId) captureElement.setPointerCapture(event.pointerId);
    }

    function updateSelectionMarquee(event) {
        if (!marqueeState || marqueeState.pointerId !== event.pointerId) return;
        const current = marqueePoint(event.clientX, event.clientY);
        const left = Math.min(marqueeState.start.x, current.x);
        const top = Math.min(marqueeState.start.y, current.y);
        const right = Math.max(marqueeState.start.x, current.x);
        const bottom = Math.max(marqueeState.start.y, current.y);
        if (!marqueeState.moved && Math.abs(current.x - marqueeState.start.x) + Math.abs(current.y - marqueeState.start.y) > 4) {
            marqueeState.moved = true;
            if (marqueeState.originNodeId) marqueeState.captureElement.setPointerCapture(event.pointerId);
        }
        if (!marqueeState.moved) return;
        Object.assign(selectionMarqueeElement.style, {
            left: `${left}px`, top: `${top}px`, width: `${Math.max(1, right - left)}px`, height: `${Math.max(1, bottom - top)}px`
        });
        const containsGroupInterior = (group) => {
            const point = positions.get(group.id);
            if (!point) return false;
            const { width, height } = canvasNodeDimensions(group.id);
            return left >= point.x + 14 && top >= point.y + 44 &&
                right <= point.x + width - 14 && bottom <= point.y + height - 14;
        };
        const hits = [];
        for (const node of activeNodes) {
            if (node.isGroup && containsGroupInterior(node)) continue;
            const point = positions.get(node.id);
            if (!point) continue;
            const { width, height } = canvasNodeDimensions(node.id);
            const intersects = left <= point.x + width && right >= point.x &&
                top <= point.y + height && bottom >= point.y;
            if (intersects) hits.push(node.id);
        }
        selectedNodeIds = collapseSelectedGroupMembers([...new Set([...marqueeState.baseSelection, ...hits])]);
        selectedEdgeId = null;
        updateSelectionHighlight();
        updateCustomButtons();
        event.preventDefault();
    }

    function finishSelectionMarquee(event) {
        if (!marqueeState || (event && marqueeState.pointerId !== event.pointerId)) return;
        const moved = marqueeState.moved;
        const originNodeId = marqueeState.originNodeId;
        marqueeState = null;
        selectionMarqueeElement.hidden = true;
        viewport.classList.remove("is-marquee-selecting");
        if (!moved) return;
        if (isEditableView()) viewport.focus({ preventScroll: true });
        if (originNodeId) {
            const origin = nodeElements.get(originNodeId);
            if (origin) {
                origin.dataset.dragged = "true";
                window.setTimeout(() => { delete origin.dataset.dragged; }, 0);
            }
        }
        if (selectedNodeIds.length === 1) {
            const node = activeNodes.find((item) => item.id === selectedNodeIds[0]);
            if (node) showNodeDetails(node);
        } else if (selectedNodeIds.length > 1) {
            detailTitle.textContent = `${selectedNodeIds.length} items selected`;
            reportData.innerHTML = `<p class="detail-lead">Drag any selected object to move the selection together. Group selected items to keep them locked as a step.</p>`;
        } else showOverview();
        updateCustomButtons();
    }

    function selectNode(node, event = null, { focus = true } = {}) {
        if (focus && isEditableView()) nodeElements.get(node.id)?.focus({ preventScroll: true });
        selectedEdgeId = null;
        if (isEditableView() && connectMode) {
            if (selectedNodeIds.includes(node.id)) return;
            selectedNodeIds.push(node.id);
            updateSelectionHighlight();
            updateCustomButtons();
            if (selectedNodeIds.length === 1) selectionHint.textContent = `Choose a target for ${node.label}`;
            else connectSelected();
            return;
        }
        const additive = Boolean(event?.ctrlKey || event?.metaKey);
        const existing = selectedNodeIds.indexOf(node.id);
        if (additive) {
            if (existing >= 0) selectedNodeIds.splice(existing, 1);
            else selectedNodeIds.push(node.id);
        } else {
            selectedNodeIds = [node.id];
        }
        updateSelectionHighlight();
        updateCustomButtons();
        if (selectedNodeIds.length === 1) {
            const selected = activeNodes.find((item) => item.id === selectedNodeIds[0]);
            if (selected) showNodeDetails(selected);
        } else if (selectedNodeIds.length > 1) {
            detailTitle.textContent = `${selectedNodeIds.length} nodes selected`;
            reportData.innerHTML = `<p class="detail-lead">The selected nodes and their downstream steps are highlighted. Click empty canvas space to clear the selection.</p>`;
        } else {
            showOverview();
        }
    }

    function selectEdge(edge) {
        if (isEditableView()) viewport.focus({ preventScroll: true });
        selectedNodeIds = [];
        selectedEdgeId = edge.id;
        updateSelectionHighlight();
        detailTitle.textContent = edge.label || "Connector";
        const source = activeNodes.find((node) => node.id === edge.from);
        const target = activeNodes.find((node) => node.id === edge.to);
        reportData.innerHTML = `<div class="detail-block"><h3>FROM</h3><span class="detail-chip">${escapeHTML(source?.label || edge.from)}</span></div>
            <div class="detail-block"><h3>TO</h3><span class="detail-chip">${escapeHTML(target?.label || edge.to)}</span></div>
            <div class="detail-block"><h3>RELATIONSHIP</h3><div class="detail-code">${escapeHTML(edge.detail || edge.label || "Custom relationship")}${edge.cardinality ? `\nCardinality: ${escapeHTML(edge.cardinality)}` : ""}</div></div>
            <p class="detail-lead">${isEditableView() ? "Double-click the connector to edit its label, or select it and press Delete to remove it." : "Highlighted path shows the steps that follow this relationship."}</p>`;
        updateCustomButtons();
    }

    function closeDiagramContextMenu() {
        if (!contextMenu) return;
        contextMenu.hidden = true;
    }

    function openDiagramContextMenu(event) {
        if (!contextMenu || !isEditableView()) return;
        const nodeElement = event.target.closest(".diagram-node");
        const edgeElement = event.target.closest(".graph-edge, .edge-label");
        if (nodeElement) {
            const node = customNodes.find((item) => item.id === nodeElement.dataset.id);
            if (node && !selectedNodeIds.includes(node.id)) selectNode(node);
        } else if (edgeElement) {
            const edge = customEdges.find((item) => item.id === edgeElement.dataset.edgeId);
            if (edge) selectEdge(edge);
        }
        event.preventDefault();
        const hasNode = selectedNodeIds.length > 0;
        const hasEdge = Boolean(selectedEdgeId);
        const hasSelection = hasNode || hasEdge;
        const canEdit = hasEdge || selectedNodeIds.length === 1;
        const canMoveOut = selectedNodeIds.some((id) => Boolean(customNodes.find((node) => node.id === id)?.parentGroupId));
        for (const button of contextMenu.querySelectorAll("[data-context-action]")) {
            const action = button.dataset.contextAction;
            button.hidden = (action === "edit" && !canEdit)
                || (action === "duplicate" && !hasSelection)
                || (action === "copy" && !hasSelection)
                || (action === "move-out" && !canMoveOut)
                || (action === "delete" && !hasSelection);
            button.disabled = (action === "paste" && !diagramClipboard?.nodes?.length);
        }
        contextMenu.hidden = false;
        const margin = 8;
        const menuWidth = contextMenu.offsetWidth || 200;
        const menuHeight = contextMenu.offsetHeight || 250;
        contextMenu.style.left = `${Math.max(margin, Math.min(event.clientX, window.innerWidth - menuWidth - margin))}px`;
        contextMenu.style.top = `${Math.max(margin, Math.min(event.clientY, window.innerHeight - menuHeight - margin))}px`;
        window.requestAnimationFrame(() => contextMenu.querySelector("button:not([hidden]):not(:disabled)")?.focus());
    }

    function duplicateSelectedObjects() {
        if (!isEditableView()) return false;
        if (selectedEdgeId) {
            const edge = customEdges.find((item) => item.id === selectedEdgeId);
            if (!edge) return false;
            rememberCanvasChange();
            const copy = { ...edge, id: `link-${Date.now()}-${Math.random().toString(36).slice(2, 8)}` };
            customEdges.push(copy);
            selectedEdgeId = copy.id;
            const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
            saveCustomBoard();
            renderGraph(activeView);
            viewport.scrollTo(scrollPosition);
            selectEdge(activeEdges.find((item) => item.id === copy.id) || copy);
            selectionHint.textContent = "Connector duplicated.";
            return true;
        }
        if (!copySelectedObjects()) return false;
        return pasteCopiedObjects();
    }

    function moveSelectedOutOfGroup() {
        if (!isEditableView()) return false;
        const rootIds = collapseSelectedGroupMembers(selectedNodeIds, customNodes);
        const movable = rootIds.map((id) => customNodes.find((node) => node.id === id)).filter((node) => node?.parentGroupId);
        if (!movable.length) return false;
        rememberCanvasChange();
        let freeOffsetY = 0;
        for (const node of movable) {
            const oldParent = customNodes.find((candidate) => candidate.id === node.parentGroupId && candidate.isGroup);
            if (!oldParent) {
                node.parentGroupId = "";
                node.parentStepId = "";
                continue;
            }
            const oldParentPoint = positions.get(oldParent.id) || oldParent;
            const oldParentSize = nodeCanvasSize(oldParent);
            node.parentGroupId = oldParent.parentGroupId || "";
            node.parentStepId = oldParent.parentStepId || "";
            if (!node.parentGroupId || customNodes.find((candidate) => candidate.id === node.parentGroupId)?.layoutMode === "free") {
                const point = {
                    x: oldParentPoint.x + oldParentSize.width + 48,
                    y: oldParentPoint.y + 48 + freeOffsetY
                };
                const origin = positions.get(node.id) || node;
                const dx = point.x - origin.x;
                const dy = point.y - origin.y;
                const ids = new Set([node.id, ...(node.isGroup ? groupDescendantIds(node.id, customNodes) : [])]);
                for (const child of customNodes) {
                    if (!ids.has(child.id)) continue;
                    const previous = positions.get(child.id) || child;
                    const next = { x: previous.x + dx, y: previous.y + dy };
                    Object.assign(child, next);
                    positionCanvasNode(child.id, next);
                }
                freeOffsetY += nodeCanvasSize(node).height + 18;
            }
        }
        arrangeAllGroupLayouts();
        const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
        const selection = [...selectedNodeIds];
        saveCustomBoard();
        renderGraph(activeView);
        viewport.scrollTo(scrollPosition);
        selectedNodeIds = selection.filter((id) => activeNodes.some((node) => node.id === id));
        updateSelectionHighlight();
        updateCustomButtons();
        selectionHint.textContent = `Moved ${movable.length} item${movable.length === 1 ? "" : "s"} out of its layout.`;
        return true;
    }

    function nodeMount(element) {
        return element?.closest(".diagram-node-shell") || element;
    }

    function toggleFlowCard(id) {
        setFlowCardsExpanded([id], !expandedFlowNodes.has(id), id, true);
        nodeMount(nodeElements.get(id))?.querySelector(".node-details-toggle")?.focus({ preventScroll: true });
    }

    function flowViewportAnchor() {
        const left = viewport.scrollLeft / zoom;
        const top = viewport.scrollTop / zoom;
        const right = left + viewport.clientWidth / zoom;
        const bottom = top + viewport.clientHeight / zoom;
        const isInView = (id) => {
            const point = positions.get(id);
            return point && point.x >= left && point.x < right && point.y >= top && point.y < bottom;
        };
        return selectedNodeIds.find(isInView) || nodeRenderOrder.find(isInView);
    }

    function resizeFlowDisclosure(node, { width, height }) {
        Object.assign(node, { width, height });
        nodeMeasurements.set(node.id, { width, height, shape: node.shape });
        const card = nodeElements.get(node.id);
        if (!card?.isConnected) {
            // Offscreen cards are rebuilt with the new size when they enter the window.
            nodeElements.delete(node.id);
            return;
        }
        applyNodeSize(card, width, height);
        updateFlowDisclosure(node, card.querySelector(".diagram-node-extra"), card,
            nodeMount(card).querySelector(".node-details-toggle"));
        applyNodeSelectionState(node.id, card);
    }

    function refreshFlowDisclosureGeometry() {
        if (windowedCanvas) drawCanvasWindow(false, true);
        else updateEdges();
        updateTraceExpansionButton();
        updateMiniMap();
    }

    function setFlowCardsExpanded(ids, expanded, anchorId, anchorRightEdge = false) {
        const changedIds = new Set(ids.filter((id) => expandedFlowNodes.has(id) !== expanded));
        if (!changedIds.size) return;
        const oldPoint = positions.get(anchorId);
        const oldWidth = anchorRightEdge ? canvasNodeDimensions(anchorId).width : 0;
        const oldScroll = { left: viewport.scrollLeft, top: viewport.scrollTop };
        for (const id of changedIds) {
            if (expanded) expandedFlowNodes.add(id);
            else expandedFlowNodes.delete(id);
        }

        inspectionLayout = Boolean(expandedFlowNodes.size || columnTrace);
        const layout = layoutGraphView("flow", flowBaseNodes, activeEdges);
        const anchor = oldPoint && layout.nodes.find((node) => node.id === anchorId);
        // Offset layout movement at the current zoom. A card's own disclosure
        // sits at the top right, while a group action anchors the card itself.
        const deltaX = anchor ? anchor.x - oldPoint.x + (anchorRightEdge ? anchor.width - oldWidth : 0) : 0;
        const deltaY = anchor ? anchor.y - oldPoint.y : 0;
        const left = oldScroll.left + deltaX * zoom;
        const top = oldScroll.top + deltaY * zoom;
        const shiftX = Math.max(0, Math.ceil(-left / zoom));
        const shiftY = Math.max(0, Math.ceil(-top / zoom));
        for (const node of layout.nodes) {
            const point = { x: node.x + shiftX, y: node.y + shiftY };
            const previous = positions.get(node.id);
            if (point.x !== previous.x || point.y !== previous.y) positionCanvasNode(node.id, point);
            const active = activeNodeById.get(node.id);
            Object.assign(active, point);
            if (changedIds.has(node.id)) resizeFlowDisclosure(active, node);
        }
        resizeCanvasToContents();
        scrollCanvasTo(left + shiftX * zoom, top + shiftY * zoom);
        sortTraceSteps();
        refreshFlowDisclosureGeometry();
        for (const id of changedIds) {
            if (nodeElements.get(id)?.isConnected) revealTracedRow(id);
        }
    }

    function collapseTraceMatches(ids) {
        const matches = new Set(ids);
        // Shrink in place and keep the current scroll bounds. Compacting the
        // layout here could shift the viewport or clamp it at the far edge.
        for (const baseNode of flowBaseNodes) {
            if (!matches.has(baseNode.id)) continue;
            expandedFlowNodes.delete(baseNode.id);
            resizeFlowDisclosure(activeNodeById.get(baseNode.id), flowCardSize(baseNode, false));
        }
        refreshFlowDisclosureGeometry();
    }

    function layoutGraphView(view, baseNodes, edges) {
        const arranged = inspectionLayout ? null : arrangedViewPositions.get(view);
        const layoutView = !inspectionLayout && (view === "custom" || isEditableView(view) || savedViewOverrides[view] || arranged) ? "custom" : view;
        const nodes = baseNodes.map((node) => ({
            ...node, ...arranged?.get(node.id), ...(isFlowCard(node, view) ? flowCardSize(node) : {})
        }));
        return { ...layoutGraph(nodes, edges, layoutView, flowOrientation, layoutSpacingScale), layoutView };
    }

    function renderGraph(view, { preserveInteraction = false } = {}) {
        const scrollPosition = preserveInteraction && { left: viewport.scrollLeft, top: viewport.scrollTop };
        clearDropFeedback();
        if (dragState) {
            const { element } = dragState;
            if (dragState.frame) window.cancelAnimationFrame(dragState.frame);
            dragState.preview?.element.remove();
            element.onpointermove = null;
            element.onpointerup = null;
            element.onpointercancel = null;
            element.onlostpointercapture = null;
            dragState = null;
        }
        if (view !== activeView) panExtent = { width: 0, height: 0 };
        activeView = view;
        diagramCard.classList.toggle("is-custom", isEditableView(view));
        diagramCard.classList.toggle("flow-editor", view === "flow-edit");
        diagramCard.classList.toggle("er-editor", view === "er-edit");
        diagramCard.classList.toggle("connect-mode", isEditableView(view) && connectMode);
        if (!preserveInteraction) {
            selectedNodeIds = [];
            selectedEdgeId = null;
            columnTrace = null;
        }
        const graph = graphForView(view);
        const edges = graph.edges.map((edge, index) => edge.id ? edge : { ...edge, id: `${view}-edge-${index + 1}` });
        // Reflow with the current card sizes while inspecting. Keep saved coordinates for the normal view.
        inspectionLayout = view === "flow" && Boolean(expandedFlowNodes.size || columnTrace);
        flowBaseNodes = view === "flow" ? graph.nodes : [];
        const layout = layoutGraphView(view, graph.nodes, edges);
        activeNodes = layout.nodes;
        activeEdges = edges;
        windowedCanvas = activeNodes.length > 350 || activeEdges.length > 700;
        canvas.classList.toggle("is-windowed", windowedCanvas);
        indexActiveGraph();
        if (!preserveInteraction) resetLineageToolbar();
        canvasSize = { width: layout.width, height: layout.height };
        positions = new Map(activeNodes.map((node) => [node.id, { x: node.x, y: node.y }]));
        nodeElements = new Map();
        nodeMeasurements = new Map();
        visibleNodeIds = new Set();
        canvas.replaceChildren();
        canvas.style.width = `${layout.width}px`;
        canvas.style.height = `${layout.height}px`;
        applyCanvasZoom();

        edgeLayer = createSvgElement("svg", { class: "graph-edges", width: layout.width, height: layout.height, viewBox: `0 0 ${layout.width} ${layout.height}`, "aria-hidden": "true" });
        canvas.appendChild(edgeLayer);

        const frames = activeNodes.filter((node) => node.isGroup).sort((a, b) => groupDepth(a) - groupDepth(b));
        const renderOrder = frames.length ? [...frames, ...activeNodes.filter((node) => !node.isGroup)] : activeNodes;
        nodeRenderOrder = renderOrder.map((node) => node.id);
        const nodesFragment = document.createDocumentFragment();
        let detailsSequence = 0;
        createActiveNodeElement = (node) => {
            const element = document.createElement("button");
            element.type = "button";
            const operationSlug = String(node.label || "operation").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
            const shape = safeShape(node.shape, node.type);
            const styleType = queryNodeTypes.has(node.type) ? "cte" : String(node.type || "NOTE").toLowerCase();
            element.className = `diagram-node node-${styleType} shape-${shape}${node.type === "OPERATION" ? ` operation-${operationSlug}` : ""}`;
            if (isErView(view) && ["TABLE", "VIEW"].includes(node.type)) element.classList.add("er-entity-node");
            element.style.left = `${node.x}px`;
            element.style.top = `${node.y}px`;
            element.dataset.id = node.id;
            element.dataset.shape = shape;
            if (nodeColors.has(node.color)) element.dataset.nodeColor = node.color;
            applyNodeSize(element, node.width, node.height, node.isGroup);
            if (node.isGroup && node.layoutMode === "steps") addStepLanes(element, node.layoutSteps);
            if (ER_RELATIONSHIP_SHAPES.has(shape)) element.append(createRelationshipOutline(shape));
            else if (Object.hasOwn(angularShapePaths, shape)) element.append(createAngularOutline(shape));
            const type = document.createElement("span");
            type.className = "diagram-node-type";
            const defaultTypeLabel = freeformShapes.has(shape) || isErView(view) || view === "custom" ? shapeLabels[shape] : (node.type || "NODE").replaceAll("_", " ");
            type.textContent = node.type === "VIEW" || (queryNodeTypes.has(node.type) && node.type !== "CTE") ? node.type : defaultTypeLabel;
            const originLabel = originLabels[node.origin];
            let originBadge = null;
            if (originLabel) {
                originBadge = document.createElement("small");
                originBadge.className = "diagram-origin-badge";
                originBadge.dataset.origin = node.origin;
                originBadge.textContent = originLabel;
                originBadge.title = originDescriptions[node.origin];
                element.dataset.origin = node.origin;
            }
            const title = document.createElement("strong");
            title.className = "diagram-node-title";
            title.textContent = clippedText(node.label || "Untitled node", 180);
            const content = document.createElement("span");
            content.className = "diagram-node-content";
            if (shape === "image") {
                element.append(images.frameFor(node));
                element.setAttribute("aria-label", "Image · " + node.label);
                element.title = node.label;
                title.hidden = true;
                if (node.typeLabel !== "show") type.hidden = true;
            }
            if (node.typeLabel === "show") type.style.display = "block";
            if (node.typeLabel === "hide") type.hidden = true;
            content.append(type);
            if (originLabel) content.append(originBadge);
            content.append(title);
            const flowCard = isFlowCard(node, view);
            const columnDisplay = !isErView(view) ? flowColumnsDisplay(node) : null;
            const lineage = !isErView(view) && !flowCard ? flowColumnLineageDisplay(node) : null;
            const addColumnRow = (text, className, limit = 150) => {
                const row = document.createElement("span");
                row.className = className;
                row.textContent = clippedText(text, limit);
                row.title = text;
                content.append(row);
            };
            if (columnDisplay?.usageRows.length) {
                const [heading, ...used] = columnDisplay.usageRows;
                addColumnRow(heading, "flow-column-usage flow-column-heading");
                if (!flowCard) for (const column of used) addColumnRow(column, "flow-used-column");
            }
            if (lineage) {
                addColumnRow(lineage.title, "flow-column-heading flow-lineage-heading");
                for (const mapping of lineage.rows) addColumnRow(mapping, "flow-column-lineage");
                if (lineage.more) addColumnRow(lineage.more, "flow-lineage-more");
            }
            if (columnDisplay && !flowCard) {
                const columns = document.createElement("span");
                columns.className = "flow-columns";
                columns.textContent = columnDisplay.summary;
                content.append(columns);
            }
            const groupMeta = activeGroupMeta.get(node.id);
            const detailText = node.isGroup && node.detailLabel !== "show" ? `${groupMeta?.count || 0} items · move together` : node.detail;
            const showDetail = node.detailLabel === "show" || (node.detailLabel !== "hide"
                && shape !== "image" && (node.type === "OPERATION" || ER_RELATIONSHIP_SHAPES.has(shape) || freeformShapes.has(shape)));
            if (showDetail && detailText && !flowCard) {
                const detail = document.createElement("span");
                detail.className = "diagram-node-detail";
                detail.textContent = clippedText(detailText, 280).replace(/\s+/g, " ").trim();
                content.append(detail);
            }
            if (node.legend) {
                const legend = document.createElement("span");
                legend.className = "diagram-node-legend";
                legend.textContent = clippedText(node.legend, 180);
                content.append(legend);
            }
            if (flowCard) {
                const extra = document.createElement("span");
                extra.className = "diagram-node-extra";
                extra.id = `flow-card-details-${++detailsSequence}`;
                content.append(extra);
                const shell = document.createElement("div");
                shell.className = "diagram-node-shell";
                shell.style.left = element.style.left;
                shell.style.top = element.style.top;
                element.style.left = element.style.top = "";
                element.classList.add("flow-card");
                const toggle = document.createElement("button");
                toggle.type = "button";
                toggle.className = "node-details-toggle";
                toggle.setAttribute("aria-controls", extra.id);
                updateFlowDisclosure(node, extra, element, toggle);
                toggle.addEventListener("click", () => toggleFlowCard(node.id));
                shell.append(element, toggle);
            }
            element.append(content);
            applyNodeAppearance(element, node, content);
            if (isEditableView(view)) {
                const resizeHandle = document.createElement("span");
                resizeHandle.className = "node-resize-handle";
                resizeHandle.title = "Drag to resize";
                resizeHandle.setAttribute("aria-hidden", "true");
                element.append(resizeHandle);
            }
            if (isErView(view) && node.shape === "relationship") element.setAttribute("aria-label", `Relationship: ${node.label}. ${node.detail || ""}`);
            if (node.isGroup) {
                element.classList.add("is-group");
                element.setAttribute("aria-label", `Group: ${node.label}. ${groupMeta?.count || 0} grouped items.`);
                paintLayoutDividers(node, element);
            }
            if (isErView(view) && ["TABLE", "VIEW"].includes(node.type)) {
                element.setAttribute("aria-label", `Entity: ${node.label}${originLabel ? `. ${originDescriptions[node.origin]}` : ""}${node.columns?.length ? `. Attributes: ${node.columns.join(", ")}` : ". No referenced columns detected."}`);
            }
            element.addEventListener("click", (event) => {
                if (element.dataset.dragged === "true") {
                    delete element.dataset.dragged;
                    return;
                }
                selectNode(node, event);
            });
            element.addEventListener("dblclick", (event) => {
                if (!isEditableView()) return;
                event.preventDefault();
                openNodeDialog(node);
            });
            element.addEventListener("pointerdown", (event) => startNodeDrag(event, node, element));
            nodeElements.set(node.id, element);
            return element;
        };
        // Fixed-size shapes and measured containers do not need an initial
        // offscreen DOM pass.
        const predictableSize = (node) => {
            const shape = safeShape(node.shape, node.type);
            const defaults = freeformShapeSizes[shape];
            if (node.isGroup) return {
                width: groupSize(node.width, 100) || freeformShapeSizes.frame.width,
                height: groupSize(node.height, 48) || freeformShapeSizes.frame.height,
                shape
            };
            return { width: nodeWidth(node.width) || defaults?.width, height: nodeHeight(node.height) || defaults?.height, shape };
        };
        const lazyNodes = windowedCanvas && renderOrder.every((node) => {
            const size = predictableSize(node);
            return size.width && size.height;
        });
        if (lazyNodes) {
            for (const node of renderOrder) nodeMeasurements.set(node.id, predictableSize(node));
        } else {
            for (const node of renderOrder) nodesFragment.appendChild(nodeMount(createActiveNodeElement(node)));
        }

        selectionMarqueeElement = document.createElement("div");
        selectionMarqueeElement.className = "selection-marquee";
        selectionMarqueeElement.hidden = true;
        selectionMarqueeElement.setAttribute("aria-hidden", "true");
        nodesFragment.appendChild(selectionMarqueeElement);
        canvas.appendChild(nodesFragment);

        if (isEditableView(view)) arrangeAllGroupLayouts();
        for (const [id, element] of nodeElements) {
            nodeMeasurements.set(id, { width: element.offsetWidth, height: element.offsetHeight, shape: element.dataset.shape });
        }
        if (windowedCanvas && !lazyNodes) visibleNodeIds = new Set(nodeRenderOrder);
        if (layout.layoutView === "custom") resizeCanvasToContents();
        buildEdgeVisuals();
        drawCanvasWindow();
        updateEdges();
        const saveLabel = document.querySelector("#saveDiagramButton span");
        if (saveLabel) saveLabel.textContent = view === "flow-edit" ? "Save flow" : view === "er-edit" ? "Save ER" : drive ? "Save to Drive" : "Save edits";
        const saveButton = document.getElementById("saveDiagramButton");
        saveButton.title = view === "flow-edit" ? "Save to Query Flow (Ctrl+S)"
            : view === "er-edit" ? "Save to the ER diagram (Ctrl+S)" : "Save this diagram";
        if (isEditorView(view)) saveButton.setAttribute("aria-keyshortcuts", "Control+S Meta+S");
        else saveButton.removeAttribute("aria-keyshortcuts");
        if (!connectMode) selectionHint.textContent = view === "custom" && driveBoard
            ? (canEditDriveBoard() ? "Save changes to Drive" : "Read-only Drive file")
            : isEditableView(view)
            ? (isEditorView(view) ? "Draft auto-saves in this browser" : "Changes save automatically")
            : "Select a node to inspect it";
        graphHelp.innerHTML = isEditableView(view)
            ? "<span>Drag empty canvas</span> to pan · Ctrl + drag a selection box or Ctrl + click items to multi-select · Drag selected items to move · Group selected items · Ctrl+C / Ctrl+V duplicates elements and nested layouts"
            : "<span>Drag blank map</span> to pan · Ctrl + drag a selection box or Ctrl + click items to multi-select · Drag nodes to reposition · <span>Wheel</span> to zoom · Click blank space to clear";
        document.querySelectorAll(".view-tab").forEach((tab) => {
            const isActive = tab.dataset.view === view;
            tab.classList.toggle("active", isActive);
            tab.setAttribute("aria-selected", isActive ? "true" : "false");
        });
        const orientationControl = document.querySelector(".flow-orientation");
        if (orientationControl) orientationControl.hidden = view !== "flow" && view !== "flow-edit";
        const spacingControl = document.getElementById("layoutSpacingSelect");
        if (spacingControl) spacingControl.value = String(layoutSpacingScale);
        const arrangeLayout = isErView(view) ? "er" : "flow";
        document.querySelectorAll("[data-arrange-layout]").forEach((button) => {
            button.hidden = button.dataset.arrangeLayout !== arrangeLayout;
            button.disabled = !activeNodes.length;
        });
        document.getElementById("flowHorizontalButton")?.classList.toggle("active", flowOrientation === "horizontal");
        document.getElementById("flowVerticalButton")?.classList.toggle("active", flowOrientation === "vertical");
        document.getElementById("flowHorizontalButton")?.setAttribute("aria-pressed", flowOrientation === "horizontal" ? "true" : "false");
        document.getElementById("flowVerticalButton")?.setAttribute("aria-pressed", flowOrientation === "vertical" ? "true" : "false");
        updateLegend(view);
        customEmpty.hidden = true;
        updateEmptyState();
        const selected = selectedNodeIds.length === 1 && activeNodeById.get(selectedNodeIds[0]);
        if (preserveInteraction && selected) showNodeDetails(selected);
        else showOverview();
        updateCustomButtons();
        viewport.scrollTo(scrollPosition || { left: 0, top: 0 });
        updateMiniMap();
    }

    function arrangeCurrentGraph(layoutKind) {
        if (!activeNodes.length) return;
        const preserveInteraction = inspectionLayout;
        const measuredNodes = (preserveInteraction ? graphForView("flow").nodes : activeNodes).map((node) => {
            if (preserveInteraction && isFlowCard(node, "flow")) return { ...node, ...flowCardSize(node, false) };
            const { width, height } = canvasNodeDimensions(node.id);
            return { ...node, width, height };
        });
        const groups = new Set(measuredNodes.filter((node) => node.isGroup).map((node) => node.id));
        const roots = measuredNodes.filter((node) => !groups.has(node.parentGroupId));
        const rootById = new Map(roots.map((node) => [node.id, node.id]));
        if (groups.size) {
            const members = groupMembersByParent(measuredNodes);
            const seen = [...roots];
            for (let index = 0; index < seen.length; index += 1) {
                const parent = seen[index];
                for (const child of members.get(parent.id) || []) {
                    rootById.set(child.id, rootById.get(parent.id));
                    seen.push(child);
                }
            }
        }
        const edges = groups.size ? activeEdges.map((edge) => ({
            ...edge, from: rootById.get(edge.from), to: rootById.get(edge.to)
        })).filter((edge) => edge.from && edge.to && edge.from !== edge.to) : activeEdges;
        const layout = layoutGraph(roots, edges, layoutKind, flowOrientation, layoutSpacingScale);
        const coordinates = new Map(layout.nodes.map(({ id, x, y }) => [id, { x, y }]));
        if (groups.size) {
            for (const node of measuredNodes) {
                const rootId = rootById.get(node.id);
                if (!rootId || rootId === node.id) continue;
                const root = positions.get(rootId);
                const placed = coordinates.get(rootId);
                const own = positions.get(node.id);
                if (root && placed && own) coordinates.set(node.id, { x: placed.x + own.x - root.x, y: placed.y + own.y - root.y });
            }
        }
        const editing = isEditorView();
        let draftSaved;
        if (editing) {
            rememberCanvasChange();
            customNodes = customNodes.map((node) => ({ ...node, ...coordinates.get(node.id) }));
            draftSaved = saveCustomBoard();
        } else {
            arrangedViewPositions.set(activeView, coordinates);
        }
        renderGraph(activeView, { preserveInteraction });
        if (preserveInteraction) {
            sortTraceSteps();
            const focusId = selectedNodeIds[0] || [...expandedFlowNodes].at(-1);
            if (focusId) {
                focusFlowCard(focusId);
                revealTracedRow(focusId);
            }
        } else fitCanvasToView();
        const layoutStatus = layoutKind === "er" ? "ER layout applied" : "Flow layout applied";
        const saveLabel = activeView === "er-edit" ? "Save ER" : "Save flow";
        selectionHint.textContent = editing
            ? layoutStatus + (draftSaved ? ` · ${saveLabel} to publish` : " · Browser storage unavailable")
            : layoutStatus;
    }

    function refreshCanvasAtCurrentScroll() {
        const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
        renderGraph(activeView);
        viewport.scrollTo(scrollPosition);
    }

    function refreshEditedContainer(container) {
        const node = activeNodeById.get(container.id);
        if (!node?.isGroup || !createActiveNodeElement) return false;
        Object.assign(node, container);
        const previous = nodeElements.get(container.id);
        if (previous) {
            const replacement = createActiveNodeElement(node);
            if (previous.isConnected) previous.replaceWith(replacement);
        }
        arrangeAllGroupLayouts();
        resizeCanvasToContents();
        if (windowedCanvas) scheduleViewportDraw(true);
        else updateEdges();
        updateMiniMap();
        return true;
    }

    function createGroupDragPreview(origins) {
        let left = Infinity;
        let top = Infinity;
        let right = -Infinity;
        let bottom = -Infinity;
        for (const [id, point] of origins) {
            const { width, height } = canvasNodeDimensions(id);
            left = Math.min(left, point.x);
            top = Math.min(top, point.y);
            right = Math.max(right, point.x + width);
            bottom = Math.max(bottom, point.y + height);
        }
        const element = document.createElement("div");
        element.className = "group-drag-preview";
        element.setAttribute("aria-hidden", "true");
        viewport.parentElement.append(element);
        return { element, left, top, right, bottom, dx: 0, dy: 0 };
    }

    function moveGroupDragPreview(preview, dx, dy) {
        preview.dx = dx;
        preview.dy = dy;
        // Keep the preview viewport-sized even for layouts thousands of
        // pixels tall. Only the outline moves until the pointer is released.
        const margin = 2;
        const left = Math.max(margin, (preview.left + dx) * zoom - viewport.scrollLeft);
        const top = Math.max(margin, (preview.top + dy) * zoom - viewport.scrollTop);
        const right = Math.min(viewport.clientWidth - margin, (preview.right + dx) * zoom - viewport.scrollLeft);
        const bottom = Math.min(viewport.clientHeight - margin, (preview.bottom + dy) * zoom - viewport.scrollTop);
        preview.element.style.transform = `translate3d(${left}px, ${top}px, 0)`;
        preview.element.style.width = `${Math.max(0, right - left)}px`;
        preview.element.style.height = `${Math.max(0, bottom - top)}px`;
    }

    function startNodeDrag(event, node, element) {
        if (event.button !== 0 || !event.isPrimary || connectMode || spacePanPressed || event.target.closest(".diagram-node-extra")) return;
        const resizing = event.target.closest(".node-resize-handle");
        if (!resizing && node.isGroup && isGroupInteriorPointer(element, event)) return;
        dragState = {
            id: node.id, element,
            startX: event.clientX, startY: event.clientY,
            moved: false, started: false, additive: Boolean(event.ctrlKey || event.metaKey),
            size: resizing ? { width: element.offsetWidth, height: element.offsetHeight } : null,
            moveIds: [], origins: new Map()
        };
        element.setPointerCapture(event.pointerId);
        function updateDrag(moveEvent) {
            if (!dragState || dragState.id !== node.id) return;
            const dx = moveEvent.clientX - dragState.startX;
            const dy = moveEvent.clientY - dragState.startY;
            if (Math.abs(dx) + Math.abs(dy) > 3) dragState.moved = true;
            if (!dragState.moved) return;
            if (!dragState.started) {
                dragState.started = true;
                if (!selectedNodeIds.includes(node.id)) {
                    selectedNodeIds = dragState.additive ? [...new Set([...selectedNodeIds, node.id])] : [node.id];
                    selectedEdgeId = null;
                    updateSelectionHighlight();
                    updateCustomButtons();
                }
                dragState.moveIds = dragState.size ? [node.id] : selectedMovableNodeIds(node.id);
                dragState.origins = new Map(dragState.moveIds.map((id) => [id, { ...(positions.get(id) || { x: 10, y: 10 }) }]));
                dragState.minX = Infinity;
                dragState.minY = Infinity;
                for (const point of dragState.origins.values()) {
                    dragState.minX = Math.min(dragState.minX, point.x);
                    dragState.minY = Math.min(dragState.minY, point.y);
                }
                if (isEditableView() && !dragState.size) {
                    dragState.moving = new Set(dragState.moveIds);
                    dragState.roots = collapseSelectedGroupMembers(dragState.moveIds, customNodes);
                    dragState.fromLayout = customNodes.some((item) => item.parentGroupId && dragState.roots.includes(item.id));
                }
                if (!dragState.size && dragState.moveIds.length >= 250
                    && (dragState.roots || selectedNodeIds).some((id) => activeNodeById.get(id)?.isGroup)) {
                    dragState.preview = createGroupDragPreview(dragState.origins);
                }
            }
            if (dragState.size) {
                const width = Math.min(16000, Math.max(100, Math.round(dragState.size.width + dx / zoom)));
                const height = Math.min(16000, Math.max(48, Math.round(dragState.size.height + dy / zoom)));
                applyNodeSize(element, width, height);
            } else {
                if (dragState.moving) {
                    const drop = resolveDiagramDrop(moveEvent, { moving: dragState.moving, fromLayout: dragState.fromLayout });
                    showDropFeedback(moveEvent, drop);
                }
                const requestedX = dx / zoom;
                const requestedY = dy / zoom;
                const appliedX = Math.max(requestedX, 10 - dragState.minX);
                const appliedY = Math.max(requestedY, 10 - dragState.minY);
                if (dragState.preview) {
                    moveGroupDragPreview(dragState.preview, appliedX, appliedY);
                    return;
                }
                for (const id of dragState.moveIds) {
                    const origin = dragState.origins.get(id);
                    const point = { x: origin.x + appliedX, y: origin.y + appliedY };
                    positionCanvasNode(id, point);
                }
            }
            resizeCanvasToContents();
            updateEdges();
            updateMiniMap();
        }
        element.onpointermove = (moveEvent) => {
            const current = dragState;
            if (!current || current.id !== node.id) return;
            current.pendingMove = moveEvent;
            if (current.frame) return;
            current.frame = window.requestAnimationFrame(() => {
                if (dragState !== current) return;
                current.frame = 0;
                const latest = current.pendingMove;
                current.pendingMove = null;
                if (latest) updateDrag(latest);
            });
        };
        dragState.update = updateDrag;
        element.onpointerup = (upEvent) => finishNodeDrag(node, upEvent);
        element.onpointercancel = () => finishNodeDrag(node);
        element.onlostpointercapture = () => finishNodeDrag(node);
    }

    function inspectionDropOverlaps(origins) {
        const box = (id) => {
            const { x, y } = positions.get(id);
            const { width, height } = canvasNodeDimensions(id);
            return { left: x, top: y, right: x + width, bottom: y + height };
        };
        const stationary = activeNodes.filter((node) => !node.isGroup && !origins.has(node.id)).map((node) => box(node.id));
        return [...origins.keys()].some((id) => {
            if (activeNodeById.get(id)?.isGroup) return false;
            const a = box(id);
            return stationary.some((b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top);
        });
    }

    function finishNodeDrag(node, event = null) {
        if (!dragState || dragState.id !== node.id) return;
        if (dragState.frame) {
            window.cancelAnimationFrame(dragState.frame);
            if (event && dragState.pendingMove) dragState.update(event);
        }
        const { moved, element, size, moveIds, origins, moving, roots, fromLayout, preview } = dragState;
        const drop = moving && event ? resolveDiagramDrop(event, { moving, fromLayout }) : null;
        preview?.element.remove();
        element.onpointermove = null;
        element.onpointerup = null;
        element.onpointercancel = null;
        element.onlostpointercapture = null;
        if (moved) {
            element.dataset.dragged = "true";
            window.setTimeout(() => { delete element.dataset.dragged; }, 0);
        }
        dragState = null;
        clearDropFeedback();
        if (moving && (!drop || !drop.allowed)) {
            if (!preview) {
                for (const [id, point] of origins) positionCanvasNode(id, point);
                resizeCanvasToContents();
                updateEdges();
                updateMiniMap();
            }
            if (drop) selectionHint.textContent = drop.message;
            return;
        }
        if (preview) {
            if (!event) return;
            for (const [id, point] of origins) positionCanvasNode(id, { x: point.x + preview.dx, y: point.y + preview.dy });
        }
        if (inspectionLayout && moved) {
            if (!event || inspectionDropOverlaps(origins)) {
                for (const [id, point] of origins) positionCanvasNode(id, point);
                resizeCanvasToContents();
                updateEdges();
                if (event) selectionHint.textContent = "Drop on empty canvas to keep cards separate";
            } else {
                sortTraceSteps();
            }
            updateMiniMap();
            return;
        }
        if (isEditableView() && moved) {
            rememberCanvasChange();
            const nodesById = new Map(customNodes.map((item) => [item.id, item]));
            const primary = nodesById.get(node.id);
            for (const id of (size ? [node.id] : moveIds)) {
                const point = positions.get(id);
                const storedNode = nodesById.get(id);
                if (!storedNode || !point) continue;
                Object.assign(storedNode, point);
                if (size && id === node.id) {
                    const dimensions = { width: element.offsetWidth, height: element.offsetHeight };
                    Object.assign(storedNode, dimensions);
                    Object.assign(node, dimensions);
                    if (storedNode.isGroup) {
                        storedNode.layoutMinWidth = dimensions.width;
                        storedNode.layoutMinHeight = dimensions.height;
                    }
                }
            }
            let hierarchyChanged = false;
            if (drop) {
                for (const id of roots) {
                    const storedNode = nodesById.get(id);
                    const point = positions.get(id);
                    if (!storedNode || !point) continue;
                    const nextParentId = drop.group?.id || "";
                    const nextStepId = drop.step?.id || "";
                    if (nextParentId !== (storedNode.parentGroupId || "") || nextStepId !== (storedNode.parentStepId || "")) {
                        storedNode.parentGroupId = nextParentId;
                        storedNode.parentStepId = nextStepId;
                        hierarchyChanged = true;
                    }
                }
            }
            if (hierarchyChanged || drop?.group || (size && (primary?.isGroup || primary?.parentGroupId))) {
                arrangeAllGroupLayouts();
            }
            resizeCanvasToContents();
            updateEdges();
            updateMiniMap();
            const saved = saveCustomBoard();
            if (hierarchyChanged) {
                const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
                const selection = [...selectedNodeIds];
                renderGraph(activeView);
                viewport.scrollTo(scrollPosition);
                selectedNodeIds = selection.filter((id) => activeNodes.some((item) => item.id === id));
                updateSelectionHighlight();
                updateCustomButtons();
                viewport.focus({ preventScroll: true });
                if (saved) selectionHint.textContent = drop.step ? `Moved into ${drop.step.label}`
                    : drop.group ? `Moved into ${drop.group.label}` : "Moved out to canvas";
            }
            if (selectedNodeIds.length === 1 && selectedNodeIds[0] === node.id) showNodeDetails(activeNodes.find((item) => item.id === node.id) || node);
        } else if (!isEditableView() && moved) {
            if (preview) {
                resizeCanvasToContents();
                updateEdges();
                updateMiniMap();
            }
            arrangedViewPositions.set(activeView, new Map(activeNodes.map((item) => [item.id, { ...positions.get(item.id) }])));
        }
    }

    function applyNodeSize(element, width, height, isGroup = false) {
        if (isGroup ? groupSize(width, 100) : nodeWidth(width)) element.style.width = `${width}px`;
        if (isGroup ? groupSize(height, 48) : nodeHeight(height)) {
            element.dataset.sizedHeight = "true";
            element.style.minHeight = "0";
            element.style.height = `${height}px`;
        }
        const cached = nodeMeasurements.get(element.dataset.id);
        if (cached) {
            if (isGroup ? groupSize(width, 100) : nodeWidth(width)) cached.width = width;
            if (isGroup ? groupSize(height, 48) : nodeHeight(height)) cached.height = height;
        }
    }

    function erAttributeOwner(targetId, excludeId) {
        if (activeView !== "er-edit") return null;
        const owners = customNodes.filter((node) => node.id !== excludeId && ER_OWNER_SHAPES.has(node.shape));
        const target = owners.find((node) => node.id === targetId);
        if (target) return target;
        const selected = owners.filter((node) => selectedNodeIds.includes(node.id));
        return selected.length === 1 ? selected[0] : null;
    }

    function nextAttributePosition(point, appearance) {
        const boxes = [...positions.keys()].map((id) => ({
            ...positions.get(id), ...canvasNodeDimensions(id)
        }));
        const { x } = point;
        const width = appearance.width || 250;
        const height = appearance.height || 120;
        let { y } = point;
        for (const box of boxes.sort((first, second) => first.y - second.y)) {
            if (x + width + 16 > box.x && x < box.x + box.width + 16 && y + height + 16 > box.y && y < box.y + box.height + 16) {
                y = box.y + box.height + 16;
            }
        }
        return { x, y };
    }

    function nextCanvasPosition(shape, appearance) {
        const defaults = freeformShapeSizes[shape] || { width: 300, height: 112 };
        const width = appearance.width || defaults.width;
        const height = appearance.height || defaults.height;
        const x = viewport.scrollLeft / zoom + Math.max(25, (viewport.clientWidth / zoom - width) / 2);
        let y = viewport.scrollTop / zoom + Math.max(25, (viewport.clientHeight / zoom - height) / 2);
        if (shape !== "frame" || appearance.isGroup) {
            const boxes = activeNodes.filter((node) => appearance.isGroup || node.shape !== "frame").map((node) => {
                return { ...positions.get(node.id), ...canvasNodeDimensions(node.id) };
            }).sort((first, second) => first.y - second.y);
            for (const box of boxes) {
                const overlapsHorizontally = x + width + 16 > box.x && x < box.x + box.width + 16;
                if (overlapsHorizontally && y + height + 16 > box.y && y < box.y + box.height + 16) y = box.y + box.height + 16;
            }
        }
        return { x, y };
    }

    function addCustomNode(label, type, detail, shape = null, requestedPoint = null, drop = null, appearance = {}) {
        const id = `node-${Date.now()}-${customNodes.length}`;
        const resolvedShape = appearance.isGroup ? "frame" : safeShape(shape, type);
        const resolvedType = appearance.isGroup ? "SHAPE" : type;
        const isAttribute = activeView === "er-edit" && ER_ATTRIBUTE_SHAPES.has(resolvedShape);
        const owner = isAttribute ? (drop ? drop.owner : erAttributeOwner(null)) : null;
        const center = {
            x: viewport.scrollLeft / zoom + Math.max(55, viewport.clientWidth / (2 * zoom) - 125),
            y: viewport.scrollTop / zoom + Math.max(55, viewport.clientHeight / (2 * zoom) - 60)
        };
        let point = requestedPoint || nextCanvasPosition(resolvedShape, appearance);
        if (isAttribute) {
            const ownerPoint = owner && positions.get(owner.id);
            const belowOwner = ownerPoint && { x: ownerPoint.x, y: ownerPoint.y + canvasNodeDimensions(owner.id).height + 28 };
            point = nextAttributePosition((drop?.owner === owner && belowOwner) || requestedPoint || belowOwner || center, appearance);
        }
        const { x, y } = point;
        const parentGroupId = drop?.group?.id || "";
        const node = { id, label, type: resolvedType, detail, shape: resolvedShape, x, y, parentGroupId, parentStepId: drop?.step?.id || "", ...appearance };
        placeCustomNodes([node], drop, owner, isAttribute || !requestedPoint);
    }

    function placeCustomNodes(nodes, drop, owner, reveal) {
        const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
        rememberCanvasChange();
        if (connectMode) setConnectMode(false);
        for (const node of nodes) {
            positions.set(node.id, { x: node.x, y: node.y });
            customNodes.push(node);
            if (owner) linkErAttribute(owner, node);
        }
        renderGraph(activeView);
        const saved = saveCustomBoard();
        viewport.scrollTo(scrollPosition);
        const first = activeNodeById.get(nodes[0].id);
        if (nodes.length > 1) {
            selectedNodeIds = nodes.map(node => node.id);
            updateSelectionHighlight();
            updateCustomButtons();
            detailTitle.textContent = nodes.length + " images selected";
            reportData.innerHTML = '<p class="detail-lead">Drag the images together or choose Group to keep them in one layout.</p>';
        } else if (first) selectNode(first);
        if (saved && drop?.owner) selectionHint.textContent = `Attribute attached to ${drop.owner.label}`;
        else if (saved && drop?.group) selectionHint.textContent = `Added to ${drop.step?.label || drop.group.label}`;
        if (reveal && first) revealCanvasNode(first.id);
    }

    function linkErAttribute(owner, attribute) {
        customEdges.push({ id: `link-${Date.now()}-${customEdges.length}`, from: owner.id, to: attribute.id, label: "has", type: "RELATIONSHIP", detail: `${owner.label}.${attribute.label}` });
    }

    function syncErAttributeOwners() {
        const byId = new Map(customNodes.map((node) => [node.id, node]));
        for (const node of customNodes) if (ER_ATTRIBUTE_SHAPES.has(node.shape)) node.entityId = "";
        for (const edge of customEdges) {
            const from = byId.get(edge.from);
            const to = byId.get(edge.to);
            if (!from || !to) continue;
            if (ER_OWNER_SHAPES.has(from.shape) && ER_ATTRIBUTE_SHAPES.has(to.shape) && !to.entityId) to.entityId = from.id;
            if (ER_OWNER_SHAPES.has(to.shape) && ER_ATTRIBUTE_SHAPES.has(from.shape) && !from.entityId) from.entityId = to.id;
        }
    }

    function defaultNodeLabel(type, requestedLabel = "") {
        if (requestedLabel) return requestedLabel;
        const base = { TABLE: "Table", VIEW: "View", OPERATION: "Operation", CTE: "Query", SHAPE: "Process", NOTE: "Note" }[type];
        const count = customNodes.filter((node) => node.type === type).length + 1;
        return `${base} ${count}`;
    }

    function addPaletteNode(type, point = null, metadata = {}, drop = null) {
        const isContainer = Boolean(metadata.isContainer);
        const finalType = isContainer ? "SHAPE" : type;
        const label = defaultNodeLabel(finalType, metadata.label || "");
        const shape = isContainer ? "frame" : safeShape(metadata.shape, type);
        const detail = String(metadata.detail || "");
        const position = point ? { x: Math.max(12, point.x), y: Math.max(12, point.y) } : null;
        addCustomNode(label, finalType, detail, shape, position, drop, isContainer ? {
            isGroup: true,
            layoutMode: layoutModes.has(metadata.layoutMode) ? metadata.layoutMode : "free",
            ...(metadata.layoutMode === "steps" ? { layoutSteps: normalizedSteps() } : {}),
            layoutMinWidth: null,
            layoutMinHeight: null,
            layoutColumns: Math.max(1, Math.min(16, Number(metadata.layoutColumns) || 2)),
            layoutGap: 24,
            layoutPadding: 28
        } : {});
    }

    function normalizeDividerMode(mode, layout) {
        if (!["rows", "columns", "both"].includes(mode)) return "none";
        if (layout === "horizontal") return mode === "rows" ? "none" : "columns";
        if (layout === "vertical") return mode === "columns" ? "none" : "rows";
        if (layout === "steps") return "none";
        return mode;
    }

    function normalizeDividerLines(lines) {
        const validPositions = (positions) => Array.isArray(positions) ? positions.filter(Number.isFinite) : [];
        return { columns: validPositions(lines?.columns), rows: validPositions(lines?.rows) };
    }

    function layoutDividerPath(group, lines) {
        const { width, height } = group;
        const mode = normalizeDividerMode(group.layoutDividers, group.layoutMode);
        if (mode === "none" || !Number.isFinite(width) || !Number.isFinite(height) || height <= groupHeaderHeight) return "";
        const margin = Math.min(8, width / 4, (height - groupHeaderHeight) / 4);
        const top = groupHeaderHeight;
        const bottom = height - margin;
        const right = width - margin;
        const { rows, columns } = group.layoutMode === "free"
            ? { rows: [(height + top) / 2], columns: [width / 2] }
            : normalizeDividerLines(lines);
        const parts = [];
        if (mode === "rows" || mode === "both") {
            for (const y of rows) if (y > top && y < bottom) parts.push(`M ${margin} ${y} H ${right}`);
        }
        if (mode === "columns" || mode === "both") {
            for (const x of columns) if (x > margin && x < right) parts.push(`M ${x} ${top} V ${bottom}`);
        }
        return parts.join(" ");
    }

    function dividerStrokeAttributes(pattern, width) {
        if (pattern === "dashed") return { "stroke-dasharray": `${width * 5} ${width * 3}` };
        if (pattern === "dotted") return { "stroke-dasharray": `${width * .25} ${width * 2.5}`, "stroke-linecap": "round" };
        return {};
    }

    function paintLayoutDividers(group, element, measuredLines) {
        const mode = normalizeDividerMode(group.layoutDividers, group.layoutMode);
        if (measuredLines !== undefined && mode !== "none" && group.layoutMode !== "free") {
            group.layoutDividerLines = normalizeDividerLines(measuredLines);
        } else if (mode === "none" || group.layoutMode === "free") {
            delete group.layoutDividerLines;
        }
        if (!element) return;
        const width = group.layoutDividerWidth || 1;
        if (group.layoutMode === "steps") {
            element.style.setProperty("--divider-width", `${width}px`);
            element.style.setProperty("--divider-style", group.layoutDividerStyle || "solid");
            if (group.layoutDividerColor) element.style.setProperty("--divider-color", group.layoutDividerColor);
            return;
        }
        let layer = element.querySelector(".layout-divider-layer");
        const path = layoutDividerPath(group, group.layoutDividerLines);
        if (!path) {
            layer?.remove();
            return;
        }
        if (!layer) {
            layer = createSvgElement("svg", { class: "layout-divider-layer", "aria-hidden": "true" });
            element.prepend(layer);
        }
        // The line positions are measured from the outer frame, while absolute
        // children start inside its border.
        const border = group.borderStyle === "none" ? 0 : group.borderWidth || 2;
        layer.style.left = `${-border}px`;
        layer.style.top = `${-border}px`;
        layer.setAttribute("width", group.width);
        layer.setAttribute("height", group.height);
        layer.replaceChildren(createSvgElement("path", {
            d: path,
            fill: "none",
            stroke: group.layoutDividerColor || "var(--divider-color)",
            "stroke-width": width,
            ...dividerStrokeAttributes(group.layoutDividerStyle, width)
        }));
    }

    function addStepLanes(element, steps) {
        element.classList.add("is-steps-layout");
        const layer = document.createElement("div");
        layer.className = "step-lanes";
        layer.setAttribute("aria-hidden", "true");
        steps.forEach((step, index) => {
            const lane = document.createElement("div");
            lane.className = "step-lane";
            lane.style.left = `${index / steps.length * 100}%`;
            lane.style.width = `${100 / steps.length}%`;
            lane.style.top = `${groupHeaderHeight}px`;
            lane.style.bottom = "0";
            const label = document.createElement("span");
            label.className = "step-lane-label";
            label.textContent = step.label;
            lane.append(label);
            layer.append(lane);
        });
        element.append(layer);
    }

    function resolveDiagramDrop({ clientX, clientY }, { moving, fromLayout, shape } = {}) {
        // Pointer capture delivers moves to the dragged node, so look through
        // it and its passengers to find the actual receiver at the pointer.
        const hits = document.elementsFromPoint(clientX, clientY);
        if (!hits.length || !viewport.contains(hits[0])) {
            return { allowed: false, message: "Drop inside the canvas" };
        }
        const hitIds = new Set();
        for (const element of hits) {
            const nodeId = element.closest(".diagram-node")?.dataset.id;
            if (nodeId && !moving?.has(nodeId)) hitIds.add(nodeId);
        }
        const nodes = [...hitIds].map((id) => activeNodeById.get(id)).filter(Boolean);
        const hovered = nodes[0];
        const attribute = activeView === "er-edit" && ER_ATTRIBUTE_SHAPES.has(shape);
        const owner = attribute && hovered && ER_OWNER_SHAPES.has(hovered.shape) ? hovered : null;
        // Hit order can differ from nesting order for frames at the same z-index.
        const group = nodes.filter((node) => node.isGroup)
            .sort((a, b) => groupDepth(b) - groupDepth(a))[0];
        let stepIndex = -1;
        let step = null;
        if (group?.layoutSteps?.length) {
            const rect = nodeElements.get(group.id).querySelector(".step-lanes").getBoundingClientRect();
            stepIndex = Math.max(0, Math.min(group.layoutSteps.length - 1, Math.floor((clientX - rect.left) / rect.width * group.layoutSteps.length)));
            step = group.layoutSteps[stepIndex];
        }
        if (owner) return { allowed: true, target: owner, owner, group, step, stepIndex, message: `Attach attribute to ${owner.label}` };
        if (group) return { allowed: true, target: group, group, step, stepIndex, message: `Place inside ${step?.label || group.label}` };
        if (hovered) return { allowed: false, target: hovered, message: `${hovered.label} cannot accept this item` };
        const selectedOwner = attribute ? erAttributeOwner(null) : null;
        if (selectedOwner) {
            return { allowed: true, target: selectedOwner, owner: selectedOwner, message: `Attach attribute to ${selectedOwner.label}` };
        }
        return { allowed: true, message: fromLayout ? "Move out to canvas" : "Place on canvas" };
    }

    function showDropFeedback(event, drop) {
        const target = drop.target && nodeElements.get(drop.target.id);
        const lane = drop.step && nodeElements.get(drop.group.id)?.querySelector(".step-lanes")?.children[drop.stepIndex];
        if (dropFeedbackLane !== lane) {
            dropFeedbackLane?.classList.remove("is-drop-target");
            dropFeedbackLane = lane;
            lane?.classList.add("is-drop-target");
        }
        if (dropFeedbackTarget !== target) {
            dropFeedbackTarget?.removeAttribute("data-drop-state");
            dropFeedbackTarget = target;
        }
        const state = !drop.allowed ? "blocked" : target ? "accept" : "canvas";
        if (target && target.dataset.dropState !== state) target.dataset.dropState = state;
        dropFeedback.hidden = false;
        dropFeedback.dataset.dropState = state;
        if (dropFeedback.textContent !== drop.message) dropFeedback.textContent = drop.message;
        dropFeedback.style.setProperty("--pointer-x", `${event.clientX}px`);
        dropFeedback.style.setProperty("--pointer-y", `${event.clientY}px`);
    }

    function clearDropFeedback() {
        dropFeedbackTarget?.removeAttribute("data-drop-state");
        dropFeedbackTarget = null;
        dropFeedbackLane?.classList.remove("is-drop-target");
        dropFeedbackLane = null;
        dropFeedback.hidden = true;
    }

    function positionCanvasNode(id, point) {
        positions.set(id, point);
        const element = nodeMount(nodeElements.get(id));
        if (element?.isConnected) {
            element.style.left = `${point.x}px`;
            element.style.top = `${point.y}px`;
        }
    }

    function nodeCanvasSize(node) {
        const defaults = freeformShapeSizes[node.shape]
            || (ER_RELATIONSHIP_SHAPES.has(node.shape) ? { width: 220, height: 150 }
                : ER_ATTRIBUTE_SHAPES.has(node.shape) ? { width: 235, height: 110 } : { width: 300, height: 140 });
        return canvasNodeDimensions(node.id, node.width || defaults.width, node.height || defaults.height);
    }

    function measureGroup(group, box, members, boxes) {
        const dividerMode = normalizeDividerMode(group.layoutDividers, group.layoutMode);
        const gap = Math.max(group.layoutGap ?? 24, dividerMode === "none" ? 0 : (group.layoutDividerWidth || 1) + 2);
        const padding = group.layoutPadding ?? 28;
        const minWidth = group.layoutMinWidth ?? freeformShapeSizes.frame.width;
        const minHeight = group.layoutMinHeight ?? freeformShapeSizes.frame.height;
        const children = members.map((node) => ({ node, box: boxes.get(node.id) }));
        const offsets = new Map();
        let { x, y } = box;
        let width = minWidth;
        let height = minHeight;
        let dividers;
        if (group.layoutMode === "free") {
            for (const { box: child } of children) {
                x = Math.min(x, child.x - padding);
                y = Math.min(y, child.y - padding - groupHeaderHeight);
            }
            x = Math.max(10, x);
            y = Math.max(10, y);
            for (const { node, box: child } of children) {
                offsets.set(node.id, { x: child.x - x, y: child.y - y });
                width = Math.max(width, child.x - x + child.width + padding);
                height = Math.max(height, child.y - y + child.height + padding);
            }
        } else if (group.layoutMode === "steps") {
            const steps = group.layoutSteps;
            const lanes = new Map(steps.map((step, index) => [step.id, index]));
            let laneWidth = Math.max(180, width / steps.length);
            for (const { box: child } of children) laneWidth = Math.max(laneWidth, child.width + padding * 2 + 2);
            width = Math.ceil(laneWidth) * steps.length;
            laneWidth = width / steps.length;
            const nextY = steps.map(() => groupHeaderHeight + stepHeaderHeight + padding);
            for (const { node, box: child } of children) {
                const lane = lanes.get(node.parentStepId) ?? 0;
                node.parentStepId = steps[lane].id;
                offsets.set(node.id, { x: lane * laneWidth + padding + 1, y: nextY[lane] });
                nextY[lane] += child.height;
                height = Math.max(height, nextY[lane] + padding);
                nextY[lane] += gap;
            }
        } else if (children.length) {
            const widest = children.reduce((result, { box: child }) => Math.max(result, child.width), 1);
            const columns = group.layoutMode === "horizontal" ? children.length
                : group.layoutMode === "vertical" ? 1
                    : group.layoutMode === "grid" ? Math.min(children.length, group.layoutColumns || 2)
                        : Math.max(1, Math.min(children.length, Math.floor((width - padding * 2 + gap) / (widest + gap))));
            const columnWidths = Array(columns).fill(0);
            const rowHeights = Array(Math.ceil(children.length / columns)).fill(0);
            children.forEach(({ box: child }, index) => {
                const column = index % columns;
                const row = Math.floor(index / columns);
                columnWidths[column] = Math.max(columnWidths[column], child.width);
                rowHeights[row] = Math.max(rowHeights[row], child.height);
            });
            function trackOffsets(sizes, start) {
                let end = start;
                const coordinates = sizes.map((size) => {
                    const previous = end;
                    end += size + gap;
                    return previous;
                });
                return { coordinates, end: end - gap + padding };
            }
            const horizontal = trackOffsets(columnWidths, padding);
            const vertical = trackOffsets(rowHeights, padding + groupHeaderHeight);
            if (dividerMode !== "none") {
                dividers = {
                    columns: horizontal.coordinates.slice(1).map((position) => position - gap / 2),
                    rows: vertical.coordinates.slice(1).map((position) => position - gap / 2)
                };
            }
            children.forEach(({ node }, index) => offsets.set(node.id, {
                x: horizontal.coordinates[index % columns],
                y: vertical.coordinates[Math.floor(index / columns)]
            }));
            width = Math.max(width, horizontal.end);
            height = Math.max(height, vertical.end);
        }
        return { x, y, width, height, offsets, dividers };
    }

    function arrangeAllGroupLayouts() {
        const groups = new Map(customNodes.filter((node) => node.isGroup).map((node) => [node.id, node]));
        if (!groups.size) return;
        const members = new Map([...groups.keys()].map((id) => [id, []]));
        const roots = [];
        for (const node of customNodes) {
            const siblings = members.get(node.parentGroupId);
            if (siblings) siblings.push(node);
            else if (node.isGroup) roots.push(node);
            if (groups.get(node.parentGroupId)?.layoutMode !== "steps") node.parentStepId = "";
        }
        const order = [...roots];
        const boxes = new Map();
        for (let index = 0; index < order.length; index += 1) {
            const node = order[index];
            if (node.isGroup) for (const child of members.get(node.id)) order.push(child);
            const point = positions.get(node.id) || node;
            boxes.set(node.id, { x: point.x ?? 10, y: point.y ?? 10, ...nodeCanvasSize(node) });
        }
        // Measure nested groups first, then place all of their members relative to their final parent.
        for (let index = order.length - 1; index >= 0; index -= 1) {
            const node = order[index];
            if (node.isGroup) boxes.set(node.id, measureGroup(node, boxes.get(node.id), members.get(node.id), boxes));
        }
        for (const node of order) {
            const box = boxes.get(node.id);
            const parent = boxes.get(node.parentGroupId);
            const offset = parent?.offsets?.get(node.id);
            if (offset) {
                box.x = parent.x + offset.x;
                box.y = parent.y + offset.y;
            }
            const point = { x: box.x, y: box.y };
            Object.assign(node, point);
            positionCanvasNode(node.id, point);
            if (node.isGroup) {
                Object.assign(node, { width: box.width, height: box.height });
                const element = nodeElements.get(node.id);
                if (element) applyNodeSize(element, box.width, box.height, true);
                else nodeMeasurements.set(node.id, { width: box.width, height: box.height, shape: node.shape });
                paintLayoutDividers(node, element, box.dividers ?? { columns: [], rows: [] });
                const rendered = activeNodeById.get(node.id);
                if (rendered) {
                    rendered.width = box.width;
                    rendered.height = box.height;
                    rendered.layoutDividerLines = node.layoutDividerLines;
                }
            }
        }
    }

    function groupSelectedObjects() {
        if (!isEditableView()) return;
        const members = groupCandidates();
        if (members.length < 2) {
            selectionHint.textContent = "Select at least two objects to create a group. Existing groups stay together.";
            return;
        }
        const boxes = members.map((node) => {
            const ids = [node.id, ...(node.isGroup ? groupDescendantIds(node.id) : [])];
            return ids.map((id) => {
                const point = positions.get(id) || customNodes.find((item) => item.id === id) || { x: 0, y: 0 };
                const child = customNodes.find((item) => item.id === id);
                return { x: point.x, y: point.y, ...canvasNodeDimensions(id, child?.width || 250, child?.height || 110) };
            });
        }).flat();
        const minX = Math.min(...boxes.map((box) => box.x));
        const minY = Math.min(...boxes.map((box) => box.y));
        const maxX = Math.max(...boxes.map((box) => box.x + box.width));
        const maxY = Math.max(...boxes.map((box) => box.y + box.height));
        const parentIds = new Set(members.map((node) => node.parentGroupId || ""));
        const parentGroupId = parentIds.size === 1 ? [...parentIds][0] : "";
        const groupNumber = customNodes.filter((node) => node.isGroup).length + 1;
        const group = {
            id: `group-${Date.now()}-${groupNumber}`, label: `Group ${groupNumber}`, type: "SHAPE", shape: "frame",
            detail: "", isGroup: true, parentGroupId, parentStepId: members[0].parentStepId || "",
            layoutMode: "free", layoutColumns: 2, layoutGap: 24, layoutPadding: 28,
            layoutMinWidth: 270, layoutMinHeight: 140,
            x: Math.max(10, minX - 28), y: Math.max(10, minY - 28 - groupHeaderHeight),
            width: Math.max(270, maxX - minX + 56), height: Math.max(140, maxY - minY + 56 + groupHeaderHeight)
        };
        rememberCanvasChange();
        for (const node of members) node.parentGroupId = group.id;
        customNodes.push(group);
        positions.set(group.id, { x: group.x, y: group.y });
        arrangeAllGroupLayouts();
        saveCustomBoard();
        refreshCanvasAtCurrentScroll();
        const renderedGroup = activeNodes.find((node) => node.id === group.id);
        if (renderedGroup) selectNode(renderedGroup);
        selectionHint.textContent = `${group.label} created. Double-click its frame to rename it.`;
    }

    function copySelectedObjects() {
        if (!isEditableView()) return false;
        let rootIds = collapseSelectedGroupMembers(selectedNodeIds, customNodes);
        const selectedConnector = selectedEdgeId ? customEdges.find((edge) => edge.id === selectedEdgeId) : null;
        if (!rootIds.length && selectedConnector) rootIds = [selectedConnector.from, selectedConnector.to];
        if (!rootIds.length) return false;
        const includedIds = new Set();
        for (const rootId of rootIds) {
            includedIds.add(rootId);
            const root = customNodes.find((node) => node.id === rootId);
            if (root?.isGroup) groupDescendantIds(root.id, customNodes).forEach((id) => includedIds.add(id));
        }
        const nodes = customNodes.filter((node) => includedIds.has(node.id)).map((node) => ({
            ...node,
            ...(positions.get(node.id) || {})
        }));
        const edges = customEdges.filter((edge) => includedIds.has(edge.from) && includedIds.has(edge.to));
        diagramClipboard = {
            nodes: JSON.parse(JSON.stringify(nodes)),
            edges: JSON.parse(JSON.stringify(edges)),
            rootIds: [...rootIds],
            pasteMode: "near",
            sourceBoardKey: boardStorageKey(),
            origin: canvasOriginForBoard().current
        };
        pasteSequence = 0;
        updateCustomButtons();
        selectionHint.textContent = `Copied ${nodes.length} element${nodes.length === 1 ? "" : "s"} and ${edges.length} connector${edges.length === 1 ? "" : "s"}. Press Ctrl+V to paste.`;
        return true;
    }

    function pasteCopiedObjects() {
        if (!isEditableView() || !diagramClipboard?.nodes?.length) return false;
        const oldIds = new Set(diagramClipboard.nodes.map((node) => node.id));
        const idMap = new Map(diagramClipboard.nodes.map((node, index) => [node.id, `node-${Date.now()}-${pasteSequence}-${index}-${Math.random().toString(36).slice(2, 7)}`]));
        const sizes = diagramClipboard.nodes.map((node) => ({
            x: Number.isFinite(node.x) ? node.x : 0,
            y: Number.isFinite(node.y) ? node.y : 0,
            ...nodeCanvasSize(node)
        }));
        const minX = Math.min(...sizes.map((box) => box.x));
        const minY = Math.min(...sizes.map((box) => box.y));
        const maxX = Math.max(...sizes.map((box) => box.x + box.width));
        const maxY = Math.max(...sizes.map((box) => box.y + box.height));
        const boundsWidth = Math.max(1, maxX - minX);
        const preserveParent = diagramClipboard.sourceBoardKey === boardStorageKey();
        let offsetX = (pasteSequence + 1) * (boundsWidth + 48);
        let offsetY = pasteSequence * 36;
        if (diagramClipboard.pasteMode === "viewport") {
            const centerX = (viewport.scrollLeft + viewport.clientWidth / 2) / zoom + pasteSequence * 36;
            const centerY = (viewport.scrollTop + viewport.clientHeight / 2) / zoom + pasteSequence * 36;
            offsetX = centerX - (minX + maxX) / 2;
            offsetY = centerY - (minY + maxY) / 2;
        } else if (preserveParent && diagramClipboard.origin) {
            const origin = canvasOriginForBoard().current;
            offsetX += origin.x - diagramClipboard.origin.x;
            offsetY += origin.y - diagramClipboard.origin.y;
        }
        const keptParentIds = new Set(preserveParent
            ? diagramClipboard.nodes.map((node) => node.parentGroupId).filter((id) => id && !oldIds.has(id))
            : []);
        for (const id of [...keptParentIds]) {
            let parent = customNodes.find((node) => node.id === id);
            while (parent?.parentGroupId && !keptParentIds.has(parent.parentGroupId)) {
                keptParentIds.add(parent.parentGroupId);
                parent = customNodes.find((node) => node.id === parent.parentGroupId);
            }
        }
        const collisionNodes = customNodes.filter((node) => !oldIds.has(node.id) && !keptParentIds.has(node.id));
        const hasCollision = (xOffset, yOffset) => collisionNodes.some((node) => {
            const position = positions.get(node.id) || node;
            const size = nodeCanvasSize(node);
            return minX + xOffset < position.x + size.width + 18 && maxX + xOffset + 18 > position.x
                && minY + yOffset < position.y + size.height + 18 && maxY + yOffset + 18 > position.y;
        });
        for (let attempt = 0; attempt < 40 && hasCollision(offsetX, offsetY); attempt += 1) offsetX += boundsWidth + 48;
        const pastedNodes = diagramClipboard.nodes.map((node) => ({
            ...node,
            id: idMap.get(node.id),
            x: (Number.isFinite(node.x) ? node.x : 0) + offsetX,
            y: (Number.isFinite(node.y) ? node.y : 0) + offsetY,
            parentGroupId: oldIds.has(node.parentGroupId) ? idMap.get(node.parentGroupId)
                : preserveParent && customNodes.some((candidate) => candidate.id === node.parentGroupId && candidate.isGroup) ? node.parentGroupId : "",
            entityId: oldIds.has(node.entityId) ? idMap.get(node.entityId)
                : preserveParent && customNodes.some((candidate) => candidate.id === node.entityId) ? node.entityId : ""
        }));
        const pastedEdges = diagramClipboard.edges.filter((edge) => idMap.has(edge.from) && idMap.has(edge.to)).map((edge, index) => ({
            ...edge,
            id: `link-${Date.now()}-${pasteSequence}-${index}-${Math.random().toString(36).slice(2, 7)}`,
            from: idMap.get(edge.from), to: idMap.get(edge.to)
        }));
        rememberCanvasChange();
        customNodes.push(...pastedNodes);
        customEdges.push(...pastedEdges);
        for (const node of pastedNodes) positions.set(node.id, { x: node.x, y: node.y });
        const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
        renderGraph(activeView);
        saveCustomBoard();
        selectedNodeIds = diagramClipboard.rootIds.map((id) => idMap.get(id)).filter(Boolean);
        viewport.scrollTo(scrollPosition);
        updateSelectionHighlight();
        updateCustomButtons();
        const selected = activeNodes.filter((node) => selectedNodeIds.includes(node.id));
        if (selected.length === 1) showNodeDetails(selected[0]);
        else if (selected.length > 1) {
            detailTitle.textContent = `${selected.length} elements selected`;
            reportData.innerHTML = `<p class="detail-lead">The copied layout and its nested contents are selected. Drag to reposition or group them.</p>`;
        }
        pasteSequence += 1;
        selectionHint.textContent = `Pasted ${pastedNodes.length} element${pastedNodes.length === 1 ? "" : "s"} with ${pastedEdges.length} connector${pastedEdges.length === 1 ? "" : "s"}.`;
        return true;
    }

    function ungroupSelectedObjects() {
        if (!isEditableView()) return;
        const selectedGroups = customNodes.filter((node) => node.isGroup && selectedNodeIds.includes(node.id));
        if (!selectedGroups.length) return;
        const selectedGroupIds = new Set(selectedGroups.map((node) => node.id));
        const topGroups = selectedGroups.filter((node) => {
            let parent = customNodes.find((item) => item.id === node.parentGroupId);
            while (parent) {
                if (selectedGroupIds.has(parent.id)) return false;
                parent = customNodes.find((item) => item.id === parent.parentGroupId);
            }
            return true;
        });
        rememberCanvasChange();
        for (const group of topGroups) {
            for (const child of customNodes) {
                if (child.parentGroupId === group.id) {
                    child.parentGroupId = group.parentGroupId || "";
                    child.parentStepId = group.parentStepId || "";
                }
            }
        }
        const removed = new Set(topGroups.map((node) => node.id));
        customNodes = customNodes.filter((node) => !removed.has(node.id));
        customEdges = customEdges.filter((edge) => !removed.has(edge.from) && !removed.has(edge.to));
        arrangeAllGroupLayouts();
        selectedNodeIds = [];
        saveCustomBoard();
        refreshCanvasAtCurrentScroll();
        selectionHint.textContent = "Group removed; its contents remain on the canvas.";
    }

    function boardWithLayout(graph, view) {
        const layoutView = graph.nodes.some((node) => Number.isFinite(node.x) && Number.isFinite(node.y)) ? "custom" : view;
        const layout = layoutGraph(graph.nodes, graph.edges, layoutView, flowOrientation);
        return normalizeBoardGraph({ nodes: layout.nodes, edges: graph.edges });
    }

    function legacyEditorBoard(view) {
        const legacy = normalizeBoardGraph(readStorage(storageKey));
        if (!legacy) return null;
        const erNodes = legacy.nodes.filter((node) => isErSpecificShape(node.shape));
        const wasErDraft = legacy.nodes.some((node) => /^er-(table|attribute|relationship)-/.test(node.id))
            || (erNodes.length > 0 && !legacy.nodes.some((node) => node.shape === "operation" || node.shape === "cte"));
        if (view === "flow") {
            if (wasErDraft) return null;
            return normalizeBoardGraph({ nodes: legacy.nodes.filter((node) => !isErSpecificShape(node.shape)), edges: legacy.edges });
        }
        if (wasErDraft) return legacy;
        if (!erNodes.length) return null;

        const base = boardWithLayout(graphForView("er"), "er");
        const nodes = new Map(base.nodes.map((node) => [node.id, node]));
        const entities = new Map(base.nodes.filter((node) => node.shape === "strong-entity").map((node) => [tableKey(node.label), node.id]));
        const erIds = new Set(erNodes.map((node) => node.id));
        const erEdges = legacy.edges.filter((edge) => erIds.has(edge.from) || erIds.has(edge.to));
        const connected = new Set([...erEdges.flatMap((edge) => [edge.from, edge.to]), ...erNodes.map((node) => node.entityId)]);
        const remappedIds = new Map();
        for (const node of legacy.nodes) {
            if (node.shape !== "strong-entity" || !connected.has(node.id)) continue;
            const existingId = entities.get(tableKey(node.label));
            if (existingId) remappedIds.set(node.id, existingId);
            else nodes.set(node.id, node);
        }
        const remap = (id) => remappedIds.get(id) || id;
        for (const node of erNodes) nodes.set(node.id, { ...node, entityId: remap(node.entityId) });
        const edges = base.edges.concat(erEdges.map((edge) => ({ ...edge, id: `legacy-er-${edge.id}`, from: remap(edge.from), to: remap(edge.to) })));
        return normalizeBoardGraph({ nodes: [...nodes.values()], edges });
    }

    function seedCustomBoardFromAnalysis(view, useGenerated = false) {
        const graph = useGenerated ? generatedGraphForView(view) : graphForView(view);
        setCustomBoard(boardWithLayout(graph, view));
        canvasOriginForBoard().current = storedGraphOrigin(useGenerated ? null : savedViewOverrides[view]);
        selectedNodeIds = [];
        saveCustomBoard();
    }

    function connectSelected() {
        if (selectedNodeIds.length !== 2) return;
        const from = customNodes.find((node) => node.id === selectedNodeIds[0]);
        const to = customNodes.find((node) => node.id === selectedNodeIds[1]);
        if (!from || !to) return;
        openEdgeDialog(null, from, to);
    }

    function openEdgeDialog(edge = null, from = null, to = null) {
        editingEdgeId = edge?.id || null;
        const source = from || customNodes.find((node) => node.id === edge?.from);
        const target = to || customNodes.find((node) => node.id === edge?.to);
        document.getElementById("edgeDialogTitle").textContent = editingEdgeId ? "Edit connector" : "Connect nodes";
        document.getElementById("confirmEdgeButton").innerHTML = editingEdgeId ? "Save link <span>→</span>" : "Create link <span>→</span>";
        document.getElementById("edgeDirection").textContent = `${source?.label || "Source"}  →  ${target?.label || "Target"}`;
        document.getElementById("newEdgeLabel").value = edge?.label || "";
        const style = document.getElementById("newEdgeType");
        style.querySelector('[value="LINE"]').hidden = false;
        style.value = edge?.type && ["FLOW", "LINE", "SUBQUERY", "OUTPUT", "RELATIONSHIP"].includes(edge.type)
            ? edge.type : isErView() ? "RELATIONSHIP" : "FLOW";
        document.getElementById("newEdgeCardinality").value = edge?.cardinality || "";
        document.getElementById("newEdgeLineStyle").value = edge?.lineStyle || "";
        document.getElementById("newEdgeLineWidth").value = edge?.lineWidth ?? "";
        document.getElementById("newEdgeLineRoute").value = edge?.lineRoute || "";
        document.getElementById("newEdgeLineCap").value = edge?.lineCap || "";
        document.getElementById("newEdgeLineOpacity").value = edge?.lineOpacity ?? "";
        document.getElementById("newEdgeMarkerShape").value = edge?.markerShape || "";
        document.getElementById("newEdgeMarkerSize").value = edge?.markerSize ?? "";
        const lineColor = document.getElementById("newEdgeLineColor");
        const labelColor = document.getElementById("newEdgeLabelColor");
        const defaultLineColor = () => style.value === "RELATIONSHIP" ? "#d6a241" : "#7185a6";
        const defaultLabelColor = document.documentElement.dataset.theme === "dark" ? "#b5c3d8" : "#526782";
        for (const [field, value, fallback] of [[lineColor, edge?.lineColor, defaultLineColor()], [labelColor, edge?.labelColor, defaultLabelColor]]) {
            field.value = value || fallback;
            field.dataset.active = String(Boolean(value));
            field.oninput = () => { field.dataset.active = "true"; };
        }
        document.getElementById("clearEdgeColors").onclick = () => {
            lineColor.dataset.active = labelColor.dataset.active = "false";
            lineColor.value = defaultLineColor();
            labelColor.value = defaultLabelColor;
        };
        document.getElementById("newEdgeLabelFont").value = edge?.labelFontFamily || "";
        document.getElementById("newEdgeLabelSize").value = edge?.labelFontSize || "";
        document.getElementById("newEdgeLabelWeight").value = edge?.labelFontWeight || "";
        document.getElementById("newEdgeLabelItalic").checked = Boolean(edge?.labelItalic);
        document.getElementById("newEdgeLabelUnderline").checked = Boolean(edge?.labelUnderline);
        document.getElementById("newEdgeLabelStrike").checked = Boolean(edge?.labelStrike);
        document.getElementById("newEdgeLabelPosition").value = edge?.labelPosition ?? "";
        document.getElementById("newEdgeLabelOffset").value = edge?.labelOffset ?? "";
        document.getElementById("newEdgeLabelHalo").value = edge?.labelHalo ?? "";
        document.getElementById("newEdgeArrowStart").checked = edge ? edgeHasStartArrow(edge) : false;
        document.getElementById("newEdgeArrowEnd").checked = edge ? edgeHasArrow(edge) : !["RELATIONSHIP", "LINE"].includes(style.value);
        style.onchange = () => {
            if (lineColor.dataset.active !== "true") lineColor.value = defaultLineColor();
            if (edge) return;
            document.getElementById("newEdgeArrowEnd").checked = !["RELATIONSHIP", "LINE"].includes(style.value);
        };
        document.getElementById("edgeDialog").showModal();
        document.getElementById("newEdgeLabel").focus();
    }

    function setConnectMode(enabled) {
        connectMode = Boolean(enabled);
        const connector = document.getElementById("connectorTool");
        connector?.setAttribute("aria-pressed", connectMode ? "true" : "false");
        diagramCard.classList.toggle("connect-mode", connectMode);
        if (!connectMode || selectedNodeIds.length !== 1) selectedNodeIds = [];
        selectedEdgeId = null;
        updateSelectionHighlight();
        const source = connectMode && activeNodes.find((node) => node.id === selectedNodeIds[0]);
        selectionHint.textContent = source ? `Choose a target for ${source.label}` : connectMode ? "Select a source, then a target" : "Saved in this browser";
        updateCustomButtons();
    }

    function exportCustomBoard() {
        if (!canDownloadDriveBoard()) return;
        const payload = { format: "querycanvas-board-v2", nodes: customNodes, edges: customEdges };
        const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = "querycanvas-board.json";
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function visibleTextLines(textNode, bottom) {
        const text = textNode.data;
        const range = document.createRange();
        range.selectNodeContents(textNode);
        const rects = range.getClientRects();
        if (rects.length === 1) return [{ text, rect: rects[0] }];

        const lines = [];
        let start = 0;
        let top = null;
        const appendLine = (end) => {
            const line = text.slice(start, end).trimEnd();
            if (!line) return;
            range.setStart(textNode, start);
            range.setEnd(textNode, start + line.length);
            lines.push({ text: line, rect: range.getBoundingClientRect() });
        };
        // A text range reports browser line breaks even when part of the node is off-screen.
        for (let index = 0; index < text.length;) {
            const next = index + (text.codePointAt(index) > 0xffff ? 2 : 1);
            range.setStart(textNode, index);
            range.setEnd(textNode, next);
            const rect = range.getBoundingClientRect();
            if (rect.width && (top === null || rect.top > top + 1)) {
                if (top !== null) appendLine(index);
                if (rect.top >= bottom) return lines;
                start = index;
                top = rect.top;
            }
            index = next;
        }
        appendLine(text.length);
        return lines;
    }

    function exportTextStyle(style, xml, fill = style.color) {
        return `font-family="${xml(style.fontFamily)}" font-size="${xml(style.fontSize)}" font-weight="${xml(style.fontWeight)}" font-style="${xml(style.fontStyle)}" letter-spacing="${xml(style.letterSpacing)}" text-decoration="${xml(style.textDecorationLine)}" fill="${xml(fill)}"`;
    }

    function exportNodeText(element, x, y, xml) {
        const content = element.querySelector(".diagram-node-content");
        const nodeBox = element.getBoundingClientRect();
        const contentBox = content.getBoundingClientRect();
        const labels = [...content.children].flatMap((label) =>
            label.matches(".diagram-node-extra:not([hidden])") ? [...label.children] : [label]);
        return labels.map((label) => {
            const textNode = label.firstChild;
            if (!textNode?.data || label.hidden || !label.getClientRects().length) return "";
            const labelBox = label.getBoundingClientRect();
            const clippingBox = label.closest(".diagram-node-extra")?.getBoundingClientRect() || contentBox;
            const left = Math.max(nodeBox.left, clippingBox.left, labelBox.left);
            const top = Math.max(nodeBox.top, clippingBox.top, labelBox.top);
            const right = Math.min(nodeBox.right, clippingBox.right, labelBox.right);
            const bottom = Math.min(nodeBox.bottom, clippingBox.bottom, labelBox.bottom);
            if (right <= left || bottom <= top) return "";

            const lines = visibleTextLines(textNode, bottom).map(({ text, rect }) => {
                if (!rect.width || rect.bottom <= top || rect.top >= bottom) return "";
                const lineX = x + (rect.left - nodeBox.left) / zoom;
                const lineY = y + (rect.top + rect.height / 2 - nodeBox.top) / zoom;
                return `<text x="${lineX}" y="${lineY}" dominant-baseline="central" textLength="${rect.width / zoom}" lengthAdjust="spacingAndGlyphs">${xml(text)}</text>`;
            }).join("");
            const clipX = x + (left - nodeBox.left) / zoom;
            const clipY = y + (top - nodeBox.top) / zoom;
            const width = (right - left) / zoom;
            const height = (bottom - top) / zoom;
            return `<svg x="${clipX}" y="${clipY}" width="${width}" height="${height}" viewBox="${clipX} ${clipY} ${width} ${height}" overflow="hidden"><g ${exportTextStyle(getComputedStyle(label), xml)}>${lines}</g></svg>`;
        }).join("");
    }

    function exportLayoutDividers(element, x, y, xml) {
        const path = element?.querySelector(".layout-divider-layer path");
        if (!path) return "";
        const dash = path.getAttribute("stroke-dasharray");
        const cap = path.getAttribute("stroke-linecap");
        return `<path d="${xml(path.getAttribute("d"))}" transform="translate(${x} ${y})" fill="none" stroke="${xml(getComputedStyle(path).stroke)}" stroke-width="${xml(path.getAttribute("stroke-width"))}"${dash ? ` stroke-dasharray="${xml(dash)}"` : ""}${cap ? ` stroke-linecap="${xml(cap)}"` : ""}/>`;
    }

    function exportStepLanes(element, x, y, xml) {
        const layer = element?.querySelector(".step-lanes");
        if (!layer) return "";
        const left = x + element.clientLeft;
        const top = y + element.clientTop;
        return [...layer.children].map((lane, index) => {
            const laneStyle = getComputedStyle(lane);
            const label = lane.firstElementChild;
            const labelStyle = getComputedStyle(label);
            const laneX = left + lane.offsetLeft;
            const laneY = top + lane.offsetTop;
            const width = lane.offsetWidth;
            const height = lane.offsetHeight;
            const labelY = (parseFloat(labelStyle.paddingTop) || 0) + (parseFloat(labelStyle.fontSize) || 12);
            const labelX = parseFloat(labelStyle.paddingLeft) || 0;
            const topStroke = xml(laneStyle.borderTopColor);
            const dividerWidth = parseFloat(laneStyle.borderLeftWidth) || 1;
            const dividerStyle = dividerStrokeAttributes(laneStyle.borderLeftStyle, dividerWidth);
            const dividerAttributes = Object.entries(dividerStyle).map(([name, value]) => ` ${name}="${xml(value)}"`).join("");
            const divider = index ? `<path d="M ${dividerWidth / 2} 0 V ${height}" fill="none" stroke="${xml(laneStyle.borderLeftColor)}" stroke-width="${dividerWidth}"${dividerAttributes}/>` : "";
            return `<svg x="${laneX}" y="${laneY}" width="${width}" height="${height}" overflow="hidden">
                <rect width="${width}" height="${height}" fill="${xml(laneStyle.backgroundColor)}"/>
                <path d="M 0 .5 H ${width}" fill="none" stroke="${topStroke}"/>
                <path d="M 0 ${label.offsetHeight - .5} H ${width}" fill="none" stroke="${xml(labelStyle.borderBottomColor)}"/>
                ${divider}<text x="${labelX}" y="${labelY}" ${exportTextStyle(labelStyle, xml)}>${xml(label.textContent)}</text>
            </svg>`;
        }).join("");
    }

    function buildExportSvg({ transparent = false } = {}) {
        const dimensions = (node) => {
            const element = nodeElements.get(node.id);
            if (element?.offsetWidth && element.offsetHeight) return { width: element.offsetWidth, height: element.offsetHeight };
            if (freeformShapeSizes[node.shape]) return freeformShapeSizes[node.shape];
            if (["relationship", "identifying-relationship"].includes(node.shape)) return { width: 220, height: 150 };
            if (["attribute", "key-attribute", "multivalued-attribute", "derived-attribute"].includes(node.shape)) return { width: 235, height: 100 };
            if (["strong-entity", "weak-entity"].includes(node.shape)) return { width: 300, height: 150 };
            return { width: 300, height: 132 };
        };
        const measured = activeNodes.map((node) => {
            const point = positions.get(node.id) || node;
            return { node, x: Number.isFinite(point.x) ? point.x : 40, y: Number.isFinite(point.y) ? point.y : 40, ...dimensions(node) };
        });
        const pad = 64;
        const minX = measured.length ? Math.min(...measured.map((item) => item.x - pad)) : 0;
        const minY = measured.length ? Math.min(...measured.map((item) => item.y - pad)) : 0;
        const maxX = Math.max(minX + 900, ...measured.map((item) => item.x + item.width + pad));
        const maxY = Math.max(minY + 560, ...measured.map((item) => item.y + item.height + pad));
        const width = Math.ceil(maxX - minX);
        const height = Math.ceil(maxY - minY);
        const xml = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" })[character]);
        const dark = document.documentElement.dataset.theme === "dark";
        const background = getComputedStyle(document.documentElement).getPropertyValue("--paper").trim() || (dark ? "#101722" : "#f8faff");
        const colors = dark
            ? { table: ["#1d304e", "#80a9ff"], operation: ["#3a2430", "#f38d9d"], cte: ["#193d37", "#58c8a5"], relationship: ["#3d3423", "#f2bd56"], attribute: ["#223a36", "#72cdb5"], note: ["#292c48", "#a9a7ff"] }
            : { table: ["#eef4ff", "#7496e8"], operation: ["#fff1f0", "#ea7c85"], cte: ["#e9f7f2", "#5eae91"], relationship: ["#fff5e4", "#ddaa44"], attribute: ["#eef8f4", "#63aa91"], note: ["#f3f1ff", "#8980d5"] };
        const itemById = new Map(measured.map((item) => [item.node.id, item]));
        const edgeSvg = activeEdges.map((edge, index) => {
            const from = itemById.get(edge.from);
            const to = itemById.get(edge.to);
            if (!from || !to) return "";
            const a = { x: from.x - minX, y: from.y - minY };
            const b = { x: to.x - minX, y: to.y - minY };
            const { path } = edgeRoute(edge, a, b, { ...from, shape: from.node.shape }, { ...to, shape: to.node.shape });
            const stroke = edge.lineColor || (edge.type === "RELATIONSHIP" ? colors.relationship[1] : dark ? "#7185a6" : "#9aa9bf");
            const width = Number.isFinite(edge.lineWidth) ? edge.lineWidth : 2.4;
            const strokeOptions = {
                ...(edge.type === "SUBQUERY" && !edge.lineStyle ? { "stroke-dasharray": "6 5" } : {}),
                ...edgeStrokeOverrides(edge)
            };
            const attributes = Object.entries(strokeOptions).map(([name, value]) => ` ${name}="${xml(value)}"`).join("");
            const markerId = `exportArrow${index}`;
            const markers = edgeHasArrow(edge) || edgeHasStartArrow(edge)
                ? `<defs>${createConnectorMarker(edge, markerId, stroke).outerHTML}</defs>` : "";
            return `${markers}<path d="${path}" fill="none" stroke="${xml(stroke)}" stroke-width="${width}"${attributes}${edgeHasStartArrow(edge) ? ` marker-start="url(#${markerId})"` : ""}${edgeHasArrow(edge) ? ` marker-end="url(#${markerId})"` : ""}/>`;
        }).join("");
        const edgeLabels = [...edgeLayer.querySelectorAll(".edge-label")].map((label) => {
            const style = getComputedStyle(label);
            const x = label.x.baseVal.getItem(0).value - minX;
            const y = label.y.baseVal.getItem(0).value - minY;
            const stroke = transparent && !parseFloat(label.style.strokeWidth) ? "none" : background;
            return `<text x="${x}" y="${y}" text-anchor="${xml(style.textAnchor)}" ${exportTextStyle(style, xml, style.fill)} stroke="${xml(stroke)}" stroke-width="${xml(style.strokeWidth)}" paint-order="stroke" stroke-linejoin="round">${xml(label.textContent)}</text>`;
        }).join("");
        const renderNode = (item, index) => {
            const node = item.node;
            const x = item.x - minX, y = item.y - minY, w = item.width, h = item.height;
            const isRelationship = ["relationship", "identifying-relationship"].includes(node.shape);
            const isAttribute = ["attribute", "key-attribute", "multivalued-attribute", "derived-attribute"].includes(node.shape);
            const defaultColors = isRelationship ? colors.relationship : isAttribute ? colors.attribute : node.type === "TABLE" ? colors.table : queryNodeTypes.has(node.type) ? colors.cte : node.type === "OPERATION" ? colors.operation : colors.note;
            const element = nodeElements.get(node.id);
            const style = element ? getComputedStyle(element) : null;
            const angular = Object.hasOwn(angularShapePaths, node.shape);
            const themeFill = angular ? style?.getPropertyValue("--shape-fill").trim()
                : isRelationship ? style?.getPropertyValue("--relationship-fill").trim() : style?.backgroundColor;
            const themeStroke = angular ? style?.getPropertyValue("--shape-stroke").trim()
                : isRelationship ? style?.getPropertyValue("--relationship-stroke").trim() : style?.borderTopColor;
            const fill = xml(node.transparentFill ? "none" : node.fillColor || themeFill || defaultColors[0]);
            const borderless = node.borderStyle === "none" || (node.shape === "image" && !parseFloat(style?.borderTopWidth));
            const stroke = xml(borderless ? "none" : node.strokeColor || themeStroke || defaultColors[1]);
            const radius = cornerRadiusShapes.has(node.shape) && Number.isFinite(node.borderRadius)
                ? node.borderRadius : node.shape === "terminator" ? h / 2 : (parseFloat(style?.borderTopLeftRadius) || 0);
            const strokeWidth = node.borderWidth || (node.shape === "image" ? 1 : isRelationship ? 2.4 : 2);
            const border = node.borderStyle || style?.borderTopStyle;
            const dashAttribute = border === "dashed" ? ' stroke-dasharray="7 5"'
                : border === "dotted" ? ' stroke-dasharray="1 5" stroke-linecap="round"' : "";
            const strokeAttributes = `stroke="${stroke}" stroke-width="${strokeWidth}"${dashAttribute}`;
            const innerStrokeAttributes = `stroke="${stroke}" stroke-width="${Math.max(1, strokeWidth * 0.6)}"${dashAttribute}`;
            let outline = `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${radius}" fill="${fill}" ${strokeAttributes}/>`;
            if (angular) {
                const paths = angularShapePaths[node.shape].map((d, index) =>
                    `<path d="${d}" fill="${index ? "none" : fill}" ${strokeAttributes} stroke-linejoin="round" vector-effect="non-scaling-stroke"/>`
                ).join("");
                outline = `<svg x="${x}" y="${y}" width="${w}" height="${h}" viewBox="0 0 100 100" preserveAspectRatio="none" overflow="visible">${paths}</svg>`;
            } else if (isRelationship) {
                outline = `<polygon points="${x + w / 2},${y} ${x + w},${y + h / 2} ${x + w / 2},${y + h} ${x},${y + h / 2}" fill="${fill}" ${strokeAttributes}/>`;
                if (node.shape === "identifying-relationship") outline += `<polygon points="${x + w * .5},${y + h * .07} ${x + w * .93},${y + h * .5} ${x + w * .5},${y + h * .93} ${x + w * .07},${y + h * .5}" fill="none" ${innerStrokeAttributes}/>`;
            } else if (isAttribute || node.shape === "ellipse") {
                outline = `<ellipse cx="${x + w / 2}" cy="${y + h / 2}" rx="${w / 2 - 2}" ry="${h / 2 - 2}" fill="${fill}" ${strokeAttributes}/>`;
                if (node.shape === "multivalued-attribute") outline += `<ellipse cx="${x + w / 2}" cy="${y + h / 2}" rx="${w / 2 - 9}" ry="${h / 2 - 8}" fill="none" ${innerStrokeAttributes}/>`;
            } else if (node.shape === "weak-entity") {
                outline += `<rect x="${x + 7}" y="${y + 7}" width="${w - 14}" height="${h - 14}" rx="${Math.max(0, radius - 5)}" fill="none" ${innerStrokeAttributes}/>`;
            } else if (node.shape === "database") {
                const cap = h * 0.12;
                outline = `<path d="M ${x},${y + cap} A ${w / 2},${cap} 0 0 1 ${x + w},${y + cap} V ${y + h - cap} A ${w / 2},${cap} 0 0 1 ${x},${y + h - cap} Z" fill="${fill}" ${strokeAttributes}/><path d="M ${x},${y + cap} A ${w / 2},${cap} 0 0 0 ${x + w},${y + cap}" fill="none" ${innerStrokeAttributes}/>`;
            }
            if (node.shape === "image" && element) outline += images.exportImage(element, node, x, y, radius, zoom, xml, index);
            const opacity = Math.max(0.1, Math.min(1, (Number(node.opacity) || 100) / 100));
            const shadow = ["soft", "strong"].includes(node.shadow) ? ` filter="url(#nodeShadow-${node.shadow})"` : "";
            return `<g opacity="${opacity}"${shadow}>${outline}${exportLayoutDividers(element, x, y, xml)}${exportStepLanes(element, x, y, xml)}${element ? exportNodeText(element, x, y, xml) : ""}</g>`;
        };
        const frameSvg = measured.filter(({ node }) => node.shape === "frame")
            .sort((a, b) => (activeGroupMeta.get(a.node.id)?.depth || 0) - (activeGroupMeta.get(b.node.id)?.depth || 0))
            .map(renderNode).join("");
        const nodeSvg = measured.filter(({ node }) => node.shape !== "frame").map(renderNode).join("");
        const title = `QueryCanvas · ${isErView() ? "ER diagram" : isEditorView() ? (editorViewKind(activeView) === "er" ? "ER editor" : "Flow editor") : activeView === "custom" ? "Manual diagram" : "Query flow"}`;
        const backdrop = transparent ? "" : `<rect width="100%" height="100%" fill="${background}"/><rect width="100%" height="100%" fill="url(#dots)"/>`;
        const shadows = '<filter id="nodeShadow-soft" x="-30%" y="-45%" width="160%" height="190%"><feDropShadow dx="1" dy="3" stdDeviation="4" flood-color="#141d2a" flood-opacity=".24"/></filter>'
            + '<filter id="nodeShadow-strong" x="-30%" y="-45%" width="160%" height="190%"><feDropShadow dx="2" dy="6" stdDeviation="8" flood-color="#141d2a" flood-opacity=".44"/></filter>';
        return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-labelledby="title"><title id="title">${xml(title)}</title><defs><pattern id="dots" width="24" height="24" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r=".8" fill="${dark ? "#36445b" : "#dce3ee"}"/></pattern>${shadows}</defs>${backdrop}${frameSvg}${edgeSvg}${edgeLabels}${nodeSvg}</svg>`;
    }

    function downloadBlob(blob, filename) {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1500);
    }

    function rasterizeSvg(svg, mimeType = "image/png", quality = 0.94, transparent = false) {
        return new Promise((resolve, reject) => {
            const svgUrl = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml;charset=utf-8" }));
            const image = new Image();
            image.onload = () => {
                const factor = Math.min(1, 14000 / image.naturalWidth, 14000 / image.naturalHeight, Math.sqrt(48000000 / (image.naturalWidth * image.naturalHeight)));
                const output = document.createElement("canvas");
                output.width = Math.max(1, Math.floor(image.naturalWidth * factor));
                output.height = Math.max(1, Math.floor(image.naturalHeight * factor));
                const context = output.getContext("2d");
                if (!context) { URL.revokeObjectURL(svgUrl); reject(new Error("Image export is not supported by this browser.")); return; }
                if (!transparent) {
                    context.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--paper").trim() || "#ffffff";
                    context.fillRect(0, 0, output.width, output.height);
                }
                context.drawImage(image, 0, 0, output.width, output.height);
                output.toBlob((blob) => {
                    URL.revokeObjectURL(svgUrl);
                    if (blob) resolve({ blob, canvas: output });
                    else reject(new Error("The graph image could not be created."));
                }, mimeType, quality);
            };
            image.onerror = () => { URL.revokeObjectURL(svgUrl); reject(new Error("The graph could not be rendered for export.")); };
            image.src = svgUrl;
        });
    }

    async function exportGraphAsPdf(svg) {
        const { canvas } = await rasterizeSvg(svg, "image/jpeg", 0.94);
        const jpeg = atob(canvas.toDataURL("image/jpeg", 0.94).split(",")[1]);
        const pageWidth = 842, pageHeight = 595;
        const scale = Math.min(pageWidth / canvas.width, pageHeight / canvas.height);
        const drawWidth = canvas.width * scale, drawHeight = canvas.height * scale;
        const x = (pageWidth - drawWidth) / 2, y = (pageHeight - drawHeight) / 2;
        const objects = [
            "<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${pageWidth} ${pageHeight}] /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>`,
            `<< /Type /XObject /Subtype /Image /Width ${canvas.width} /Height ${canvas.height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${jpeg.length} >>\nstream\n${jpeg}\nendstream`,
            `<< /Length ${`q ${drawWidth} 0 0 ${drawHeight} ${x} ${y} cm /Im0 Do Q`.length} >>\nstream\nq ${drawWidth} 0 0 ${drawHeight} ${x} ${y} cm /Im0 Do Q\nendstream`
        ];
        let pdf = "%PDF-1.4\n%\xE2\xE3\xCF\xD3\n";
        const offsets = [0];
        objects.forEach((object, index) => {
            offsets.push(pdf.length);
            pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
        });
        const xrefOffset = pdf.length;
        pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
        for (let index = 1; index < offsets.length; index += 1) pdf += `${String(offsets[index]).padStart(10, "0")} 00000 n \n`;
        pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xrefOffset}\n%%EOF`;
        const bytes = new Uint8Array(pdf.length);
        for (let index = 0; index < pdf.length; index += 1) bytes[index] = pdf.charCodeAt(index) & 255;
        downloadBlob(new Blob([bytes], { type: "application/pdf" }), "querycanvas-diagram.pdf");
    }

    async function downloadCurrentGraph() {
        const button = document.getElementById("downloadGraphButton");
        if (!canDownloadDriveBoard() || button.getAttribute("aria-busy") === "true") return;
        const format = document.getElementById("graphExportFormat").value;
        const busy = window.DriveProgress?.spinner("Preparing diagram download…");
        button.setAttribute("aria-busy", "true");
        button.disabled = true;
        if (busy) {
            busy.classList.add("workspace-export-progress");
            reportShell.append(busy);
        }
        try {
            if (busy && document.visibilityState === "visible") {
                await new Promise((resolve) => {
                    const fallback = setTimeout(resolve, 80);
                    requestAnimationFrame(() => requestAnimationFrame(() => {
                        clearTimeout(fallback);
                        resolve();
                    }));
                });
            }
            if (!canDownloadDriveBoard()) return;
            const view = activeView;
            let svg;
            drawCanvasWindow(true);
            try {
                svg = buildExportSvg({ transparent: format === "png" });
            } finally {
                drawCanvasWindow();
            }
            if (format === "pdf") {
                await exportGraphAsPdf(svg);
            } else {
                const mime = format === "jpg" ? "image/jpeg" : "image/png";
                const { blob } = await rasterizeSvg(svg, mime, 0.94, format === "png");
                downloadBlob(blob, `querycanvas-${view}.${format === "jpg" ? "jpg" : "png"}`);
            }
        } catch (error) {
            window.alert(error.message || "The graph could not be downloaded.");
        } finally {
            busy?.remove();
            button.removeAttribute("aria-busy");
            button.disabled = !canDownloadDriveBoard();
        }
    }

    function parseDiagramFile(text) {
        const board = JSON.parse(text);
        const graph = normalizeBoardGraph(board);
        if (!graph) throw new Error("Choose a diagram file that contains nodes and links.");
        // Draft cleanup can drop orphaned links. A file must open in full before it replaces the canvas.
        if (graph.nodes.length !== board.nodes.length || new Set(graph.nodes.map(node => node.id)).size !== graph.nodes.length) {
            throw new Error("Every node needs a label and a unique ID. The current diagram is unchanged.");
        }
        if (graph.edges.length !== board.edges.length || new Set(graph.edges.map(edge => edge.id)).size !== graph.edges.length) {
            throw new Error("Each link must have a unique ID and connect two existing nodes. The current diagram is unchanged.");
        }
        return graph;
    }

    async function importCustomBoard(file, openLocal = false) {
        if (!openLocal && !canEditDriveBoard()) return;
        const view = activeView;
        const key = boardStorageKey(view);
        const sourceFile = driveBoardFile;
        try {
            if (file.size > 16 * 1024 ** 2) throw new Error("Choose a diagram file of 16 MiB or less.");
            const text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
            const graph = parseDiagramFile(text);
            if (sourceFile !== driveBoardFile || (!openLocal && !canEditDriveBoard())) return;
            if (view !== activeView) {
                localStorage.setItem(key, stringifyBoardStorage({ format: "querycanvas-board-v2", ...graph }));
                return;
            }
            if (openLocal && driveBoard) {
                if (driveBoardDirty && !window.confirm("Open this file and discard the unsaved changes in the current diagram?")) return;
                driveBoard = false;
                driveBoardFile = null;
                driveBoardDirty = false;
                canvasHistoryByBoard.delete(key);
                canvasOriginsByBoard.delete(key);
                diagramClipboard = null;
                const url = new URL(location.href);
                url.searchParams.delete("file");
                window.history.replaceState(null, "", url);
                syncDriveBoardActions();
            } else {
                rememberCanvasChange();
            }
            setCustomBoard(graph);
            saveCustomBoard();
            renderGraph(view);
            if (openLocal) {
                fitCanvasToView();
                showDriveBoardStatus(`Opened ${file.name} from this device.`);
            }
        } catch (error) {
            const message = error instanceof SyntaxError ? "Choose a valid diagram JSON file." : error.message;
            if (openLocal) showDriveBoardStatus(message, true);
            else window.alert(message || "This board file could not be opened.");
        }
    }

    function syncDriveBoardActions() {
        if (!drive) return;
        document.getElementById("saveDiagramToDrive").disabled = !canEditDriveBoard();
        document.getElementById("downloadGraphButton").disabled = !canDownloadDriveBoard();
        document.getElementById("exportButton").disabled = !canDownloadDriveBoard();
        document.getElementById("importButton").disabled = !canEditDriveBoard();
        document.getElementById("draftsButton").hidden = driveBoard;
        const saveTemplate = document.getElementById("saveLayoutTemplateButton");
        if (saveTemplate) saveTemplate.hidden = driveBoard;
    }

    function showDriveBoardStatus(message, error = false) {
        const status = document.getElementById("queryDriveStatus");
        status.textContent = message;
        status.classList.toggle("is-error", error);
    }

    function openDriveBoardFile(file) {
        let graph;
        try { graph = parseDiagramFile(file.content); } catch (error) {
            if (error instanceof SyntaxError) throw new Error("This file does not contain a valid QueryCanvas diagram.");
            throw error;
        }
        if (driveBoardDirty && !window.confirm("Open this file and discard the unsaved changes in the current diagram?")) return;
        driveBoard = true;
        driveBoardFile = file;
        driveBoardDirty = false;
        canvasHistoryByBoard.delete(boardStorageKey());
        canvasOriginsByBoard.delete(boardStorageKey());
        diagramClipboard = null;
        panExtent = { width: 0, height: 0 };
        setConnectMode(false);
        setCustomBoard(graph);
        renderGraph("custom");
        fitCanvasToView();
        syncDriveBoardActions();
        showDriveBoardStatus(`Opened ${file.name} from Drive.${canEditDriveBoard() ? "" : " Read only."}`);
        const url = new URL(location.href);
        url.searchParams.set("file", file.id);
        window.history.replaceState(null, "", url);
    }

    function saveDiagramToDrive() {
        if (!canEditDriveBoard()) return;
        drive.show({
            mode: "save", kind: "diagram",
            extension: ".json", filename: driveBoardFile?.name || "workflow.json", folderId: driveBoardFile?.parent,
            update: driveBoardFile?.id, allowCopy: canDownloadDriveBoard(),
            version: driveBoardFile?.updated_at,
            read: () => ({ content: currentCanvasSnapshot() }),
            onSave(file) {
                driveBoard = true;
                driveBoardFile = file;
                driveBoardDirty = false;
                syncDriveBoardActions();
                selectionHint.textContent = "Saved to Drive";
                showDriveBoardStatus(`Saved ${file.name} to Drive.`);
                const url = new URL(location.href);
                url.searchParams.set("file", file.id);
                window.history.replaceState(null, "", url);
            }
        });
    }

    function setupAnalyzedDiagramDrive() {
        const button = document.getElementById("saveAnalyzedDiagramToDrive");
        const picker = window.QueryCanvasDrive;
        if (!button || !picker) return;
        const status = document.getElementById("diagramDriveStatus");
        const savedViews = new Map();
        button.addEventListener("click", () => {
            if (!activeNodes.length) {
                status.textContent = "Build a diagram before saving it to Drive.";
                status.hidden = false;
                return;
            }
            const view = editorViewKind(activeView) || activeView;
            const file = savedViews.get(view);
            const graph = normalizeBoardGraph({
                nodes: activeNodes.map((node) => ({ ...node, ...positions.get(node.id) })),
                edges: activeEdges
            });
            const snapshot = stringifyBoardStorage({ format: "querycanvas-board-v2", ...graph });
            picker.show({
                mode: "save", kind: "diagram", extension: ".json",
                filename: file?.name || (view === "er" ? "er-diagram.json" : "query-flow.json"),
                folderId: file?.parent, update: file?.permissions?.includes("edit") ? file.id : null,
                version: file?.updated_at,
                read: () => ({ content: snapshot }),
                onSave(saved) {
                    savedViews.set(view, saved);
                    const link = document.createElement("a");
                    const url = new URL(button.dataset.designerUrl, location.href);
                    url.searchParams.set("file", saved.id);
                    link.href = url.href;
                    link.textContent = saved.name;
                    status.replaceChildren("Saved to Drive. Open in Designer: ", link);
                    status.hidden = false;
                }
            });
        });
    }

    function updateLayoutDividerControls() {
        const layout = document.getElementById("newNodeLayoutMode").value;
        const mode = document.getElementById("newNodeLayoutDividers");
        const steps = layout === "steps";
        for (const option of mode.options) {
            option.disabled = !steps && option.value !== normalizeDividerMode(option.value, layout);
        }
        document.getElementById("nodeDividerModeSetting").hidden = steps;
        if (!steps) mode.value = normalizeDividerMode(mode.value, layout);
        const enabled = steps || mode.value !== "none";
        document.getElementById("nodeDividerAppearance").hidden = !enabled;
        const help = document.getElementById("nodeDividerHelp");
        help.hidden = !steps && (layout !== "free" || !enabled);
        help.textContent = steps ? "Step columns always have dividers." : "Guides cross the center of the free positioning area.";
        const theme = document.getElementById("newNodeDividerTheme");
        document.getElementById("newNodeDividerColor").disabled = theme.checked;
    }

    function populateLayoutDividerControls(node) {
        const mode = document.getElementById("newNodeLayoutDividers");
        mode.value = normalizeDividerMode(node?.layoutDividers, node?.layoutMode);
        mode.onchange = updateLayoutDividerControls;
        document.getElementById("newNodeDividerStyle").value = node?.layoutDividerStyle ?? "solid";
        document.getElementById("newNodeDividerWidth").value = node?.layoutDividerWidth ?? 1;
        const theme = document.getElementById("newNodeDividerTheme");
        theme.checked = !node?.layoutDividerColor;
        theme.onchange = updateLayoutDividerControls;
        document.getElementById("newNodeDividerColor").value = node?.layoutDividerColor || "#8294ae";
    }

    function layoutDividerFormValues(layout) {
        const mode = document.getElementById("newNodeLayoutDividers").value;
        return {
            layoutDividers: normalizeDividerMode(mode, layout),
            layoutDividerStyle: document.getElementById("newNodeDividerStyle").value,
            layoutDividerWidth: appearanceNumber(document.getElementById("newNodeDividerWidth").valueAsNumber, 1, 12) ?? 1,
            layoutDividerColor: document.getElementById("newNodeDividerTheme").checked ? null : document.getElementById("newNodeDividerColor").value
        };
    }

    function openNodeDialog(node = null) {
        editingNodeId = node?.id || null;
        images.edit(node);
        document.getElementById("nodeDialogTitle").textContent = node?.shape === "image" ? "Edit image" : editingNodeId ? "Edit element" : "Add an element";
        document.getElementById("confirmNodeButton").innerHTML = editingNodeId ? "Save changes <span>→</span>" : "Add element <span>→</span>";
        document.getElementById("newNodeLabel").value = node?.label || "";
        const typeSelect = document.getElementById("newNodeType");
        const shapeSelect = document.getElementById("newNodeShape");
        shapeSelect.querySelector('option[value="image"]')?.remove();
        if (node?.shape === "image") shapeSelect.add(new Option("Image", "image"));
        const colorSelect = document.getElementById("newNodeColor");
        const containerToggle = document.getElementById("newNodeIsContainer");
        const layoutOptions = document.getElementById("nodeLayoutOptions");
        const containerSetting = document.getElementById("nodeContainerSetting");
        const layoutMode = document.getElementById("newNodeLayoutMode");
        const stepSettings = document.getElementById("newNodeStepSettings");
        const stepList = document.getElementById("newNodeStepList");
        const addStepButton = document.getElementById("addNodeStepButton");
        const draftSteps = normalizedSteps(node?.layoutSteps);
        let nextStep = draftSteps.length + 1;
        function showStepSettings(focusIndex = -1) {
            const rows = draftSteps.map((step, index) => {
                const row = document.createElement("div");
                row.className = "step-settings-row";
                const label = document.createElement("label");
                label.append(`Column ${index + 1}`);
                const input = document.createElement("input");
                input.type = "text";
                input.maxLength = 80;
                input.value = step.label;
                input.dataset.stepId = step.id;
                input.addEventListener("input", () => { step.label = input.value; });
                label.append(input);
                const remove = document.createElement("button");
                remove.type = "button";
                remove.className = "tool-button";
                remove.textContent = "Remove";
                remove.setAttribute("aria-label", `Remove column ${index + 1}`);
                remove.disabled = draftSteps.length === 1;
                remove.addEventListener("click", () => {
                    draftSteps.splice(index, 1);
                    showStepSettings(Math.min(index, draftSteps.length - 1));
                });
                row.append(label, remove);
                return row;
            });
            stepList.replaceChildren(...rows);
            if (focusIndex >= 0) rows[focusIndex]?.querySelector("input").focus();
        }
        addStepButton.onclick = () => {
            while (draftSteps.some((step) => step.label === `Step ${nextStep}`)) nextStep += 1;
            draftSteps.push({ id: `step-${Date.now()}-${nextStep}`, label: `Step ${nextStep}` });
            nextStep += 1;
            showStepSettings(draftSteps.length - 1);
        };
        showStepSettings();
        layoutMode.onchange = updateContainerControls;
        colorSelect.disabled = false;
        colorSelect.closest("label").hidden = false;
        for (const option of [...typeSelect.options, ...shapeSelect.options]) option.hidden = false;
        shapeSelect.onchange = () => {
            if (shapeSelect.value === "frame") {
                containerToggle.checked = true;
                typeSelect.value = "SHAPE";
            }
            updateContainerControls();
            if (shapeSelect.value === "view") {
                typeSelect.value = "VIEW";
                return;
            }
            if (freeformShapes.has(shapeSelect.value)) {
                typeSelect.value = "SHAPE";
                return;
            }
            if (["relationship", "identifying-relationship", "operation"].includes(shapeSelect.value)) typeSelect.value = "OPERATION";
            else if (shapeSelect.value === "cte") typeSelect.value = "CTE";
            else if (["attribute", "key-attribute", "multivalued-attribute", "derived-attribute", "note"].includes(shapeSelect.value)) typeSelect.value = "NOTE";
            else if (shapeSelect.value !== "auto") typeSelect.value = "TABLE";
            updateContainerControls();
        };
        typeSelect.onchange = () => { shapeSelect.value = "auto"; updateContainerControls(); };
        containerToggle.checked = Boolean(node?.isGroup);
        containerToggle.onchange = () => {
            if (containerToggle.checked) {
                shapeSelect.value = "frame";
                typeSelect.value = "SHAPE";
            } else if (node?.isGroup) {
                shapeSelect.disabled = false;
                typeSelect.disabled = false;
                shapeSelect.value = "auto";
            }
            updateContainerControls();
        };
        function updateContainerControls() {
            const isContainer = containerToggle.checked;
            const visibleShape = isContainer ? "frame" : safeShape(shapeSelect.value, typeSelect.value);
            const radiusField = document.getElementById("newNodeBorderRadius");
            radiusField.disabled = !cornerRadiusShapes.has(visibleShape);
            document.getElementById("nodeCornerRadiusSetting").hidden = radiusField.disabled;
            document.getElementById("newNodeTextVertical").disabled = isContainer;
            layoutOptions.hidden = !isContainer;
            stepSettings.hidden = !isContainer || layoutMode.value !== "steps";
            if (isContainer) updateLayoutDividerControls();
            const columnsSetting = document.getElementById("newNodeLayoutColumns").closest("label");
            if (columnsSetting) columnsSetting.hidden = layoutMode.value !== "grid";
            containerSetting.hidden = false;
            shapeSelect.disabled = isContainer;
            typeSelect.disabled = isContainer;
        }
        typeSelect.querySelector("[data-derived-type]")?.remove();
        if (queryNodeTypes.has(node?.type) && node.type !== "CTE") {
            const option = new Option(node.type, node.type);
            option.dataset.derivedType = "";
            typeSelect.add(option);
        }
        typeSelect.value = node?.type || (isErView() ? "TABLE" : "SHAPE");
        shapeSelect.value = node?.shape || "auto";
        if (node?.isGroup) shapeSelect.value = "frame";
        document.getElementById("newNodeDetail").value = node?.detail || "";
        colorSelect.value = node?.color || "";
        document.getElementById("newNodeWidth").value = (node?.isGroup ? node.layoutMinWidth : node?.width) ?? "";
        document.getElementById("newNodeHeight").value = (node?.isGroup ? node.layoutMinHeight : node?.height) ?? "";
        document.getElementById("newNodeLegend").value = node?.legend || "";
        document.getElementById("newNodeFontFamily").value = node?.fontFamily || "";
        document.getElementById("newNodeFontSize").value = node?.fontSize || "";
        document.getElementById("newNodeFontWeight").value = node?.fontWeight || "";
        document.getElementById("newNodeTextAlign").value = node?.textAlign || "";
        document.getElementById("newNodeTextVertical").value = node?.textVertical || "";
        document.getElementById("newNodeLetterSpacing").value = node?.letterSpacing ?? "";
        document.getElementById("newNodeLineHeight").value = node?.lineHeight ?? "";
        document.getElementById("newNodeTypeLabel").value = node?.typeLabel || "";
        document.getElementById("newNodeDetailLabel").value = node?.detailLabel || "";
        document.getElementById("newNodeContentPadding").value = node?.contentPadding ?? "";
        document.getElementById("newNodeItalic").checked = Boolean(node?.textItalic);
        document.getElementById("newNodeUnderline").checked = Boolean(node?.textUnderline);
        document.getElementById("newNodeStrike").checked = Boolean(node?.textStrike);
        document.getElementById("newNodeBorderStyle").value = node?.borderStyle || "";
        document.getElementById("newNodeBorderWidth").value = node?.borderWidth ?? "";
        document.getElementById("newNodeBorderRadius").value = node?.borderRadius ?? "";
        document.getElementById("newNodeShadow").value = node?.shadow || "";
        const transparentFill = document.getElementById("newNodeTransparentFill");
        const fillField = document.getElementById("newNodeFillColor");
        transparentFill.checked = Boolean(node?.transparentFill);
        transparentFill.onchange = () => { fillField.disabled = transparentFill.checked; };
        transparentFill.onchange();
        document.getElementById("newNodeOpacity").value = node?.opacity && node.opacity !== 100 ? node.opacity : "";
        layoutMode.value = node?.layoutMode || "free";
        populateLayoutDividerControls(node);
        document.getElementById("newNodeLayoutColumns").value = node?.layoutColumns || 2;
        document.getElementById("newNodeLayoutGap").value = Number.isFinite(node?.layoutGap) ? node.layoutGap : 24;
        document.getElementById("newNodeLayoutPadding").value = Number.isFinite(node?.layoutPadding) ? node.layoutPadding : 28;
        const customColorFields = [
            ["newNodeFillColor", node?.fillColor, "#ffffff"],
            ["newNodeStrokeColor", node?.strokeColor, "#6689ca"],
            ["newNodeTextColor", node?.textColor, "#243247"]
        ];
        for (const [id, value, fallback] of customColorFields) {
            const field = document.getElementById(id);
            field.value = value || fallback;
            field.dataset.active = value ? "true" : "false";
            field.oninput = () => { field.dataset.active = "true"; };
        }
        document.getElementById("clearNodeColors").onclick = () => {
            for (const [id, , fallback] of customColorFields) {
                const field = document.getElementById(id);
                field.value = fallback;
                field.dataset.active = "false";
            }
        };
        updateContainerControls();
        document.getElementById("nodeDialog").showModal();
        if (node?.layoutMode === "steps") {
            stepSettings.scrollIntoView({ block: "center" });
            addStepButton.focus({ preventScroll: true });
        } else {
            document.getElementById("newNodeLabel").focus();
        }
    }

    function activateView(view) {
        if (view === activeView) return;
        const previousView = activeView;
        const previousScroll = { left: viewport.scrollLeft, top: viewport.scrollTop };
        setConnectMode(false);
        const kind = editorViewKind(view);
        if (view === "flow" || view === "er") savedViewOverrides[view] = readPublishedView(view);
        activeView = view;
        if (kind) {
            const key = boardStorageKey(view);
            const origin = canvasOriginForBoard(key);
            const stored = readStorage(key);
            origin.current = origin.saved = storedGraphOrigin(stored);
            const draft = restoreFlowQueryTypes(normalizeBoardGraph(stored), kind);
            if (draft) setCustomBoard(kind === "er" ? restoreErBoard(stored, draft, key) : draft);
            else {
                savedViewOverrides[kind] = readPublishedView(kind);
                const legacy = legacyEditorBoard(kind);
                if (legacy) {
                    setCustomBoard(kind === "er" ? restoreErBoard(null, legacy, key) : restoreFlowQueryTypes(legacy));
                    saveCustomBoard();
                } else seedCustomBoardFromAnalysis(kind);
            }
        } else if (view === "custom") {
            loadManualBoard();
        }
        renderGraph(view);
        if (view === "er" && previousView === "er-edit" && savedViewOverrides.er) viewport.scrollTo(previousScroll);
        else if (arrangedViewPositions.has(view)) fitCanvasToView();
        else fitCanvasToView(view === "flow" ? 0.8 : view === "flow-edit" ? 0.7 : undefined);
    }

    document.querySelectorAll(".view-tab").forEach((tab) => tab.addEventListener("click", () => activateView(tab.dataset.view)));
    document.getElementById("zoomFitButton").addEventListener("click", () => fitCanvasToView());
    document.getElementById("zoomInButton").addEventListener("click", () => setCanvasZoom(zoom * 1.18));
    document.getElementById("zoomOutButton").addEventListener("click", () => setCanvasZoom(zoom / 1.18));
    toggleLineageButton?.addEventListener("click", () => {
        const open = lineageToolbar.hidden;
        setLineagePanelOpen(open);
        if (open) {
            if (!lineageTable.disabled) (lineageColumn.disabled ? lineageTable : lineageColumn).focus({ preventScroll: true });
        } else if (columnTrace) {
            updateLineageColumns();
            clearGraphSelection();
        }
    });
    lineageTable?.addEventListener("change", () => {
        updateLineageColumns();
        clearGraphSelection();
    });
    lineageColumn?.addEventListener("change", startColumnTrace);
    nextLineageButton?.addEventListener("click", () => {
        if (!columnTrace?.stepIds.length) return;
        const trace = columnTrace;
        trace.index = (trace.index + 1) % trace.stepIds.length;
        const id = trace.stepIds[trace.index];
        showTraceStep(id);
        revealLineageNode(id);
    });
    expandTraceMatchesButton?.addEventListener("click", () => {
        const ids = expandableTraceSteps();
        if (ids.some((id) => !expandedFlowNodes.has(id))) setFlowCardsExpanded(ids, true, flowViewportAnchor());
        else if (ids.length) collapseTraceMatches(ids);
    });
    clearLineageButton?.addEventListener("click", () => {
        updateLineageColumns();
        clearGraphSelection();
        lineageColumn.focus();
    });
    const inspectorToggle = document.getElementById("inspectorToggle");
    const railCollapseButton = document.getElementById("railCollapseButton");
    function setInspectorExpanded(expanded) {
        const mobile = window.matchMedia("(max-width: 760px)").matches;
        diagramCard.classList.toggle("inspector-open", mobile && expanded);
        diagramCard.classList.toggle("inspector-collapsed", !mobile && !expanded);
        inspectorToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
        railCollapseButton.setAttribute("aria-label", expanded ? "Collapse inspector" : "Expand inspector");
        railCollapseButton.title = expanded ? "Collapse inspector" : "Expand inspector";
    }
    if (window.matchMedia("(max-width: 760px)").matches) setInspectorExpanded(false);
    inspectorToggle.addEventListener("click", () => {
        const mobile = window.matchMedia("(max-width: 760px)").matches;
        const expanded = mobile
            ? !diagramCard.classList.contains("inspector-open")
            : diagramCard.classList.contains("inspector-collapsed");
        setInspectorExpanded(expanded);
    });
    railCollapseButton.addEventListener("click", () => setInspectorExpanded(false));
    const paletteToggle = document.getElementById("paletteToggle");
    const paletteCollapseButton = document.getElementById("paletteCollapseButton");
    const paletteReopenButton = document.getElementById("paletteReopenButton");
    function setPaletteExpanded(expanded) {
        diagramCard.classList.toggle("palette-collapsed", !expanded);
        paletteToggle.setAttribute("aria-expanded", String(expanded));
        paletteReopenButton.setAttribute("aria-expanded", String(expanded));
    }
    paletteToggle.addEventListener("click", () => setPaletteExpanded(diagramCard.classList.contains("palette-collapsed")));
    paletteCollapseButton.addEventListener("click", () => {
        setPaletteExpanded(false);
        paletteReopenButton.focus({ preventScroll: true });
    });
    paletteReopenButton.addEventListener("click", () => {
        setPaletteExpanded(true);
        const focusTarget = paletteCollapseButton.getClientRects().length ? paletteCollapseButton : paletteToggle;
        focusTarget.focus({ preventScroll: true });
    });
    document.getElementById("flowHorizontalButton")?.addEventListener("click", () => {
        flowOrientation = "horizontal";
        arrangeCurrentGraph("flow");
    });
    document.getElementById("flowVerticalButton")?.addEventListener("click", () => {
        flowOrientation = "vertical";
        arrangeCurrentGraph("flow");
    });
    document.getElementById("minimapToggle").addEventListener("click", (event) => {
        minimapCollapsed = !minimapCollapsed;
        document.getElementById("mapMinimap").classList.toggle("collapsed", minimapCollapsed);
        event.currentTarget.textContent = minimapCollapsed ? "+" : "−";
        event.currentTarget.setAttribute("aria-expanded", minimapCollapsed ? "false" : "true");
        event.currentTarget.setAttribute("aria-label", minimapCollapsed ? "Expand overview map" : "Collapse overview map");
    });
    const sqlEditor = document.getElementById("editableSqlQuery");
    sqlEditor?.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
            event.preventDefault();
            event.currentTarget.form.requestSubmit();
        }
    });
    const sqlEditorGrip = document.getElementById("sqlEditorGrip");
    if (sqlEditor && sqlEditorGrip) {
        const panel = sqlEditor.closest("details");
        const minHeight = 96;
        const maxHeight = () => Math.max(120, Math.floor(window.innerHeight * 0.72));
        const currentHeight = () => Math.round(sqlEditor.getBoundingClientRect().height);
        const updateHeight = (requestedHeight) => {
            const height = Math.min(maxHeight(), Math.max(minHeight, Math.round(requestedHeight)));
            sqlEditor.style.setProperty("--sql-editor-height", `${height}px`);
            sqlEditorGrip.setAttribute("aria-valuemin", String(minHeight));
            sqlEditorGrip.setAttribute("aria-valuemax", String(maxHeight()));
            sqlEditorGrip.setAttribute("aria-valuenow", String(height));
            sqlEditorGrip.setAttribute("aria-valuetext", `${height} pixels`);
        };
        let resize = null;
        sqlEditorGrip.hidden = false;
        panel.addEventListener("toggle", () => { if (panel.open) updateHeight(currentHeight()); });
        window.addEventListener("resize", () => { if (panel.open) updateHeight(currentHeight()); });
        sqlEditorGrip.addEventListener("pointerdown", (event) => {
            if (event.button !== 0 || !event.isPrimary) return;
            resize = { pointerId: event.pointerId, y: event.clientY, height: currentHeight() };
            sqlEditorGrip.setPointerCapture(event.pointerId);
            event.preventDefault();
        });
        sqlEditorGrip.addEventListener("pointermove", (event) => {
            if (resize?.pointerId === event.pointerId) updateHeight(resize.height + resize.y - event.clientY);
        });
        sqlEditorGrip.addEventListener("lostpointercapture", () => { resize = null; });
        sqlEditorGrip.addEventListener("keydown", (event) => {
            const heights = { ArrowUp: currentHeight() + 24, ArrowDown: currentHeight() - 24, Home: minHeight, End: maxHeight() };
            if (!Object.hasOwn(heights, event.key)) return;
            event.preventDefault();
            updateHeight(heights[event.key]);
        });
    }
    function scheduleCanvasOverlays() {
        scheduleMiniMapDraw();
        scheduleViewportDraw();
    }
    viewport.addEventListener("scroll", scheduleCanvasOverlays, { passive: true });
    window.addEventListener("resize", () => {
        if (window.matchMedia("(max-width: 760px)").matches && !diagramCard.classList.contains("inspector-open")) {
            inspectorToggle.setAttribute("aria-expanded", "false");
        } else if (!window.matchMedia("(max-width: 760px)").matches) {
            inspectorToggle.setAttribute("aria-expanded", diagramCard.classList.contains("inspector-collapsed") ? "false" : "true");
        }
        updateMiniMap();
        scheduleViewportDraw();
    });
    if (window.ResizeObserver) new ResizeObserver(scheduleCanvasOverlays).observe(viewport);
    document.addEventListener("keydown", (event) => {
        const typing = event.target instanceof Element && event.target.closest("input, textarea, select, [contenteditable]");
        const control = event.target instanceof Element && event.target.closest("button, a, [role='button']");
        if (event.code === "Space" && isEditableView() && !typing && !control) {
            spacePanPressed = true;
            event.preventDefault();
        }
    });
    document.addEventListener("keyup", (event) => {
        if (event.code === "Space") spacePanPressed = false;
    });
    window.addEventListener("blur", () => { spacePanPressed = false; });
    viewport.addEventListener("wheel", (event) => {
        const details = event.target.closest(".diagram-node-extra");
        if (details && !event.ctrlKey && !event.metaKey && details.scrollHeight > details.clientHeight) return;
        event.preventDefault();
        const rect = viewport.getBoundingClientRect();
        setCanvasZoom(zoom * Math.exp(-event.deltaY * 0.0015), event.clientX - rect.left, event.clientY - rect.top);
    }, { passive: false });
    viewport.addEventListener("pointerdown", (event) => {
        if (dragState || marqueeState?.pointerId === event.pointerId) return;
        const nodeTarget = event.target.closest(".diagram-node");
        const groupInterior = isGroupInteriorPointer(nodeTarget, event);
        if (event.button !== 0 || event.target.closest(".map-controls, .map-minimap, .graph-empty, .graph-help, .node-details-toggle")) return;
        // Ctrl/meta + drag on blank canvas (or inside a group frame) draws a
        // marquee. On a node, the node's own pointer handlers handle Ctrl+click
        // toggling and dragging so multi-selected nodes can still move together.
        if ((event.ctrlKey || event.metaKey) && !nodeTarget && !connectMode && !spacePanPressed) {
            beginSelectionMarquee(event, viewport);
            return;
        }
        if (nodeTarget && !groupInterior) return;
        if (nodeTarget && groupInterior && (event.ctrlKey || event.metaKey) && !connectMode && !spacePanPressed) {
            beginSelectionMarquee(event, viewport);
            return;
        }
        if (event.target.closest(".graph-edge")) return;
        panState = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop, moved: false, groupInterior };
        // Leave clicks on a frame attached to the frame until a pan actually starts.
        if (!groupInterior) {
            viewport.classList.add("is-panning");
            viewport.setPointerCapture(event.pointerId);
        }
        event.preventDefault();
    });
    viewport.addEventListener("pointermove", (event) => {
        if (marqueeState) {
            updateSelectionMarquee(event);
            return;
        }
        if (!panState || panState.pointerId !== event.pointerId || panState.minimap) return;
        const deltaX = event.clientX - panState.x;
        const deltaY = event.clientY - panState.y;
        if (!panState.moved && Math.abs(deltaX) + Math.abs(deltaY) > 3) {
            panState.moved = true;
            if (panState.groupInterior) {
                viewport.classList.add("is-panning");
                viewport.setPointerCapture(event.pointerId);
            }
        }
        if (panState.moved) {
            panCanvasTo(panState.left - deltaX, panState.top - deltaY);
        }
    });
    const finishPan = (event) => {
        if (!panState || panState.minimap || (event && panState.pointerId !== event.pointerId)) return;
        const clearSelection = !panState.moved && !panState.groupInterior;
        panState = null;
        viewport.classList.remove("is-panning");
        if (clearSelection) clearGraphSelection();
    };
    viewport.addEventListener("pointerup", finishPan);
    viewport.addEventListener("pointercancel", finishPan);
    viewport.addEventListener("pointerleave", (event) => {
        if (panState?.groupInterior && !panState.moved) finishPan(event);
        if (marqueeState?.originNodeId && !marqueeState.moved) finishSelectionMarquee(event);
    });
    viewport.addEventListener("pointerup", finishSelectionMarquee);
    viewport.addEventListener("pointercancel", finishSelectionMarquee);
    viewport.addEventListener("contextmenu", openDiagramContextMenu);
    document.addEventListener("pointerdown", (event) => {
        if (!contextMenu?.hidden && !contextMenu.contains(event.target)) closeDiagramContextMenu();
    });
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && contextMenu && !contextMenu.hidden) closeDiagramContextMenu();
    });
    contextMenu?.addEventListener("click", (event) => {
        const button = event.target.closest("[data-context-action]");
        if (!button || button.disabled || button.hidden) return;
        event.preventDefault();
        const action = button.dataset.contextAction;
        closeDiagramContextMenu();
        if (action === "edit") {
            if (selectedEdgeId) openEdgeDialog(customEdges.find((edge) => edge.id === selectedEdgeId));
            else if (selectedNodeIds.length === 1) openNodeDialog(customNodes.find((node) => node.id === selectedNodeIds[0]));
        } else if (action === "duplicate") duplicateSelectedObjects();
        else if (action === "copy") copySelectedObjects();
        else if (action === "paste") pasteCopiedObjects();
        else if (action === "move-out") moveSelectedOutOfGroup();
        else if (action === "delete") deleteCanvasSelection();
        else if (action === "add") openNodeDialog();
    });
    const minimapSvg = document.getElementById("minimapSvg");
    minimapSvg.addEventListener("pointerdown", (event) => {
        if (event.button !== 0) return;
        const draggingWindow = event.target.id === "minimapWindow";
        panState = { pointerId: event.pointerId, minimap: true };
        minimapSvg.setPointerCapture(event.pointerId);
        centerMapAtPointer(event);
        if (draggingWindow) minimapSvg.classList.add("is-dragging-window");
        event.preventDefault();
    });
    minimapSvg.addEventListener("pointermove", (event) => {
        if (panState?.minimap && panState.pointerId === event.pointerId) centerMapAtPointer(event);
    });
    const finishMinimapPan = (event) => {
        if (!panState?.minimap || (event && panState.pointerId !== event.pointerId)) return;
        panState = null;
        minimapSvg.classList.remove("is-dragging-window");
    };
    minimapSvg.addEventListener("pointerup", finishMinimapPan);
    minimapSvg.addEventListener("pointercancel", finishMinimapPan);
    document.getElementById("addNodeButton").addEventListener("click", () => openNodeDialog());
    document.getElementById("groupSelectedButton")?.addEventListener("click", groupSelectedObjects);
    document.getElementById("ungroupSelectedButton")?.addEventListener("click", ungroupSelectedObjects);
    document.getElementById("copySelectionButton")?.addEventListener("click", copySelectedObjects);
    document.getElementById("pasteSelectionButton")?.addEventListener("click", pasteCopiedObjects);
    document.getElementById("editSelectedButton")?.addEventListener("click", () => {
        if (selectedEdgeId) openEdgeDialog(customEdges.find((edge) => edge.id === selectedEdgeId));
        else if (selectedNodeIds.length === 1) openNodeDialog(customNodes.find((node) => node.id === selectedNodeIds[0]));
    });
    document.getElementById("saveLayoutTemplateButton")?.addEventListener("click", saveSelectedLayoutTemplate);
    document.getElementById("insertLayoutTemplateButton")?.addEventListener("click", insertReusableLayout);
    document.getElementById("savedLayoutTemplates")?.addEventListener("change", updateCustomButtons);
    document.getElementById("emptyAddButton").addEventListener("click", () => openNodeDialog());
    document.getElementById("connectButton").addEventListener("click", connectSelected);
    document.getElementById("undoButton").addEventListener("click", () => restoreCanvasHistory("undo"));
    document.getElementById("redoButton").addEventListener("click", () => restoreCanvasHistory("redo"));
    document.getElementById("connectorTool").addEventListener("click", () => setConnectMode(!connectMode));
    const draftsDialog = document.getElementById("draftsDialog");
    const draftStatus = document.getElementById("draftStatus");
    document.getElementById("draftsButton").addEventListener("click", () => {
        document.getElementById("draftName").value = "";
        draftStatus.textContent = "";
        refreshNamedDrafts();
        draftsDialog.showModal();
    });
    document.getElementById("closeDraftsDialog").addEventListener("click", () => draftsDialog.close());
    document.getElementById("draftsForm").addEventListener("submit", (event) => {
        event.preventDefault();
        const name = document.getElementById("draftName").value.trim();
        if (!name) return;
        const drafts = namedDrafts().filter((draft) => draft.name !== name);
        drafts.unshift({ name, graph: JSON.parse(currentCanvasSnapshot()) });
        try {
            localStorage.setItem(namedDraftsKey, JSON.stringify(drafts));
            refreshNamedDrafts(name);
            draftStatus.textContent = `Saved ${name} in this browser.`;
        } catch (_) {
            draftStatus.textContent = "Browser storage could not save this draft.";
        }
    });
    document.getElementById("openDraftButton").addEventListener("click", () => {
        const name = document.getElementById("savedDrafts").value;
        const graph = normalizeBoardGraph(namedDrafts().find((draft) => draft.name === name)?.graph);
        if (!graph) {
            draftStatus.textContent = "This draft could not be opened.";
            return;
        }
        rememberCanvasChange();
        setCustomBoard(graph);
        saveCustomBoard();
        renderGraph(activeView);
        fitCanvasToView();
        draftsDialog.close();
    });
    document.getElementById("loadQueryMapButton").addEventListener("click", () => {
        if (!analysis) return;
        if (customNodes.length && !window.confirm("Replace the editable canvas with a fresh copy of this SQL map?")) return;
        rememberCanvasChange();
        seedCustomBoardFromAnalysis("flow", true);
        renderGraph("flow-edit");
        fitCanvasToView();
    });
    document.getElementById("loadErMapButton").addEventListener("click", () => {
        if (!analysis) return;
        if (customNodes.length && !window.confirm("Replace the editable canvas with a fresh copy of this ER diagram?")) return;
        rememberCanvasChange();
        seedCustomBoardFromAnalysis("er", true);
        renderGraph("er-edit");
        fitCanvasToView();
    });
    document.querySelectorAll("[data-arrange-layout]").forEach((button) => {
        button.addEventListener("click", () => arrangeCurrentGraph(button.dataset.arrangeLayout));
    });
    document.getElementById("layoutSpacingSelect")?.addEventListener("change", (event) => {
        const next = Number(event.currentTarget.value);
        layoutSpacingScale = Number.isFinite(next) ? Math.max(1, Math.min(3, next)) : 1;
        if (!activeNodes.length) return;
        arrangeCurrentGraph(isErView(activeView) ? "er" : "flow");
    });
    document.querySelectorAll("[data-palette-type]").forEach((item) => {
        const metadata = () => ({ label: item.dataset.paletteLabel, detail: item.dataset.paletteDetail, shape: item.dataset.paletteShape, isContainer: item.dataset.paletteContainer === "true", layoutMode: item.dataset.paletteLayout });
        item.addEventListener("click", () => addPaletteNode(item.dataset.paletteType, null, metadata()));
        item.addEventListener("dragstart", (event) => {
            paletteDrag = { type: item.dataset.paletteType, ...metadata() };
            event.dataTransfer.effectAllowed = "copy";
            event.dataTransfer.setData("application/x-querycanvas-node", JSON.stringify(paletteDrag));
        });
    });
    document.addEventListener("dragend", () => {
        if (!paletteDrag) return;
        paletteDrag = null;
        clearDropFeedback();
    });
    const insertImage = images.setup({
        canEdit: () => isEditableView() && !diagramCard.inert,
        board: () => customNodes,
        add(items, center, drop) {
            const cellWidth = Math.max(...items.map(item => item.width)) + 20;
            const cellHeight = Math.max(...items.map(item => item.height)) + 20;
            const columns = Math.max(1, Math.min(Math.ceil(Math.sqrt(items.length)), Math.floor(viewport.clientWidth / zoom / cellWidth)));
            const start = center ? {
                x: Math.max(12, center.x - items[0].width / 2),
                y: Math.max(12, center.y - items[0].height / 2)
            } : nextCanvasPosition("image", {
                width: columns * cellWidth - 20,
                height: Math.ceil(items.length / columns) * cellHeight - 20
            });
            const stamp = Date.now();
            const nodes = items.map((item, i) => ({
                id: `node-${stamp}-${customNodes.length + i}`, type: "SHAPE", shape: "image", detail: "",
                x: start.x + i % columns * cellWidth, y: start.y + Math.floor(i / columns) * cellHeight,
                parentGroupId: drop?.group?.id || "", parentStepId: drop?.step?.id || "",
                borderStyle: "none", shadow: "none", ...item
            }));
            placeCustomNodes(nodes, drop, null, !center);
        }
    });
    const droppingFile = event => event.dataTransfer.types.includes("Files");
    viewport.addEventListener("dragover", (event) => {
        if (!paletteDrag && !droppingFile(event)) return;
        event.preventDefault();
        if (!isEditableView()) { event.dataTransfer.dropEffect = "none"; return; }
        const drop = resolveDiagramDrop(event, { shape: paletteDrag?.shape || "image" });
        event.dataTransfer.dropEffect = drop.allowed ? "copy" : "none";
        showDropFeedback(event, drop);
    });
    viewport.addEventListener("dragleave", (event) => {
        if (viewport.contains(event.relatedTarget)) return;
        if (!viewport.contains(document.elementFromPoint(event.clientX, event.clientY))) clearDropFeedback();
    });
    viewport.addEventListener("drop", (event) => {
        if (!paletteDrag && !droppingFile(event)) return;
        event.preventDefault();
        if (!isEditableView()) return;
        const payload = paletteDrag;
        const drop = resolveDiagramDrop(event, { shape: payload?.shape || "image" });
        paletteDrag = null;
        clearDropFeedback();
        if (!drop.allowed) return;
        const rect = canvas.getBoundingClientRect();
        if (!payload) {
            insertImage([...event.dataTransfer.files], { x: (event.clientX - rect.left) / zoom, y: (event.clientY - rect.top) / zoom }, drop);
            return;
        }
        const shape = safeShape(payload.shape, payload.type);
        const dimensions = freeformShapeSizes[shape];
        const width = dimensions ? dimensions.width / 2 : shape.includes("relationship") ? 105 : 125;
        const height = dimensions ? dimensions.height / 2 : shape.includes("relationship") ? 85 : ER_ATTRIBUTE_SHAPES.has(shape) ? 60 : 45;
        addPaletteNode(payload.type, { x: (event.clientX - rect.left) / zoom - width, y: (event.clientY - rect.top) / zoom - height }, payload, drop);
    });
    function deleteCanvasSelection() {
        if (!isEditableView() || (!selectedNodeIds.length && !selectedEdgeId)) return false;
        rememberCanvasChange();
        closeDiagramContextMenu();
        const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
        const removed = new Set(selectedNodeIds);
        const parents = new Map(customNodes.map((node) => [node.id, node]));
        customNodes = customNodes.filter((node) => !removed.has(node.id));
        for (const node of customNodes) {
            while (removed.has(node.parentGroupId)) {
                const parent = parents.get(node.parentGroupId);
                node.parentGroupId = parent.parentGroupId || "";
                node.parentStepId = parent.parentStepId || "";
            }
        }
        customEdges = customEdges.filter((edge) => edge.id !== selectedEdgeId && !removed.has(edge.from) && !removed.has(edge.to));
        arrangeAllGroupLayouts();
        selectedEdgeId = null;
        selectedNodeIds = [];
        saveCustomBoard();
        renderGraph(activeView);
        viewport.scrollTo(scrollPosition);
        viewport.focus({ preventScroll: true });
        return true;
    }
    document.getElementById("deleteButton").addEventListener("click", deleteCanvasSelection);
    document.getElementById("saveDiagramButton").addEventListener("click", () => {
        if (drive) saveDiagramToDrive();
        else saveAndSyncDiagram();
    });
    setupGraphHistory();
    setupAnalyzedDiagramDrive();
    if (drive) {
        document.getElementById("openDiagramFromDrive").addEventListener("click", () => drive.show({
            mode: "open", kind: "diagram", onOpen: openDriveBoardFile
        }));
        document.getElementById("saveDiagramToDrive").addEventListener("click", saveDiagramToDrive);
    }
    document.getElementById("exportButton").addEventListener("click", exportCustomBoard);
    document.getElementById("downloadGraphButton").addEventListener("click", downloadCurrentGraph);
    document.getElementById("importButton").addEventListener("click", () => document.getElementById("importFile").click());
    document.getElementById("importFile").addEventListener("change", (event) => {
        if (event.target.files[0]) importCustomBoard(event.target.files[0]);
        event.target.value = "";
    });
    const localDiagram = document.getElementById("localDiagramFile");
    document.getElementById("openLocalDiagram")?.addEventListener("click", () => localDiagram.click());
    localDiagram?.addEventListener("change", () => {
        if (localDiagram.files[0]) importCustomBoard(localDiagram.files[0], true);
        localDiagram.value = "";
    });
    document.getElementById("clearButton").addEventListener("click", () => {
        if (!isEditableView() || !window.confirm(isEditorView() ? "Clear this editor draft?" : "Clear this saved manual diagram?")) return;
        rememberCanvasChange();
        setCustomBoard(null);
        saveCustomBoard();
        renderGraph(activeView);
    });
    const closeNodeDialog = () => {
        document.getElementById("nodeDialog").close();
        editingNodeId = null;
    };
    const closeEdgeDialog = () => {
        document.getElementById("edgeDialog").close();
        editingEdgeId = null;
        setConnectMode(false);
    };
    document.getElementById("closeNodeDialog").addEventListener("click", closeNodeDialog);
    document.getElementById("cancelNodeButton").addEventListener("click", closeNodeDialog);
    document.getElementById("closeEdgeDialog").addEventListener("click", closeEdgeDialog);
    document.getElementById("cancelEdgeButton").addEventListener("click", closeEdgeDialog);
    document.getElementById("nodeDialog").addEventListener("cancel", () => { editingNodeId = null; });
    document.getElementById("edgeDialog").addEventListener("cancel", () => { editingEdgeId = null; setConnectMode(false); });
    document.getElementById("nodeForm").addEventListener("submit", (event) => {
        event.preventDefault();
        const label = document.getElementById("newNodeLabel").value.trim();
        if (!label) return;
        const isContainer = document.getElementById("newNodeIsContainer").checked;
        const layoutMode = isContainer ? document.getElementById("newNodeLayoutMode").value : "free";
        const layoutSteps = layoutMode === "steps" ? normalizedSteps([...document.querySelectorAll("#newNodeStepList input")].map((input) => ({
            id: input.dataset.stepId,
            label: input.value
        }))) : null;
        const type = isContainer ? "SHAPE" : document.getElementById("newNodeType").value;
        const requestedShape = document.getElementById("newNodeShape").value;
        const shape = isContainer ? "frame" : safeShape(requestedShape === "auto" ? null : requestedShape, type);
        const detail = document.getElementById("newNodeDetail").value.trim();
        const colorValue = (id) => {
            const field = document.getElementById(id);
            return field.dataset.active === "true" ? field.value : null;
        };
        const optionalNumber = (id) => {
            const value = document.getElementById(id).valueAsNumber;
            return Number.isFinite(value) ? value : null;
        };
        const appearance = {
            ...(shape === "image" ? images.values() : {}),
            width: nodeWidth(document.getElementById("newNodeWidth").valueAsNumber),
            height: nodeHeight(document.getElementById("newNodeHeight").valueAsNumber),
            color: document.getElementById("newNodeColor").value,
            legend: document.getElementById("newNodeLegend").value.trim(),
            fontFamily: safeFontFamily(document.getElementById("newNodeFontFamily").value),
            fontSize: optionalNumber("newNodeFontSize"),
            fontWeight: document.getElementById("newNodeFontWeight").value,
            textAlign: document.getElementById("newNodeTextAlign").value,
            textVertical: document.getElementById("newNodeTextVertical").value,
            letterSpacing: optionalNumber("newNodeLetterSpacing"),
            lineHeight: optionalNumber("newNodeLineHeight"),
            typeLabel: document.getElementById("newNodeTypeLabel").value,
            detailLabel: document.getElementById("newNodeDetailLabel").value,
            contentPadding: optionalNumber("newNodeContentPadding"),
            textItalic: document.getElementById("newNodeItalic").checked,
            textUnderline: document.getElementById("newNodeUnderline").checked,
            textStrike: document.getElementById("newNodeStrike").checked,
            borderStyle: document.getElementById("newNodeBorderStyle").value,
            borderWidth: optionalNumber("newNodeBorderWidth"),
            borderRadius: optionalNumber("newNodeBorderRadius"),
            shadow: document.getElementById("newNodeShadow").value,
            transparentFill: document.getElementById("newNodeTransparentFill").checked,
            opacity: optionalNumber("newNodeOpacity") ?? 100,
            fillColor: colorValue("newNodeFillColor"),
            strokeColor: colorValue("newNodeStrokeColor"),
            textColor: colorValue("newNodeTextColor"),
            isGroup: isContainer,
            layoutMode,
            layoutSteps,
            ...layoutDividerFormValues(layoutMode),
            ...(isContainer ? {
                layoutMinWidth: nodeWidth(document.getElementById("newNodeWidth").valueAsNumber),
                layoutMinHeight: nodeHeight(document.getElementById("newNodeHeight").valueAsNumber)
            } : {}),
            layoutColumns: Math.max(1, Math.min(16, Number(document.getElementById("newNodeLayoutColumns").value) || 2)),
            layoutGap: Math.max(0, Math.min(200, Number(document.getElementById("newNodeLayoutGap").value) || 0)),
            layoutPadding: Math.max(0, Math.min(240, Number(document.getElementById("newNodeLayoutPadding").value) || 0))
        };
        const current = customNodes.find((node) => node.id === editingNodeId);
        if (current) {
            rememberCanvasChange();
            const remainsContainer = current.isGroup && isContainer;
            const formerParentId = current.parentGroupId;
            if (current.isGroup && !isContainer) {
                for (const child of customNodes) {
                    if (child.parentGroupId !== current.id) continue;
                    child.parentGroupId = formerParentId || "";
                    child.parentStepId = current.parentStepId || "";
                }
            } else if (layoutSteps && current.layoutSteps) {
                const remaining = new Set(layoutSteps.map((step) => step.id));
                const previous = current.layoutSteps.map((step) => step.id);
                for (const child of customNodes) {
                    if (child.parentGroupId !== current.id || remaining.has(child.parentStepId)) continue;
                    const index = Math.max(0, previous.indexOf(child.parentStepId));
                    const adjacent = previous.slice(index + 1).find((id) => remaining.has(id))
                        || previous.slice(0, index).reverse().find((id) => remaining.has(id));
                    child.parentStepId = adjacent || layoutSteps[0].id;
                }
            }
            if (type !== "OPERATION" || detail !== current.detail) delete current.projection_fields;
            if (label !== current.label || type !== current.type) {
                current.origin = "unverified";
                delete current.catalog_columns;
                if (isErView() && ["strong-entity", "weak-entity", "view"].includes(current.shape)) {
                    const owned = new Set([current.id, ...customEdges.flatMap((edge) =>
                        edge.from === current.id ? [edge.to] : edge.to === current.id ? [edge.from] : [])]);
                    for (const child of customNodes) {
                        if (child.entityId === current.id || owned.has(child.id)) {
                            child.origin = "unverified";
                            delete child.catalog_columns;
                        }
                    }
                }
            }
            Object.assign(current, {
                label, type, shape, detail, ...appearance,
                isGroup: isContainer,
                ...(isContainer ? {} : { layoutMode: "free" })
            });
            if (isErView() && ER_ATTRIBUTE_SHAPES.has(shape)) {
                syncErAttributeOwners();
                const owner = !current.entityId && erAttributeOwner(null, current.id);
                if (owner) linkErAttribute(owner, current);
            }
            const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
            const refreshed = remainsContainer && refreshEditedContainer(current);
            document.getElementById("nodeDialog").close();
            if (!refreshed) {
                renderGraph(activeView);
                viewport.scrollTo(scrollPosition);
            }
            const edited = activeNodeById.get(current.id);
            saveCustomBoard({ refreshUi: !edited });
            if (edited) {
                selectNode(edited, null, { focus: !refreshed });
                if (refreshed && document.activeElement === document.body) {
                    window.requestAnimationFrame(() => {
                        if (document.activeElement === document.body) viewport.focus({ preventScroll: true });
                    });
                }
            }
            editingNodeId = null;
            return;
        }
        addCustomNode(label, type, detail, shape, null, null, appearance);
        document.getElementById("nodeDialog").close();
        editingNodeId = null;
    });
    document.getElementById("edgeForm").addEventListener("submit", (event) => {
        event.preventDefault();
        const label = document.getElementById("newEdgeLabel").value.trim();
        const type = document.getElementById("newEdgeType").value;
        const cardinality = document.getElementById("newEdgeCardinality").value;
        const field = (name) => document.getElementById(`newEdge${name}`);
        const color = (name) => field(name).dataset.active === "true" ? field(name).value : null;
        const number = (name, min, max) => appearanceNumber(field(name).valueAsNumber, min, max);
        const appearance = {
            lineStyle: field("LineStyle").value,
            lineWidth: number("LineWidth", 1, 24),
            lineColor: color("LineColor"),
            lineRoute: field("LineRoute").value,
            lineCap: field("LineCap").value,
            lineOpacity: number("LineOpacity", 10, 100),
            arrowStart: field("ArrowStart").checked,
            arrowEnd: field("ArrowEnd").checked,
            markerShape: field("MarkerShape").value,
            markerSize: number("MarkerSize", 25, 250),
            labelColor: color("LabelColor"),
            labelFontFamily: safeFontFamily(field("LabelFont").value),
            labelFontSize: number("LabelSize", 8, 32),
            labelFontWeight: field("LabelWeight").value,
            labelItalic: field("LabelItalic").checked,
            labelUnderline: field("LabelUnderline").checked,
            labelStrike: field("LabelStrike").checked,
            labelPosition: number("LabelPosition", 0, 100),
            labelOffset: number("LabelOffset", -100, 100),
            labelHalo: number("LabelHalo", 0, 12)
        };
        const detail = label || "Custom relationship";
        const current = customEdges.find((edge) => edge.id === editingEdgeId);
        if (current) {
            rememberCanvasChange();
            Object.assign(current, { label, type, cardinality, detail, ...appearance });
        } else {
            const [fromId, toId] = selectedNodeIds;
            if (!fromId || !toId) return;
            rememberCanvasChange();
            customEdges.push({ id: `link-${Date.now()}`, from: fromId, to: toId, label, type, cardinality, detail, ...appearance });
        }
        document.getElementById("edgeDialog").close();
        selectedNodeIds = [];
        selectedEdgeId = null;
        editingEdgeId = null;
        setConnectMode(false);
        const scrollPosition = { left: viewport.scrollLeft, top: viewport.scrollTop };
        saveCustomBoard();
        renderGraph(activeView);
        viewport.scrollTo(scrollPosition);
    });
    function canvasClipboardEvent(event) {
        return isEditableView() && !event.defaultPrevented && !diagramCard.inert &&
            !document.querySelector("dialog[open]") && !event.target.closest?.("input, textarea, select, [contenteditable]");
    }
    document.addEventListener("copy", (event) => {
        if (!canvasClipboardEvent(event) || !copySelectedObjects()) return;
        // Replace any previous clipboard bitmap without exposing the diagram.
        event.clipboardData.setData("application/x-querycanvas-selection", "1");
        event.preventDefault();
    });
    document.addEventListener("paste", (event) => {
        if (!canvasClipboardEvent(event)) return;
        const files = Array.from(event.clipboardData.files).filter(file => file.type.startsWith("image/"));
        if (files.length) {
            event.preventDefault();
            insertImage(files);
        } else if (pasteCopiedObjects()) event.preventDefault();
    });
    document.addEventListener("keydown", (event) => {
        if (!isEditableView() || event.defaultPrevented || event.isComposing) return;
        const dialogOpen = document.querySelector("dialog[open]");
        const target = event.target;
        const editingText = target instanceof Element && (target.isContentEditable || target.closest("input, textarea, select"));
        const key = event.key.toLowerCase();
        if (isEditorView() && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && key === "s") {
            event.preventDefault();
            if (!event.repeat && !dialogOpen && !editingText) saveAndSyncDiagram();
            return;
        }
        if (dialogOpen || editingText) return;
        if ((key === "delete" || key === "backspace") && !event.ctrlKey && !event.metaKey && !event.altKey && deleteCanvasSelection()) {
            event.preventDefault();
            return;
        }
        if ((event.ctrlKey || event.metaKey) && (key === "z" || key === "y")) {
            event.preventDefault();
            restoreCanvasHistory(key === "y" || event.shiftKey ? "redo" : "undo");
        }
    });

    if (analysis) {
        const tableCount = new Set([...(analysis.source_tables || []), ...(analysis.target_tables || [])]).size;
        const operationCount = (analysis.nodes || []).filter((node) => node.type === "OPERATION").length;
        document.getElementById("summaryTables").textContent = tableCount;
        document.getElementById("summaryOperations").textContent = operationCount;
        document.getElementById("summaryJoins").textContent = (analysis.relationships || []).length;
        document.getElementById("summaryStatements").textContent = analysis.statement_count || 0;
        document.getElementById("flowCount").textContent = (analysis.nodes || []).length;
        document.getElementById("erCount").textContent = tableCount;
        document.getElementById("dialectBadge").textContent = analysis.dialect || document.getElementById("dialectBadge").textContent;
        renderGraph("flow");
        fitCanvasToView(0.8);
    } else if (manualPage) {
        loadManualBoard();
        renderGraph("custom");
        fitCanvasToView();
        if (drive && initialDriveFile) {
            diagramCard.inert = true;
            showDriveBoardStatus("Opening from Drive…");
            drive.openFile(initialDriveFile, "diagram").then(openDriveBoardFile)
                .catch((error) => showDriveBoardStatus(error.message, true))
                .finally(() => { diagramCard.inert = false; });
        }
    } else {
        document.getElementById("flowCount").textContent = "0";
        document.getElementById("erCount").textContent = "0";
        renderGraph("flow");
        fitCanvasToView();
    }
})();
