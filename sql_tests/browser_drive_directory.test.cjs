// Run against an isolated local QueryCanvas server. This creates test accounts.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";

async function openDrive(t, route = "/drive/") {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    t.after(() => assert.deepEqual(errors, []));
    const username = "drive-ui-" + randomUUID().slice(0, 12);
    const password = "Local-Drive-Test!" + randomUUID();
    await page.goto(app + "/register");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/login");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/dashboard");
    await page.goto(app + route);
    await page.locator("#driveNewFolder:enabled").waitFor();
    return page;
}

async function createEntry(page, data) {
    return page.evaluate(async (entry) => {
        const response = await fetch("/drive/api/entries/", {
            method: "POST",
            headers: {
                "X-CSRFToken": document.querySelector("#driveCSRF input").value,
                "Content-Type": "application/json"
            },
            body: JSON.stringify(entry)
        });
        if (!response.ok) throw new Error(await response.text());
        return response.json();
    }, data);
}

test("Drive switches among Details, Grid and List while keeping selected items", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    await createEntry(page, { name: "Reports", kind: "folder" });
    await createEntry(page, { name: "Orders.sql", kind: "sql", content: "SELECT 12" });
    await createEntry(page, { name: "Revenue.sql", kind: "sql", content: "SELECT 25" });
    await page.reload();

    const details = page.getByRole("button", { name: "Details view", exact: true });
    const grid = page.getByRole("button", { name: "Grid view", exact: true });
    const list = page.getByRole("button", { name: "List view", exact: true });
    const table = page.locator("#driveTableWrap");
    const cards = page.locator("#driveCards");
    const orders = page.getByRole("button", { name: "Orders.sql", exact: true });
    const revenue = page.getByRole("button", { name: "Revenue.sql", exact: true });
    const ordersCheck = page.getByRole("checkbox", { name: "Select Orders.sql", exact: true });
    const revenueCheck = page.getByRole("checkbox", { name: "Select Revenue.sql", exact: true });
    await orders.waitFor();
    assert.equal(await details.getAttribute("aria-pressed"), "true");
    for (const column of ["Owner", "Modified", "Size"]) {
        await table.getByRole("columnheader", { name: column, exact: true }).waitFor();
    }
    await orders.click({ modifiers: ["Control"] });
    assert.equal(await ordersCheck.isChecked(), true);

    await grid.click();
    assert.equal(await grid.getAttribute("aria-pressed"), "true");
    assert.equal(await details.getAttribute("aria-pressed"), "false");
    await table.waitFor({ state: "hidden" });
    await cards.waitFor();
    assert.equal(await cards.getByRole("listitem").count(), 3);
    assert.equal(await ordersCheck.isChecked(), true);
    const gridItems = cards.locator(":scope > li");
    const firstTile = await gridItems.nth(0).boundingBox();
    const secondTile = await gridItems.nth(1).boundingBox();
    assert.ok(secondTile.x > firstTile.x);
    assert.equal(secondTile.y, firstTile.y);
    await revenue.click({ modifiers: ["Shift"] });

    await list.click();
    assert.equal(await list.getAttribute("aria-pressed"), "true");
    assert.equal(await ordersCheck.isChecked(), true);
    assert.equal(await revenueCheck.isChecked(), true);
    assert.equal(await page.locator("#driveSelectionCount").textContent(), "2 selected");
    const firstRow = await gridItems.nth(0).boundingBox();
    const secondRow = await gridItems.nth(1).boundingBox();
    assert.ok(secondRow.y > firstRow.y);
    assert.ok(firstRow.height < firstTile.height);
    assert.equal(await table.isVisible(), false);

    await page.reload();
    await orders.waitFor();
    assert.equal(await list.getAttribute("aria-pressed"), "true");
    await orders.click();
    await page.locator("#driveActionDialog pre").getByText("SELECT 12").waitFor();
    await page.keyboard.press("Escape");
    const reports = page.getByRole("link", { name: "Reports", exact: true });
    const sourceRow = cards.getByRole("listitem").filter({ has: revenue });
    const destinationRow = cards.getByRole("listitem").filter({ has: reports });
    await sourceRow.locator(".drive-kind-icon").dragTo(destinationRow.locator(".drive-kind-icon"));
    await page.locator("#driveStatus").getByText("1 item moved.").waitFor();
    await reports.click();
    await revenue.waitFor();
    assert.equal(await list.getAttribute("aria-pressed"), "true");
    await details.click();
    await page.locator("#driveRootLink").click();
    await table.getByRole("columnheader", { name: "Modified", exact: true }).waitFor();
    assert.equal(await details.getAttribute("aria-pressed"), "true");
});

