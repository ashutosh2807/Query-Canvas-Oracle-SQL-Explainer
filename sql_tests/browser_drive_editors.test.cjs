// Run against an isolated local QueryCanvas server. This creates a test account.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";

async function createAccount(page) {
    const username = "editor-" + randomUUID().slice(0, 12);
    const password = "Local-Editor-Test!" + randomUUID();
    await page.goto(app + "/register");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/login");
    await signIn(page, { username, password });
    await page.waitForURL("**/dashboard");
    return { username, password };
}

async function signIn(page, account) {
    await page.locator("#username").fill(account.username);
    await page.locator("#password").fill(account.password);
    await page.locator("form button[type=submit]").click();
}

async function saveFile(page, name) {
    await page.locator("#driveDocumentName").fill(name);
    await page.locator("#driveDocumentSave").click();
    await page.locator("#driveDocumentDialog").waitFor({ state: "hidden" });
}

async function findFile(page, name, location) {
    const data = await page.evaluate(async (location) => {
        async function read(folder) {
            const url = new URL("/drive/api/entries/", window.location.origin);
            if (folder) url.searchParams.set("folder", folder);
            const response = await fetch(url);
            if (!response.ok) throw new Error(await response.text());
            return response.json();
        }
        const root = await read();
        return location && root.defaults?.[location] ? read(root.defaults[location]) : root;
    }, location);
    return data.entries.find((item) => item.name === name);
}

test("Canvas embeds a Drive image and keeps it after the photo is replaced", { timeout: 45000 }, async t => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage();
    await createAccount(page);
    await page.goto(app + "/diagram");
    await page.evaluate(async () => {
        const root = await (await fetch("/drive/api/entries/?managed=1")).json();
        const data = new FormData();
        data.append("parent", root.defaults.user_data);
        const bitmap = document.createElement("canvas");
        for (const width of [120, 240]) {
            bitmap.width = width;
            const blob = await new Promise(resolve => bitmap.toBlob(resolve, "image/png"));
            data.append("files", blob, "logo-" + width + ".png");
        }
        const response = await fetch("/drive/api/upload/", {
            method: "POST", body: data,
            headers: { "X-CSRFToken": document.querySelector("#driveDocumentForm [name=csrfmiddlewaretoken]").value }
        });
        if (!response.ok) throw new Error(await response.text());
    });
    const image = page.locator(".diagram-node.shape-image img");
    await page.locator("#addDriveImage").click();
    await page.locator("#driveDocumentEntries button").filter({ hasText: "logo-120.png" }).click();
    const width = () => image.evaluate(async img => { await img.decode(); return img.naturalWidth; });
    assert.equal(await width(), 120);
    await page.locator(".shape-image").dblclick();
    await page.locator("#replaceDriveImage").click();
    await page.locator("#driveDocumentEntries button").filter({ hasText: "logo-240.png" }).click();
    await page.locator("#confirmNodeButton").click();
    assert.equal(await width(), 240);
    await page.locator("#saveDiagramToDrive").click();
    await saveFile(page, "Image diagram");
    await page.waitForURL("**/diagram?file=*");
    await page.route("**/preview/file/", route => route.abort());
    await page.reload();
    assert.equal(await width(), 240);
});

