// Run against an isolated QueryCanvas server with a fixture Oracle profile.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { mkdir, mkdtemp, rmdir, unlink, writeFile } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";
const user = process.env.QUERYCANVAS_PROCEDURE_TEST_USER;
const password = process.env.QUERYCANVAS_PROCEDURE_TEST_PASSWORD;
const profile = process.env.QUERYCANVAS_PROCEDURE_CATALOG_FIXTURE;
const importFixture = process.env.QUERYCANVAS_DATA_DESK_IMPORT_FIXTURE;

test("Data Desk uses the window edge and keeps each view usable at narrower widths", {
    skip: !(user && password) && "Set fixture account credentials",
    timeout: 35_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");

    const nav = page.getByRole("navigation", { name: "Data Desk views" });
    const views = { export: "Export reports", import: "Import data", jobs: "Jobs" };
    for (const [theme, label] of [["forest", "Forest theme"], ["dark", "Dark theme"]]) {
        await page.locator("#themeToggle").click();
        await page.getByRole("button", { name: label, exact: true }).click();
        assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
        for (const width of [1920, 1024, 390]) {
            await page.setViewportSize({ width, height: 900 });
            for (const [id, view] of Object.entries(views)) {
                await nav.locator(`button[data-desk-view="${id}"]`).click();
                const panel = page.locator(`[data-desk-pane="${id}"]`);
                await panel.waitFor();
                const navBox = await nav.boundingBox();
                const panelBox = await panel.boundingBox();
                const { clientWidth, scrollWidth } = await page.evaluate(() => {
                    const { clientWidth, scrollWidth } = document.documentElement;
                    return { clientWidth, scrollWidth };
                });
                const context = `${theme} → ${width}px → ${view}`;
                assert.ok(navBox.x <= 20, `${context} starts near the left edge`);
                assert.ok(panelBox.x + panelBox.width >= clientWidth - 20, `${context} fills the workspace width`);
                assert.ok(scrollWidth <= clientWidth + 1, `${context} avoids horizontal page overflow`);
                if (width >= 1024) {
                    assert.ok(panelBox.x >= navBox.x + navBox.width - 1, `${context} places the work area beside navigation`);
                }
            }
        }
        await page.setViewportSize({ width: 1920, height: 1080 });
    }
    await page.setViewportSize({ width: 1280, height: 720 });
    await nav.locator('button[data-desk-view="export"]').click();
    await page.getByLabel("Date mode", { exact: true }).selectOption("daily");
    await page.getByText("File options", { exact: true }).click();
    const editor = page.getByLabel("Oracle SQL", { exact: true });
    await editor.fill("SELECT value FROM source_table\n".repeat(200));
    const editorScrollTop = await editor.evaluate((element) => {
        element.scrollTop = 140;
        return element.scrollTop;
    });
    assert.ok(editorScrollTop > 0, "long SQL scrolls inside the editor");
    assert.ok(await page.evaluate(() => document.documentElement.scrollHeight <= window.innerHeight + 1),
        "expanded settings leave the desktop workspace within the window");
    const queue = await page.getByRole("button", { name: "Queue export", exact: true }).boundingBox();
    assert.ok(queue.y >= 0 && queue.y + queue.height <= page.viewportSize().height,
        "Queue export stays visible with expanded settings");
});

