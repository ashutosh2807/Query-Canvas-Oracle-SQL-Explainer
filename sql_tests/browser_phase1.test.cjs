// Start the Django development server and install playwright-core in a test environment.
// QUERYCANVAS_URL and QUERYCANVAS_PLAYWRIGHT_MODULE can override the defaults below.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { after, test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";
const browserReady = chromium.launch({
    channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome",
    headless: true
});
after(async () => { await (await browserReady).close(); });

async function pageFor(t, path, viewport = { width: 1440, height: 900 }) {
    const browser = await browserReady;
    const context = await browser.newContext({ viewport, acceptDownloads: true });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    t.after(async () => {
        await context.close();
        assert.deepEqual(errors, [], "No uncaught browser errors");
    });
    const response = await page.goto(app + path);
    assert.equal(response.status(), 200);
    page.setDefaultTimeout(5000);
    return page;
}

async function readManualBoard(page) {
    return page.evaluate(() => JSON.parse(localStorage.getItem(
        "querycanvas.board.v2." + document.querySelector("#reportShell").dataset.boardKey
    )));
}

function nodeFor(page, id) {
    return page.locator('.diagram-node[data-id="' + id + '"]');
}

function nodeDetailsToggle(page, node) {
    return page.locator(".diagram-node-shell").filter({ has: node }).locator(".node-details-toggle");
}

async function assertFlowCardsDoNotOverlap(page, state) {
    const boxes = await page.locator("#graphCanvas .diagram-node").evaluateAll((nodes) => nodes.map((node) => {
        const { left, right, top, bottom } = node.getBoundingClientRect();
        return { left, right, top, bottom, title: node.querySelector(".diagram-node-title").textContent };
    }));
    assert.ok(boxes.length > 1, "The flow has multiple rendered cards");
    for (const [index, first] of boxes.entries()) {
        for (const second of boxes.slice(index + 1)) {
            const width = Math.min(first.right, second.right) - Math.max(first.left, second.left);
            const height = Math.min(first.bottom, second.bottom) - Math.max(first.top, second.top);
            assert.ok(width < 1 || height < 1, `${state}: ${first.title} overlaps ${second.title} by ${width}px × ${height}px`);
        }
    }
}

async function importBoard(page, nodes, edges = []) {
    await page.locator("#importFile").setInputFiles({
        name: "regression-board.json",
        mimeType: "application/json",
        buffer: Buffer.from(JSON.stringify({ nodes, edges }))
    });
    await nodeFor(page, nodes[0].id).waitFor();
}

function processNode(id, x, y, extra = {}) {
    return { id, label: id, type: "SHAPE", shape: "process", x, y, ...extra };
}

async function imageFixture(page) {
    const data = await page.evaluate(() => {
        const bitmap = document.createElement("canvas");
        bitmap.width = 200;
        bitmap.height = 100;
        const ctx = bitmap.getContext("2d");
        ctx.fillStyle = "#ff0000";
        ctx.fillRect(0, 0, 100, 100);
        ctx.fillStyle = "#00ff00";
        ctx.fillRect(100, 0, 100, 100);
        return bitmap.toDataURL().split(",")[1];
    });
    return { name: "Process map.png", mimeType: "image/png", buffer: Buffer.from(data, "base64") };
}

test("Canvas images keep edits through copy, undo, reload and rendered downloads", async (t) => {
    const page = await pageFor(t, "/diagram");
    const file = await imageFixture(page);
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.locator("#addCanvasImage").click()]);
    await chooser.setFiles(file);
    const image = page.locator(".diagram-node.shape-image").first();
    await image.dblclick();
    await page.locator("#imageRotate").click();
    await page.locator("#imageFlipX").click();
    await page.locator("#imageFit").selectOption("cover");
    await page.locator("#imageZoom").fill("130");
    await page.locator("#imageBrightness").fill("90");
    await page.locator("#newNodeLegend").fill("Stage 1");
    await page.locator("#confirmNodeButton").click();
    const [saved] = (await readManualBoard(page)).nodes;
    assert.equal(saved.label, "Process map");
    assert.equal(saved.imageRotation, 90);
    assert.equal(saved.imageFlipX, true);
    assert.equal(saved.imageFit, "cover");
    assert.equal(saved.imageZoom, 130);
    assert.equal(saved.imageBrightness, 90);
    assert.match(saved.imageSrc, /^data:image\/(png|webp);base64,/);
    await page.keyboard.press("Control+c");
    await page.keyboard.press("Control+v");
    await page.waitForFunction(() => document.querySelectorAll(".shape-image").length === 2);
    assert.equal((await readManualBoard(page)).nodes[1].imageSrc, saved.imageSrc);
    await page.keyboard.press("Control+z");
    await page.reload();
    assert.equal(await image.locator(".diagram-node-legend").innerText(), "Stage 1");
    assert.equal((await readManualBoard(page)).nodes.length, 1);
    for (const format of ["png", "jpg", "pdf"]) {
        await page.locator("#graphExportFormat").selectOption(format);
        const downloading = page.waitForEvent("download");
        await page.locator("#downloadGraphButton").click();
        const downloaded = await downloading;
        let bytes = await fs.readFile(await downloaded.path());
        if (format === "pdf") {
            assert.equal(bytes.subarray(0, 4).toString(), "%PDF");
            bytes = bytes.subarray(bytes.indexOf(Buffer.from([255, 216])), bytes.indexOf(Buffer.from([255, 217])) + 2);
        }
        const [red, green] = await page.evaluate(async (base64) => {
            const picture = new Image();
            picture.src = base64;
            await picture.decode();
            const bitmap = document.createElement("canvas");
            bitmap.width = picture.width;
            bitmap.height = picture.height;
            const ctx = bitmap.getContext("2d");
            ctx.drawImage(picture, 0, 0);
            const pixels = ctx.getImageData(0, 0, bitmap.width, bitmap.height).data;
            const rows = [[], []];
            for (let i = 0; i < pixels.length; i += 4) {
                if (pixels[i] > 190 && pixels[i + 1] < 40 && pixels[i + 2] < 40) rows[0].push(i / 4 / bitmap.width);
                if (pixels[i + 1] > 190 && pixels[i] < 40 && pixels[i + 2] < 40) rows[1].push(i / 4 / bitmap.width);
            }
            return rows.map((values) => values.length > 200 ? values[Math.floor(values.length / 2)] : null);
        }, "data:image/" + (format === "png" ? "png" : "jpeg") + ";base64," + bytes.toString("base64"));
        assert.ok(red !== null && green !== null && red < green, format + " includes the rotated image");
    }
    await image.dblclick();
    await page.locator("#imageReset").click();
    await page.locator("#confirmNodeButton").click();
    const [reset] = (await readManualBoard(page)).nodes;
    assert.equal(reset.imageRotation, 0);
    assert.equal(reset.imageZoom, 100);
    assert.equal(reset.imageSrc, saved.imageSrc);
});

test("Canvas images import together and an unreadable selection leaves the board intact", async (t) => {
    const page = await pageFor(t, "/diagram");
    const file = await imageFixture(page);
    const input = page.locator("#canvasImageFile");
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.locator("#addCanvasImage").click()]);
    assert.equal(chooser.isMultiple(), true);
    await chooser.setFiles([file, { ...file, name: "Second.png" }]);
    await page.waitForFunction(() => document.querySelectorAll(".shape-image").length === 2);
    const { nodes } = await readManualBoard(page);
    assert.deepEqual(nodes.map(node => node.label), ["Process map", "Second"]);
    assert.ok(nodes[0].x + nodes[0].width <= nodes[1].x || nodes[0].y + nodes[0].height <= nodes[1].y);
    await page.locator("#undoButton").click();
    assert.equal((await readManualBoard(page)).nodes.length, 0);
    await page.locator("#redoButton").click();
    const restored = await readManualBoard(page);
    assert.equal(restored.nodes.length, 2);
    await input.setInputFiles([file, { ...file, name: "broken.png", buffer: Buffer.from("not a bitmap") }]);
    await page.locator("#canvasImageError:not([hidden]):not([data-busy])").waitFor();
    assert.match(await page.locator("#canvasImageError").textContent(), /broken\.png/);
    assert.deepEqual(await readManualBoard(page), restored);
});

test("Invalid diagram imports leave the existing canvas intact", async (t) => {
    const page = await pageFor(t, "/diagram");
    await importBoard(page, [processNode("keep", 100, 100)]);
    const before = await readManualBoard(page);
    const a = processNode("a", 200, 200);
    const b = processNode("b", 500, 200);
    const link = { id: "one", from: "a", to: "b" };
    for (const board of [
        { nodes: [a, a], edges: [] },
        { nodes: [a], edges: [link] },
        { nodes: [a, b], edges: [link, { ...link, from: "b", to: "a" }] },
        { nodes: [a, null], edges: [] }
    ]) {
        const alert = page.waitForEvent("dialog").then(async dialog => {
            const message = dialog.message();
            await dialog.accept();
            return message;
        });
        await page.locator("#importFile").setInputFiles({
            name: "invalid.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(board))
        });
        assert.match(await alert, /node|link/i);
        assert.deepEqual(await readManualBoard(page), before);
        await nodeFor(page, "keep").waitFor();
    }
});

test("Canvas shortcuts stay inactive behind a file picker dialog", async (t) => {
    const page = await pageFor(t, "/diagram");
    await importBoard(page, [processNode("keep", 100, 100)]);
    await nodeFor(page, "keep").click();
    await page.evaluate(() => {
        const dialog = document.createElement("dialog");
        dialog.append(document.createElement("button"));
        document.body.append(dialog);
        dialog.showModal();
    });
    await page.keyboard.press("Delete");
    await page.keyboard.press("Backspace");
    await page.keyboard.press("Escape");
    assert.equal(await nodeFor(page, "keep").count(), 1);
    await page.keyboard.press("Delete");
    assert.equal(await nodeFor(page, "keep").count(), 0);
});

