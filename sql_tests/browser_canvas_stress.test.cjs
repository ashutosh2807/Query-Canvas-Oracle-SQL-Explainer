// Start Django first. Use the same Playwright settings as browser_phase1.test.cjs.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";
const size = 12000;
const columns = 110;
const last = size - 5;

function nodeAt(page, index) {
    return page.locator(`.diagram-node[data-id="n${index}"]`);
}

async function panTo(page, index) {
    await page.locator("#graphScroller").evaluate((viewport, { index, columns }) => {
        const zoom = parseFloat(document.querySelector("#graphCanvas").style.transform.slice(6));
        const x = 70 + index % columns * 330;
        const y = 70 + Math.floor(index / columns) * 175;
        viewport.scrollTo({ left: x * zoom - 140, top: y * zoom - 120, behavior: "instant" });
    }, { index, columns });
    await nodeAt(page, index).waitFor();
}

async function storedBoard(page) {
    return page.evaluate(() => {
        const { boardKey } = document.querySelector("#reportShell").dataset;
        const raw = localStorage.getItem("querycanvas.board.v2." + boardKey);
        return JSON.parse(raw);
    });
}

test("a 12,000-node board renders by viewport, edits, and reloads from browser storage", { timeout: 90000 }, async (t) => {
    const browser = await chromium.launch({
        channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true
    });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(app + "/diagram");
    await page.evaluate(({ size, columns }) => {
        const nodes = Array.from({ length: size }, (_, index) => ({
            id: "n" + index, label: "Step " + index, type: "SHAPE", shape: "process",
            width: 220, height: 94, x: 70 + index % columns * 330, y: 70 + Math.floor(index / columns) * 175
        }));
        const edges = nodes.slice(1).map(({ id }, index) => ({
            id: "e" + index, from: "n" + index, to: id, type: "FLOW", label: "Link " + index
        }));
        const { boardKey } = document.querySelector("#reportShell").dataset;
        localStorage.setItem("querycanvas.board.v2." + boardKey, JSON.stringify({ nodes, edges }));
    }, { size, columns });
    const start = Date.now();
    await page.reload();
    await panTo(page, 0);
    t.diagnostic(`Loaded the large board and mounted its first viewport in ${Date.now() - start} ms`);
    assert.ok(await page.locator(".diagram-node").count() < 1000, "Only the nearby nodes should be mounted");
    await page.locator(".minimap-raster").waitFor();
    assert.equal(await nodeAt(page, last).count(), 0);
    await panTo(page, last);
    assert.equal(await nodeAt(page, 0).count(), 0);

    const edge = page.locator(`path[data-edge-id="e${last - 1}"]`);
    const center = await edge.evaluate((path) => {
        const point = path.getPointAtLength(path.getTotalLength() / 2).matrixTransform(path.getScreenCTM());
        return { x: point.x, y: point.y };
    });
    await page.mouse.click(center.x, center.y);
    assert.ok(await edge.evaluate((path) => path.classList.contains("selected")), "Scrolled connectors remain selectable");

    const item = nodeAt(page, last);
    const box = await item.boundingBox();
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x, y + 15, { steps: 8 });
    await page.mouse.up();
    const afterMove = await storedBoard(page);
    const moved = afterMove.nodes[last];
    assert.ok(moved.y > 70 + Math.floor(last / columns) * 175);
    await item.click();
    await page.keyboard.press("Control+c");
    await page.keyboard.press("Control+v");
    const copied = await storedBoard(page);
    assert.equal(copied.nodes.length, size + 1);
    assert.equal(copied.edges.length, size - 1);

    await page.reload();
    await panTo(page, last);
    const afterReload = await storedBoard(page);
    assert.equal(afterReload.nodes[last].y, moved.y);
    assert.equal(afterReload.nodes.length, size + 1);
    assert.equal(await item.evaluate((element) => parseFloat(element.style.top)), moved.y);
    assert.deepEqual(errors, []);
});