test("Data Desk plans a batch, restores a saved workflow, and cancels a queued export", {
    skip: !(user && password && profile) && "Set fixture credentials and Oracle profile",
    timeout: 40_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");
    await page.getByRole("heading", { name: "Data Desk", exact: true }).waitFor();
    await page.getByLabel("Oracle connection", { exact: true }).selectOption(profile);
    const suffix = randomUUID().slice(0, 8);
    const query = `Daily-${suffix}`;
    const workflow = `Report workflow ${suffix}`;
    const sql = "SELECT :p_repdt report_date, 1 amount FROM dual";
    await page.getByLabel("Query name", { exact: true }).fill(query);
    await page.getByLabel("Output folder", { exact: true }).fill("daily/accounts");
    await page.getByLabel("Oracle SQL", { exact: true }).fill(sql);
    await page.getByLabel("Date mode", { exact: true }).selectOption("daily");
    await page.getByLabel("From date", { exact: true }).fill("2026-11-02");
    await page.getByLabel("To date", { exact: true }).fill("2026-11-03");
    await page.getByLabel("Report files", { exact: true }).selectOption("separate");
    await page.getByRole("button", { name: "Save SQL to Drive", exact: true }).click();
    await page.getByRole("button", { name: "Save here", exact: true }).click();
    await page.locator("#driveDocumentDialog").waitFor({ state: "hidden" });
    await page.getByRole("link", { name: "View query in Drive", exact: true }).waitFor();
    await page.getByRole("button", { name: "Preview file tree", exact: true }).click();
    await page.getByText(`${query}_2026-11-03.xlsx`, { exact: true }).waitFor();
    await page.getByText("Reports.zip", { exact: true }).waitFor();
    await page.getByLabel("Workflow name", { exact: true }).fill(workflow);
    await page.getByRole("button", { name: "Save workflow", exact: true }).click();
    await page.getByRole("status").getByText("Saved workflow.", { exact: true }).waitFor();
    await page.getByRole("button", { name: "New workflow", exact: true }).click();
    await page.getByLabel("Saved workflow", { exact: true }).selectOption({ label: workflow });
    await page.getByRole("button", { name: "Load", exact: true }).click();
    await page.getByRole("status").getByText("Workflow loaded.", { exact: true }).waitFor();
    assert.equal(await page.getByLabel("Oracle SQL", { exact: true }).inputValue(), sql);
    assert.equal(await page.getByLabel("Date mode", { exact: true }).inputValue(), "daily");
    await page.getByRole("button", { name: "Queue export", exact: true }).click();
    const latestJob = page.locator(".data-job").first();
    await latestJob.getByText("queued", { exact: true }).waitFor();
    await latestJob.getByRole("button", { name: "Cancel", exact: true }).click();
    await latestJob.getByText("cancelled", { exact: true }).waitFor();

    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "Import data", exact: true }).click();
    await page.getByRole("button", { name: "Choose from Drive", exact: true }).click();
    await page.getByRole("dialog", { name: "Open from Drive", exact: true }).waitFor();
    await page.getByRole("button", { name: "Close", exact: true }).click();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true);
    await page.getByRole("link", { name: "Query files in Drive", exact: true }).click();
    await page.waitForURL((url) => url.pathname === "/drive/" && url.searchParams.has("folder"));
    await page.locator("#driveFolderTitle").getByText(user, { exact: true }).waitFor();
    await page.getByRole("button", { name: `${query}.sql`, exact: true }).waitFor();
    assert.deepEqual(errors, []);
});