test("Drive storage shows quota warning colors and announces when it is full", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    let quota = { used: 79, limit: 100 };
    await page.route("**/drive/api/entries/", async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        const response = await route.fetch();
        const listing = await response.json();
        await route.fulfill({ response, json: { ...listing, quota } });
    });
    const storage = page.locator("#driveQuota");
    const warning = page.locator("#driveQuotaWarning");
    const ring = page.locator("#driveQuotaRing");
    const progress = page.locator("#driveQuotaBar");
    const color = () => ring.evaluate((element) => getComputedStyle(element).getPropertyValue("--quota-meter").trim());

    async function expectUsage(usage, text, percentage) {
        await page.reload();
        await storage.and(page.locator(`[data-usage="${usage}"]`)).waitFor();
        await page.locator("#driveQuotaPercent").getByText(percentage, { exact: true }).waitFor();
        if (text) await warning.getByText(text, { exact: true }).waitFor();
        else await warning.waitFor({ state: "hidden" });
    }

    await expectUsage("normal", "", "79%");
    const normal = await color();
    quota = { used: 80, limit: 100 };
    await expectUsage("warning", "Storage is filling up", "80%");
    const yellow = await color();
    assert.notEqual(yellow, normal);
    quota = { used: 95, limit: 100 };
    await expectUsage("critical", "Storage nearly full", "95%");
    const red = await color();
    assert.notEqual(red, yellow);
    assert.notEqual(red, normal);
    quota = { used: 100, limit: 100 };
    await expectUsage("critical", "Storage limit reached", "100%");
    assert.equal(await progress.getAttribute("aria-valuetext"), "100 B of 100 B used");
    quota = { used: 0, limit: 0 };
    await expectUsage("critical", "No storage allocated", "—");
    assert.equal(await progress.getAttribute("hidden"), "");
});

test("one root supports keyboard selection, bulk copy and subtree moves", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t, "/drive/?section=query");
    const archive = await createEntry(page, { name: "Archive", kind: "folder" });
    const incoming = await createEntry(page, { name: "Incoming", kind: "folder" });
    const nested = await createEntry(page, { name: "Nested", kind: "folder", parent: incoming.id });
    await createEntry(page, { name: "Report.sql", kind: "sql", content: "SELECT 1", parent: nested.id });
    const expectedSelected = ["Folder-a.sql", "Folder-b.sql", "Folder-c.sql"];
    for (const name of expectedSelected) {
        await createEntry(page, { name, kind: "sql", section: "designer", content: "SELECT 2" });
    }
    await page.reload();
    const driveNav = page.getByRole("navigation", { name: "Drive", exact: true });
    assert.equal(await driveNav.getByRole("link").count(), 1);
    await driveNav.getByRole("link", { name: "All files", exact: true }).waitFor();
    await page.getByRole("button", { name: expectedSelected[0], exact: true }).click({ modifiers: ["Control"] });
    await page.getByRole("button", { name: expectedSelected[2], exact: true }).click({ modifiers: ["Shift"] });
    assert.equal(await page.locator("#driveSelectionCount").textContent(), "3 selected");
    await page.getByRole("button", { name: expectedSelected[1], exact: true }).click({ modifiers: ["Control"] });
    assert.equal(await page.locator("#driveSelectionCount").textContent(), "2 selected");
    const checkboxes = expectedSelected.map((name) => page.getByRole("checkbox", { name: `Select ${name}`, exact: true }));
    await checkboxes[0].focus();
    await page.keyboard.press("Shift+ArrowDown");
    assert.deepEqual(await Promise.all(checkboxes.map((box) => box.isChecked())), [true, true, false]);
    await page.keyboard.press("Shift+ArrowDown");
    assert.deepEqual(await Promise.all(checkboxes.map((box) => box.isChecked())), [true, true, true]);
    await page.keyboard.press("Shift+ArrowUp");
    assert.deepEqual(await Promise.all(checkboxes.map((box) => box.isChecked())), [true, true, false]);
    await page.keyboard.press("Escape");
    await page.locator("#driveSelectionBar").waitFor({ state: "hidden" });

    await page.getByRole("button", { name: expectedSelected[0], exact: true }).click({ modifiers: ["Control"] });
    await page.getByRole("button", { name: expectedSelected[2], exact: true }).click({ modifiers: ["Shift"] });
    await page.locator("#driveSelectionCopy").click();
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Incoming", exact: true }).click();
    await dialog.getByRole("button", { name: "Copy here", exact: true }).click();
    await page.locator("#driveStatus").filter({ hasText: "3 items copied." }).waitFor();
    await page.getByRole("link", { name: "Incoming", exact: true }).click();
    for (const name of expectedSelected) {
        await page.getByRole("button", { name, exact: true }).waitFor();
    }
    await page.locator("#driveRootLink").click();

    await page.getByLabel("Actions for Incoming").click();
    await page.getByRole("button", { name: "Copy to folder", exact: true }).click();
    await dialog.getByRole("button", { name: "Copy here", exact: true }).click();
    const copy = page.getByRole("row").filter({ has: page.getByRole("link", { name: "Incoming - copy", exact: true }) });
    await copy.waitFor();
    const destination = page.locator(`[data-entry="${archive.id}"]`);
    await copy.locator(".drive-owner").dragTo(destination.locator(".drive-owner"));
    await page.locator("#driveStatus").filter({ hasText: "1 item moved." }).waitFor();
    await page.getByRole("link", { name: "Archive", exact: true }).click();
    await page.getByRole("link", { name: "Incoming - copy", exact: true }).click();
    await page.getByRole("link", { name: "Nested", exact: true }).click();
    await page.getByRole("button", { name: "Report.sql", exact: true }).click();
    await dialog.locator("pre").filter({ hasText: "SELECT 1" }).waitFor();
});