test("Canvas images reject non-images and external references in imported diagrams", async (t) => {
    const page = await pageFor(t, "/diagram");
    await page.locator("#canvasImageFile").setInputFiles({
        name: "fake.png", mimeType: "image/png", buffer: Buffer.from("<svg/>")
    });
    await page.locator("#canvasImageError:not([hidden]):not([data-busy])").waitFor();
    assert.equal(await page.locator(".shape-image").count(), 0);
    const requests = [];
    await page.route("**/external.png", (route) => { requests.push(route.request().url()); return route.abort(); });
    await importBoard(page, [processNode("remote", 100, 100, { shape: "image", imageSrc: app + "/external.png" })]);
    assert.equal((await readManualBoard(page)).nodes[0].imageSrc, undefined);
    assert.deepEqual(requests, []);
});

test("Canvas images drop into a step, keep their connector on replacement, and reopen from JSON", async (t) => {
    const page = await pageFor(t, "/diagram");
    const file = await imageFixture(page);
    await page.locator('[data-palette-layout="steps"]').click();
    const lane = page.locator(".step-lane").nth(1);
    const transfer = await page.evaluateHandle(async base64 => {
        const data = new DataTransfer();
        const blob = await (await fetch("data:image/png;base64," + base64)).blob();
        data.items.add(new File([blob], "step.png", { type: blob.type }));
        return data;
    }, file.buffer.toString("base64"));
    const { x, y, width, height } = await lane.boundingBox();
    await page.locator("#graphScroller").dispatchEvent("drop", {
        dataTransfer: transfer, clientX: x + width / 2, clientY: y + height / 2
    });
    await transfer.dispose();
    const image = page.locator(".diagram-node.shape-image");
    await image.waitFor();
    const [steps, member] = (await readManualBoard(page)).nodes;
    assert.equal(member.parentStepId, steps.layoutSteps[1].id);
    assert.equal(member.parentGroupId, steps.id);
    await page.locator('[data-palette-shape="process"]').click();
    await page.locator("#zoomFitButton").click();
    await page.locator("#connectorTool").click();
    await image.click();
    await page.locator("#confirmEdgeButton").click();
    const [link] = (await readManualBoard(page)).edges;
    assert.equal(link.to, member.id);
    const other = await page.evaluate(() => {
        const c = document.createElement("canvas");
        c.width = 320;
        c.height = 220;
        return c.toDataURL("image/jpeg").split(",")[1];
    });
    await image.dblclick();
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.locator("#replaceCanvasImage").click()]);
    await chooser.setFiles({ name: "replacement.jpg", mimeType: "image/jpeg", buffer: Buffer.from(other, "base64") });
    await page.waitForFunction(() => document.querySelector("#imagePreview img")?.naturalWidth === 320);
    await page.locator("#confirmNodeButton").click();
    const downloading = page.waitForEvent("download");
    await page.locator("#exportButton").click();
    const board = JSON.parse(await fs.readFile(await (await downloading).path(), "utf8"));
    assert.notEqual(board.nodes[1].imageSrc, member.imageSrc);
    await page.locator("#undoButton").click();
    assert.equal((await readManualBoard(page)).nodes[1].imageSrc, member.imageSrc);
    await page.locator("#redoButton").click();
    assert.equal((await readManualBoard(page)).nodes[1].imageSrc, board.nodes[1].imageSrc);
    const otherPage = await pageFor(t, "/diagram");
    await importBoard(otherPage, board.nodes, board.edges);
    const persisted = await readManualBoard(otherPage);
    assert.equal(persisted.nodes[1].imageSrc, board.nodes[1].imageSrc);
    assert.equal(persisted.edges[0].to, member.id);
    assert.equal(persisted.nodes[1].parentGroupId, steps.id);
});

test("Canvas images publish from both SQL diagram editors", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill("SELECT id FROM employees");
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
    const file = await imageFixture(page);
    for (const view of ["flow", "er"]) {
        await page.locator('[data-view="' + view + '-edit"]').click();
        assert.ok(await page.locator("#addCanvasImage").isVisible());
        await page.locator("#canvasImageFile").setInputFiles(file);
        const image = page.locator(".diagram-node.shape-image img");
        await image.waitFor();
        await page.locator("#saveDiagramButton").click();
        await page.locator('[data-view="' + view + '"]').click();
        assert.equal(await image.evaluate(async img => { await img.decode(); return img.naturalWidth; }), 200);
        assert.ok(await page.locator("#addCanvasImage").isHidden());
    }
});

test("Query node labels and columns survive editing, reopening and image export", async (t) => {
    const page = await pageFor(t, "/diagram");
    await importBoard(page, [
        { id: "inline-a", label: "a", type: "INLINE VIEW", shape: "cte", columns: ["REPDT"], x: 80, y: 50 },
        { id: "result", label: "Query result", type: "QUERY RESULT", shape: "cte", x: 420, y: 50 },
        { id: "manual-cte", label: "Manual query", type: "CTE", shape: "cte", x: 80, y: 250 },
    ]);
    const inline = nodeFor(page, "inline-a");
    assert.equal(await inline.locator(".diagram-node-type").textContent(), "INLINE VIEW");
    assert.equal(await inline.locator(".flow-columns").textContent(), "Columns: REPDT");
    assert.equal(await nodeFor(page, "result").locator(".diagram-node-type").textContent(), "QUERY RESULT");
    assert.equal(await nodeFor(page, "manual-cte").locator(".diagram-node-type").textContent(), "CTE / QUERY");

    await inline.dblclick();
    assert.equal(await page.locator("#newNodeType").inputValue(), "INLINE VIEW");
    await page.locator("#newNodeLabel").fill("Inline report date");
    await page.locator("#confirmNodeButton").click();
    await page.reload();
    assert.equal(await inline.locator(".diagram-node-type").textContent(), "INLINE VIEW");
    assert.equal(await inline.locator(".diagram-node-title").textContent(), "Inline report date");

    await page.evaluate(() => {
        const createUrl = URL.createObjectURL.bind(URL);
        URL.createObjectURL = (blob) => {
            if (blob.type.startsWith("image/svg+xml")) window.inlineTestSvg = blob.text();
            return createUrl(blob);
        };
    });
    await page.locator("#graphExportFormat").selectOption("png");
    const downloading = page.waitForEvent("download");
    await page.locator("#downloadGraphButton").click();
    await downloading;
    const svg = await page.evaluate(() => window.inlineTestSvg);
    assert.match(svg, /INLINE VIEW/);
    assert.match(svg, /QUERY RESULT/);
});

test("Old Query Flow snapshots recover the label of the same inline view", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill("SELECT a.repdt FROM (SELECT DATE '2026-11-23' AS repdt FROM dual) a");
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
    const inline = page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: /^a$/i }),
    });
    await inline.waitFor();
    assert.equal(await inline.locator(".diagram-node-type").textContent(), "INLINE VIEW");
    const inlineId = await inline.getAttribute("data-id");
    await page.evaluate((id) => {
        const board = document.getElementById("reportShell").dataset.boardKey;
        localStorage.setItem(`querycanvas.view.v2.${board}.flow`, JSON.stringify({
            nodes: [
                { id, label: "a", type: "CTE", shape: "cte", detail: "Derived query source", x: 40, y: 40 },
                { id: "manually-added", label: "Manual CTE", type: "CTE", shape: "cte", x: 400, y: 40 },
            ],
            edges: [],
        }));
    }, inlineId);
    await page.locator('[data-view="er"]').click();
    await page.locator('[data-view="flow"]').click();
    assert.equal(await inline.locator(".diagram-node-type").textContent(), "INLINE VIEW");
    assert.equal(await nodeFor(page, "manually-added").locator(".diagram-node-type").textContent(), "CTE");
});

test("Oracle CASE shows and exports the subquery input for each branch", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill(`
        SELECT CASE
            WHEN EXISTS (SELECT 1 FROM approval a WHERE a.report_id = r.id)
                THEN (SELECT MAX(s.approved_total) FROM settlement s WHERE s.report_id = r.id)
            ELSE (SELECT MAX(e.estimated_total) FROM estimate e WHERE e.report_id = r.id)
        END AS decision
        FROM reports r
    `);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const caseCard = page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: /^CASE\b/ }),
    });
    assert.equal(await caseCard.count(), 1);
    const caseId = await caseCard.getAttribute("data-id");
    const analysis = JSON.parse(await page.locator("#analysisData").textContent()).analysis;
    const branchEdges = analysis.edges.filter((edge) => edge.to === caseId && edge.type === "SUBQUERY");
    const branchLabels = ["decision · WHEN 1 (EXISTS)", "decision · THEN 1", "decision · ELSE"];
    assert.deepEqual(branchEdges.map((edge) => edge.label).sort(), [...branchLabels].sort());
    assert.equal(new Set(branchEdges.map((edge) => edge.from)).size, 3);
    const visibleEdgeLabels = await page.locator(".edge-label").allTextContents();
    for (const label of branchLabels) assert.ok(visibleEdgeLabels.includes(label), `Canvas includes ${label}`);

    await caseCard.click();
    const detail = await page.locator("#detailContent").textContent();
    for (const label of branchLabels) assert.ok(detail.includes(label), `Inspector includes ${label}`);
    assert.match(detail, /WHEN 1: .*EXISTS/i);
    assert.match(detail, /THEN 1: .*approved_total/i);
    assert.match(detail, /ELSE: .*estimated_total/i);

    await page.evaluate(() => {
        const createUrl = URL.createObjectURL.bind(URL);
        URL.createObjectURL = (blob) => {
            if (blob.type.startsWith("image/svg+xml")) window.caseTestSvg = blob.text();
            return createUrl(blob);
        };
    });
    await page.locator("#graphExportFormat").selectOption("png");
    const downloading = page.waitForEvent("download");
    await page.locator("#downloadGraphButton").click();
    await downloading;
    const svg = await page.evaluate(() => window.caseTestSvg);
    for (const label of branchLabels) assert.ok(svg.includes(label), `Export includes ${label}`);
});

