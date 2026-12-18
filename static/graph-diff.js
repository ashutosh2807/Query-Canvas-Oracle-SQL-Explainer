(() => {
    "use strict";

    const MAX_CHANGES = 500;
    const MAX_RECORDS = 100000;
    const defaultShapes = {
        TABLE: "strong-entity", VIEW: "view", OPERATION: "operation", CTE: "cte", SHAPE: "process", NOTE: "note",
        "INLINE VIEW": "cte", "LATERAL INLINE VIEW": "cte", "ROW SOURCE": "cte", "QUERY RESULT": "cte", "EXISTING ROWS": "cte",
    };
    const fieldNames = {
        label: "Name", detail: "Description", isGroup: "Group", x: "Horizontal position",
        y: "Vertical position", parentGroupId: "Parent group", parentStepId: "Parent step", entityId: "Owner",
        layoutMinWidth: "Minimum width", layoutMinHeight: "Minimum height", memberOrder: "Child order",
        imageSrc: "Image", imageFlipX: "Flip horizontally", imageFlipY: "Flip vertically",
        imageRotation: "Rotation (°)", imageZoom: "Zoom (%)", imageX: "Horizontal focus (%)", imageY: "Vertical focus (%)",
        imageBrightness: "Brightness (%)", imageContrast: "Contrast (%)", imageSaturation: "Saturation (%)",
        from: "Source", to: "Target", arrowStart: "Start arrow", arrowEnd: "End arrow",
    };
    const nodeText = [
        "label", "detail", "legend", "shape", "entityId", "parentGroupId", "parentStepId",
        "fontFamily", "fontWeight", "textAlign", "textVertical", "color", "fillColor", "strokeColor", "textColor",
        "borderStyle", "shadow", "typeLabel", "detailLabel",
    ];
    const nodeNumbers = [
        "x", "y", "width", "height", "fontSize", "borderWidth", "borderRadius", "letterSpacing",
        "lineHeight", "contentPadding",
    ];
    const nodeFlags = ["isGroup", "textItalic", "textUnderline", "textStrike", "transparentFill"];
    const edgeText = [
        "label", "cardinality", "lineStyle", "lineColor", "lineRoute", "lineCap", "markerShape", "labelColor",
        "labelFontFamily", "labelFontWeight",
    ];
    const edgeNumbers = ["lineWidth", "lineOpacity", "markerSize", "labelFontSize", "labelPosition", "labelOffset", "labelHalo"];
    const edgeFlags = ["labelItalic", "labelUnderline", "labelStrike"];

    const scalar = (value) => typeof value === "string" || Number.isFinite(value) ? String(value) : "";
    const numeric = (value) => Number.isFinite(value) ? value : null;
    const object = (value) => value && typeof value === "object" && !Array.isArray(value);

    function setText(target, source, keys) {
        for (const key of keys) {
            const value = scalar(source[key]);
            target[key] = key.endsWith("Color") && /^#[0-9a-f]{6}$/i.test(value) ? value.toLowerCase() : value;
        }
    }

    function readNode(raw, imageSources) {
        const source = object(raw?.data) ? raw.data : raw;
        const id = scalar(source?.id);
        if (!id || !scalar(source?.label)) return null;
        const node = { id, type: Object.hasOwn(defaultShapes, source.type) ? source.type : "NOTE" };
        setText(node, source, nodeText);
        for (const key of nodeNumbers) node[key] = numeric(source[key]);
        for (const key of nodeFlags) node[key] = Boolean(source[key]);
        node.shape ||= defaultShapes[node.type];
        node.x = numeric(raw.position?.x) ?? node.x;
        node.y = numeric(raw.position?.y) ?? node.y;
        node.columns = Array.isArray(source.columns) ? source.columns.map(scalar) : [];
        node.opacity = numeric(source.opacity) ?? 100;
        if (node.shape === "image") {
            if (typeof source.imageSrc === "string" && source.imageSrc) imageSources?.set(node, source.imageSrc);
            node.imageFit = scalar(source.imageFit) || "contain";
            node.imageRotation = numeric(source.imageRotation) ?? 0;
            node.imageFlipX = Boolean(source.imageFlipX);
            node.imageFlipY = Boolean(source.imageFlipY);
            node.imageZoom = numeric(source.imageZoom) ?? 100;
            node.imageX = numeric(source.imageX) ?? 50;
            node.imageY = numeric(source.imageY) ?? 50;
            node.imageBrightness = numeric(source.imageBrightness) ?? 100;
            node.imageContrast = numeric(source.imageContrast) ?? 100;
            node.imageSaturation = numeric(source.imageSaturation) ?? 100;
        }
        if (node.isGroup) {
            node.layoutMode = scalar(source.layoutMode) || "free";
            node.layoutColumns = numeric(source.layoutColumns) ?? 2;
            node.layoutGap = numeric(source.layoutGap) ?? 24;
            node.layoutPadding = numeric(source.layoutPadding) ?? 28;
            node.layoutMinWidth = Object.hasOwn(source, "layoutMinWidth") ? numeric(source.layoutMinWidth) : node.width;
            node.layoutMinHeight = Object.hasOwn(source, "layoutMinHeight") ? numeric(source.layoutMinHeight) : node.height;
            node.layoutDividers = scalar(source.layoutDividers) || "none";
            node.layoutDividerStyle = scalar(source.layoutDividerStyle) || "solid";
            node.layoutDividerWidth = numeric(source.layoutDividerWidth) ?? 1;
            setText(node, source, ["layoutDividerColor"]);
            if (node.layoutMode === "steps") {
                const steps = Array.isArray(source.layoutSteps) && source.layoutSteps.length ? source.layoutSteps : [null, null, null];
                node.layoutSteps = steps.map((step, index) => ({
                    id: scalar(step?.id) || `step-${index + 1}`,
                    label: scalar(step?.label).trim() || `Step ${index + 1}`,
                }));
            }
        }
        return node;
    }

    function readEdge(raw, index) {
        const source = object(raw?.data) ? raw.data : raw;
        const from = scalar(source?.from) || scalar(source?.source);
        const to = scalar(source?.to) || scalar(source?.target);
        if (!from || !to) return null;
        const edge = { id: scalar(source.id) || `custom-link-${index}`, from, to, type: scalar(source.type) || "FLOW" };
        setText(edge, source, edgeText);
        for (const key of edgeNumbers) edge[key] = numeric(source[key]);
        for (const key of edgeFlags) edge[key] = Boolean(source[key]);
        edge.detail = scalar(source.detail) || edge.label;
        edge.arrowStart = source.arrowStart === true;
        edge.arrowEnd = typeof source.arrowEnd === "boolean" ? source.arrowEnd : null;
        return edge;
    }

    function readBoard(input, imageSources) {
        const board = typeof input === "string" ? JSON.parse(input.replace(/^\uFEFF/, "")) : input;
        if (!Array.isArray(board?.nodes) || !Array.isArray(board?.edges)) {
            throw new Error("A saved diagram must include nodes and connectors.");
        }
        if (board.nodes.length + board.edges.length > MAX_RECORDS) {
            throw new Error("This diagram exceeds the graph comparison limit.");
        }
        const nodes = new Map();
        const originX = numeric(board.canvasOrigin?.x) ?? 0;
        const originY = numeric(board.canvasOrigin?.y) ?? 0;
        for (const raw of board.nodes) {
            const node = readNode(raw, imageSources);
            if (!node) continue;
            if (nodes.has(node.id)) throw new Error("This diagram contains duplicate node IDs.");
            if (node.x !== null) node.x = numeric(node.x - originX);
            if (node.y !== null) node.y = numeric(node.y - originY);
            nodes.set(node.id, node);
        }
        const edges = new Map();
        for (const raw of board.edges) {
            const edge = readEdge(raw, edges.size);
            if (!edge || !nodes.has(edge.from) || !nodes.has(edge.to)) continue;
            if (edges.has(edge.id)) throw new Error("This diagram contains duplicate connector IDs.");
            edges.set(edge.id, edge);
        }
        return { nodes: [...nodes.values()], edges: [...edges.values()] };
    }

    function orderedChildren(board) {
        const ordered = new Map();
        const groups = new Map(board.nodes.filter((node) => node.isGroup).map((node) => [node.id, node]));
        for (const node of board.nodes) {
            const group = groups.get(node.parentGroupId);
            if (!group || group.layoutMode === "free") continue;
            const lane = group.layoutMode === "steps" ? node.parentStepId || group.layoutSteps[0].id : "";
            if (!ordered.has(group.id)) ordered.set(group.id, new Map());
            const groupOrder = ordered.get(group.id);
            if (!groupOrder.has(lane)) groupOrder.set(lane, []);
            groupOrder.get(lane).push(node.id);
        }
        return ordered;
    }

    function sharedChildOrder(before, after) {
        const oldOrder = [];
        const newOrder = [];
        if (!before || !after) return [oldOrder, newOrder];
        for (const [lane, previous] of before) {
            const current = after.get(lane);
            if (!current) continue;
            const oldIds = new Set(previous);
            const newIds = new Set(current);
            for (const id of previous) if (newIds.has(id)) oldOrder.push(id);
            for (const id of current) if (oldIds.has(id)) newOrder.push(id);
        }
        return [oldOrder, newOrder];
    }

    function equal(before, after) {
        if (before === after) return true;
        return Array.isArray(before) && Array.isArray(after) && JSON.stringify(before) === JSON.stringify(after);
    }

    function fieldChange(key, before, after) {
        const words = key.replace(/([A-Z])/g, " $1").toLowerCase();
        const label = fieldNames[key] || words[0].toUpperCase() + words.slice(1);
        return { key, label, before: before ?? null, after: after ?? null };
    }

    function inspect(beforeInput, afterInput) {
        // Compare the exact strings without copying image data into the returned graphs or field list.
        const imageSources = new Map();
        const before = readBoard(beforeInput, imageSources);
        const after = readBoard(afterInput, imageSources);
        const oldChildren = orderedChildren(before);
        const newChildren = orderedChildren(after);
        const oldNodes = new Map(before.nodes.map((node) => [node.id, node]));
        const newNodes = new Map(after.nodes.map((node) => [node.id, node]));
        const changes = [];
        const counts = { added: 0, removed: 0, changed: 0 };
        function compareRecords(previous, next, isEdge) {
            const oldById = new Map(previous.map((record) => [record.id, record]));
            const newById = new Map(next.map((record) => [record.id, record]));
            for (const id of new Set([...newById.keys(), ...oldById.keys()])) {
                const oldRecord = oldById.get(id);
                const newRecord = newById.get(id);
                const record = newRecord || oldRecord;
                const status = !oldRecord ? "added" : !newRecord ? "removed" : "changed";
                const fields = [];
                if (status === "changed") {
                    if (oldRecord.shape === "image" || newRecord.shape === "image") {
                        const previousImage = imageSources.get(oldRecord);
                        const nextImage = imageSources.get(newRecord);
                        if (previousImage !== nextImage) {
                            fields.push(fieldChange("imageSrc", previousImage ? "Original image" : null,
                                nextImage ? (previousImage ? "Replacement image" : "New image") : null));
                        }
                    }
                    for (const key of new Set([...Object.keys(oldRecord), ...Object.keys(newRecord)])) {
                        if (!equal(oldRecord[key], newRecord[key])) fields.push(fieldChange(key, oldRecord[key], newRecord[key]));
                    }
                    if (!isEdge && oldChildren.has(id) && newChildren.has(id)) {
                        const [oldOrder, newOrder] = sharedChildOrder(oldChildren.get(id), newChildren.get(id));
                        if (!equal(oldOrder, newOrder)) fields.push(fieldChange("memberOrder", oldOrder, newOrder));
                    }
                    if (!fields.length) continue;
                }
                counts[status]++;
                if (changes.length >= MAX_CHANGES) continue;
                const kind = isEdge ? "edge" : record.isGroup ? "group" : "node";
                const nodes = newRecord ? newNodes : oldNodes;
                const label = record.label || `${nodes.get(record.from)?.label || record.from} → ${nodes.get(record.to)?.label || record.to}`;
                changes.push({ id, label, kind, status, before: oldRecord ?? null, after: newRecord ?? null, fields });
            }
        }
        compareRecords(before.nodes, after.nodes, false);
        compareRecords(before.edges, after.edges, true);
        const total = counts.added + counts.removed + counts.changed;
        return { before, after, diff: { identical: total === 0, counts, changes, truncated: total > changes.length } };
    }

    function compare(before, after) {
        return inspect(before, after).diff;
    }

    const api = { compare, inspect, readBoard };
    if (typeof module === "object" && module.exports) module.exports = api;
    if (typeof window === "object") window.QueryCanvasGraphDiff = api;
})();
