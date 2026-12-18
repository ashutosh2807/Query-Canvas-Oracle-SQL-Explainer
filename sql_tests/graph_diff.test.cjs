const assert = require("node:assert/strict");
const { test } = require("node:test");
const { compare, inspect } = require("../static/graph-diff.js");

test("graph diff tracks node moves, edits, deletions, additions and connector changes by ID", () => {
    const source = { id: "source", label: "Input", type: "TABLE", x: 10, y: 40 };
    const result = { id: "result", label: "Output", type: "TABLE", x: 240, y: 40 };
    const removed = { id: "filter", label: "Filter", type: "OPERATION" };
    const edge = { id: "line", from: "source", to: "result", label: "output", lineStyle: "solid" };
    const before = { nodes: [source, result, removed], edges: [edge] };
    const after = {
        nodes: [{ ...source, label: "Data source", x: 25 }, result, { ...removed, id: "project", label: "Project" }],
        edges: [{ ...edge, to: "project", lineStyle: "dotted" }],
    };
    const diff = compare(JSON.stringify(before), JSON.stringify(after));
    assert.deepEqual(diff.counts, { added: 1, removed: 1, changed: 2 });
    const changeById = new Map(diff.changes.map((change) => [change.id, change]));
    assert.deepEqual(changeById.get("source").fields.map(({ key }) => key).sort(), ["label", "x"]);
    assert.deepEqual(changeById.get("line").fields.map(({ key }) => key).sort(), ["lineStyle", "to"]);
    assert.equal(changeById.get("filter").status, "removed");
    assert.equal(changeById.get("project").status, "added");
});

test("graph diff retains query node roles and their common styling", () => {
    const node = { id: "a", label: "Inner query", type: "INLINE VIEW", shape: "cte" };
    const before = { nodes: [node], edges: [] };
    const after = { nodes: [{ ...node, type: "LATERAL INLINE VIEW" }], edges: [] };
    assert.deepEqual(compare(before, after).changes[0].fields.map(({ key, before, after }) => [key, before, after]),
        [["type", "INLINE VIEW", "LATERAL INLINE VIEW"]]);
});

test("layout member order and reassignment to steps are structural changes", () => {
    const layout = {
        id: "layout", label: "Load", isGroup: true, layoutMode: "steps",
        layoutSteps: [{ id: "extract", label: "Extract" }, { id: "write", label: "Write" }],
    };
    const a = { id: "a", label: "Read", parentGroupId: "layout", parentStepId: "extract" };
    const b = { id: "b", label: "Validate", parentGroupId: "layout", parentStepId: "extract" };
    const c = { id: "c", label: "Record", parentGroupId: "layout", parentStepId: "extract" };
    const before = { nodes: [layout, a, b, c], edges: [] };
    const after = { nodes: [layout, b, a, { ...c, parentStepId: "write" }], edges: [] };
    const diff = compare(before, after);
    assert.equal(diff.changes.find((change) => change.id === "layout").kind, "group");
    assert.deepEqual(diff.changes.find((change) => change.id === "layout").fields.map(({ key }) => key), ["memberOrder"]);
    assert.deepEqual(diff.changes.find((change) => change.id === "c").fields.map(({ key }) => key), ["parentStepId"]);
});

test("compact and legacy encodings compare equally across node order and edge wrappers", () => {
    const a = { id: "a", label: "Read", type: "TABLE", x: 5, y: 12 };
    const b = { id: "b", label: "Write", type: "TABLE" };
    const edge = { id: "edge", from: "a", to: "b", label: "input" };
    const before = { nodes: [a, b], edges: [edge] };
    const after = {
        nodes: [b, { data: { id: "a", label: "Read", type: "TABLE", opacity: 100 }, position: { x: 5, y: 12 } }],
        edges: [{ data: { id: "edge", source: "a", target: "b", label: "input", detail: "input", type: "FLOW" } }],
    };
    assert.equal(compare(before, after).identical, true);
});

test("large comparisons keep accurate totals with a bounded list", () => {
    const before = { nodes: [], edges: [] };
    const after = {
        nodes: Array.from({ length: 2500 }, (_node, i) => ({ id: String(i + 1), label: `Node ${i + 1}` })),
        edges: [],
    };
    const diff = compare(before, after);
    assert.equal(diff.counts.added, 2500);
    assert.equal(diff.changes.length, 500);
    assert.equal(diff.truncated, true);
});

test("saved canvas origin shifts do not make stationary objects look moved", () => {
    const node = { id: "a", label: "Read", x: 30, y: 40 };
    const before = { nodes: [node], edges: [] };
    const after = { nodes: [{ ...node, x: 1030, y: 640 }], edges: [], canvasOrigin: { x: 1000, y: 600 } };
    assert.equal(compare(before, after).identical, true);
    after.nodes[0].x += 10;
    assert.deepEqual(compare(before, after).changes[0].fields, [
        { key: "x", label: "Horizontal position", before: 30, after: 40 },
    ]);
});

test("same-size image replacements are visible without putting image bytes in comparison results", () => {
    const photo = { id: "logo", label: "Logo", type: "SHAPE", shape: "image", imageSrc: "data:image/png;base64,AAAB" };
    const before = { nodes: [photo], edges: [] };
    const after = { nodes: [{ ...photo, imageSrc: "data:image/png;base64,AAAC" }], edges: [] };
    const result = inspect(JSON.stringify(before), JSON.stringify(after));
    assert.deepEqual(result.diff.counts, { added: 0, removed: 0, changed: 1 });
    const fields = result.diff.changes[0].fields;
    assert.deepEqual(fields.map(({ key }) => key), ["imageSrc"]);
    assert.notEqual(fields[0].before, fields[0].after);
    assert.doesNotMatch(JSON.stringify(result), /base64|AAAB|AAAC/);
    assert.equal(compare(before, before).identical, true);
    assert.equal(photo.imageSrc, "data:image/png;base64,AAAB");
});

test("image property changes compare against canvas defaults and preserve zero adjustments", () => {
    const photo = { id: "photo", label: "Photo", type: "SHAPE", shape: "image", imageSrc: "data:image/png;base64,AABB" };
    const before = { nodes: [photo], edges: [] };
    const defaults = {
        imageFit: "contain", imageRotation: 0, imageFlipX: false, imageFlipY: false,
        imageZoom: 100, imageX: 50, imageY: 50, imageBrightness: 100, imageContrast: 100, imageSaturation: 100,
    };
    const adjustments = {
        imageFit: "cover", imageRotation: 90, imageFlipX: true, imageFlipY: true,
        imageZoom: 180, imageX: 0, imageY: 55, imageBrightness: 70, imageContrast: 200, imageSaturation: 0,
    };
    const board = (edits) => ({ nodes: [{ data: { ...photo, ...edits } }], edges: [] });
    assert.equal(compare(before, board(defaults)).identical, true);
    const diff = compare(before, board(adjustments));
    assert.equal(diff.counts.changed, 1);
    const { fields } = diff.changes[0];
    assert.deepEqual(Object.fromEntries(fields.map(({ key, before }) => [key, before])), defaults);
    assert.deepEqual(Object.fromEntries(fields.map(({ key, after }) => [key, after])), adjustments);
    assert.doesNotMatch(JSON.stringify(diff), /base64|AABB/);
});