test("Oracle SELECT-list expressions stay at the same level in both orientations", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill(`
        SELECT TO_CHAR(r.repdt, 'DD-MM-YYYY') repdt,
            CASE WHEN r.approved_by IS NULL THEN 'Pending'
                ELSE (SELECT MAX(s.approved_total) FROM settlement s WHERE s.report_id = r.id)
            END AS mrmd_approval,
            r.approved_by mrmd_approvedby,
            CASE WHEN r.checked_by IS NULL THEN 'Pending' ELSE 'Approved' END gmuk_approval,
            r.checked_by gmuk_approvedby
        FROM reports r
    `);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const { analysis } = JSON.parse(await page.locator("#analysisData").textContent());
    const findCard = (label) => analysis.nodes.find((node) => node.label === label);
    const project = findCard("PROJECT · 5 field(s)");
    const caseCard = findCard("CASE · 2 expression(s)");
    const compute = findCard("COMPUTE · 1 expression(s)");
    const direct = findCard("COLUMNS · 2 field(s)");
    assert.ok(project && caseCard && compute && direct);
    assert.match(compute.detail, /repdt/i);
    assert.doesNotMatch(compute.detail, /mrmd_approval|gmuk_approval/i);
    assert.match(direct.detail, /mrmd_approvedby/i);
    assert.match(direct.detail, /gmuk_approvedby/i);

    const siblings = [caseCard, compute, direct];
    for (const card of siblings) {
        assert.ok(analysis.edges.some((edge) => edge.from === card.id && edge.to === project.id),
            `${card.label} contributes directly to PROJECT`);
    }
    const ids = new Set(siblings.map((card) => card.id));
    assert.ok(!analysis.edges.some((edge) => ids.has(edge.from) && ids.has(edge.to)),
        "No sequential edge between sibling expressions");
    const subquery = analysis.edges.find((edge) => edge.type === "SUBQUERY" && edge.to === caseCard.id);
    assert.equal(subquery?.label, "mrmd_approval · ELSE");

    async function assertLayer(axis) {
        const otherAxis = axis === "x" ? "y" : "x";
        const position = (id) => nodeFor(page, id).evaluate((node) => {
            const mount = node.closest(".diagram-node-shell") || node;
            return { x: mount.offsetLeft, y: mount.offsetTop };
        });
        const peers = await Promise.all(siblings.map((card) => position(card.id)));
        assert.equal(new Set(peers.map((peer) => peer[axis])).size, 1, "Expressions share one layer");
        assert.equal(new Set(peers.map((peer) => peer[otherAxis])).size, peers.length, "Expression cards stay separate");
        assert.ok((await position(subquery.from))[axis] < peers[0][axis], "CASE subquery stays upstream");
        assert.ok((await position(project.id))[axis] > peers[0][axis], "PROJECT follows the shared layer");
    }
    await assertLayer("x");
    await page.locator("#flowVerticalButton").click();
    await assertLayer("y");
    await page.locator('#reportShell [data-arrange-layout="flow"]').click();
    await assertLayer("y");
});

test("Oracle PROJECT lists ordered output columns and expands long SQL expressions", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill(`
        SELECT TO_CHAR(r.report_date, 'HH24:MI:SS') formatted_date,
            :report_date bound_date,
            'batch:ready' batch_label,
            CASE WHEN r.approved_by IS NULL
                THEN 'The report requires review before publication and the responsible department must verify its totals against the source records'
                ELSE 'The report was reviewed and approved for publication after the responsible department verified all totals against the source records'
            END review_state,
            r.id report_id
        FROM reports r
    `);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const project = page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: /^PROJECT · 5 field\(s\)$/ }),
    });
    await project.click();
    const inspector = page.locator("#detailRail");
    assert.equal(await inspector.getByRole("heading", { name: "Output columns", exact: true }).count(), 1);
    const fields = inspector.locator(".projection-field");
    assert.deepEqual(await fields.locator(".projection-field-name").allTextContents(), [
        "formatted_date", "bound_date", "batch_label", "review_state", "report_id",
    ]);
    const expression = (index) => fields.nth(index).locator(".projection-field-expression");
    assert.match((await expression(0).textContent()).trim(), /^TO_CHAR\(r\.report_date, 'HH24:MI:SS'\)$/i);
    assert.equal((await expression(1).textContent()).trim(), ":report_date");
    assert.equal((await expression(2).textContent()).trim(), "'batch:ready'");
    assert.match((await expression(4).textContent()).trim(), /^r\.id$/i);

    const longExpression = inspector.locator("details").filter({
        has: page.locator(".projection-field-name", { hasText: /^review_state$/ }),
    });
    const summary = longExpression.locator("summary");
    assert.match(await summary.textContent(), /review_state/);
    assert.ok(await summary.isVisible(), "The output name stays visible while the expression is collapsed");
    assert.equal(await longExpression.getAttribute("open"), null);
    assert.ok(!await expression(3).isVisible());
    await summary.click();
    assert.ok(await expression(3).isVisible());
    const caseSql = (await expression(3).textContent()).trim();
    assert.match(caseSql, /^CASE WHEN r\.approved_by IS NULL/i);
    assert.match(caseSql, /verified all totals against the source records' END$/i);

    await page.locator('[data-view="flow-edit"]').click();
    await project.click();
    assert.equal((await expression(1).textContent()).trim(), ":report_date");
    await page.locator("#saveDiagramButton").click();
    await page.locator('[data-view="flow"]').click();
    await project.click();
    assert.equal((await expression(1).textContent()).trim(), ":report_date");
});

test("Oracle metadata unavailable is shown only on affected tables in Flow and ER", async (t) => {
    const page = await pageFor(t, "/dashboard");
    let projectedEmployeeId;
    await page.route("**/analyze-sql", async (route) => {
        const response = await route.fetch();
        const html = await response.text();
        const match = html.match(/(<script id="analysisData" type="application\/json">)([\s\S]*?)(<\/script>)/);
        assert.ok(match, "Analysis report embeds its graph payload");
        const payload = JSON.parse(match[2]);
        const analysis = payload.analysis;
        analysis.oracle_metadata = { resolved: 1, unresolved: ["hr.departments"] };
        analysis.relation_origins = {
            "hr.employees": "database", "hr.departments": "metadata-unavailable",
            staff: "query", d: "query"
        };
        analysis.catalog_columns = {
            "hr.employees": ["EMP_ID", "EMPLOYEE_ID", "EMPLOYEE_NAME", "DEPARTMENT_ID", "JOB_TITLE",
                "HIRE_DATE", "MONTHLY_SALARY", "MANAGER_ID", "OFFICE_CODE"]
        };
        for (const node of analysis.nodes) {
            if (analysis.relation_origins[node.label]) node.origin = analysis.relation_origins[node.label];
            if (node.label === "hr.employees") {
                node.catalog_columns = analysis.catalog_columns[node.label];
                node.columns = [...analysis.catalog_columns[node.label]];
                node.used_columns = ["EMP_ID", "DEPARTMENT_ID", "ACTIVE"];
            }
        }
        const projectNode = analysis.nodes.find((node) => node.label.startsWith("PROJECT ·"));
        assert.ok(projectNode, "Analysis includes a project successor");
        projectedEmployeeId = projectNode.id;
        projectNode.projection_fields = [{
            name: "EMP_ID", expression: "e.EMP_ID", sources: [{
                table: "hr.employees", alias: "e", column: "EMP_ID", label: "hr.employees.EMP_ID"
            }]
        }];
        projectNode.column_inputs = [{
            table: "hr.employees", alias: "e", column: "EMP_ID", label: "hr.employees.EMP_ID"
        }];
        await route.fulfill({ response, body: html.replace(match[0], `${match[1]}${JSON.stringify(payload)}${match[3]}`) });
    });
    const sql = `
        WITH staff AS (SELECT e.* FROM hr.employees e)
        SELECT staff.*, d.dept_name
        FROM staff
        JOIN (SELECT dept_id, dept_name FROM hr.departments) d
          ON staff.dept_id = d.dept_id
    `;
    await page.locator("#sql").fill(sql);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const findNode = (label) => page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title").filter({ hasText: label })
    });
    const missingTables = () => page.locator("#graphCanvas .diagram-node").filter({
        has: page.locator('.diagram-origin-badge[data-origin="metadata-unavailable"]')
    }).locator(".diagram-node-title").allTextContents();
    await findNode("hr.departments").waitFor();
    assert.equal(await page.locator(".oracle-metadata-status").count(), 0);
    assert.equal(await findNode("hr.employees").locator(".diagram-origin-badge").textContent(), "IN DATABASE");
    assert.equal(await findNode("hr.departments").locator(".diagram-origin-badge").textContent(), "METADATA UNAVAILABLE");
    assert.equal(await findNode("staff").locator(".diagram-origin-badge").textContent(), "QUERY ONLY");
    assert.deepEqual(await missingTables(), ["hr.departments"]);
    const employeeCard = findNode("hr.employees");
    assert.match(await employeeCard.textContent(), /Columns used\s*·\s*2 of 9/i);
    const usedOverview = page.locator("#detailContent details").filter({
        has: page.locator("summary").filter({ hasText: "Columns used" })
    });
    assert.match(await usedOverview.textContent(), /hr\.employees\.EMP_ID/);
    assert.doesNotMatch(await usedOverview.textContent(), /hr\.employees\.JOB_TITLE/);
    await nodeDetailsToggle(page, employeeCard).click();
    const employeeExtra = employeeCard.locator(".diagram-node-extra");
    await employeeExtra.waitFor({ state: "visible" });
    const employeeCardColumns = await employeeExtra.textContent();
    for (const column of ["EMP_ID", "EMPLOYEE_ID", "EMPLOYEE_NAME", "DEPARTMENT_ID", "JOB_TITLE", "HIRE_DATE", "MONTHLY_SALARY", "MANAGER_ID", "OFFICE_CODE"]) {
        assert.ok(employeeCardColumns.includes(column), `Expanded flow card shows Oracle column ${column}`);
    }
    assert.deepEqual(new Set((await employeeExtra.locator(".flow-used-column").allTextContents()).map((text) => text.trim())),
        new Set(["EMP_ID", "DEPARTMENT_ID", "ACTIVE"]));
    await assertFlowCardsDoNotOverlap(page, "Expanded metadata card");
    const originColors = await page.locator(".diagram-origin-badge").evaluateAll((badges) =>
        new Set(badges.map((badge) => getComputedStyle(badge).backgroundColor)).size);
    assert.equal(originColors, 3, "Each source status has its own visual color");

    await findNode("hr.employees").click();
    assert.match(await page.locator("#detailContent").textContent(), /Confirmed by the selected Oracle catalog/);
    assert.match(await page.locator("#detailContent").textContent(), /EMP_ID/);
    const projectCard = nodeFor(page, projectedEmployeeId);
    await nodeDetailsToggle(page, projectCard).click();
    assert.match(await projectCard.locator(".flow-column-lineage").textContent(), /EMP_ID ← hr\.employees\.EMP_ID/);
    await projectCard.click();
    assert.match(await page.locator("#detailContent").textContent(), /From hr\.employees\.EMP_ID \(e\)/);
    await page.locator('[data-view="er"]').click();
    assert.equal(await findNode("hr.employees").locator(".diagram-origin-badge").textContent(), "IN DATABASE");
    assert.equal(await findNode("hr.departments").locator(".diagram-origin-badge").textContent(), "METADATA UNAVAILABLE");
    assert.deepEqual(await missingTables(), ["hr.departments"], "ER attributes do not repeat the metadata warning");
    const erColumnNames = await page.locator(".diagram-node.shape-attribute .diagram-node-title").allTextContents();
    for (const column of ["EMP_ID", "EMPLOYEE_ID", "EMPLOYEE_NAME", "DEPARTMENT_ID", "JOB_TITLE", "HIRE_DATE", "MONTHLY_SALARY", "MANAGER_ID", "OFFICE_CODE"]) {
        assert.ok(erColumnNames.includes(column), `ER diagram shows Oracle column ${column}`);
    }
    const empId = await findNode("EMP_ID").getAttribute("data-id");
    await findNode("EMP_ID").click();
    assert.match(await page.locator("#detailContent").textContent(), /IN DATABASE/);
    assert.ok(empId, "A confirmed catalog column is visible as an ER attribute");

    await page.locator('[data-view="flow-edit"]').click();
    await page.locator("#saveDiagramButton").click();
    await page.locator('[data-view="er-edit"]').click();
    await page.locator("#saveDiagramButton").click();
    await page.evaluate(() => {
        const boardKey = document.getElementById("reportShell").dataset.boardKey;
        for (const view of ["flow", "er"]) {
            const key = `querycanvas.view.v2.${boardKey}.${view}`;
            const board = JSON.parse(localStorage.getItem(key));
            for (const node of board.nodes) {
                if (node.label === "hr.departments") node.origin = "unverified";
                else delete node.origin;
                delete node.catalog_columns;
            }
            localStorage.setItem(key, JSON.stringify(board));
        }
    });
    await page.goto(app + "/dashboard");
    await page.locator("#sql").fill(sql);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
    await findNode("hr.departments").waitFor();
    assert.deepEqual(await missingTables(), ["hr.departments"], "Legacy Flow layout restores the current table status");
    await page.locator('[data-view="er"]').click();
    assert.equal(await findNode("hr.employees").locator(".diagram-origin-badge").textContent(), "IN DATABASE");
    assert.deepEqual(await missingTables(), ["hr.departments"], "Legacy ER layout restores the current table status");
    await findNode("hr.employees").click();
    assert.match(await page.locator("#detailContent").textContent(), /EMP_ID/);
});