test("copy destination identifies folders with the same name", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    const first = await createEntry(page, { name: "Archive", kind: "folder", section: "query" });
    const second = await createEntry(page, { name: "Designer archive", kind: "folder", section: "designer" });
    await createEntry(page, { name: "Report.sql", kind: "sql", content: "SELECT 1" });

    // Present the historical root duplicates that predate Drive-wide name checks.
    await page.route((url) => url.pathname === "/drive/api/entries/" && !url.searchParams.has("folder"), async (route) => {
        const response = await route.fetch();
        const listing = await response.json();
        listing.entries.find((entry) => entry.id === first.id).section = "query";
        Object.assign(listing.entries.find((entry) => entry.id === second.id), { name: first.name, section: "designer" });
        await route.fulfill({ response, json: listing });
    });
    await page.reload();
    await page.getByLabel("Actions for Report.sql").click();
    await page.getByRole("button", { name: "Copy to folder", exact: true }).click();
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: /Archive.*QueryCanvas/ }).waitFor({ timeout: 5000 });
    await dialog.getByRole("button", { name: /Archive.*Workflow Designer/ }).click();
    const sent = page.waitForRequest((request) => request.url().endsWith("/drive/api/transfer/"));
    await dialog.getByRole("button", { name: "Copy here", exact: true }).click();
    assert.equal((await sent).postDataJSON().parent, second.id);
    await page.locator("#driveStatus").filter({ hasText: "1 item copied." }).waitFor();
});

test("upload checks a multipart batch and leaves rejected files out of Drive", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Choose files", exact: true }).waitFor();
    const upload = page.locator("#driveFileInput");
    const safe = { name: "valid.txt", mimeType: "text/plain", buffer: Buffer.from("safe text") };
    const blocked = { name: "unsupported.exe", mimeType: "application/octet-stream", buffer: Buffer.from("unsupported format") };
    await upload.setInputFiles([safe, blocked]);
    await dialog.getByText("Unsupported file type", { exact: true }).waitFor();
    assert.equal(await dialog.getByRole("button", { name: "Check and upload" }).isDisabled(), true);
    const wrongContents = { ...blocked, name: "mismatch.png", mimeType: "image/png" };
    await upload.setInputFiles([safe, wrongContents]);
    const response = page.waitForResponse((res) => res.url().endsWith("/drive/api/upload/"));
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    const rejected = await response;
    assert.match(rejected.request().headers()["content-type"], /^multipart\/form-data; boundary=/);
    assert.equal(rejected.status(), 415);
    await dialog.waitFor({ state: "hidden" });
    const job = page.locator('#driveTransfersPanel .drive-transfer-job[data-state="failed"]').filter({ hasText: "mismatch.png" });
    await job.waitFor();
    await job.getByRole("button", { name: "Cancel", exact: true }).click();
    await page.locator('#driveTransfersPanel .drive-transfer-job[data-state="cancelled"]').waitFor();
    await page.reload();
    await page.locator("#driveEmpty").waitFor();
});

test("a clean multipart upload appears in Drive and opens a type-specific preview", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Choose files", exact: true }).waitFor();
    const png = Buffer.from(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jGHsAAAAASUVORK5CYII=", "base64"
    );
    await page.locator("#driveFileInput").setInputFiles([
        { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Upload batch verified\nBatch completed") },
        { name: "sample.png", mimeType: "image/png", buffer: png }
    ]);
    const uploaded = page.waitForResponse((response) => response.url().endsWith("/drive/api/upload/"));
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    const response = await uploaded;
    assert.equal(response.status(), 201, await response.text());
    await page.getByRole("button", { name: "sample.png", exact: true }).click();
    const preview = dialog.locator("img");
    await preview.waitFor();
    await page.waitForFunction(() => document.querySelector("#driveActionDialog img")?.naturalWidth === 1);
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    await page.getByRole("button", { name: "notes.txt", exact: true }).click();
    await dialog.locator("pre").filter({ hasText: "Upload batch verified" }).waitFor();
    const search = dialog.getByRole("searchbox", { name: "Find in preview" });
    await search.fill("batch");
    await search.press("Enter");
    await dialog.getByText("1 of 2 matches", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Next match", exact: true }).click();
    assert.equal(await dialog.locator("mark").textContent(), "Batch");
});

test("Python preview preserves logical lines and Edit opens at the start of the source", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    const dialog = page.locator("#driveActionDialog");
    const lines = Array.from({ length: 120 }, (_, index) => `# example comment ${index + 1}`);
    lines[1] = "";
    lines[79] = `# ${"abcdef ".repeat(90)}needle`;
    const source = lines.join("\n") + "\n".repeat(40);
    await page.locator("#driveFileInput").setInputFiles({
        name: "report.py", mimeType: "text/plain", buffer: Buffer.from(source)
    });
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    await page.getByRole("button", { name: "report.py", exact: true }).click();
    const preview = dialog.getByRole("region", { name: "Text preview" });
    const gutter = preview.locator(".drive-code-gutter");
    await gutter.locator("span").filter({ hasText: /^1\s+2\s+3/ }).waitFor();
    const startingX = (await gutter.boundingBox()).x;

    const find = dialog.getByRole("searchbox", { name: "Find in preview" });
    await find.fill("needle");
    await find.press("Enter");
    await preview.locator("mark").filter({ hasText: "needle" }).waitFor();
    await gutter.locator("span").filter({ hasText: /\b80\b/ }).waitFor();
    const scrolled = await preview.evaluate((node) => ({ top: node.scrollTop, left: node.scrollLeft }));
    assert.ok(scrolled.top > 1_000 && scrolled.left > 500);
    assert.ok(Math.abs((await gutter.boundingBox()).x - startingX) < 1, "gutter should remain fixed while scrolling horizontally");
    const baselineGap = await preview.evaluate((node) => {
        const text = node.querySelector(".drive-code-gutter span").firstChild;
        const offset = text.data.indexOf("80");
        const range = document.createRange();
        range.setStart(text, offset);
        range.setEnd(text, offset + 2);
        return range.getBoundingClientRect().y - node.querySelector("mark").getBoundingClientRect().y;
    });
    assert.ok(Math.abs(baselineGap) < 2, "search hit should align to its logical line number");

    await find.fill("121");
    await find.press("Enter");
    await dialog.getByText("No matches in the preview.", { exact: true }).waitFor();
    await preview.evaluate((node) => { node.scrollTop = node.scrollHeight; });
    await gutter.locator("span").filter({ hasText: /\b160$/ }).waitFor();
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
    await dialog.getByRole("button", { name: "Copy text", exact: true }).click();
    await dialog.getByText("Copied to clipboard.", { exact: true }).waitFor();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    assert.equal(copied.replace(/\r\n/g, "\n"), source);

    await dialog.getByRole("button", { name: "Edit file", exact: true }).click();
    const editor = dialog.getByRole("textbox", { name: "File contents", exact: true });
    await dialog.locator("textarea#driveEditableText:enabled").waitFor();
    assert.equal(await editor.inputValue(), source);
    assert.deepEqual(await editor.evaluate((input) => [input.selectionStart, input.scrollTop, input.scrollLeft]), [0, 0, 0]);
});