test("Data Desk configures PKG_EXCEL object exports and deletes a finished job from history", {
    skip: !(user && password && profile) && "Set fixture credentials and Oracle profile",
    timeout: 35_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");
    await page.getByLabel("Oracle connection", { exact: true }).selectOption(profile);

    const suffix = randomUUID().slice(0, 8);
    const query = `Oracle object ${suffix}`;
    const batch = `Package export ${suffix}`;
    const sql = page.getByLabel("Oracle SQL", { exact: true });
    const source = page.locator('[data-query="source_kind"]');
    const excel = page.getByLabel("Excel generation", { exact: true });
    const format = page.getByLabel("Output format", { exact: true });
    const plan = page.getByRole("button", { name: "Preview file tree", exact: true });
    const dateMode = page.getByLabel("Date mode", { exact: true });
    const queryText = "SELECT 1 FROM dual";
    await page.getByLabel("Query name", { exact: true }).fill(query);
    await page.getByLabel("Batch name", { exact: true }).fill(batch);
    await sql.fill(queryText);
    await page.getByText("File options", { exact: true }).click();
    await excel.selectOption("package");
    await page.getByLabel("Sheet name", { exact: true }).fill("Monthly overview");
    await page.getByLabel("Date display format", { exact: true }).fill("dd-mm-yyyy");
    await page.getByLabel("Table style", { exact: true }).fill("TableStyleDark1");
    await page.getByRole("checkbox", { name: "Auto filter", exact: true }).uncheck();

    async function preview() {
        const [response] = await Promise.all([
            page.waitForResponse((entry) => new URL(entry.url()).pathname === "/data-desk/plan/"),
            plan.click(),
        ]);
        assert.equal(response.status(), 200, await response.text());
        return { files: (await response.json()).files, config: response.request().postDataJSON().config.queries[0] };
    }

    const queryPreview = await preview();
    assert.equal(queryPreview.config.excel_method, "package");
    assert.equal(queryPreview.config.sql, queryText);
    assert.equal(queryPreview.config.excel_auto_filter, false);
    assert.equal(queryPreview.config.excel_table_style, "TableStyleDark1");

    await source.selectOption("object");
    assert.equal(await sql.isVisible(), false);
    assert.equal(await dateMode.isVisible(), false);
    assert.equal(await format.inputValue(), "xlsx");
    assert.equal(await format.isDisabled(), true);
    assert.equal(await excel.inputValue(), "package");
    assert.equal(await excel.isDisabled(), true);
    await page.getByLabel("Owner", { exact: true }).fill("REPORTS");
    await page.getByLabel("Object name", { exact: true }).fill("MONTHLY_BALANCES");
    const objectPreview = await preview();
    assert.deepEqual(objectPreview.files, [`${query}.xlsx`, `${batch}.zip`]);
    assert.deepEqual(objectPreview.config, {
        source_kind: "object", name: query, folder: "", headers: true, object_owner: "REPORTS",
        object_name: "MONTHLY_BALANCES", format: "xlsx", excel_method: "package", date_mode: "none",
        sheet_name: "Monthly overview", excel_date_format: "dd-mm-yyyy", excel_auto_filter: false,
        excel_table_style: "TableStyleDark1",
    });
    await source.selectOption("query");
    assert.equal(await sql.inputValue(), queryText);
    await source.selectOption("object");

    const [queued] = await Promise.all([
        page.waitForResponse((entry) => new URL(entry.url()).pathname === "/data-desk/jobs/"
            && entry.request().method() === "POST"),
        page.getByRole("button", { name: "Queue export", exact: true }).click(),
    ]);
    assert.equal(queued.status(), 201, await queued.text());
    const job = await queued.json();
    assert.equal(job.delete_url, null);
    const row = page.locator(".data-job").filter({ hasText: batch });
    await row.getByText("queued", { exact: true }).waitFor();
    await row.getByRole("button", { name: "Cancel", exact: true }).click();
    await row.getByText("cancelled", { exact: true }).waitFor();
    const remove = row.getByRole("button", { name: `Delete ${batch}`, exact: true });
    const confirm = page.getByRole("dialog", { name: "Delete transfer job?", exact: true });
    await remove.click();
    await confirm.getByRole("button", { name: "Keep job", exact: true }).click();
    await confirm.waitFor({ state: "hidden" });
    await remove.click();
    const [removed] = await Promise.all([
        page.waitForResponse((entry) => new URL(entry.url()).pathname === job.url
            && entry.request().method() === "DELETE"),
        confirm.getByRole("button", { name: "Delete job", exact: true }).click(),
    ]);
    assert.equal(removed.status(), 204);
    await row.waitFor({ state: "detached" });
    assert.equal((await page.request.get(new URL(job.url, app).href)).status(), 404);
});

