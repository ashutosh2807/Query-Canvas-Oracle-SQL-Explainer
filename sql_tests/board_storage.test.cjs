const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const script = readFileSync(join(__dirname, "../static/script.js"), "utf8");
const start = script.indexOf("    function stringifyBoardStorage(");
const end = script.indexOf("    function currentCanvasSnapshot(", start);
const stringifyBoardStorage = runInNewContext(script.slice(start, end) + "\nstringifyBoardStorage;");

test("compact storage retains automatic frame sizing and step assignments", () => {
    const board = {
        format: "querycanvas-board-v2",
        nodes: [
            { id: "frame", isGroup: true, layoutMode: "steps", layoutMinWidth: null,
                layoutMinHeight: 130, layoutGap: 0, layoutSteps: [{ id: "finish", label: "Finish" }] },
            { id: "child", x: 0, y: 5, parentGroupId: "frame", parentStepId: "finish",
                layoutMode: "free", layoutGap: 24, opacity: 100, columns: [], textItalic: false }
        ],
        edges: []
    };
    const result = JSON.parse(stringifyBoardStorage(board));
    assert.deepEqual(result.nodes[0], board.nodes[0]);
    assert.deepEqual(result.nodes[1], { id: "child", x: 0, y: 5, parentGroupId: "frame", parentStepId: "finish" });
});

test("compact storage distinguishes disabled connector markers from defaults", () => {
    const edge = { id: "edge", from: "a", to: "b", type: "FLOW", label: "then", detail: "then",
        arrowStart: false, arrowEnd: false, lineWidth: 2, lineOpacity: 100 };
    const result = JSON.parse(stringifyBoardStorage({ nodes: [], edges: [edge] }));
    assert.equal(result.edges[0].arrowStart, false);
    assert.equal(result.edges[0].arrowEnd, false);
    assert.equal(result.edges[0].lineOpacity, 100);
    assert.ok(!Object.hasOwn(result.edges[0], "detail"));
});

test("undo entries share bitmap strings while portable saves contain the image itself", () => {
    const imageSrc = "data:image/png;base64," + "a".repeat(100000);
    const board = { nodes: [{ id: "logo", shape: "image", label: "Logo", imageSrc }], edges: [] };
    const sources = new Map();
    const snapshot = stringifyBoardStorage(board, sources);
    assert.ok(snapshot.length < 500, "Moving a photo should not copy its pixels into every undo entry");
    assert.equal(sources.get("logo"), imageSrc);
    assert.deepEqual(JSON.parse(stringifyBoardStorage(board)), board);
});