test("Drive pages through a PDF and presents CSV data in a table", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    const pdfFixture = await page.context().browser().newPage();
    await pdfFixture.setContent("<h1>First test page</h1><h1 style='break-before: page'>Second test page</h1><p style='margin-top: 4em'>Second test page</p>");
    const pdf = await pdfFixture.pdf();
    await pdfFixture.close();
    const dialog = page.locator("#driveActionDialog");
    await page.locator("#driveFileInput").setInputFiles([
        { name: "two-pages.pdf", mimeType: "application/pdf", buffer: pdf },
        { name: "table.csv", mimeType: "text/csv", buffer: Buffer.from('Name,Note\nTest,"quoted, value"') }
    ]);
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    await page.route(/\/preview\/file\/\?page=1$/, (route) => route.fulfill({
        status: 503, json: { error: "The PDF renderer is busy. Try again in a moment." }
    }), { times: 1 });
    await page.getByRole("button", { name: "two-pages.pdf", exact: true }).click();
    await dialog.getByRole("button", { name: "Retry preview", exact: true }).click();
    await dialog.getByText("Page 1 of 2", { exact: true }).waitFor();
    await dialog.getByRole("img", { name: "Page 1 of two-pages.pdf", exact: true }).waitFor();
    const stage = dialog.locator(".drive-pdf-stage");
    const dock = await stage.getByRole("group", { name: "PDF zoom controls" }).boundingBox();
    const frame = await stage.boundingBox();
    assert.ok(frame.y + frame.height - dock.y - dock.height < 30, "Zoom controls float at the bottom of the PDF viewport");
    await dialog.getByRole("button", { name: "Next PDF page" }).click();
    await dialog.getByRole("img", { name: "Page 2 of two-pages.pdf", exact: true }).waitFor();
    await dialog.getByText("Page 2 of 2", { exact: true }).waitFor();
    assert.equal(await dialog.getByRole("button", { name: "Next PDF page" }).isDisabled(), true);
    await dialog.getByRole("button", { name: "Previous PDF page" }).click();
    await dialog.getByText("Page 1 of 2", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Zoom in", exact: true }).click();
    assert.equal(await dialog.locator(".drive-image-scaled").count(), 1);
    await dialog.getByRole("button", { name: "Fit", exact: true }).click();
    assert.equal(await dialog.locator(".drive-image-scaled").count(), 0);
    await page.keyboard.press("Control+f");
    const find = dialog.getByRole("searchbox", { name: "Find in PDF" });
    assert.equal(await find.evaluate((input) => input === document.activeElement), true);
    await find.fill("second test page");
    await find.press("Enter");
    await dialog.getByText("Page 2 of 2", { exact: true }).waitFor();
    await dialog.getByText("1 of 2 matches", { exact: true }).waitFor();
    const image = dialog.getByRole("img", { name: "Page 2 of two-pages.pdf", exact: true });
    const highlight = stage.locator(".drive-pdf-highlight.is-current");
    await highlight.waitFor();
    assert.equal(await stage.locator(".drive-pdf-highlight").count(), 2);
    async function relativeHighlight() {
        const hit = await highlight.boundingBox();
        const pageBox = await image.boundingBox();
        return { y: (hit.y - pageBox.y) / pageBox.height, w: hit.width / pageBox.width };
    }
    const first = await relativeHighlight();
    assert.ok(first.y >= 0 && first.y < 1 && first.w > 0 && first.w < 1);
    await dialog.getByRole("button", { name: "Zoom in", exact: true }).click();
    const zoomed = await relativeHighlight();
    assert.ok(Math.abs(first.y - zoomed.y) < .002 && Math.abs(first.w - zoomed.w) < .002, "The highlight scales with the document");
    await dialog.getByRole("button", { name: "Next match", exact: true }).click();
    await dialog.getByText("2 of 2 matches", { exact: true }).waitFor();
    assert.ok((await relativeHighlight()).y > first.y, "Next moves to the next occurrence on the same page");
    await page.setViewportSize({ width: 390, height: 680 });
    const mobileDock = await stage.getByRole("group", { name: "PDF zoom controls" }).boundingBox();
    assert.ok(mobileDock.x >= 0 && mobileDock.x + mobileDock.width <= 390, "Zoom controls fit the mobile viewport");
    await dialog.getByRole("button", { name: "Fit", exact: true }).click();
    assert.ok((await relativeHighlight()).y > first.y, "Fit keeps the selected highlight aligned on mobile");
    await find.clear();
    assert.equal(await stage.locator(".drive-pdf-highlight").count(), 0);
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
    await dialog.getByRole("button", { name: "Copy page text", exact: true }).click();
    await dialog.getByText("Copied to clipboard.", { exact: true }).waitFor();
    assert.match(await page.evaluate(() => navigator.clipboard.readText()), /Second test page/);
    await dialog.getByRole("button", { name: "Share", exact: true }).click();
    const sharing = page.locator("#driveShareDialog");
    await sharing.waitFor();
    await sharing.getByRole("button", { name: "Close sharing dialog", exact: true }).click();
    await page.getByRole("button", { name: "table.csv", exact: true }).click();
    await dialog.getByRole("table").getByRole("cell", { name: "quoted, value", exact: true }).waitFor();
});