test("Data Desk preserves a renamed batch query when updating Drive SQL with terminators", {
    skip: !(user && password) && "Set fixture credentials",
    timeout: 35_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");

    const suffix = randomUUID().slice(0, 8);
    const original = `Export source ${suffix}`;
    const renamed = `Accounting report ${suffix}`;
    const workflow = `Renamed query ${suffix}`;
    const sqlWithTerminators = "SELECT 'north;south' AS regions FROM DUAL;; -- trailing comment ;";
    const name = page.getByLabel("Query name", { exact: true });
    const sql = page.getByLabel("Oracle SQL", { exact: true });
    const tree = page.locator("#dataQueries");
    const save = page.getByRole("button", { name: "Save SQL to Drive", exact: true });
    const dialog = page.locator("#driveDocumentDialog");
    await name.fill(original);
    await sql.fill("SELECT 'north' AS regions FROM DUAL");
    await save.click();
    await page.getByRole("button", { name: "Save here", exact: true }).click();
    await dialog.waitFor({ state: "hidden" });

    await page.getByRole("button", { name: "Add query", exact: true }).click();
    await sql.fill("SELECT 2 AS other_report FROM DUAL");
    await tree.getByRole("button", { name: `Rename ${original}`, exact: true }).click();
    assert.equal(await name.inputValue(), original);
    assert.ok(await name.evaluate((input) => document.activeElement === input));
    await name.fill(renamed);
    await name.press("Enter");
    await tree.getByRole("button", { name: `Rename ${renamed}`, exact: true }).waitFor();
    await tree.getByRole("button", { name: `Rename ${renamed}`, exact: true }).click();
    await name.fill("Discard this rename");
    await name.press("Escape");
    assert.equal(await name.inputValue(), renamed);

    await sql.fill(sqlWithTerminators);
    await save.click();
    await page.getByRole("button", { name: "Update open file", exact: true }).click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await name.inputValue(), renamed);
    await page.getByRole("button", { name: "Preview file tree", exact: true }).click();
    await page.getByText(`${renamed}.xlsx`, { exact: true }).waitFor();
    assert.equal(await sql.inputValue(), sqlWithTerminators);

    await page.getByLabel("Workflow name", { exact: true }).fill(workflow);
    await page.getByRole("button", { name: "Save workflow", exact: true }).click();
    await page.getByRole("status").getByText("Saved workflow.", { exact: true }).waitFor();
    await page.getByRole("button", { name: "New workflow", exact: true }).click();
    await page.getByLabel("Saved workflow", { exact: true }).selectOption({ label: workflow });
    await page.getByRole("button", { name: "Load", exact: true }).click();
    await page.getByRole("status").getByText("Workflow loaded.", { exact: true }).waitFor();
    assert.equal(await name.inputValue(), renamed);
    assert.equal(await sql.inputValue(), sqlWithTerminators);
});

test("The saved two-bind range mode keeps its single-execution report-date options", {
    skip: !(user && password && profile) && "Set fixture credentials and Oracle profile",
    timeout: 30_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");

    const dates = page.getByLabel("Date mode", { exact: true });
    const reportDate = page.getByLabel("Report date column", { exact: true });
    assert.equal(await reportDate.isVisible(), false);
    await dates.selectOption("range");
    assert.equal(await reportDate.inputValue(), "query");
    await page.getByLabel("Oracle SQL", { exact: true }).fill("SELECT :p_from_date REPORT_DATE, :p_to_date END_DATE FROM DUAL");
    await page.getByLabel("From date", { exact: true }).fill("2026-11-02");
    await page.getByLabel("To date", { exact: true }).fill("2026-11-03");

    const plan = page.getByRole("button", { name: "Preview file tree", exact: true });
    async function fieldInPreviewRequest() {
        const [response] = await Promise.all([
            page.waitForResponse((response) => new URL(response.url()).pathname === "/data-desk/plan/"),
            plan.click(),
        ]);
        assert.equal(response.status(), 200, await response.text());
        return response.request().postDataJSON().config.queries[0].include_report_date;
    }
    assert.equal(await fieldInPreviewRequest(), undefined);
    await reportDate.selectOption("include");
    await page.locator("#dataReportDateHelp").waitFor({ state: "visible" });
    assert.equal(await fieldInPreviewRequest(), true);
    await reportDate.selectOption("hide");
    assert.equal(await fieldInPreviewRequest(), false);
    const workflow = `Hide report date ${randomUUID().slice(0, 8)}`;
    await page.getByLabel("Workflow name", { exact: true }).fill(workflow);
    await page.getByRole("button", { name: "Save workflow", exact: true }).click();
    await page.getByRole("status").getByText("Saved workflow.", { exact: true }).waitFor();
    await page.getByRole("button", { name: "New workflow", exact: true }).click();
    await page.getByLabel("Saved workflow", { exact: true }).selectOption({ label: workflow });
    await page.getByRole("button", { name: "Load", exact: true }).click();
    await page.getByRole("status").getByText("Workflow loaded.", { exact: true }).waitFor();
    assert.equal(await reportDate.inputValue(), "hide");
});

