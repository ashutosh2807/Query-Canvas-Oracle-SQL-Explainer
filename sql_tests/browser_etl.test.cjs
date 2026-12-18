// Run against an isolated local QueryCanvas server with an ETL manager account.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";
const username = process.env.QUERYCANVAS_ETL_TEST_USER;
const password = process.env.QUERYCANVAS_ETL_TEST_PASSWORD;
const profile = process.env.QUERYCANVAS_ETL_TEST_PROFILE || "fixture";

test("dated dashboard, nested function blocks, revisions, schedules, runs and recent views", {
    skip: !username || !password ? "Set isolated ETL test account credentials" : false,
    timeout: 45000
}, async (t) => {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(app + "/login");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/dashboard");

    const dashboard = await page.goto(app + "/flow-manager/");
    assert.equal(dashboard.status(), 200);
    await page.getByRole("navigation", { name: "Report date" }).getByRole("link", { name: "Yesterday", exact: true }).click();
    await page.waitForURL("**/flow-manager/?date=*&tab=runs");
    await page.getByLabel("Go to report date").fill("2026-11-24");
    await page.getByRole("button", { name: "Go", exact: true }).click();
    assert.equal(new URL(page.url()).searchParams.get("date"), "2026-11-24");

    await page.getByRole("link", { name: "New workflow" }).click();
    const name = "Excel export " + randomUUID().slice(0, 8);
    const query = "INSERT INTO APP.FLOW_XLSX_OUT (REPORT_DATE, TOTAL)\nSELECT :p_repdt, 2 FROM dual";
    const queryName = `${name}.sql`;
    await page.getByLabel("Workflow name").fill(name);
    await page.getByLabel("Oracle profile").selectOption(profile);
    await page.getByLabel("Add a workflow block").selectOption("loop");
    await page.getByRole("button", { name: "Add block", exact: true }).first().click();
    await page.getByLabel("Add a block to Loop body").selectOption("call_function");
    await page.getByRole("button", { name: "Add block to Loop body" }).click();
    await page.getByLabel("Oracle routine").fill("APP.AS_XLSX.GET_FILE");
    await page.getByLabel("Return type").selectOption("blob");
    await page.getByLabel("Output variable").fill("workbook");
    await page.getByLabel("BLOB download filename").fill("daily.xlsx");

    await page.route("**/flow-manager/api/metadata/", (route) => route.fulfill({ json: {
        status: "succeeded", columns: ["REPORT_DATE", "TOTAL"].map((name) => ({ name, identifier: name }))
    } }));
    await page.getByLabel("Add a workflow block").selectOption("insert");
    await page.getByRole("button", { name: "Add block", exact: true }).first().click();
    await page.getByText("Map Oracle columns", { exact: true }).click();
    await page.getByLabel("Destination table").fill("APP.FLOW_XLSX_OUT");
    await page.getByLabel("Map from").selectOption("query");
    await page.getByLabel("Source SELECT").fill("SELECT :p_repdt AS report_date, 1 AS total FROM dual");
    await page.getByRole("button", { name: "Get columns" }).click();
    await page.getByLabel("REPORT_DATE", { exact: true }).fill("REPORT_DATE");
    await page.getByLabel("TOTAL", { exact: true }).fill("TOTAL");
    await page.getByRole("button", { name: "Use mapped SELECT" }).click();
    await page.getByText("Mapped SELECT → APP.FLOW_XLSX_OUT", { exact: true }).waitFor();

    await page.getByRole("button", { name: "Publish workflow" }).click();
    await page.waitForURL(/\/flow-manager\/designer\/[a-f0-9-]+\//i);
    const workflowUrl = page.url();
    await page.getByRole("button", { name: /Oracle function/ }).click();
    assert.equal(await page.getByLabel("Oracle routine").inputValue(), "APP.AS_XLSX.GET_FILE");
    assert.equal(await page.getByLabel("Return type").inputValue(), "blob");
    assert.equal(await page.getByLabel("BLOB download filename").inputValue(), "daily.xlsx");

    await page.getByLabel("Block name").fill("Publish Excel workbook");
    await page.locator('.etl-step-card[data-kind="insert"]').click();
    assert.match(await page.getByLabel("Oracle SQL", { exact: true }).inputValue(), /INSERT INTO "APP"\."FLOW_XLSX_OUT"/);
    await page.getByRole("button", { name: "Switch to manual SQL" }).click();
    await page.getByLabel("Oracle SQL", { exact: true }).fill(query);
    await page.getByRole("button", { name: "Save SQL to Drive", exact: true }).click();
    await page.locator("#driveDocumentName").fill(queryName);
    await page.locator("#driveDocumentSave").click();
    await page.locator("#driveDocumentDialog").waitFor({ state: "hidden" });
    await page.getByLabel("Oracle SQL", { exact: true }).fill("SELECT 1 FROM dual");
    await page.getByRole("button", { name: "Open SQL from Drive", exact: true }).click();
    await page.locator("#driveDocumentEntries button").filter({ hasText: queryName }).click();
    await page.locator("#driveDocumentDialog").waitFor({ state: "hidden" });
    assert.equal(await page.getByLabel("Oracle SQL", { exact: true }).inputValue(), query);
    await page.locator(".sql-line-numbers").filter({ hasText: "2" }).first().waitFor();
    const revisionLoaded = page.waitForNavigation();
    await page.getByRole("button", { name: "Publish workflow" }).click();
    await revisionLoaded;
    await page.getByText("Published v2", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Compare versions" }).click();
    await page.getByText("modified: Publish Excel workbook", { exact: true }).waitFor();
    await page.getByText("modified: Insert", { exact: true }).click();
    await page.getByText("+SELECT :p_repdt, 2 FROM dual", { exact: true }).waitFor();

    await page.getByRole("button", { name: "Dependencies", exact: true }).click();
    await page.getByLabel("Workflow dependency graph").waitFor();
    await page.getByText("Dependency list", { exact: true }).click();
    await page.getByText(/APP\.AS_XLSX\.GET_FILE/).first().waitFor();

    await page.getByRole("button", { name: "Run & schedule" }).click();
    const runDialog = page.getByRole("dialog", { name: "Run & schedule" });
    await runDialog.getByLabel("Local time").fill("06:30");
    await runDialog.getByRole("button", { name: "Save schedule" }).click();
    await runDialog.getByText("Schedule saved.", { exact: true }).waitFor();
    await runDialog.getByLabel("Report date", { exact: true }).fill("2026-11-24");
    await runDialog.getByRole("button", { name: "Run workflow", exact: true }).click();
    await page.waitForURL(/\/flow-manager\/runs\/[a-f0-9-]+\//i);
    const originalRun = new URL(page.url()).pathname;
    await page.locator("#etlRunStatus").getByText("Queued", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Cancel run" }).click();
    await page.locator("#etlRunStatus").getByText("Cancelled", { exact: true }).waitFor();
    await page.getByRole("link", { name: "Run timeline" }).click();
    assert.equal(new URL(page.url()).searchParams.get("date"), "2026-11-24");
    await page.getByRole("row").filter({ hasText: name }).getByText("Cancelled", { exact: true }).waitFor();

    await page.getByRole("link", { name: `Re-run ${name}`, exact: true }).click();
    assert.equal(await page.getByRole("link", { name: "original run" }).getAttribute("href"), originalRun);
    await page.getByRole("button", { name: "Queue re-run", exact: true }).click();
    await page.locator("#etlRunStatus").getByText("Queued", { exact: true }).waitFor();
    const newestRun = new URL(page.url()).pathname;
    assert.notEqual(newestRun, originalRun);
    await page.getByRole("link", { name: "Run timeline" }).click();
    assert.equal(await page.getByRole("row").filter({ hasText: name }).count(), 1);
    assert.equal(await page.getByRole("link", { name, exact: true }).getAttribute("href"), newestRun);
    await page.getByRole("link", { name: `History for ${name}`, exact: true }).click();
    await page.getByRole("heading", { name: `Run history · ${name}` }).waitFor();
    const attempts = await page.getByRole("link", { name, exact: true }).evaluateAll(links => links.map(link => link.getAttribute("href")));
    assert.deepEqual(attempts, [newestRun, originalRun]);

    await page.getByRole("link", { name: "Data lineage", exact: true }).click();
    await page.getByText("APP.FLOW_XLSX_OUT", { exact: true }).first().waitFor();

    await page.goto(app + "/flow-manager/?tab=recent");
    const recent = page.getByRole("link", { name, exact: true });
    assert.ok(await recent.isVisible());
    assert.equal(new URL(await recent.getAttribute("href"), app).href, workflowUrl);
    assert.deepEqual(errors, [], "No uncaught browser errors");
});