test("Drive edits SQL in place and protects changes from another editor", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    const entry = await createEntry(page, { name: "editable.sql", kind: "sql", content: "SELECT 1;" });
    await page.reload();
    const dialog = page.locator("#driveActionDialog");
    await page.getByRole("button", { name: entry.name, exact: true }).click();
    await dialog.getByRole("button", { name: "Edit file", exact: true }).click();
    const editor = dialog.getByRole("textbox", { name: "File contents", exact: true });
    await editor.waitFor();
    await page.waitForFunction(() => document.querySelector("#driveEditableText")?.value === "SELECT 1;");
    await editor.fill("SELECT 2;\n-- note");
    await dialog.locator(".sql-line-numbers").getByText(/1\s+2/).waitFor();
    await dialog.locator('.sql-active-line[data-line="2"]').waitFor();
    await editor.press("Control+s");
    await dialog.getByText("Saved", { exact: true }).waitFor();

    const newer = await page.evaluate(async (id) => {
        const url = `/drive/api/entries/${id}/`;
        const latest = await fetch(url).then((result) => result.json());
        const response = await fetch(url, {
            method: "PATCH",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": document.querySelector("#driveCSRF input").value
            },
            body: JSON.stringify({ content: "SELECT 3;", expected_updated_at: latest.updated_at })
        });
        return response.status;
    }, entry.id);
    assert.equal(newer, 200);
    await editor.fill("SELECT 4;");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await dialog.getByText("A newer version is saved in Drive.", { exact: false }).waitFor();
    assert.equal(await editor.inputValue(), "SELECT 4;");
    await dialog.getByRole("button", { name: "Select edits", exact: true }).click();
    assert.equal(await editor.evaluate((node) => node.selectionEnd - node.selectionStart), "SELECT 4;".length);
    page.once("dialog", (confirmation) => confirmation.dismiss());
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    assert.equal(await dialog.isVisible(), true);
    page.once("dialog", (confirmation) => confirmation.accept());
    await dialog.getByRole("button", { name: "Reload saved version", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("#driveEditableText")?.value === "SELECT 3;");
    await dialog.getByRole("button", { name: "Preview", exact: true }).click();
    await dialog.locator("pre").getByText("SELECT 3;", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Version history", exact: true }).click();
    await dialog.getByRole("button", { name: /Version 3 · Current/ }).waitFor();
    assert.equal(await dialog.getByRole("button", { name: /Version 3 · Current/ }).getAttribute("aria-pressed"), "true");
    await dialog.getByRole("button", { name: /Version 3 · Current/ }).getByText(entry.owner, { exact: false }).waitFor();
    await dialog.locator('[data-change="remove"] code').getByText("SELECT 2;", { exact: true }).waitFor();
    await dialog.locator('[data-change="add"] code').getByText("SELECT 3;", { exact: true }).waitFor();
    assert.equal(await dialog.getByText("SELECT 4;", { exact: true }).count(), 0);
    await dialog.getByRole("button", { name: /Version 1/ }).click();
    await dialog.getByText("This is the earliest available version.").waitFor();
    await dialog.getByRole("button", { name: "Saved text", exact: true }).click();
    await dialog.locator("pre").getByText("SELECT 1;", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Back to preview", exact: true }).click();
    await dialog.locator("pre").getByText("SELECT 3;", { exact: true }).waitFor();
});

test("Drive text edits preserve legacy carriage-return line endings", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    const entry = await createEntry(page, { name: "legacy.sql", kind: "sql", content: "SELECT 1\rFROM dual\r" });
    await page.reload();
    await page.getByRole("button", { name: "legacy.sql", exact: true }).click();
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Edit file", exact: true }).click();
    const editor = dialog.getByRole("textbox", { name: "File contents", exact: true });
    await editor.fill("SELECT 2\nFROM dual\n");
    await editor.press("Control+s");
    await dialog.getByText("Saved", { exact: true }).waitFor();
    const saved = await page.evaluate(async (id) => {
        const response = await fetch(`/drive/api/entries/${id}/text/`);
        return (await response.json()).content;
    }, entry.id);
    assert.equal(saved, "SELECT 2\rFROM dual\r");
});