test("From / To dates use a chosen daily bind, typed fixed binds, and a selectable file layout", {
    skip: !(user && password && profile) && "Set fixture credentials and Oracle profile",
    timeout: 40_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");
    await page.getByLabel("Oracle connection", { exact: true }).selectOption(profile);

    const suffix = randomUUID().slice(0, 8);
    const query = `Daily-bound-${suffix}`;
    const workflow = `Daily binds ${suffix}`;
    const sql = "SELECT :as_at as_of, :p_input amount, :p_input other_amount, :p_code code, ':ignored' note FROM dual -- :comment";
    const dates = page.getByLabel("Date mode", { exact: true });
    const reportFiles = page.getByLabel("Report files", { exact: true });
    const reportDate = page.getByLabel("Report date column", { exact: true });
    await dates.selectOption({ label: "From / To dates" });
    assert.equal(await dates.inputValue(), "daily");
    assert.equal(await reportFiles.inputValue(), "combined");
    await page.getByLabel("Query name", { exact: true }).fill(query);
    await page.getByLabel("Oracle SQL", { exact: true }).fill(sql);
    await page.getByLabel("From date", { exact: true }).fill("2026-11-02");
    await page.getByLabel("To date", { exact: true }).fill("2026-11-04");

    const [bindResponse] = await Promise.all([
        page.waitForResponse((response) => /\/data-desk\/[^/]*bind[^/]*\/$/.test(new URL(response.url()).pathname)),
        page.getByRole("button", { name: "Find binds in SQL", exact: true }).click(),
    ]);
    assert.equal(bindResponse.status(), 200, await bindResponse.text());
    await page.waitForFunction(() => [...document.querySelectorAll("[data-bind-name]")]
        .some((input) => input.value.replace(/^:/, "").toLowerCase() === "as_at"));
    const rows = page.locator(".data-bind-row");
    const names = rows.getByLabel("Bind name", { exact: true });
    const enteredNames = await names.evaluateAll((inputs) => inputs.map((input) => input.value.replace(/^:/, "").toLowerCase()));
    assert.deepEqual(enteredNames.slice().sort(), ["as_at", "p_code", "p_input"]);
    const dateRow = rows.nth(enteredNames.indexOf("as_at"));
    const numberRow = rows.nth(enteredNames.indexOf("p_input"));
    await dateRow.locator("[data-bind-purpose]").selectOption("report_date");
    await numberRow.locator("[data-bind-purpose]").selectOption("fixed");
    await numberRow.locator("[data-bind-type]").selectOption("number");
    await numberRow.getByLabel("Bind value", { exact: true }).fill("1");
    await rows.nth(enteredNames.indexOf("p_code")).getByRole("button", { name: "Remove bind", exact: true }).click();
    await page.getByRole("button", { name: "Add bind", exact: true }).click();
    const textRow = rows.last();
    await textRow.getByLabel("Bind name", { exact: true }).fill(":p_code");
    await textRow.locator("[data-bind-purpose]").selectOption("fixed");
    await textRow.locator("[data-bind-type]").selectOption("text");
    await textRow.getByLabel("Bind value", { exact: true }).fill("00017");

    async function preview() {
        const [response] = await Promise.all([
            page.waitForResponse((response) => new URL(response.url()).pathname === "/data-desk/plan/"),
            page.getByRole("button", { name: "Preview file tree", exact: true }).click(),
        ]);
        assert.equal(response.status(), 200, await response.text());
        return { files: (await response.json()).files, config: response.request().postDataJSON().config.queries[0] };
    }

    await reportDate.selectOption("include");
    const combined = await preview();
    assert.deepEqual(combined.files, [`${query}_2026-11-02_to_2026-11-04.xlsx`, "Reports.zip"]);
    assert.equal(combined.config.date_mode, "daily");
    assert.equal(combined.config.date_bind, "as_at");
    assert.equal(combined.config.include_report_date, true);
    assert.deepEqual(combined.config.binds, { p_input: 1, p_code: "00017" });

    await reportDate.selectOption("hide");
    await reportFiles.selectOption("separate");
    const separate = await preview();
    assert.equal(separate.config.include_report_date, false);
    assert.deepEqual(separate.files, ["02", "03", "04"].map((day) => `${query}_2026-11-${day}.xlsx`).concat("Reports.zip"));
    await page.getByLabel("Workflow name", { exact: true }).fill(workflow);
    await page.getByRole("button", { name: "Save workflow", exact: true }).click();
    await page.getByRole("status").getByText("Saved workflow.", { exact: true }).waitFor();
    await page.getByRole("button", { name: "New workflow", exact: true }).click();
    await page.getByLabel("Saved workflow", { exact: true }).selectOption({ label: workflow });
    await page.getByRole("button", { name: "Load", exact: true }).click();
    await page.getByRole("status").getByText("Workflow loaded.", { exact: true }).waitFor();
    assert.equal(await dates.inputValue(), "daily");
    assert.equal(await reportFiles.inputValue(), "separate");
    assert.equal(await reportDate.inputValue(), "hide");
    assert.deepEqual((await preview()).config, separate.config);
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
        "multiple typed bind rows fit the mobile viewport");
});