test("SQL-only analysis shows no metadata status on table cards or their ER attributes", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill("SELECT order_id FROM orders");
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const table = page.locator("#graphCanvas .diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: /^orders$/i })
    });
    await table.waitFor();
    assert.equal(await page.locator(".oracle-metadata-status").count(), 0);
    assert.equal(await table.locator(".diagram-origin-badge").count(), 0);
    await page.locator('[data-view="er"]').click();
    await table.waitFor();
    assert.equal(await table.locator(".diagram-origin-badge").count(), 0);
    assert.equal(await page.locator("#graphCanvas .shape-attribute .diagram-origin-badge").count(), 0);
});

test("Query Flow traces a used table column through a CTE and restores lineage on older layouts", async (t) => {
    const page = await pageFor(t, "/dashboard");
    const sql = `
        WITH staged_orders AS (
            SELECT o.order_id, o.customer_id, o.net_total AS amount
            FROM sales.orders o
            WHERE o.net_total > 0
        )
        SELECT s.amount AS revenue, c.name
        FROM staged_orders s
        JOIN sales.customers c ON c.customer_id = s.customer_id
        ORDER BY c.name
    `;
    async function analyze() {
        await page.locator("#sql").fill(sql);
        await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
    }
    const findNode = (label) => page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: label }),
    });
    const orders = findNode(/^sales\.orders$/i);
    const customers = findNode(/^sales\.customers$/i);
    const filter = findNode(/^FILTER.*WHERE/i);
    const cte = findNode(/^staged_orders$/i);
    const join = findNode(/^JOIN/i);
    const result = findNode(/^QUERY RESULT$/i);
    const revenueMapping = result.locator(".flow-column-lineage", { hasText: /^revenue\s*←\s*sales\.orders\.net_total$/i });
    const traceToggle = page.locator("#toggleLineageButton");
    const expandMatches = page.locator("#expandTraceMatchesButton");
    const isMarked = (node, className) => node.evaluate((element, name) => element.classList.contains(name), className);
    async function openTrace() {
        await traceToggle.click();
        assert.equal(await traceToggle.getAttribute("aria-expanded"), "true");
        await page.locator("#lineageTable").waitFor({ state: "visible" });
    }
    async function trace(column) {
        await page.locator("#lineageTable").selectOption({ label: "sales.orders" });
        await page.locator("#lineageColumn").selectOption(column);
    }

    await analyze();
    assert.equal(await traceToggle.getAttribute("aria-expanded"), "false");
    assert.ok(!await page.locator("#lineageTable").isVisible());
    await openTrace();
    assert.ok(await expandMatches.isDisabled(), "Choose a column before expanding its matches");
    assert.match(await orders.textContent(), /Columns used/i);
    assert.ok(!await revenueMapping.isVisible());
    await nodeDetailsToggle(page, result).click();
    assert.ok(await revenueMapping.isVisible());
    await nodeDetailsToggle(page, result).click();

    await trace("net_total");
    for (const card of [orders, filter, cte, result]) {
        assert.ok(await isMarked(card, "is-lineage-match"), `${await card.locator(".diagram-node-title").textContent()} uses net_total`);
    }
    for (const card of [customers, join]) assert.ok(await isMarked(card, "is-lineage-muted"));
    const matchedToggles = page.locator(".diagram-node-shell").filter({
        has: page.locator(".diagram-node.is-lineage-match:not(.node-table)"),
    }).locator(".node-details-toggle");
    const matchCount = await matchedToggles.count();
    assert.ok(matchCount > 3, "The trace has several downstream operations and outputs");
    await nodeDetailsToggle(page, customers).click();
    const initialZoom = await page.locator("#zoomLevel").textContent();
    for (const expanded of [true, false]) {
        assert.match(await expandMatches.textContent(), expanded ? /Expand matches/ : /Collapse matches/);
        await expandMatches.click();
        const matchStates = await matchedToggles.evaluateAll((buttons) => buttons.map((button) => button.getAttribute("aria-expanded")));
        assert.deepEqual(matchStates, Array(matchCount).fill(String(expanded)), "All downstream matches update together");
        assert.equal(await revenueMapping.isVisible(), expanded, "The result shows the traced output when expanded");
        assert.equal(await nodeDetailsToggle(page, orders).getAttribute("aria-expanded"), "false", "The source table keeps its own expansion state");
        assert.equal(await nodeDetailsToggle(page, join).getAttribute("aria-expanded"), "false", "The unrelated join stays collapsed");
        assert.equal(await nodeDetailsToggle(page, customers).getAttribute("aria-expanded"), "true", "An unrelated card can stay expanded");
        assert.equal(await page.locator("#zoomLevel").textContent(), initialZoom);
        await assertFlowCardsDoNotOverlap(page, `Trace matches ${expanded ? "expanded" : "collapsed"}`);
    }
    await nodeDetailsToggle(page, customers).click();
    assert.ok(await page.locator("#nextLineageButton").isEnabled());
    assert.match(await page.locator("#lineageStatus").textContent(), /\d+.*(?:step|match)/i);
    await page.locator("#nextLineageButton").click();
    assert.match(await page.locator("#lineageStatus").textContent(), /\bUse 1 of \d+/);
    assert.equal(await page.locator(".diagram-node.is-lineage-match.selected").count(), 1);
    assert.ok(!await isMarked(orders, "selected"), "Next use selects a successor instead of the source table");
    await traceToggle.click();
    assert.equal(await traceToggle.getAttribute("aria-expanded"), "false");
    await page.locator("#lineageTable").waitFor({ state: "hidden" });
    assert.equal(await page.locator(".is-lineage-match, .is-lineage-muted").count(), 0);

    await orders.click();
    await page.locator('#detailContent [data-trace-column="customer_id"]').click();
    assert.equal(await traceToggle.getAttribute("aria-expanded"), "true", "An inspector shortcut opens the trace panel");
    assert.equal(await page.locator("#lineageColumn").inputValue(), "customer_id");
    assert.ok(await isMarked(join, "is-lineage-match"), "The join uses orders.customer_id");
    assert.ok(await isMarked(result, "is-lineage-muted"), "The result does not output orders.customer_id");
    await page.locator("#clearLineageButton").click();
    assert.ok(await expandMatches.isDisabled(), "Clearing the trace disables the bulk action");

    await page.locator('[data-view="flow-edit"]').click();
    await page.locator("#saveDiagramButton").click();
    const overlappingSavedPositions = await page.evaluate(() => {
        const key = `querycanvas.view.v2.${document.getElementById("reportShell").dataset.boardKey}.flow`;
        const board = JSON.parse(localStorage.getItem(key));
        for (const node of board.nodes) {
            delete node.used_columns;
            delete node.column_inputs;
            delete node.column_mappings;
            for (const field of node.projection_fields || []) delete field.sources;
        }
        const orders = board.nodes.find((node) => node.label === "sales.orders");
        const customers = board.nodes.find((node) => node.label === "sales.customers");
        customers.x = orders.x;
        customers.y = orders.y;
        localStorage.setItem(key, JSON.stringify(board));
        return [customers.x, customers.y];
    });
    await page.goto(app + "/dashboard");
    await analyze();
    assert.ok(!await page.locator("#lineageTable").isVisible());
    await openTrace();
    await trace("net_total");
    assert.ok(await isMarked(orders, "is-lineage-match"));
    assert.ok(await isMarked(result, "is-lineage-match"));
    await assertFlowCardsDoNotOverlap(page, "Tracing an older saved flow with overlapping cards");
    await nodeDetailsToggle(page, result).click();
    assert.ok(await revenueMapping.isVisible());
    const savedPosition = await page.evaluate(() => {
        const key = `querycanvas.view.v2.${document.getElementById("reportShell").dataset.boardKey}.flow`;
        const customers = JSON.parse(localStorage.getItem(key)).nodes.find((node) => node.label === "sales.customers");
        return [customers.x, customers.y];
    });
    assert.deepEqual(savedPosition, overlappingSavedPositions, "Tracing preserves the saved arrangement");
});

