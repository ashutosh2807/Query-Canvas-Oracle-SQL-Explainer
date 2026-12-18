const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const script = path.join(__dirname, "..", "static", "graph-history.js");
const origin = "http://querycanvas-history.test/";

test("diagram history retains attributed versions across reloads and tabs", async (t) => {
    const browser = await chromium.launch({
        channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome",
        headless: true,
    });
    t.after(() => browser.close());
    const context = await browser.newContext();
    await context.route(origin, (route) => route.fulfill({ contentType: "text/html", body: "<title>History test</title>" }));
    const first = await context.newPage();
    const second = await context.newPage();
    for (const page of [first, second]) {
        await page.goto(origin);
        await page.addScriptTag({ path: script });
    }

    const save = (page, data) => page.evaluate(
        (options) => window.QueryCanvasGraphHistory.record({ boardKey: "board-1", view: "flow", ...options }),
        data,
    );
    const list = (page, view = "flow", key = "board-1") => page.evaluate(
        ([boardKey, graphView]) => window.QueryCanvasGraphHistory.list(boardKey, graphView),
        [key, view],
    );
    const initial = '{ "nodes": [], "edges": [] }';
    const custom = '{ "nodes": [{ "id": "1" }], "edges": [] }';
    const revision = await save(first, { snapshot: custom, previous: initial, author: "first-editor" });
    assert.equal(revision.number, 2);
    assert.equal(revision.author, "first-editor");
    assert.equal(await save(second, { snapshot: custom, author: "second-editor" }), null);

    await Promise.all([
        save(first, { snapshot: "first changed graph", author: "first-editor" }),
        save(second, { snapshot: "second changed graph", author: "second-editor" }),
    ]);
    await first.reload();
    await first.addScriptTag({ path: script });
    assert.deepEqual((await list(first)).map((row) => row.number), [4, 3, 2, 1]);
    assert.deepEqual(new Set((await list(first)).slice(0, 2).map((row) => row.author)),
        new Set(["first-editor", "second-editor"]));
    const version = await first.evaluate(() => window.QueryCanvasGraphHistory.get("board-1", "flow", 1));
    assert.equal(version.snapshot, initial);
    assert.equal(version.author, null);
    assert.ok(Number.isFinite(Date.parse(version.created_at)));

    await save(first, { snapshot: "ER graph", view: "er", author: "first-editor" });
    assert.equal((await list(first, "er")).length, 1);
    assert.deepEqual(await list(first, "flow", "board-2"), []);

    await first.evaluate(async () => {
        const history = window.QueryCanvasGraphHistory;
        for (let index = 0; index < history.maxVersions; index++) {
            await history.record({ boardKey: "board-1", view: "flow", snapshot: `graph ${index}` });
        }
    });
    assert.equal((await list(first)).length, 20);
    assert.equal((await list(first))[0].number, 24);
    assert.equal(await first.evaluate(() => window.QueryCanvasGraphHistory.get("board-1", "flow", 1)), null);
    assert.equal((await list(first, "er")).length, 1);
});