test("Drive offers recovery for missing text and saves a local copy as a new revision", { timeout: 35_000 }, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage();
    await createAccount(page);
    await page.goto(app + "/drive/");
    const entry = await page.evaluate(async () => {
        const csrf = document.querySelector('#driveApp [name="csrfmiddlewaretoken"]').value;
        const response = await fetch("/drive/api/entries/", {
            method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
            body: JSON.stringify({ name: "Recover.sql", kind: "sql", content: "SELECT 1 FROM dual" }),
        });
        if (!response.ok) throw new Error(await response.text());
        return response.json();
    });
    await page.route(`**/drive/api/entries/${entry.id}/text/`, (route) => route.fulfill({
        status: 404, json: { error: "The file contents are unavailable.", code: "blob_missing" }
    }), { times: 1 });
    await page.goto(`${app}/drive/?entry=${entry.id}`);
    await page.getByRole("button", { name: "Edit file", exact: true }).click();
    const recover = page.getByRole("button", { name: "Recover from file", exact: true });
    await recover.waitFor();
    assert.equal(await page.locator("#driveEditableText").isVisible(), false);
    const sql = "SELECT 2 FROM dual\r\n";
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByLabel("Recovery file").setInputFiles({
        name: "local-copy.sql", mimeType: "text/plain", buffer: Buffer.from("\ufeff" + sql),
    });
    await page.getByText("Saved as a new revision", { exact: true }).waitFor();
    assert.equal(await page.locator("#driveEditableText").inputValue(), sql.replaceAll("\r\n", "\n"));
    const persisted = await page.evaluate(async ({ id }) => (await fetch(`/drive/api/entries/${id}/text/`)).json(), entry);
    assert.equal(persisted.id, entry.id);
    assert.equal(persisted.utf8_bom, true);
    assert.equal(persisted.content, sql);

    // The old revision is still listed even if its contents are gone.
    await page.route(`**/drive/api/entries/${entry.id}/versions/?page=1`, async route => {
        const response = await route.fetch();
        const result = await response.json();
        result.versions[1].available = false;
        await route.fulfill({ response, json: result });
    });
    await page.getByRole("button", { name: "Version history", exact: true }).click();
    const panel = page.locator(".drive-version-history");
    await panel.getByText("SELECT 2 FROM dual", { exact: true }).waitFor({ timeout: 5000 });
    assert.equal(await panel.getByRole("button", { name: "Changes", exact: true }).isDisabled(), true);
    await panel.getByRole("button", { name: /Version 1 · Unavailable/ }).click();
    await panel.getByText("The saved contents of this version are unavailable.").waitFor({ timeout: 5000 });
});