test("Query Flow traces exact column rows and keeps expanded cards clear in either orientation", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill(`
        SELECT o.net_total AS revenue, o.order_id, o.customer_id, o.status, o.sales_region,
            o.sales_rep, o.placed_on, o.shipping_method, o.sales_tax, o.currency_code,
            o.sales_channel, o.external_id, c.name AS customer_name
        FROM sales.orders o
        JOIN sales.customers c ON c.customer_id = o.customer_id
        WHERE o.net_total > 0
        ORDER BY c.name
    `);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const nodeNamed = (label) => page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: label }),
    });
    const orders = nodeNamed(/^sales\.orders$/i);
    const join = nodeNamed(/^JOIN/i);
    const filter = nodeNamed(/^FILTER.*WHERE/i);
    const result = nodeNamed(/^QUERY RESULT$/i);
    const toggleTrace = page.locator("#toggleLineageButton");
    const column = page.locator("#lineageColumn");
    const expanded = (node) => node.locator(".diagram-node-extra");
    const cardHeight = (node) => node.evaluate((element) => element.offsetHeight);

    async function expand(node) {
        const toggle = nodeDetailsToggle(page, node);
        assert.equal(await toggle.getAttribute("aria-expanded"), "false");
        assert.ok(!await expanded(node).isVisible());
        const height = await cardHeight(node);
        await toggle.click();
        assert.equal(await toggle.getAttribute("aria-expanded"), "true");
        await expanded(node).waitFor({ state: "visible" });
        assert.equal(await toggle.getAttribute("aria-controls"), await expanded(node).getAttribute("id"));
        assert.ok(await cardHeight(node) > height, "The expanded card makes room for its details");
    }

    async function collapse(node) {
        const toggle = nodeDetailsToggle(page, node);
        const height = await cardHeight(node);
        await toggle.click();
        assert.equal(await toggle.getAttribute("aria-expanded"), "false");
        assert.ok(!await expanded(node).isVisible());
        assert.ok(await cardHeight(node) < height, "The collapsed card returns to a compact size");
    }

    await toggleTrace.click();
    await page.locator("#lineageTable").selectOption({ label: "sales.orders" });
    await column.selectOption("net_total");
    await assertFlowCardsDoNotOverlap(page, "Horizontal, tracing before expansion");

    await expand(orders);
    const used = await expanded(orders).locator(".flow-used-column").allTextContents();
    assert.ok(used.some((name) => /shipping_method/i.test(name)), "The expanded table lists columns beyond the preview");
    await expand(filter);
    assert.match(await expanded(filter).textContent(), /o\.net_total\s*>\s*0/i);
    await expand(result);
    assert.match(await expanded(result).textContent(), /external_id\s*←\s*sales\.orders\.external_id/i);
    const sourceRow = expanded(orders).locator(".flow-used-column.is-traced-column");
    const outputRow = expanded(result).locator(".flow-column-lineage.is-traced-column");
    assert.deepEqual(await sourceRow.allTextContents(), ["net_total"]);
    assert.deepEqual(await outputRow.allTextContents(), ["revenue ← sales.orders.net_total"]);
    await column.selectOption("order_id");
    assert.deepEqual(await sourceRow.allTextContents(), ["order_id"], "Changing the trace updates existing expanded rows");
    assert.deepEqual(await outputRow.allTextContents(), ["order_id ← sales.orders.order_id"]);
    await column.selectOption("net_total");
    await assertFlowCardsDoNotOverlap(page, "Horizontal, tracing with multiple cards expanded");

    await page.locator("#nextLineageButton").click();
    assert.ok(await filter.evaluate((node) => node.classList.contains("selected")));
    await join.scrollIntoViewIfNeeded();
    const point = (card) => card.evaluate((element) => {
        const shell = element.closest(".diagram-node-shell");
        return [shell.offsetLeft, shell.offsetTop];
    });
    const beforeDrag = await point(filter);
    const sourceBox = await filter.locator(".diagram-node-title").boundingBox();
    const targetBox = await join.locator(".diagram-node-title").boundingBox();
    const titleCenter = ({ x, y, width, height }) => ({ x: x + width / 2, y: y + height / 2 });
    await dragTo(page, titleCenter(sourceBox), titleCenter(targetBox));
    assert.match(await page.locator("#selectionHint").textContent(), /Drop on empty canvas/);
    assert.deepEqual(await point(filter), beforeDrag, "A drop onto another card restores the original position");
    await assertFlowCardsDoNotOverlap(page, "After a blocked drag during trace");

    await page.locator("#flowVerticalButton").click();
    assert.equal(await column.inputValue(), "net_total", "Changing orientation keeps the active trace");
    assert.ok(await filter.evaluate((node) => {
        const view = document.getElementById("graphScroller").getBoundingClientRect();
        const card = node.getBoundingClientRect();
        return node.classList.contains("selected") && card.top >= view.top - 1 && card.top < view.bottom;
    }), "The selected step remains in view after changing orientation");
    assert.deepEqual(await outputRow.allTextContents(), ["revenue ← sales.orders.net_total"]);
    await assertFlowCardsDoNotOverlap(page, "Vertical, tracing with multiple cards expanded");
    for (const node of [result, filter, orders]) await collapse(node);
    await assertFlowCardsDoNotOverlap(page, "Vertical, tracing after collapse");
    await page.locator("#clearLineageButton").click();
    assert.equal(await page.locator("#flowVerticalButton").getAttribute("aria-pressed"), "true");
    assert.ok((await point(join))[1] > (await point(orders))[1], "Clearing the trace keeps the selected vertical layout");
});

test("Collapsing all trace matches leaves the panned Flow layout in place", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill(`
        WITH eligible AS (
            SELECT customer_id, net_total FROM sales.orders WHERE net_total > 0
        ), totals AS (
            SELECT customer_id, SUM(net_total) AS total FROM eligible GROUP BY customer_id
        )
        SELECT customer_id, total FROM totals WHERE total > 10 ORDER BY total DESC
    `);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const scroller = page.locator("#graphScroller");
    const bulk = page.locator("#expandTraceMatchesButton");
    await page.locator("#toggleLineageButton").click();
    await page.locator("#lineageTable").selectOption({ label: "sales.orders" });
    await page.locator("#lineageColumn").selectOption("net_total");
    const viewportSnapshot = () => scroller.evaluate((element) => ({
        scrollLeft: element.scrollLeft,
        scrollTop: element.scrollTop,
        zoom: document.getElementById("zoomLevel").textContent,
        cards: Array.from(element.querySelectorAll(".diagram-node"), (node) => {
            const { left, top } = node.getBoundingClientRect();
            return [node.dataset.id, left, top];
        }),
    }));

    for (const [orientation, axis] of [["Horizontal", "scrollLeft"], ["Vertical", "scrollTop"]]) {
        await page.locator(`#flow${orientation}Button`).click();
        assert.equal(await bulk.textContent(), "Expand matches");
        await bulk.click();
        assert.equal(await bulk.textContent(), "Collapse matches");
        await scroller.evaluate((element) => element.scrollTo({
            left: element.scrollWidth - element.clientWidth,
            top: element.scrollHeight - element.clientHeight,
            behavior: "instant",
        }));
        const before = await viewportSnapshot();
        assert.ok(before[axis] > 100, `The ${orientation} view is panned away from the source`);
        await bulk.click();
        assert.equal(await bulk.textContent(), "Expand matches");
        assert.deepEqual(await viewportSnapshot(), before,
            `${orientation} bulk collapse preserves scrolling, zoom, and every card's position`);
        await assertFlowCardsDoNotOverlap(page, `${orientation} bulk collapse`);

        const blank = await scroller.evaluate((element) => {
            const { left, top, width, height } = element.getBoundingClientRect();
            for (const row of [0.55, 0.35, 0.7]) {
                for (const column of [0.55, 0.35, 0.7]) {
                    const x = left + width * column;
                    const y = top + height * row;
                    const hit = document.elementFromPoint(x, y);
                    if (hit && element.contains(hit) && !hit.closest(".diagram-node-shell, .graph-edge")) return { x, y };
                }
            }
            return null;
        });
        assert.ok(blank, `The ${orientation} view has empty canvas to grab`);
        await dragTo(page, blank, {
            x: blank.x + (axis === "scrollLeft" ? 50 : 0),
            y: blank.y + (axis === "scrollTop" ? 50 : 0),
        });
        assert.ok((await viewportSnapshot())[axis] < before[axis] - 25,
            `The ${orientation} view pans after bulk collapse`);
    }
});

