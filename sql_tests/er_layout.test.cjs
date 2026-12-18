const assert = require("node:assert/strict");
const fs = require("node:fs");
const { join: joinPath } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = fs.readFileSync(joinPath(__dirname, "../static/script.js"), "utf8");
const begin = source.indexOf("    function erNodeSize(");
const end = source.indexOf("    function layoutGraph(");
const { arrangeErGraph, arrangeFlowGraph, mergeGeneratedErJoins } = runInNewContext(
    source.slice(begin, end) + "\n({ arrangeErGraph, arrangeFlowGraph, mergeGeneratedErJoins });",
    {
        ER_ATTRIBUTE_SHAPES: new Set(["attribute", "key-attribute", "multivalued-attribute", "derived-attribute"]),
        tableKey: (name) => name.toLowerCase()
    }
);

const entity = (id, label) => ({ id, label, type: "TABLE", shape: "strong-entity" });
const join = { id: "join", type: "OPERATION", shape: "relationship", label: "LEFT JOIN", detail: "Join condition\na.id = b.id" };
const attr = (id, entityId) => ({ id, label: id, shape: "attribute", entityId });
const link = (id, from, to) => ({ id, from, to, type: "RELATIONSHIP" });
const a = entity("a", "orders");
const b = entity("b", "customers");
const generated = { nodes: [a, b, join], edges: [link("a-join", "a", "join"), link("b-join", "b", "join")] };

test("arrangement separates wide entities, relationships, owned attributes and free shapes", () => {
    const nodes = [
        { ...a, width: 560, height: 220 }, b, join,
        { ...join, id: "join-2" }, attr("custom-column", "a"), attr("column-2", "b"),
        { id: "note", label: "note", shape: "note" }
    ];
    const edges = generated.edges.concat(link("a-join-2", "a", "join-2"), link("b-join-2", "b", "join-2"));
    const { nodes: placed, width, height } = arrangeErGraph(nodes, edges);
    assert.equal(placed.length, nodes.length);
    for (const [index, left] of placed.entries()) {
        const w = left.width || 300, h = left.height || 170;
        assert(left.x + w <= width && left.y + h <= height);
        for (const right of placed.slice(index + 1)) {
            assert(left.x + w <= right.x || right.x + (right.width || 300) <= left.x ||
                left.y + h <= right.y || right.y + (right.height || 170) <= left.y,
            `${left.id} overlaps ${right.id}`);
        }
    }
});

test("legacy draft restores SQL join and its links while retaining custom objects", () => {
    const board = { nodes: [{ ...a, id: "my-orders" }, attr("custom-column", "my-orders")], edges: [link("owner", "my-orders", "custom-column")] };
    const restored = mergeGeneratedErJoins(board, generated);
    assert(restored.nodes.some((node) => node.id === "custom-column"));
    assert(restored.nodes.some((node) => node.label === "customers"));
    assert(restored.edges.some((edge) => edge.from === "my-orders" && edge.to === "join"));
    assert(restored.edges.some((edge) => edge.id === "owner"));
    assert.equal(mergeGeneratedErJoins(restored, generated), restored);
});

test("matching SQL in different join scopes keeps its own endpoints", () => {
    const c = entity("c", "invoices");
    const d = entity("d", "suppliers");
    const second = { ...join, id: "second-join" };
    const graph = {
        nodes: [...generated.nodes, c, d, second],
        edges: [...generated.edges, link("c-join", "c", second.id), link("d-join", "d", second.id)]
    };
    assert.equal(mergeGeneratedErJoins(graph, graph), graph);
});

test("flow arrangement spaces resized nodes in both orientations", () => {
    const wide = { ...a, width: 710, height: 360 };
    const other = { ...b, width: 310, height: 170 };
    const nodes = [wide, other, join];
    const edges = [link("a-b", "a", "b"), link("join-b", "join", "b")];
    const horizontal = new Map(arrangeFlowGraph(nodes, edges, "horizontal").nodes.map((node) => [node.id, node]));
    const vertical = new Map(arrangeFlowGraph(nodes, edges, "vertical").nodes.map((node) => [node.id, node]));
    assert(horizontal.get("b").x > horizontal.get("a").x + wide.width);
    assert(horizontal.get("join").y > horizontal.get("a").y + wide.height);
    assert(vertical.get("b").y > vertical.get("a").y + wide.height);
    assert(vertical.get("join").x > vertical.get("a").x + wide.width);
});

test("projection cards align after all sibling inputs in both orientations", () => {
    const nodes = ["table", "subquery", "filter", "case", "compute", "columns", "project", "result"].map((id) => ({
        id, ...(["case", "compute", "columns"].includes(id) ? { projection_group: "select-1" } : {})
    }));
    const edges = [
        ["table", "case"], ["table", "compute"], ["table", "columns"],
        ["subquery", "filter"], ["filter", "case"],
        ["case", "project"], ["compute", "project"], ["columns", "project"], ["project", "result"]
    ].map(([from, to]) => link(`${from}-${to}`, from, to));
    for (const [orientation, axis, across] of [["horizontal", "x", "y"], ["vertical", "y", "x"]]) {
        const positions = new Map(arrangeFlowGraph(nodes, edges, orientation).nodes.map((node) => [node.id, node]));
        assert.equal(positions.get("case")[axis], positions.get("compute")[axis]);
        assert.equal(positions.get("case")[axis], positions.get("columns")[axis]);
        assert.equal(new Set(["case", "compute", "columns"].map((id) => positions.get(id)[across])).size, 3);
        for (const edge of edges) assert(positions.get(edge.from)[axis] < positions.get(edge.to)[axis]);
    }
});

test("edited projection cards keep dependency order when alignment becomes impossible", () => {
    const nodes = ["case", "intermediate", "compute", "project"].map((id) => ({
        id, ...(["case", "compute"].includes(id) ? { projection_group: "select-1" } : {})
    }));
    const edges = [
        ["case", "intermediate"], ["intermediate", "compute"], ["compute", "project"]
    ].map(([from, to]) => link(`${from}-${to}`, from, to));
    const positions = new Map(arrangeFlowGraph(nodes, edges, "horizontal").nodes.map((node) => [node.id, node]));
    for (const edge of edges) assert(positions.get(edge.from).x < positions.get(edge.to).x);
});