test("Data Desk imports a SQL tree, retains its output paths, and removes queries down to an empty batch", {
    skip: !(user && password) && "Set fixture credentials",
    timeout: 35_000,
}, async (t) => {
    const scratch = await mkdtemp(join(tmpdir(), "qc-data-desk-sql-tree-"));
    const rootName = "Monthly exports";
    const root = join(scratch, rootName);
    const domestic = join(root, "Domestic");
    const international = join(root, "International");
    const archived = join(international, "Archive");
    const directSql = "SELECT 1 AS PORTFOLIO FROM DUAL";
    const domesticSql = "SELECT 2 AS DOMESTIC_LEDGER FROM DUAL";
    const archivedSql = "SELECT 3 AS ARCHIVED_LEDGER FROM DUAL";
    const files = new Map([
        [join(root, "portfolio.SQL"), directSql],
        [join(domestic, "ledger.sql"), domesticSql],
        [join(archived, "ledger.sql"), Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(archivedSql, "utf16le")])],
        [join(root, "notes.txt"), "Only SQL files belong in the batch."],
    ]);
    t.after(async () => {
        for (const file of files.keys()) await unlink(file);
        for (const folder of [archived, international, domestic, root, scratch]) await rmdir(folder);
    });
    await mkdir(domestic, { recursive: true });
    await mkdir(archived, { recursive: true });
    await Promise.all([...files].map(([file, content]) => writeFile(file, content)));

    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");

    const tree = page.locator("#dataQueries");
    const rows = tree.locator(".data-query-row");
    const sql = page.getByLabel("Oracle SQL", { exact: true });
    const folder = page.getByLabel("Output folder", { exact: true });
    const importButton = page.getByRole("button", { name: "Import SQL folder", exact: true });
    const plan = page.getByRole("button", { name: "Preview file tree", exact: true });
    async function importFolder() {
        const [chooser] = await Promise.all([page.waitForEvent("filechooser"), importButton.click()]);
        await chooser.setFiles(root);
    }
    async function preview() {
        const [response] = await Promise.all([
            page.waitForResponse((entry) => new URL(entry.url()).pathname === "/data-desk/plan/"),
            plan.click(),
        ]);
        assert.equal(response.status(), 200, await response.text());
        return (await response.json()).files.sort();
    }

    await importFolder();
    await page.waitForFunction(() => document.querySelectorAll("#dataQueries .data-query-row").length === 3);
    const folderSummaries = await tree.locator("summary").allTextContents();
    for (const name of [rootName, "Domestic", "International", "Archive"]) {
        assert.ok(folderSummaries.some((value) => value.includes(name)), `${name} appears in the imported tree`);
    }
    await tree.getByRole("button", { name: /^portfolio\b/i }).click();
    assert.equal(await sql.inputValue(), directSql);
    assert.equal(await folder.inputValue(), rootName);
    const archivedGroup = tree.locator("summary").filter({ hasText: "Archive" }).locator("..");
    await archivedGroup.getByRole("button", { name: /^ledger\b/i }).click();
    assert.equal(await sql.inputValue(), archivedSql);
    assert.equal(await folder.inputValue(), `${rootName}/International/Archive`);
    const planned = [
        `${rootName}/Domestic/ledger.xlsx`, `${rootName}/International/Archive/ledger.xlsx`,
        `${rootName}/portfolio.xlsx`, "Reports.zip",
    ].sort();
    assert.deepEqual(await preview(), planned);

    await archivedGroup.getByRole("button", { name: "Remove ledger", exact: true }).click();
    assert.equal(await rows.count(), 2);
    assert.deepEqual(await preview(), planned.filter((file) => !file.includes("Archive")));
    await tree.getByRole("button", { name: "Remove portfolio", exact: true }).click();
    await page.getByRole("button", { name: "Remove query", exact: true }).click();
    assert.equal(await rows.count(), 0);
    assert.equal(await sql.isVisible(), false);
    assert.equal(await plan.isDisabled(), true);

    await page.getByRole("button", { name: "Add query", exact: true }).click();
    await sql.fill("SELECT 4 AS MANUAL_REPORT FROM DUAL");
    const manualName = await page.getByLabel("Query name", { exact: true }).inputValue();
    await importFolder();
    await page.waitForFunction(() => document.querySelectorAll("#dataQueries .data-query-row").length === 4);
    assert.deepEqual(await preview(), [...planned, `${manualName}.xlsx`].sort());
});