test("Expanding and collapsing a scrolled Query Flow card preserves its viewport anchor and zoom", async (t) => {
    const page = await pageFor(t, "/dashboard");
    await page.locator("#sql").fill(`
        WITH eligible AS (
            SELECT customer_id, net_total FROM sales.orders WHERE status = 'open'
        ), totals AS (
            SELECT customer_id, SUM(net_total) AS total FROM eligible GROUP BY customer_id
        )
        SELECT t.customer_id, t.total FROM totals t WHERE t.total > 10 ORDER BY t.total DESC
    `);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);

    const scroller = page.locator("#graphScroller");
    const card = page.locator(".diagram-node").filter({
        has: page.locator(".diagram-node-title", { hasText: /^GROUP BY\b/i }),
    });
    const disclosure = nodeDetailsToggle(page, card);
    const disclosurePoint = async () => {
        const { x, y, width, height } = await disclosure.boundingBox();
        return { x: x + width / 2, y: y + height / 2 };
    };
    const zoom = () => page.locator("#zoomLevel").innerText();

    for (const [orientation, axis] of [["Horizontal", "scrollLeft"], ["Vertical", "scrollTop"]]) {
        await page.locator(`#flow${orientation}Button`).click();
        // Keep the graph large enough to scroll, at a zoom the previous disclosure logic would override.
        while (parseInt(await zoom(), 10) < 55) await page.locator("#zoomInButton").click();
        while (parseInt(await zoom(), 10) > 74) await page.locator("#zoomOutButton").click();
        const originalZoom = await zoom();
        assert.ok(parseInt(originalZoom, 10) < 80, "The test starts below the automatic focus zoom");
        const point = await disclosurePoint();
        await scroller.evaluate((element, target) => {
            const { left, top, width, height } = element.getBoundingClientRect();
            element.scrollTo({
                left: element.scrollLeft + target.x - left - width * 0.24,
                top: element.scrollTop + target.y - top - height * 0.24,
                behavior: "instant",
            });
        }, point);
        assert.ok(await scroller.evaluate((element, property) => element[property], axis) > 20,
            `${orientation} flow starts scrolled away from its origin`);
        const anchor = await disclosurePoint();
        const originalButton = await disclosure.elementHandle();

        for (const open of [true, false]) {
            // Clicking at the original pointer position catches a moved button without auto-scrolling it back into view.
            await page.mouse.click(anchor.x, anchor.y);
            assert.equal(await disclosure.getAttribute("aria-expanded"), String(open));
            assert.ok(await disclosure.evaluate((button, original) => button === original, originalButton),
                "The disclosure control stays mounted and can be clicked again immediately");
            assert.equal(await zoom(), originalZoom, `${orientation} disclosure keeps the user's zoom`);
            const current = await disclosurePoint();
            assert.ok(Math.hypot(current.x - anchor.x, current.y - anchor.y) <= 3,
                `${orientation} ${open ? "expansion" : "collapse"} moved the disclosure from ${JSON.stringify(anchor)} to ${JSON.stringify(current)}`);
            await assertFlowCardsDoNotOverlap(page, `${orientation} disclosure at preserved viewport anchor`);
        }
        await originalButton.dispose();

        const blank = await scroller.evaluate((element) => {
            const { left, top, width, height } = element.getBoundingClientRect();
            for (const fraction of [0.65, 0.48, 0.31]) {
                const x = left + width * fraction;
                const y = top + height * 0.66;
                const hit = document.elementFromPoint(x, y);
                if (element.contains(hit) && !hit.closest(".diagram-node-shell, .graph-edge")) return { x, y };
            }
            return null;
        });
        assert.ok(blank, "There is empty canvas to grab");
        const start = await scroller.evaluate((element, property) => element[property], axis);
        await dragTo(page, blank, { x: blank.x - (orientation === "Horizontal" ? 65 : 0),
            y: blank.y - (orientation === "Vertical" ? 65 : 0) });
        const end = await scroller.evaluate((element, property) => element[property], axis);
        assert.ok(end > start + 30, `${orientation} canvas still pans after changing disclosure state`);
    }
});

async function dragTo(page, start, end) {
    await page.mouse.move(start.x, start.y);
    await page.mouse.down();
    await page.mouse.move(end.x, end.y, { steps: 16 });
    await page.mouse.up();
}

test("Steps frame body opens settings and saved changes survive reload", async (t) => {
    const page = await pageFor(t, "/diagram");
    await page.locator('[data-palette-layout="steps"]').click();
    const frame = page.locator(".is-steps-layout");
    assert.equal(await frame.locator(".step-lane").count(), 3);
    await frame.dblclick();
    await page.locator("#newNodeStepSettings").waitFor();
    assert.ok((await page.locator("#addNodeStepButton").boundingBox()).y < 900);
    await page.locator("#addNodeStepButton").click();
    await page.locator("#newNodeStepList input").last().fill("Reconcile");
    await page.locator("#confirmNodeButton").click();
    assert.equal(await frame.locator(".step-lane").count(), 4);

    await frame.dblclick();
    await page.getByRole("button", { name: "Remove column 2" }).click();
    await page.locator("#confirmNodeButton").click();
    await page.reload();
    assert.deepEqual(await frame.locator(".step-lane-label").allTextContents(), ["Step 1", "Step 3", "Reconcile"]);
});

test("Nested layouts reparent, copy, recover from undo, and keep members when a step is removed", async (t) => {
    const page = await pageFor(t, "/diagram");
    const steps = ["prepare", "run", "check"].map((id) => ({ id, label: id }));
    await importBoard(page, [
        { id: "scale", label: "Scale", shape: "frame", type: "SHAPE", x: 100, y: 100,
            isGroup: true, layoutMode: "steps", layoutSteps: steps, layoutMinWidth: 630, layoutMinHeight: 240 },
        { id: "nested", label: "Nested grid", shape: "frame", type: "SHAPE", x: 120, y: 220,
            isGroup: true, layoutMode: "grid", layoutMinWidth: 180, layoutMinHeight: 160,
            parentGroupId: "scale", parentStepId: "prepare" },
        processNode("inside", 130, 270, { parentGroupId: "nested", width: 130, height: 62 }),
        processNode("loose", 130, 570, { width: 130, height: 62 })
    ]);
    await page.locator("#zoomFitButton").click();
    const source = await nodeFor(page, "loose").boundingBox();
    const lane = await nodeFor(page, "scale").locator(".step-lane").nth(1).boundingBox();
    await dragTo(page, { x: source.x + source.width / 2, y: source.y + source.height / 2 },
        { x: lane.x + lane.width / 2, y: lane.y + lane.height / 2 });
    assert.equal((await readManualBoard(page)).nodes.find((node) => node.id === "loose").parentStepId, "run");

    await nodeFor(page, "scale").locator(".diagram-node-title").dblclick();
    await page.getByRole("button", { name: "Remove column 2" }).click();
    await page.locator("#confirmNodeButton").click();
    const moved = (await readManualBoard(page)).nodes.find((node) => node.id === "loose");
    assert.equal(moved.parentGroupId, "scale");
    assert.equal(moved.parentStepId, "check");
    await page.keyboard.press("Control+c");
    await page.keyboard.press("Control+v");
    assert.equal((await readManualBoard(page)).nodes.length, 8);
    const copied = (await readManualBoard(page)).nodes.filter((node) => !["scale", "nested", "inside", "loose"].includes(node.id));
    const copiedGrid = copied.find((node) => node.label === "Nested grid");
    assert.equal(copied.find((node) => node.label === "inside").parentGroupId, copiedGrid.id);
    await page.keyboard.press("Control+z");
    assert.equal((await readManualBoard(page)).nodes.length, 4);
    await page.keyboard.press("Control+Shift+z");
    assert.equal((await readManualBoard(page)).nodes.length, 8);
});

test("Grid dividers, node styles, connectors, keyboard removal and downloads", async (t) => {
    const page = await pageFor(t, "/diagram");
    await importBoard(page, [
        { id: "grid", label: "Grid", shape: "frame", type: "SHAPE", x: 65, y: 50,
            isGroup: true, layoutMode: "grid", layoutMinWidth: 490, layoutMinHeight: 360 },
        ...Array.from({ length: 4 }, (_, index) => processNode("item" + index, 80, 100, {
            parentGroupId: "grid", width: 150 + 5 * index, height: 65
        }))
    ], [{ id: "link", from: "item0", to: "item1", label: "Next", type: "FLOW" }]);
    await page.locator("#zoomFitButton").click();
    await nodeFor(page, "grid").locator(".diagram-node-title").dblclick();
    await page.locator("#newNodeLayoutDividers").selectOption("both");
    await page.locator("#newNodeDividerStyle").selectOption("dashed");
    await page.locator("#newNodeDividerWidth").fill("3");
    await page.locator("#confirmNodeButton").click();
    const grid = (await readManualBoard(page)).nodes.find((node) => node.id === "grid");
    assert.equal(grid.layoutDividerLines.columns.length, 1);
    assert.equal(grid.layoutDividerLines.rows.length, 1);
    assert.ok(await nodeFor(page, "grid").locator(".layout-divider-layer path").count());

    await nodeFor(page, "item0").dblclick();
    await page.locator("#newNodeBorderStyle").selectOption("dotted");
    await page.locator("#newNodeFontWeight").selectOption("700");
    await page.locator("#confirmNodeButton").click();
    assert.equal(await nodeFor(page, "item0").evaluate((element) => getComputedStyle(element).borderTopStyle), "dotted");
    await nodeFor(page, "item1").click({ modifiers: ["Control"] });
    assert.equal(await page.locator(".diagram-node.selected").count(), 2);
    await page.locator("#connectButton").click();
    await page.locator("#newEdgeLabel").fill("Alternate route");
    await page.locator("#newEdgeLineRoute").selectOption("orthogonal");
    await page.locator("#confirmEdgeButton").click();
    assert.ok((await readManualBoard(page)).edges.some((edge) => edge.label === "Alternate route" && edge.lineRoute === "orthogonal"));

    for (const [format, magic] of [["png", "89504e470d0a1a0a"], ["jpg", "ffd8ff"], ["pdf", "25504446"]]) {
        await page.locator("#graphExportFormat").selectOption(format);
        const download = page.waitForEvent("download");
        await page.locator("#downloadGraphButton").click();
        const file = await download;
        assert.ok(file.suggestedFilename().endsWith("." + format));
        assert.ok((await fs.readFile(await file.path())).subarray(0, magic.length / 2).equals(Buffer.from(magic, "hex")));
    }
    await nodeFor(page, "item3").click();
    await page.keyboard.press("Backspace");
    assert.equal((await readManualBoard(page)).nodes.length, 4);
    await nodeFor(page, "grid").locator(".diagram-node-title").click();
    await page.keyboard.press("Delete");
    assert.equal((await readManualBoard(page)).nodes.length, 3);
    assert.ok((await readManualBoard(page)).nodes.every((node) => !node.parentGroupId));
});

