const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../static/script.js"), "utf8");
const from = source.indexOf("    function normalizeDividerMode(");
const to = source.indexOf("    function addStepLanes(", from);
const { normalizeDividerMode, layoutDividerPath, paintLayoutDividers, dividerStrokeAttributes } = runInNewContext(
    source.slice(from, to) + "\n({ normalizeDividerMode, layoutDividerPath, paintLayoutDividers, dividerStrokeAttributes });",
    { groupHeaderHeight: 50 }
);

test("a Grid can show row and column dividers at the measured track boundaries", () => {
    const grid = { width: 430, height: 270, layoutMode: "grid", layoutDividers: "both" };
    const lines = { columns: [102, 271, NaN], rows: [28, 144, 193, Infinity] };
    assert.equal(layoutDividerPath(grid, lines), "M 8 144 H 422 M 8 193 H 422 M 102 50 V 262 M 271 50 V 262");
    assert.equal(layoutDividerPath({ ...grid, layoutMode: "dynamic", layoutDividers: "rows" }, lines), "M 8 144 H 422 M 8 193 H 422");
    assert.equal(layoutDividerPath({ ...grid, layoutDividers: "none" }, lines), "");
});

test("single track layouts expose their useful axis and Steps retain their own dividers", () => {
    assert.equal(normalizeDividerMode("both", "horizontal"), "columns");
    assert.equal(normalizeDividerMode("rows", "horizontal"), "none");
    assert.equal(normalizeDividerMode("both", "vertical"), "rows");
    assert.equal(normalizeDividerMode("columns", "vertical"), "none");
    assert.equal(normalizeDividerMode("both", "steps"), "none");
});

test("free positioning dividers are centered under the group title", () => {
    const group = { width: 500, height: 300, layoutMode: "free", layoutDividers: "both" };
    assert.equal(layoutDividerPath(group), "M 8 175 H 492 M 250 50 V 292");
});

test("divider coordinates recalculate and persist with a saved group", () => {
    const group = { width: 500, height: 300, layoutMode: "grid", layoutDividers: "columns" };
    paintLayoutDividers(group, null, { columns: [170], rows: [] });
    assert.equal(layoutDividerPath(JSON.parse(JSON.stringify(group)), group.layoutDividerLines), "M 170 50 V 292");
    paintLayoutDividers(group, null, { columns: [], rows: [] });
    assert.equal(layoutDividerPath(group, group.layoutDividerLines), "");
    group.layoutDividers = "none";
    paintLayoutDividers(group, null);
    assert.equal(group.layoutDividerLines, undefined);
});

test("divider dash measurements scale with stroke width", () => {
    assert.equal(dividerStrokeAttributes("dashed", 2)["stroke-dasharray"], "10 6");
    assert.equal(dividerStrokeAttributes("dotted", 2)["stroke-dasharray"], "0.5 5");
    assert.equal(dividerStrokeAttributes("dotted", 2)["stroke-linecap"], "round");
    assert.equal(dividerStrokeAttributes("solid", 2)["stroke-dasharray"], undefined);
});