test("SQL and workflow editors save to Drive and reopen in another browser session", { timeout: 75000 }, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const errors = [];
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("pageerror", (error) => errors.push(error.message));
    const account = await createAccount(page);
    await page.locator("#localSqlFile").setInputFiles({
        name: "local.sql", mimeType: "text/plain", buffer: Buffer.from("SELECT id FROM payroll")
    });
    await page.waitForFunction(() => document.getElementById("sql").value === "SELECT id FROM payroll");
    await page.locator("#dialect").selectOption("postgres");
    await page.locator("#saveQueryToDrive").click();
    await page.waitForFunction((username) => document.getElementById("driveDocumentLocation").textContent === `Drive / queries / ${username}`, account.username, { timeout: 4000 });
    await saveFile(page, "Board query");
    const sql = await findFile(page, "Board query.sql", "queries");
    assert.ok(sql?.id);
    assert.equal(sql.dialect, "postgres");
    await page.locator("#sql").fill("SELECT 1");
    await page.locator("#openQueryFromDrive").click();
    await page.locator("#driveDocumentEntries button").filter({ hasText: "Board query.sql" }).click();
    await page.locator("#driveDocumentDialog").waitFor({ state: "hidden" });
    assert.equal(await page.locator("#sql").inputValue(), "SELECT id FROM payroll");
    const newerVersion = await page.evaluate(async ({ id, name }) => {
        const csrf = document.querySelector("#driveDocumentForm [name=csrfmiddlewaretoken]").value;
        for (const nextName of ["Renamed elsewhere.sql", name]) {
            const response = await fetch(`/drive/api/entries/${id}/`, {
                method: "PATCH", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
                body: JSON.stringify({ name: nextName })
            });
            if (!response.ok) throw new Error(await response.text());
            if (nextName === name) return (await response.json()).updated_at;
        }
    }, sql);
    assert.notEqual(newerVersion, sql.updated_at);
    await page.getByRole("button", { name: /Build query map/ }).click();
    await page.locator("#saveAnalyzedQueryToDrive").click();
    await page.locator("#driveDocumentReplace").click();
    await page.locator("#driveDocumentStatus").filter({ hasText: /file changed after you opened it/i }).waitFor();
    await page.locator("#closeDriveDocument").click();
    await page.locator("#saveAnalyzedDiagramToDrive").click();
    await page.waitForFunction((username) => document.getElementById("driveDocumentLocation").textContent === `Drive / usr_data / ${username}`, account.username);
    await saveFile(page, "Payroll flow");
    const analysis = await findFile(page, "Payroll flow.json", "user_data");
    assert.equal(analysis.kind, "diagram");
    await page.goto(app + "/diagram?file=" + analysis.id);
    await page.locator(".diagram-node").filter({ hasText: "payroll" }).waitFor();

    await page.goto(app + "/diagram");
    await page.locator('[data-palette-shape="process"]').click();
    assert.equal(await page.locator(".diagram-node").count(), 1);
    await page.locator("#saveDiagramToDrive").click();
    await saveFile(page, "Monthly workflow");
    const graph = await findFile(page, "Monthly workflow.json", "user_data");
    assert.equal(graph.kind, "diagram");
    await page.locator('[data-palette-shape="process"]').click();
    await page.locator("#saveDiagramToDrive").click();
    await page.locator("#driveDocumentReplace").click();
    await page.locator("#driveDocumentDialog").waitFor({ state: "hidden" });

    const moved = await page.evaluate(async (fileIds) => {
        const csrf = document.querySelector("#driveDocumentForm [name=csrfmiddlewaretoken]").value;
        const headers = { "Content-Type": "application/json", "X-CSRFToken": csrf };
        const folder = await fetch("/drive/api/entries/", {
            method: "POST", headers, body: JSON.stringify({ name: "Project files", kind: "folder", section: "designer" })
        }).then((response) => response.json());
        const transfer = await fetch("/drive/api/transfer/", {
            method: "POST", headers, body: JSON.stringify({ ids: fileIds, parent: folder.id, operation: "move" })
        });
        if (!transfer.ok) throw new Error(await transfer.text());
        return transfer.json();
    }, [sql.id, graph.id]);
    assert.equal(moved.entries.length, 2);

    const fresh = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    fresh.on("pageerror", (error) => errors.push(error.message));
    await fresh.goto(app + "/diagram?file=" + graph.id);
    assert.ok(new URL(fresh.url()).pathname.endsWith("/login"));
    await signIn(fresh, account);
    await fresh.waitForURL("**/diagram?file=" + graph.id);
    await fresh.waitForFunction(() => document.querySelectorAll(".diagram-node").length === 2);
    await fresh.locator("#localDiagramFile").setInputFiles({
        name: "local-workflow.json", mimeType: "application/json",
        buffer: Buffer.from(JSON.stringify({ nodes: [], edges: [] }))
    });
    await fresh.waitForFunction(() => !location.search && document.querySelectorAll(".diagram-node").length === 0);
    await fresh.locator("#openDiagramFromDrive").click();
    await fresh.locator("#driveDocumentUp").click();
    await fresh.locator("#driveDocumentUp").click();
    await fresh.locator("#driveDocumentEntries button").filter({ hasText: "Project files" }).click();
    await fresh.locator("#driveDocumentEntries button").filter({ hasText: "Monthly workflow.json" }).click();
    await fresh.waitForFunction(() => document.querySelectorAll(".diagram-node").length === 2);
    await fresh.goto(app + "/dashboard?file=" + sql.id);
    await fresh.waitForFunction(() => document.getElementById("sql").value === "SELECT id FROM payroll");
    assert.equal(await fresh.locator("#dialect").inputValue(), "postgres");
    await fresh.locator("#openQueryFromDrive").click();
    await fresh.locator("#driveDocumentUp").click();
    await fresh.locator("#driveDocumentUp").click();
    await fresh.locator("#driveDocumentEntries button").filter({ hasText: "Project files" }).click();
    assert.equal(await fresh.locator("#driveDocumentEntries button").filter({ hasText: "Monthly workflow.json" }).count(), 0);
    await fresh.locator("#driveDocumentEntries button").filter({ hasText: "Board query.sql" }).click();
    await fresh.locator("#driveDocumentDialog").waitFor({ state: "hidden" });

    await fresh.goto(app + "/drive/?entry=" + graph.id);
    await fresh.getByRole("button", { name: "Version history", exact: true }).click();
    const history = fresh.getByRole("region", { name: "Versions of Monthly workflow.json", exact: true });
    await history.getByRole("button", { name: "Graph changes", exact: true, pressed: true }).waitFor();
    const result = history.locator(".drive-version-result");
    await result.getByText("Version 1", { exact: true }).waitFor();
    await result.getByText("Version 2", { exact: true }).waitFor();
    await result.locator('.graph-comparison-item[data-change="added"]').filter({ hasText: "Process" }).click();
    await result.locator(".graph-comparison-fields").getByRole("heading", { name: "Added node · Process" }).waitFor();
    await history.getByRole("button", { name: "Source changes", exact: true }).click();
    await result.getByRole("region", { name: "Line-by-line changes", exact: true }).waitFor();
    await history.getByRole("button", { name: "Saved text", exact: true }).click();
    const saved = await result.locator("pre").textContent();
    assert.equal(JSON.parse(saved).nodes.length, 2);
    assert.deepEqual(errors, []);
});