test("Palette, inspector, themes, and zoom controls work at desktop and mobile sizes", async (t) => {
    for (const size of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
        const page = await pageFor(t, "/diagram", size);
        const toggle = page.locator("#paletteToggle");
        await toggle.click();
        assert.equal(await toggle.getAttribute("aria-expanded"), "false");
        await page.locator("#paletteReopenButton").click();
        assert.equal(await toggle.getAttribute("aria-expanded"), "true");
        const inspector = page.locator("#inspectorToggle");
        const wasExpanded = await inspector.getAttribute("aria-expanded");
        await inspector.click();
        assert.notEqual(await inspector.getAttribute("aria-expanded"), wasExpanded);
        if (size.width < 761) {
            await page.locator("#railCollapseButton").click();
            assert.equal(await inspector.getAttribute("aria-expanded"), "false");
        }
        await page.locator("#zoomFitButton").click();
        assert.match(await page.locator("#zoomLevel").innerText(), /^\d+%$/);
        await page.locator("#themeToggle").click();
        await page.locator('[data-theme-choice="dark"]').click();
        assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
        await page.reload();
        assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    }
});

test("Saved SQL, flow and ER views, publish edits, and reanalyze through Django CSRF", async (t) => {
    const page = await pageFor(t, "/dashboard");
    const sql = "SELECT e.employee_id, d.department_name FROM employees e JOIN departments d ON e.department_id = d.department_id";
    await page.locator("#sql").fill(sql);
    await page.locator("#openQueryLibrary").click();
    await page.locator("#savedQueryName").fill("Employees by department");
    await page.locator("#saveQuery").click();
    await page.locator("#sql").fill("SELECT 1 FROM DUAL");
    await page.locator("#loadQuery").click();
    assert.equal(await page.locator("#sql").inputValue(), sql);
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
    assert.ok(await page.locator(".diagram-node").count() >= 3);
    await page.locator('[data-view="er"]').click();
    assert.ok(await page.locator(".shape-relationship").count());
    await page.locator('[data-view="er-edit"]').click();
    await page.locator('[data-palette-shape="attribute"]').click();
    await page.keyboard.press("Control+s");
    await page.locator('[data-view="er"]').click();
    assert.ok(await page.getByText("Attribute", { exact: true }).count());
    const history = page.locator("#graphHistoryDialog");
    const openHistory = () => page.getByRole("button", { name: "Graph history", exact: true }).click();
    const closeHistory = () => history.getByRole("button", { name: "Close graph history" }).click();
    await openHistory();
    await history.getByRole("heading", { name: "ER diagram history" }).waitFor();
    await history.locator('.graph-comparison-item[data-change="added"]').filter({ hasText: "Attribute" }).click();
    await history.locator(".graph-comparison-fields").getByRole("heading", { name: "Added node · Attribute" }).waitFor();
    assert.equal(await history.getByRole("img").count(), 2);
    await closeHistory();
    await page.locator('[data-view="flow-edit"]').click();
    await openHistory();
    await history.getByText("Save changes in Edit flow to compare saved versions.").waitFor();
    await closeHistory();
    await page.locator('[data-palette-shape="process"]').click();
    await page.locator("#saveDiagramButton").click();
    await page.locator('[data-view="flow"]').click();
    assert.ok(await page.locator(".shape-process").count());
    await openHistory();
    await history.getByRole("heading", { name: "Query flow history" }).waitFor();
    await history.getByRole("button", { name: "Added 1" }).click();
    await history.locator('.graph-comparison-item[data-change="added"]').filter({ hasText: "Process" }).waitFor();
    await history.getByRole("combobox", { name: "Before version", exact: true }).selectOption("2");
    await history.getByText("No graph changes between these versions.").waitFor();
    await closeHistory();
    await page.locator('[data-view="flow-edit"]').click();
    const scroller = page.locator("#graphScroller");
    await scroller.evaluate((element) => element.scrollTo(0, 0));
    const bounds = await scroller.boundingBox();
    const x = bounds.x + bounds.width * 0.47;
    const y = bounds.y + bounds.height * 0.74;
    await dragTo(page, { x, y }, { x: x + 110, y: y + 60 });
    await page.locator("#saveDiagramButton").click();
    const origin = await page.locator("#reportShell").evaluate((element) =>
        JSON.parse(localStorage.getItem(`querycanvas.view.v2.${element.dataset.boardKey}.flow`)).canvasOrigin);
    assert.ok(origin.x > 0 && origin.y > 0);
    await openHistory();
    await history.locator("#graphHistoryBefore").waitFor();
    assert.equal(await history.locator("#graphHistoryBefore option").count(), 2);
    await closeHistory();
    await page.locator('[data-view="flow"]').click();
    await page.locator(".sql-source summary").click();
    await page.locator("#editableSqlQuery").fill("SELECT customer_id FROM customers");
    const response = page.waitForResponse((value) => value.url().endsWith("/analyze-sql") && value.request().method() === "POST");
    await page.locator("#editableSqlQuery").press("Control+Enter");
    assert.equal((await response).status(), 200);
    await page.locator(".diagram-node-title").filter({ hasText: /^customers$/i }).waitFor();
});

test("Published diagrams stay with the selected SQL dialect", async (t) => {
    const page = await pageFor(t, "/dashboard");
    const sql = "SELECT customer_id FROM customers";
    async function analyze(dialect) {
        await page.goto(app + "/dashboard");
        await page.locator("#dialect").selectOption(dialect);
        await page.locator("#sql").fill(sql);
        await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
        await page.locator(".diagram-node").first().waitFor();
    }

    await analyze("oracle");
    await page.locator('[data-view="flow-edit"]').click();
    await page.locator('[data-palette-shape="process"]').click();
    await page.locator("#saveDiagramButton").click();
    await page.locator('[data-view="flow"]').click();
    await page.locator(".shape-process").waitFor();

    await analyze("postgres");
    assert.equal(await page.locator(".shape-process").count(), 0, "PostgreSQL opens its own query flow");

    await analyze("oracle");
    await page.locator(".shape-process").waitFor();
});

test("SQL line numbers follow edits, file loads, and scrolling in both editors", async (t) => {
    const page = await pageFor(t, "/dashboard");
    const workbench = page.locator("#sql");
    const numbers = page.locator(".sql-line-numbers");
    const short = "SELECT\n\n    employee_id\nFROM employees;";
    await workbench.fill("");
    await page.waitForFunction(() => document.querySelector(".sql-line-numbers")?.textContent === "1");
    await page.locator("#localSqlFile").setInputFiles({
        name: "numbered.sql", mimeType: "text/plain", buffer: Buffer.from(short.replaceAll("\n", "\r\n"))
    });
    await page.waitForFunction(() => document.querySelector(".sql-line-numbers")?.textContent === "1\n2\n3\n4");
    assert.equal(await workbench.inputValue(), short);
    assert.equal(await numbers.locator("..").getAttribute("aria-hidden"), "true");

    const thirdLine = await workbench.evaluate((editor) => {
        const style = getComputedStyle(editor);
        return parseFloat(style.paddingTop) + parseFloat(style.lineHeight) * 2.5;
    });
    await workbench.click({ position: { x: 45, y: thirdLine } });
    await page.locator('.sql-active-line[data-line="3"]').waitFor();
    await workbench.press("ArrowDown");
    await page.locator('.sql-active-line[data-line="4"]').waitFor();
    await workbench.blur();
    await page.locator(".sql-active-line").waitFor({ state: "hidden" });

    const sql = ["SELECT employee_id", "FROM employees", ...Array.from({ length: 998 }, (_, index) => `-- line ${index + 3}`), ""].join("\n");
    await workbench.fill(sql);
    await workbench.evaluate((editor) => {
        editor.scrollTop = parseFloat(getComputedStyle(editor).lineHeight) * 900;
    });
    await page.waitForFunction(() => {
        const numbers = document.querySelector(".sql-line-numbers").textContent.split("\n").map(Number);
        return numbers.includes(901) && numbers.length < 30;
    });
    await Promise.all([page.waitForURL("**/analyze-sql"), page.locator(".query-card button[type=submit]").click()]);
    await page.locator(".sql-source summary").click();
    const report = page.locator("#editableSqlQuery");
    await page.waitForFunction(() => document.querySelector(".sql-line-numbers").textContent.startsWith("1\n2\n"));
    const before = await report.boundingBox();
    await page.locator("#sqlEditorGrip").press("End");
    assert.ok((await report.boundingBox()).height > before.height);
    await report.fill(short);
    await page.waitForFunction(() => document.querySelector(".sql-line-numbers").textContent === "1\n2\n3\n4");
    assert.equal(await report.inputValue(), short);
});