test("wide import previews and mappings stay bounded and submit selections from every page", {
    skip: !(user && password && profile && importFixture) && "Enable the isolated import fixture",
    timeout: 35_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");
    await page.getByLabel("Oracle connection", { exact: true }).selectOption(profile);
    await page.getByRole("button", { name: "Import data", exact: true }).click();
    const names = Array.from({length:1000}, (_, i) => "FIELD_" + String(i).padStart(4, "0"));
    await page.route("**/data-desk/target/", route => route.fulfill({ json: {
        columns:names.map(name => ({name, data_type:"VARCHAR2", required:false})),
    } }));
    const csv = names.join(",") + "\n" + ("x,".repeat(999) + "x\n").repeat(20);
    await page.getByLabel("Upload data file").setInputFiles({
        name:"Wide.csv", mimeType:"text/csv", buffer:Buffer.from(csv),
    });
    const [preview] = await Promise.all([
        page.waitForResponse(res => new URL(res.url()).pathname === "/data-desk/preview/"),
        page.locator("#dataPreview").click(),
    ]);
    assert.equal(preview.status(), 200, (await preview.text()).slice(0, 350));
    assert.deepEqual((await preview.json()).columns, names);
    await page.locator("#dataPreview:enabled").waitFor();
    assert.equal(await page.locator("#dataPreviewTable th").first().textContent(), names[0],
        await page.locator("#dataDeskStatus").textContent());
    await page.locator("#dataPreviewPages").getByRole("button", {name:"Next columns"}).click();
    assert.equal(await page.locator("#dataPreviewTable th").first().textContent(), names[50]);
    await page.locator("#dataTargetTable").fill("TRREPS.IMPORT_WIDE");
    await page.locator("#dataInspectTable").click();
    const first = page.getByLabel("Source for " + names[0], {exact:true});
    await first.waitFor();
    assert.equal(await page.locator("#dataPreviewTable td").count(), 1000);
    assert.ok(await page.locator("#dataMapping option").count() <= 50);
    await first.focus();
    assert.equal(await first.locator("option").count(), 1001);
    await first.selectOption("");
    await page.locator("#dataMappingPages").getByRole("button", {name:"Next columns"}).click();
    const filter = page.getByLabel("Filter target columns");
    await filter.fill(names[999]);
    const last = page.getByLabel("Source for " + names[999], {exact:true});
    await last.focus();
    await last.selectOption(names[0]);
    await filter.fill("");
    assert.equal(await first.inputValue(), "");
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    page.once("dialog", dialog => dialog.accept());
    const [response] = await Promise.all([
        page.waitForResponse(res => new URL(res.url()).pathname === "/data-desk/jobs/" && res.request().method() === "POST"),
        page.locator("#dataQueueImport").click(),
    ]);
    assert.equal(response.status(), 201, await response.text());
    const job = await response.json();
    assert.equal(Object.keys(job.config.mapping).length, 999);
    assert.equal(job.config.mapping[names[999]], names[0]);
    assert.equal(job.config.mapping[names[500]], names[500]);
    const row = page.locator(`[data-job-id="${job.id}"]`);
    await row.getByRole("button", {name:"Cancel",exact:true}).click();
    await row.getByText("cancelled", {exact:true}).waitFor();
    assert.deepEqual(errors, []);
});