test("Drive text autosave follows the account's delay, editor focus, and window settings", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    const dialog = page.locator("#driveActionDialog");
    await page.locator("#driveFileInput").setInputFiles({
        name: "draft.txt", mimeType: "text/plain", buffer: Buffer.from("\uFEFFinitial\r\nsecond line\r\n")
    });
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    await page.getByRole("button", { name: "draft.txt", exact: true }).waitFor();

    const editor = dialog.getByRole("textbox", { name: "File contents", exact: true });
    async function openWithMode(mode, hint) {
        await page.goto(app + "/settings/editor/");
        await page.locator("#id_mode").selectOption(mode);
        await page.locator("#id_delay_ms").fill("250");
        await Promise.all([
            page.waitForNavigation(),
            page.getByRole("button", { name: "Save editor settings", exact: true }).click()
        ]);
        await page.goto(app + "/drive/");
        await page.getByRole("button", { name: "draft.txt", exact: true }).click();
        await dialog.getByRole("button", { name: "Edit file", exact: true }).click();
        await dialog.getByText(hint, { exact: true }).waitFor();
    }

    await openWithMode("after_delay", "Autosave after 0.25s of inactivity");
    let intercepted;
    let release;
    const pending = new Promise((resolve) => { intercepted = resolve; });
    const resume = new Promise((resolve) => { release = resolve; });
    t.after(release);
    await page.route(/\/drive\/api\/entries\/[0-9a-f-]+\/$/, async (route) => {
        if (route.request().method() !== "PATCH") return route.continue();
        const first = await route.fetch();
        intercepted(route.request().postDataJSON());
        await resume;
        await route.fulfill({ response: first });
    }, { times: 1 });
    await editor.fill("autosaved\nsecond line\n");
    const previous = await pending;
    assert.equal(previous.content, "\uFEFFautosaved\r\nsecond line\r\n");
    await editor.fill("draft while saving\n");
    const followup = page.waitForRequest((request) => (
        request.method() === "PATCH" && request.postDataJSON().content.includes("draft while saving")
    ));
    release();
    assert.notEqual((await followup).postDataJSON().expected_updated_at, previous.expected_updated_at);
    await dialog.getByText("Saved", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Close", exact: true }).click();

    await openWithMode("on_focus_change", "Autosave when you leave the text field");
    assert.equal(await editor.inputValue(), "draft while saving\n");
    await editor.fill("on focus");
    await dialog.getByRole("heading", { name: "draft.txt", exact: true }).click();
    await dialog.getByText("Saved", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Close", exact: true }).click();

    await openWithMode("on_window_change", "Autosave when you switch browser tabs or windows");
    await editor.fill("on window");
    await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    await dialog.getByText("Saved", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Preview", exact: true }).click();
    await dialog.locator("pre").getByText("on window", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Version history", exact: true }).click();
    await dialog.getByRole("button", { name: /Version 5 · Current/ }).waitFor();
    await dialog.locator('[data-change="remove"] code').getByText("on focus", { exact: true }).waitFor();
    await dialog.locator('[data-change="add"] code').getByText("on window", { exact: true }).waitFor();
});

test("Delete handles one or more selected items and honors cancellation", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    for (const name of ["one.sql", "two.sql", "three.sql"]) {
        await createEntry(page, { name, kind: "sql", content: "SELECT 1" });
    }
    await page.reload();
    const dialog = page.locator("#driveActionDialog");
    await page.getByRole("checkbox", { name: "Select one.sql", exact: true }).check();
    await page.getByRole("checkbox", { name: "Select two.sql", exact: true }).check();
    await page.locator("#driveSelectionDelete").click();
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await page.getByRole("button", { name: "one.sql", exact: true }).waitFor();
    await page.locator("#driveSelectionDelete").click();
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await page.locator("#driveStatus").filter({ hasText: "2 items deleted." }).waitFor();
    await page.getByRole("row").filter({ hasText: "three.sql" }).locator(".drive-owner").click();
    await page.keyboard.press("Delete");
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await page.locator("#driveEmpty").waitFor({ state: "visible" });
});

test("ZIP folder browsing navigates folder levels and filters their entries", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    const zip = Buffer.from(
        "UEsDBBQAAAAIAGEGdV1sWBa2GAAAABYAAAAVAAAAcm9vdC9ub3Rlcy9yZXBvcnQudHh0S0rNy0zPUygoSi3LTC1XSMusKCktSgUAUEsBAhQAFAAAAAgAYQZ1XWxYFrYYAAAAFgAAABUAAAAAAAAAAAAAAIABAAAAAHJvb3Qvbm90ZXMvcmVwb3J0LnR4dFBLBQYAAAAAAQABAEMAAABLAAAAAAA=", "base64"
    );
    await page.locator("#driveFileInput").setInputFiles({ name: "archive.zip", mimeType: "application/zip", buffer: zip });
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    await page.getByRole("button", { name: "archive.zip", exact: true }).click();
    await dialog.getByRole("button", { name: "root", exact: true }).click();
    await dialog.getByRole("button", { name: "notes", exact: true }).click();
    await dialog.getByRole("cell", { name: "report.txt", exact: true }).waitFor();
    const search = dialog.getByRole("searchbox", { name: "Find in this ZIP folder" });
    await search.fill("missing");
    await search.press("Enter");
    await dialog.getByText("No matching items in this folder.").waitFor();
    await dialog.getByRole("button", { name: "archive.zip", exact: true }).click();
    await dialog.getByRole("button", { name: "root", exact: true }).waitFor();
});

test("uploads and query analysis show progress while a response is pending", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t, "/drive/?upload=1");
    await page.locator("#driveTransferJobs").evaluate((container) => {
        window.observedUploadProgress = new Set();
        new MutationObserver(() => {
            const job = container.querySelector('.drive-transfer-job[data-state="running"]');
            const phase = job?.querySelector(".drive-transfer-job-detail").textContent || "";
            if (phase.includes("Uploading files") && job.querySelector("progress[value]")) {
                window.observedUploadProgress.add("bytes");
            }
            if (phase.includes("Checking files and saving…") && job.querySelector("progress:not([value])")) {
                window.observedUploadProgress.add("checking");
            }
        }).observe(container, { childList: true, subtree: true, attributes: true });
    });
    const protocol = await page.context().newCDPSession(page);
    await protocol.send("Network.enable");
    await protocol.send("Network.emulateNetworkConditions", {
        offline: false, latency: 50, downloadThroughput: -1, uploadThroughput: 48 * 1024
    });
    await page.locator("#driveFileInput").setInputFiles({
        name: "progress.txt", mimeType: "text/plain", buffer: Buffer.alloc(128 * 1024, "a")
    });
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    await dialog.waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "progress.txt", exact: true }).waitFor();
    assert.deepEqual(await page.evaluate(() => [...window.observedUploadProgress]), ["bytes", "checking"]);
    await protocol.detach();

    await page.goto(app + "/dashboard");
    await page.locator("#sql").fill("SELECT * FROM employees");
    let completeAnalysis;
    const waitToFinishAnalysis = new Promise((resolve) => { completeAnalysis = resolve; });
    t.after(completeAnalysis);
    await page.route("**/analyze-sql", async (route) => {
        const response = await route.fetch();
        await waitToFinishAnalysis;
        await route.fulfill({ response });
    });
    const submission = await page.evaluate(() => {
        const form = document.querySelector('form[action$="/analyze-sql"]');
        form.requestSubmit();
        return {
            busy: form.getAttribute("aria-busy"),
            indicator: form.querySelector(".workspace-query-progress")?.textContent
        };
    });
    assert.deepEqual(submission, { busy: "true", indicator: "Building query map…" });
    completeAnalysis();
    await page.locator("#reportShell").waitFor();
});