test("Large Oracle report opens flow and ER views and keeps canvas controls responsive", async (t) => {
    const page = await pageFor(t, "/dashboard");
    const sql = Array.from({ length: 1000 }, (_, index) => "SELECT id FROM source_" + index).join(" UNION ALL ");
    await page.locator("#sql").fill(sql);
    const response = page.waitForResponse((value) => value.url().endsWith("/analyze-sql") && value.request().method() === "POST");
    await page.locator(".query-card button[type=submit]").click();
    assert.equal((await response).status(), 200);
    await page.locator('[data-view="flow"]').waitFor();
    const graph = await page.locator("#analysisData").evaluate((element) => JSON.parse(element.textContent).analysis);
    assert.equal(graph.nodes.length, 2002);
    assert.equal(graph.edges.length, 2001);
    await page.locator("#zoomInButton").click();
    assert.match(await page.locator("#zoomLevel").innerText(), /^\d+%$/);
    assert.ok(await page.locator("#graphCanvas").evaluate((canvas) => canvas.classList.contains("is-windowed")));
    const visibleCardId = await page.locator(".node-details-toggle").evaluateAll((buttons) => {
        const visible = buttons.find((button) => {
            const { left, top, width, height } = button.getBoundingClientRect();
            return document.elementFromPoint(left + width / 2, top + height / 2) === button;
        });
        return visible?.closest(".diagram-node-shell").querySelector(".diagram-node").dataset.id;
    });
    assert.ok(visibleCardId, "A disclosure button is in the visible window of the large graph");
    const disclosure = nodeDetailsToggle(page, nodeFor(page, visibleCardId));
    const { x, y, width, height } = await disclosure.boundingBox();
    const anchor = { x: x + width / 2, y: y + height / 2 };
    for (const open of [true, false]) {
        await page.mouse.click(anchor.x, anchor.y);
        assert.equal(await disclosure.getAttribute("aria-expanded"), String(open));
        const current = await disclosure.boundingBox();
        assert.ok(Math.hypot(current.x - x, current.y - y) <= 3, "Windowed drawing preserves the disclosure anchor");
    }
    await page.locator('[data-view="er"]').click();
    assert.equal(await page.locator('[data-view="er"]').getAttribute("aria-selected"), "true");
    await page.locator("#zoomFitButton").click();
    assert.match(await page.locator("#zoomLevel").innerText(), /^\d+%$/);
    assert.equal(await page.locator("#graphRuntimeError").isVisible(), false);
});

test("A 500-level Oracle CASE opens a graph with intact column lineage", async (t) => {
    const page = await pageFor(t, "/dashboard");
    const depth = 500;
    const sql = "SELECT " + "CASE WHEN flag = :status THEN ".repeat(depth) +
        "amount" + " ELSE fallback END".repeat(depth) + " AS payout FROM payroll";
    await page.locator("#sql").fill(sql);
    const response = page.waitForResponse((value) => value.url().endsWith("/analyze-sql") && value.request().method() === "POST");
    await page.locator(".query-card button[type=submit]").click();
    assert.equal((await response).status(), 200);
    await page.locator(".diagram-node-title").filter({ hasText: /^payroll$/ }).waitFor();
    const graph = await page.locator("#analysisData").evaluate((element) => JSON.parse(element.textContent).analysis);
    assert.deepEqual(graph.bind_variables, [":status"]);
    const columns = graph.column_lineage.find((item) => item.output === "payout").base_sources.map((source) => source.label);
    assert.deepEqual(new Set(columns), new Set(["payroll.flag", "payroll.amount", "payroll.fallback"]));
    assert.equal(await page.locator("#graphRuntimeError").isVisible(), false);
});

test("Panning grows the canvas around its edges and Fit returns to the drawing", async (t) => {
    const page = await pageFor(t, "/diagram");
    await importBoard(page, [processNode("anchor", 60, 65, { width: 140, height: 80 })]);
    const scroller = page.locator("#graphScroller");
    const bounds = await scroller.boundingBox();
    const measure = () => scroller.evaluate((element) => ({
        left: element.scrollLeft, top: element.scrollTop, width: element.scrollWidth, height: element.scrollHeight
    }));
    const original = await measure();
    const x = bounds.x + bounds.width * 0.5;
    const y = bounds.y + bounds.height * 0.55;
    await dragTo(page, { x, y }, { x: x + 160, y: y + 80 });
    const expanded = await measure();
    assert.ok(expanded.width > original.width && expanded.height > original.height);
    assert.ok(expanded.left > 0 && expanded.top > 0);
    await scroller.evaluate((element) => element.scrollTo(element.scrollWidth, element.scrollHeight));
    const far = await measure();
    await dragTo(page, { x, y }, { x: x - 160, y: y - 80 });
    const extended = await measure();
    assert.ok(extended.left > far.left && extended.top > far.top);
    await page.locator("#zoomFitButton").click();
    await page.waitForFunction(() => {
        const viewport = document.querySelector("#graphScroller").getBoundingClientRect();
        const node = document.querySelector('.diagram-node[data-id="anchor"]')?.getBoundingClientRect();
        return node && node.left >= viewport.left && node.right <= viewport.right &&
            node.top >= viewport.top && node.bottom <= viewport.bottom;
    });
});

test("Grouping and ungrouping preserve the current window on a large sparse board", async (t) => {
    const page = await pageFor(t, "/diagram");
    const fixtures = [
        ...Array.from({ length: 351 }, (_, i) => processNode("filler-" + i, 60 + i * 240, 60, {
            width: 140, height: 80
        })),
        processNode("far-left", 6500, 250, { width: 140, height: 80 }),
        processNode("far-right", 6750, 250, { width: 140, height: 80 })
    ];
    await importBoard(page, fixtures);
    const scroller = page.locator("#graphScroller");
    const readWindow = () => scroller.evaluate(element => ({ left: element.scrollLeft, top: element.scrollTop }));
    await scroller.evaluate(element => {
        const scale = document.querySelector("#graphCanvas").getBoundingClientRect().width /
            document.querySelector("#graphCanvas").offsetWidth;
        element.scrollLeft = 6350 * scale;
    });
    await nodeFor(page, "far-left").click();
    await nodeFor(page, "far-right").click({ modifiers: ["Control"] });
    const before = await readWindow();
    assert.ok(before.left > 2000);

    await page.locator("#groupSelectedButton").click();
    assert.deepEqual(await readWindow(), before, "grouping stays at the selected objects");
    const group = (await readManualBoard(page)).nodes.find(node => node.isGroup);
    await nodeFor(page, group.id).waitFor();
    await page.locator("#ungroupSelectedButton").click();
    assert.deepEqual(await readWindow(), before, "ungrouping stays at the selected objects");
    assert.ok(!(await readManualBoard(page)).nodes.some(node => node.isGroup));
});

test("Undo, redo, and copying stay anchored when panning beyond the old canvas origin", async (t) => {
    const page = await pageFor(t, "/diagram");
    await importBoard(page, [processNode("item", 60, 65, { width: 140, height: 80 })]);
    const item = nodeFor(page, "item");
    await item.dblclick();
    await page.locator("#newNodeLabel").fill("Updated item");
    await page.locator("#confirmNodeButton").click();
    await page.keyboard.press("Control+c");

    const scroller = await page.locator("#graphScroller").boundingBox();
    const start = { x: scroller.x + 300, y: scroller.y + 280 };
    await dragTo(page, start, { x: start.x + 200, y: start.y + 100 });
    const rebased = await item.evaluate(element => ({
        x: parseFloat(element.style.left),
        y: parseFloat(element.style.top)
    }));
    assert.ok(rebased.x > 60 && rebased.y > 65);

    await page.keyboard.press("Control+z");
    let saved = (await readManualBoard(page)).nodes[0];
    assert.equal(saved.label, "item");
    assert.deepEqual({ x: saved.x, y: saved.y }, rebased);
    await page.keyboard.press("Control+Shift+z");
    saved = (await readManualBoard(page)).nodes[0];
    assert.equal(saved.label, "Updated item");
    assert.deepEqual({ x: saved.x, y: saved.y }, rebased);

    await page.keyboard.press("Control+v");
    const copied = (await readManualBoard(page)).nodes.find(node => node.id !== "item");
    assert.ok(copied.x > rebased.x, "paste stays next to the copied object");
    assert.equal(copied.y, rebased.y);
});

test("A viewport-rendered board exports distant shapes and restores viewport rendering", async (t) => {
    const page = await pageFor(t, "/diagram");
    const left = 60, top = 65, width = 140, height = 80;
    const distant = processNode("distant", 5150, 1050, { width, height, fillColor: "#fc27ef" });
    const fixtures = [
        ...Array.from({ length: 351 }, (_, i) => processNode("tile-" + i, left + i % 24 * 160, top + Math.floor(i / 24) * 96, {
            width, height
        })),
        distant
    ];
    await importBoard(page, fixtures);
    const board = page.locator("#graphCanvas");
    assert.ok((await board.locator(".diagram-node").count()) < fixtures.length);
    assert.equal(await nodeFor(page, distant.id).count(), 0);

    await page.locator("#graphExportFormat").selectOption("png");
    const download = page.waitForEvent("download");
    await page.locator("#downloadGraphButton").click();
    const file = await download;
    const png = await fs.readFile(await file.path());
    assert.equal(png.readUInt32BE(16), distant.x + distant.width - left + 128);
    const pixel = await page.evaluate(async ({ png, x, y }) => {
        const image = new Image();
        image.src = "data:image/png;base64," + png;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 1;
        const context = canvas.getContext("2d");
        context.drawImage(image, x, y, 1, 1, 0, 0, 1, 1);
        return [...context.getImageData(0, 0, 1, 1).data];
    }, { png: png.toString("base64"), x: distant.x - left + 90, y: distant.y - top + 84 });
    assert.deepEqual(pixel, [252, 39, 239, 255], "unmounted object appears in the downloaded image");
    assert.equal(await nodeFor(page, distant.id).count(), 0, "the editor detaches distant objects again");
});