test("Data Desk previews a CSV, resets mappings for a new target, and queues the chosen columns", {
    skip: !(user && password && profile && importFixture) && "Enable the isolated import fixture",
    timeout: 30_000,
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.setDefaultTimeout(8000);
    await page.goto(`${app}/data-desk/`);
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/data-desk/");
    await page.getByLabel("Oracle connection", { exact: true }).selectOption(profile);
    await page.getByRole("button", { name: "Import data", exact: true }).click();
    const filename = `Import-${randomUUID().slice(0, 8)}.csv`;
    await page.getByLabel("Upload data file").setInputFiles({
        name: filename, mimeType: "text/csv", buffer: Buffer.from("ACCOUNT_ID,LABEL,COMMENTS\n00017,Account one,Skip this\n"),
    });
    const [preview] = await Promise.all([
        page.waitForResponse((response) => new URL(response.url()).pathname === "/data-desk/preview/"),
        page.getByRole("button", { name: "Preview file", exact: true }).click(),
    ]);
    assert.equal(preview.status(), 200, await preview.text());
    await page.getByRole("cell", { name: "00017", exact: true }).waitFor();

    const table = page.getByLabel("Target table", { exact: true });
    const inspect = page.getByRole("button", { name: "Load target columns", exact: true });
    await table.fill("TRREPS.IMPORT_SOURCE");
    await inspect.click();
    await page.getByLabel("Source for COMMENTS", { exact: true }).waitFor();
    assert.equal(await page.getByLabel("Source for COMMENTS", { exact: true }).inputValue(), "COMMENTS");
    await table.fill("TRREPS.IMPORT_NEW");
    await inspect.click();
    const account = page.getByLabel("Source for ACCOUNT_ID", { exact: true });
    const label = page.getByLabel("Source for LABEL", { exact: true });
    await label.waitFor();
    assert.equal(await account.inputValue(), "ACCOUNT_ID");
    assert.equal(await page.getByLabel("Source for COMMENTS", { exact: true }).count(), 0);

    const queue = page.getByRole("button", { name: "Queue import", exact: true });
    await label.selectOption("ACCOUNT_ID");
    await queue.click();
    await page.getByRole("status").getByText("Map each source column only once.", { exact: true }).waitFor();
    await label.selectOption("");
    page.once("dialog", (dialog) => dialog.accept());
    const [response] = await Promise.all([
        page.waitForResponse((response) => new URL(response.url()).pathname === "/data-desk/jobs/" && response.request().method() === "POST"),
        queue.click(),
    ]);
    assert.equal(response.status(), 201);
    const job = await response.json();
    assert.deepEqual(job.config.mapping, { ACCOUNT_ID: "ACCOUNT_ID" });
    assert.deepEqual(job.config.source_columns, ["ACCOUNT_ID", "LABEL", "COMMENTS"]);
    const row = page.locator(".data-job").filter({ hasText: filename });
    await row.getByRole("button", { name: "Cancel", exact: true }).click();
    await row.getByText("cancelled", { exact: true }).waitFor();
    assert.deepEqual(errors, []);
});