test("an upload stays active across folder navigation and recovers from a lost response", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const page = await openDrive(t);
    await createEntry(page, { name: "Reports", kind: "folder" });
    await page.reload();
    await page.getByRole("link", { name: "Reports", exact: true }).waitFor();

    let releaseResponse;
    const held = new Promise((resolve) => { releaseResponse = resolve; });
    t.after(releaseResponse);
    let committed;
    const firstUpload = new Promise((resolve) => { committed = resolve; });
    const tokens = new Set();
    let requests = 0;
    await page.route("**/drive/api/upload/", async (route) => {
        tokens.add(route.request().headers()["x-drive-transfer"]);
        if (++requests > 1) return route.continue();
        const response = await route.fetch();
        committed(response.status());
        await held;
        await route.abort("internetdisconnected").catch(() => {});
    });

    await page.locator("#driveFileInput").setInputFiles({
        name: "reconnected.txt", mimeType: "text/plain", buffer: Buffer.from("This upload is recoverable.")
    });
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Check and upload" }).click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await firstUpload, 201);

    const panel = page.locator("#driveTransfersPanel");
    const job = panel.locator(".drive-transfer-job").filter({ hasText: "Upload reconnected.txt" });
    await job.waitFor();
    assert.equal(await job.getAttribute("data-state"), "running");
    await panel.getByRole("button", { name: "Close transfers" }).click();
    await page.getByRole("link", { name: "Reports", exact: true }).click();
    await page.getByRole("heading", { name: "Reports", exact: true }).waitFor();
    await page.getByRole("button", { name: "Transfers", exact: true }).click();
    assert.equal(await job.getAttribute("data-state"), "running");

    await page.context().setOffline(true);
    await page.waitForFunction(() => !navigator.onLine);
    releaseResponse();
    await job.and(panel.locator('[data-state="waiting"]')).getByText("Waiting for a connection…").waitFor();
    await page.context().setOffline(false);
    await job.and(panel.locator('[data-state="completed"]')).getByText("File uploaded.", { exact: true }).waitFor();
    assert.equal(tokens.size, 1);
    assert.match([...tokens][0], /^[a-f0-9-]{36}$/i);
    await panel.getByRole("button", { name: "Close transfers" }).click();
    await page.locator("#driveRootLink").click();
    const file = page.getByRole("button", { name: "reconnected.txt", exact: true });
    await file.waitFor();
    assert.equal(await file.count(), 1);
});

test("a move completed while opening its destination updates the folder listing", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    const target = await createEntry(page, { name: "Destination", kind: "folder" });
    await createEntry(page, { name: "Moving.sql", kind: "sql", content: "SELECT 1" });
    await page.reload();

    let releaseMove;
    const moveHeld = new Promise((resolve) => { releaseMove = resolve; });
    let releaseListing;
    const listingHeld = new Promise((resolve) => { releaseListing = resolve; });
    t.after(releaseMove);
    t.after(releaseListing);
    await page.route("**/drive/api/transfer/", async (route) => {
        await moveHeld;
        await route.continue();
    }, { times: 1 });

    await page.getByRole("checkbox", { name: "Select Moving.sql" }).check();
    await page.locator("#driveSelectionMove").click();
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Destination", exact: true }).click();
    await dialog.getByRole("button", { name: "Move here", exact: true }).click();
    const panel = page.locator("#driveTransfersPanel");
    await panel.getByRole("button", { name: "Close transfers" }).click();

    let captureListing;
    const listing = new Promise((resolve) => { captureListing = resolve; });
    await page.route((url) => url.pathname === "/drive/api/entries/" && url.searchParams.get("folder") === target.id, async (route) => {
        if (!captureListing) return route.continue();
        const captured = captureListing;
        captureListing = null;
        const response = await route.fetch();
        const snapshot = await response.json();
        captured(snapshot);
        await listingHeld;
        await route.fulfill({ response, json: snapshot });
    });

    await page.getByRole("link", { name: "Destination", exact: true }).click();
    assert.deepEqual((await listing).entries, []);
    assert.equal(await page.locator("#driveFolderTitle").textContent(), "All files");
    releaseMove();
    await page.getByRole("button", { name: "Transfers", exact: true }).click();
    await panel.getByText("1 item moved.", { exact: true }).waitFor();
    assert.equal(await page.locator("#driveFolderTitle").textContent(), "All files");
    releaseListing();
    await panel.getByRole("button", { name: "Close transfers" }).click();
    await page.getByRole("heading", { name: "Destination", exact: true }).waitFor();
    await page.getByRole("button", { name: "Moving.sql", exact: true }).waitFor({ timeout: 5000 });
});

test("cancelling a copy stops a delayed transfer from being published", { timeout: 75000 }, async (t) => {
    const page = await openDrive(t);
    const source = await createEntry(page, { name: "Original.sql", kind: "sql", content: "SELECT 1" });
    const target = await createEntry(page, { name: "Copies", kind: "folder" });
    await page.reload();

    let observed;
    const copyRequest = new Promise((resolve) => { observed = resolve; });
    let releaseRequest;
    const hold = new Promise((resolve) => { releaseRequest = resolve; });
    t.after(releaseRequest);
    await page.route("**/drive/api/transfer/", async (route) => {
        const intercepted = route.request();
        observed(intercepted.headers()["x-drive-transfer"]);
        await hold;
        await route.abort().catch(() => {});
    }, { times: 1 });

    await page.getByRole("checkbox", { name: "Select Original.sql" }).check();
    await page.locator("#driveSelectionCopy").click();
    const dialog = page.locator("#driveActionDialog");
    await dialog.getByRole("button", { name: "Copies", exact: true }).click();
    await dialog.getByRole("button", { name: "Copy here", exact: true }).click();
    await dialog.waitFor({ state: "hidden" });
    const token = await copyRequest;
    assert.match(token, /^[a-f0-9-]{36}$/i);
    const job = page.locator("#driveTransfersPanel .drive-transfer-job").filter({ hasText: "Copy Original.sql to Copies" });
    await job.getByRole("button", { name: "Cancel", exact: true }).click();
    await job.getByText("Copy cancelled.", { exact: true }).waitFor();
    releaseRequest();
    const late = await page.evaluate(async ({ token, source, target }) => {
        const csrf = document.querySelector("#driveCSRF input").value;
        const response = await fetch("/drive/api/transfer/", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, "X-Drive-Transfer": token },
            body: JSON.stringify({ ids: [source], parent: target, operation: "copy" })
        });
        return { status: response.status, body: await response.json() };
    }, { token, source: source.id, target: target.id });
    assert.equal(late.status, 409);
    assert.equal(late.body.code, "transfer_cancelled");
    await page.locator("#driveTransfersClose").click();
    await page.getByRole("link", { name: "Copies", exact: true }).click();
    await page.locator("#driveEmpty").waitFor();
});
