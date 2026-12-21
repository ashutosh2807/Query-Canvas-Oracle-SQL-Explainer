// Run against a temporary QueryCanvas server and a fixture admin account.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";
const user = process.env.QUERYCANVAS_PROCEDURE_TEST_USER;
const password = process.env.QUERYCANVAS_PROCEDURE_TEST_PASSWORD;

test("admins trace tables first and open source evidence without leaving the graph", {
    skip: !user || !password ? "Set isolated Procedure Workbench test credentials" : false,
    timeout: 45_000
}, async (t) => {
    const suffix = randomUUID().slice(0, 8);
    const specName = `refresh-${suffix}.pks`;
    const bodyName = `refresh-${suffix}.pkb`;
    const stageName = `stage-${suffix}.prc`;
    const callerName = `refresh-all-${suffix}.prc`;
    const sources = {
        [specName]: "CREATE PACKAGE trreps.refresh_jobs AS\n  PROCEDURE copy_accounts;\nEND;\n/",
        [bodyName]: "CREATE PACKAGE BODY trreps.refresh_jobs AS\n  PROCEDURE copy_accounts IS\n  BEGIN\n    INSERT INTO target_accounts (id) SELECT id FROM source_accounts;\n  END;\nEND;\n/",
        [stageName]: "CREATE PROCEDURE load_accounts IS\nBEGIN\n  INSERT INTO trreps.source_accounts (id) SELECT id FROM staging.raw_accounts;\nEND;\n/",
        [callerName]: "CREATE PROCEDURE trreps.refresh_all IS\nBEGIN\n  DBMS_OUTPUT.PUT_LINE('Start');\n  trreps.refresh_jobs.copy_accounts;\n  DBMS_OUTPUT.PUT_LINE('Done');\nEND;\n/"
    };
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.setDefaultTimeout(7000);
    await page.goto(`${app}/procedures/`);
    assert.equal(new URL(page.url()).pathname, "/login");
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/procedures/");
    const editor = page.locator("#procedureSource");
    const sourceDrawer = page.locator("#procedureAnalyzeForm");
    const hideSource = page.getByRole("button", { name: "Hide source editor", exact: true });
    const explorerViews = page.locator("[aria-label='Explorer views']");
    const explore = page.locator("#procedureFiles");
    const routines = page.locator("#procedureRoutines");
    const tableSearch = page.locator("#procedureTableSearch");
    const tableList = page.locator("#procedureTables");
    const results = page.locator("#procedureResults");
    const status = page.locator("#procedureStatus");
    const dialog = page.locator("#driveDocumentDialog");
    const graphCanvas = page.locator("#procedureGraphCanvas");
    const nodePicker = page.getByLabel("Inspect graph node");
    const graphInspector = page.locator("#procedureGraphInspector");

    await sourceDrawer.waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "Source editor", exact: true }).click();
    await sourceDrawer.waitFor({ state: "visible" });
    await hideSource.click();
    await sourceDrawer.waitFor({ state: "hidden" });

    await page.locator("#procedureLocalFiles").setInputFiles(Object.entries(sources)
        .map(([name, code]) => ({ name, mimeType: "text/plain", buffer: Buffer.from(code) })));
    await status.getByText("Opened 4 of 4 files.").waitFor();
    await explorerViews.getByRole("button", { name: "Sources", exact: true }).click();
    for (const name of Object.keys(sources)) {
        await explore.getByRole("button", { name: new RegExp(`^${name.replaceAll(".", "\\.")}`) }).click();
        await page.locator("#procedureSaveDrive").click();
        await page.locator("#driveDocumentSave").click();
        await dialog.waitFor({ state: "hidden" });
        assert.equal(await page.locator("#procedureFileName").inputValue(), name);
    }

    await page.locator("#procedureAnalyzeButton").click();
    await status.getByText("Workspace analyzed.").waitFor();
    assert.match(await page.locator("#procedureSummary").textContent(), /4 files · 4 routines · 3 objects/);
    await graphCanvas.waitFor({ state: "visible" });
    assert.equal(await graphCanvas.evaluate((canvas) => Boolean(canvas.compareDocumentPosition(
        document.querySelector("#procedureAnalyzeForm")
    ) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
    await explorerViews.getByRole("button", { name: "Routines", exact: true }).click();
    await routines.getByRole("button", { name: /TRREPS\.REFRESH_ALL/ }).click();
    await page.getByRole("button", { name: "Call graph", exact: true }).click();
    assert.equal(await graphCanvas.getAttribute("data-edges"), "2");
    await nodePicker.selectOption({ label: "Oracle-supplied routine · DBMS_OUTPUT.PUT_LINE" });
    await graphInspector.getByText("This routine is part of an Oracle-supplied package.").waitFor();
    await graphInspector.getByRole("button", { name: `${callerName}:3`, exact: true }).waitFor();
    await graphInspector.getByRole("button", { name: `${callerName}:5`, exact: true }).click();
    assert.match(await editor.evaluate((input) => input.value.slice(input.selectionStart, input.selectionEnd)), /PUT_LINE\('Done'\)/);
    await nodePicker.selectOption({ label: "PROCEDURE · TRREPS.REFRESH_JOBS.COPY_ACCOUNTS" });
    await graphInspector.getByRole("button", { name: "Explain routine", exact: true }).click();
    await graphInspector.getByRole("button", { name: `${specName}:2`, exact: true }).waitFor();
    await nodePicker.selectOption({ label: "Line 4 · INSERT" });
    await graphInspector.getByRole("button", { name: `${bodyName}:4`, exact: true }).click();
    assert.equal(await page.locator("#procedureFileName").inputValue(), bodyName);
    assert.match(await editor.evaluate((input) => input.value.slice(input.selectionStart, input.selectionEnd)), /INSERT INTO/);
    const [graph] = await Promise.all([page.waitForEvent("popup"), graphInspector.getByRole("button", { name: "View SQL graph" }).click()]);
    await graph.locator("#analysisData").waitFor({ state: "attached" });
    assert.match(await graph.locator("#analysisData").textContent(), /source_accounts/i);
    await graph.close();

    const updated = sources[bodyName].replace("FROM source_accounts", "FROM trreps.source_accounts");
    await editor.fill(updated);
    assert.match(await results.textContent(), /Analyze the workspace again/);
    await page.locator("#procedureSaveDrive").click();
    await page.locator("#driveDocumentReplace").click();
    await dialog.waitFor({ state: "hidden" });
    await page.reload();
    await status.getByText("Opened 4 files from Drive.").waitFor();
    await explorerViews.getByRole("button", { name: "Sources", exact: true }).click();
    await explore.getByRole("button", { name: bodyName, exact: true }).click();
    assert.equal(await editor.inputValue(), updated);
    await page.locator("#procedureAnalyzeButton").click();
    await status.getByText("Workspace analyzed.").waitFor();
    assert.equal(await page.getByRole("button", { name: "Table lineage", exact: true }).getAttribute("aria-pressed"), "true");
    await explorerViews.getByRole("button", { name: "Tables", exact: true }).click();
    await tableSearch.fill("target_accounts");
    const targetRow = tableList.locator('[data-table-name="TRREPS.TARGET_ACCOUNTS"]');
    assert.equal(await tableList.getByRole("button").count(), 1);
    assert.match(await targetRow.textContent(), /1 writes?/i);
    await tableSearch.press("Enter");
    assert.equal(await graphCanvas.getAttribute("aria-label"), "TRREPS.TARGET_ACCOUNTS");
    assert.equal(await graphCanvas.getAttribute("data-edges"), "4");
    assert.equal(await graphCanvas.locator("canvas").count() > 0, true);
    await page.locator('[data-procedure-view="explain"]').click();
    const explain = results.locator(".lineage-explainer");
    await explain.locator(".le-answer").filter({hasText:"1 INSERT"}).waitFor();
    assert.match(await explain.textContent(), /REFRESH_JOBS\.COPY_ACCOUNTS/);
    await explain.getByRole("button", {name:"Where does it start?"}).click();
    await explain.locator(".le-path").filter({hasText:"STAGING.RAW_ACCOUNTS"}).waitFor();
    assert.match(await explain.locator(".le-path").textContent(), /SOURCE_ACCOUNTS.*TARGET_ACCOUNTS/);
    const question = explain.getByLabel("Object name or lineage question");
    await question.fill("Where does ID in TRREPS.TARGET_ACCOUNTS come from?");
    await question.press("Enter");
    await explain.locator(".le-columns").filter({hasText:/source_accounts\.id/i}).waitFor();
    await explain.getByRole("button", {name:bodyName + " · line 4"}).click();
    assert.match(await editor.evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd)), /INSERT INTO/);
    await hideSource.click();
    await explain.getByRole("button", {name:"View graph", exact:true}).click();
    assert.equal(await graphCanvas.getAttribute("aria-label"), "TRREPS.TARGET_ACCOUNTS");
    await explorerViews.getByRole("button", { name: "Sources", exact: true }).click();
    await explorerViews.getByRole("button", { name: "Tables", exact: true }).click();
    assert.equal(await tableSearch.inputValue(), "target_accounts");
    const detailsToggle = page.locator("#procedureToggleDetails");
    await detailsToggle.click();
    await graphInspector.waitFor({ state: "hidden" });
    await detailsToggle.click();
    await graphInspector.waitFor({ state: "visible" });
    if (await sourceDrawer.isVisible()) await hideSource.click();
    await sourceDrawer.waitFor({ state: "hidden" });
    await nodePicker.selectOption({ label: "Foreign schema · STAGING.RAW_ACCOUNTS" });
    assert.equal(await graphInspector.getByRole("button", { name: "Trace this table" }).count(), 0);
    await nodePicker.selectOption({ label: "INSERT · Line 3 · LOAD_ACCOUNTS" });
    await graphInspector.getByRole("button", { name: `${stageName}:3`, exact: true }).click();
    await sourceDrawer.waitFor({ state: "visible" });
    assert.match(await editor.evaluate((input) => input.value.slice(input.selectionStart, input.selectionEnd)), /INSERT INTO trreps.source_accounts/);
    await hideSource.click();
    await sourceDrawer.waitFor({ state: "hidden" });
    assert.equal(await graphCanvas.getAttribute("aria-label"), "TRREPS.TARGET_ACCOUNTS");
    const upstreamAccounts = nodePicker.locator("option").filter({ hasText: / · TRREPS\.SOURCE_ACCOUNTS$/ });
    await nodePicker.selectOption(await upstreamAccounts.getAttribute("value"));
    await graphInspector.getByRole("button", { name: "Trace this table" }).click();
    assert.equal(await graphCanvas.getAttribute("aria-label"), "TRREPS.SOURCE_ACCOUNTS");
    assert.equal(await tableSearch.inputValue(), "target_accounts");

    const diagnosticMessage = "Wildcard columns require source metadata.";
    const diagnosticsRoute = async (route) => {
        const response = await route.fetch();
        const data = await response.json();
        const { id } = route.request().postDataJSON().files.find((file) => file.name === stageName);
        const location = { file_id: id, file_name: stageName };
        const diagnostics = [
            { ...location, line: 2, code: "unexpanded_star", severity: "info", message: diagnosticMessage },
            { ...location, line: 3, code: "unexpanded_star", severity: "info", message: diagnosticMessage },
            { ...location, line: 4, message: "The workspace does not include a definition for this call." },
        ];
        const stage = data.routines.find((routine) => routine.file_id === id);
        stage.steps.find((step) => step.kind === "INSERT").notes = [diagnosticMessage];
        await route.fulfill({ response, json: { ...data, diagnostics } });
    };
    await page.route("**/procedures/analyze/", diagnosticsRoute);
    await page.locator("#procedureAnalyzeButton").click();
    await page.getByRole("button", { name: "Review 1 warning", exact: true }).click();
    const warnings = results.getByRole("region", { name: "Warnings" });
    await warnings.getByRole("button", { name: `${stageName}:4`, exact: true }).waitFor();
    const notes = results.getByRole("region", { name: "Column lineage notes" });
    assert.equal(await notes.getByText(diagnosticMessage, { exact: true }).count(), 1);
    await notes.getByRole("button", { name: `${stageName}:2`, exact: true }).waitFor();
    await notes.getByRole("button", { name: `${stageName}:3`, exact: true }).click();
    assert.match(await editor.evaluate((input) => input.value.slice(input.selectionStart, input.selectionEnd)), /INSERT INTO trreps.source_accounts/);
    await page.getByRole("button", { name: "Table lineage", exact: true }).click();
    await nodePicker.selectOption({ label: "INSERT · Line 3 · LOAD_ACCOUNTS" });
    await graphInspector.locator(".procedure-inspector-context").filter({ hasText: diagnosticMessage }).waitFor();
    await page.unroute("**/procedures/analyze/", diagnosticsRoute);

    const catalogProfile = process.env.QUERYCANVAS_PROCEDURE_CATALOG_FIXTURE;
    if (catalogProfile) {
        const files = Object.entries(sources).map(([name, source], index) => ({ id: `catalog:${index + 1}`, name, source }));
        const loadedAt = "2026-12-04T09:00:00Z";
        const requests = [];
        let discoveries = 0;
        await page.route("**/procedures/schemas/?*", async (route) => {
            discoveries++;
            assert.equal(new URL(route.request().url()).searchParams.get("oracle_profile"), catalogProfile);
            const owners = ["TRREPS", "STAGING", "OTHER", ...Array.from({ length: 240 }, (_, i) => "OWNER_" + i)];
            await route.fulfill({ json: { current_schema: "TRREPS", schemas: ["SYS","ORDPLUGINS", ...owners],
                system_schemas: ["SYS","ORDPLUGINS"] } });
        });
        await page.route("**/procedures/analyze/", async (route) => {
            requests.push(route.request().postDataJSON());
            const response = await route.fetch({ postData: { files } });
            assert.equal(response.ok(), true);
            const catalog = { files, warnings: [], loaded_at: loadedAt, cached: requests.length === 2 || requests.length === 4 };
            if (requests.length === 4) catalog.refresh_error = "The Oracle connection is unavailable.";
            const analyzed = await response.json();
            analyzed.tables.push(
                { name: "TRREPS.Z_ACCOUNT_VIEW", object_type: "VIEW", from_catalog: true,
                    definition: "SELECT * FROM Z_ACCOUNT_SYNONYM", object_dependencies: [
                        { name: "TRREPS.Z_ACCOUNT_SYNONYM", kind: "view", source: "definition" },
                    ] },
                { name: "TRREPS.Z_ACCOUNT_SYNONYM", object_type: "SYNONYM", from_catalog: true, object_dependencies: [
                    { name: "STAGING.ARCHIVE_ACCOUNTS", kind: "synonym", source: "catalog" },
                ] },
                { name: "STAGING.ARCHIVE_ACCOUNTS", object_type: "TABLE", from_catalog: true },
            );
            analyzed.summary.tables = analyzed.tables.length;
            await route.fulfill({ response, json: { ...analyzed, catalog, schemas: requests.at(-1).schemas,
                oracle_profile: catalogProfile } });
        });
        await page.getByLabel("Oracle connection").selectOption(catalogProfile);
        const loadCatalog = page.getByRole("button", { name: "Load catalog", exact: true });
        const refreshCatalog = page.getByRole("button", { name: "Refresh", exact: true });
        const snapshotState = page.locator("#procedureCatalogState");
        const picker = page.locator("#procedureChooseSchemas");
        const schemas = page.getByRole("dialog", { name: "Choose schemas" });
        assert.equal(await loadCatalog.isDisabled(), true);
        await picker.click();
        const current = schemas.getByRole("checkbox", { name: /TRREPS/ });
        await current.waitFor();
        assert.equal(await current.isChecked(), true);
        await current.uncheck();
        const apply = schemas.getByRole("button", { name: "Use selection" });
        assert.equal(await apply.isDisabled(), true);
        await current.check();
        await apply.click();
        assert.equal(requests.length, 0);
        await loadCatalog.click();
        await status.getByText("Loaded from Oracle · 4 source files · 4 objects").waitFor();
        assert.match(await snapshotState.textContent(), /^Oracle snapshot · /);
        await loadCatalog.click();
        await status.getByText("Loaded from cache · 4 source files · 4 objects").waitFor();
        assert.match(await snapshotState.textContent(), /^Cached snapshot · /);
        await refreshCatalog.click();
        await status.getByText("Loaded from Oracle · 4 source files · 4 objects").waitFor();
        await refreshCatalog.click();
        await status.getByText("Refresh failed. Showing the previous snapshot. The Oracle connection is unavailable.").waitFor();
        assert.deepEqual(requests, [
            { oracle_profile: catalogProfile, schemas: ["TRREPS"] }, { oracle_profile: catalogProfile, schemas: ["TRREPS"] },
            { oracle_profile: catalogProfile, schemas: ["TRREPS"], refresh_catalog: true },
            { oracle_profile: catalogProfile, schemas: ["TRREPS"], refresh_catalog: true },
        ]);
        assert.equal(await graphCanvas.getAttribute("aria-label"), "TRREPS.SOURCE_ACCOUNTS");
        await nodePicker.selectOption({ label: "INSERT · Line 3 · LOAD_ACCOUNTS" });
        await graphInspector.getByRole("button", { name: `${stageName}:3`, exact: true }).click();
        assert.equal(await editor.evaluate((input) => input.readOnly), true);
        await page.getByRole("button", { name: "Save copy to Drive" }).waitFor();

        await page.getByLabel("Focus table").selectOption("TRREPS.Z_ACCOUNT_VIEW");
        assert.equal(await graphCanvas.getAttribute("data-edges"), "2");
        await graphInspector.getByText("Oracle object definition", { exact: true }).click();
        await graphInspector.getByText("SELECT * FROM Z_ACCOUNT_SYNONYM", { exact: true }).waitFor();
        await nodePicker.selectOption({ label: "SYNONYM · TRREPS.Z_ACCOUNT_SYNONYM" });
        await graphInspector.getByRole("button", { name: "Trace this object", exact: true }).waitFor();
        await nodePicker.selectOption({ label: "Foreign schema · STAGING.ARCHIVE_ACCOUNTS" });
        await graphInspector.getByText("Upstream tracing stops here at the TRREPS boundary.").waitFor();
        assert.equal(discoveries, 1);
        await picker.click();
        await schemas.getByRole("searchbox").fill("stag");
        await schemas.getByRole("checkbox", { name: /STAGING/ }).check();
        await schemas.getByRole("button", { name: "Cancel" }).click();
        assert.doesNotMatch(await picker.textContent(), /STAGING/);
        await picker.click();
        await schemas.getByRole("checkbox", { name: /STAGING/ }).check();
        await apply.click();
        assert.equal(await snapshotState.isVisible(), false);
        assert.equal(await graphCanvas.count(), 0);
        await loadCatalog.click();
        await tableList.getByText("STAGING.ARCHIVE_ACCOUNTS").waitFor();
        assert.deepEqual(requests.at(-1).schemas, ["TRREPS", "STAGING"]);
        await page.getByLabel("Focus table").selectOption("TRREPS.Z_ACCOUNT_VIEW");
        assert.equal(await nodePicker.locator("option").filter({hasText: "Foreign schema · STAGING.ARCHIVE_ACCOUNTS"}).count(), 0);
        assert.equal(discoveries, 1, "Reopening the picker should reuse the visible schema list");
        await picker.click();
        await schemas.getByRole("button", { name: "Reload list" }).click();
        await schemas.getByRole("checkbox", { name: /STAGING/ }).waitFor();
        assert.equal(discoveries, 2);
        await page.keyboard.press("Escape");
    }

    await page.setViewportSize({ width: 390, height: 844 });
    await explorerViews.getByRole("button", { name: "Tables", exact: true }).click();
    await tableSearch.fill("target_accounts");
    await targetRow.click();
    assert.equal(await graphCanvas.getAttribute("aria-label"), "TRREPS.TARGET_ACCOUNTS");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true,
        "The mobile workbench fits its viewport");
    if (catalogProfile) {
        const profile = page.locator("#procedureOracleProfile");
        const other = (await profile.locator("option").allTextContents()).find(name => name !== catalogProfile);
        if (other) {
            await profile.selectOption(other);
            assert.equal(await page.locator("#procedureAnalyzeCatalog").isDisabled(), true);
            assert.equal(await graphCanvas.count(), 0);
            await profile.selectOption(catalogProfile);
            assert.equal(await page.locator("#procedureChosenSchemas").textContent(), "TRREPS, STAGING");
        }
        await page.reload();
        await page.locator("#procedureOracleProfile").selectOption(catalogProfile);
        assert.equal(await page.locator("#procedureChosenSchemas").textContent(), "TRREPS, STAGING");

        const picker = page.locator("#procedureChooseSchemas");
        const dialog = page.getByRole("dialog", { name: "Choose schemas" });
        const selectAll = dialog.getByRole("button", { name: "Select all", exact: true });
        const apply = dialog.getByRole("button", { name: "Use selection" });
        const count = dialog.locator("#procedureSchemaCount");
        const last = dialog.getByRole("checkbox", { name: "OWNER_239", exact: true });
        const selection = () => page.evaluate(() => ({
            all: window.QueryCanvasProcedureSchemas.allSelected,
            names: window.QueryCanvasProcedureSchemas.selected
        }));
        await picker.click();
        await selectAll.waitFor();
        const systems = dialog.getByRole("checkbox", { name: /Include system schemas/ });
        await dialog.getByRole("checkbox", { name: /STAGING/ }).waitFor();
        assert.equal(await dialog.getByText("SYS", {exact:true}).count(),0);
        await systems.check();
        await dialog.getByRole("checkbox", { name: /ORDPLUGINS/ }).check();
        await systems.uncheck();
        await dialog.getByRole("button", { name: "Next page" }).click();
        await last.waitFor();
        await dialog.getByRole("searchbox").fill("owner_239");
        await selectAll.click();
        assert.equal(await last.isChecked(), true);
        assert.match(await count.textContent(), /243 of 243/);
        await apply.click();
        const all = await selection();
        assert.equal(all.all, true);
        assert.equal(all.names.length, 243);
        assert.ok(!all.names.includes("SYS") && !all.names.includes("ORDPLUGINS"));
        assert.equal(all.names.at(-1), "OWNER_239");
        assert.match(await picker.textContent(), /All schemas/);
        assert.equal(await page.locator("#procedureCatalogMode").inputValue(), "map");
        let mapRequest;
        await page.context().route("**/procedures/map/", async route => {
            mapRequest = route.request().postDataJSON();
            const events = [
                {type:"start",total:243},
                {type:"schema",index:1,owner:"TRREPS",total:243},
                {type:"batch",objects:[["TRREPS","TARGET","TABLE"],["STAGING","SOURCE","TABLE"]],edges:[
                    ["STAGING","SOURCE","TABLE","TRREPS","SRC_ALIAS","SYNONYM","Synonym target"],
                    ["TRREPS","SRC_ALIAS","SYNONYM","TRREPS","V_STAGE","VIEW","View input"],
                    ["TRREPS","V_STAGE","VIEW","TRREPS","MV_STAGE","MATERIALIZED VIEW","Materialized view input"],
                    ["TRREPS","MV_STAGE","MATERIALIZED VIEW","TRREPS","LOAD · INSERT (line 2)","STATEMENT","Reads"],
                    ["TRREPS","OTHER","TABLE","TRREPS","TARGET","TABLE","Foreign key"],
                    ["TRREPS","LOAD · INSERT (line 2)","STATEMENT","TRREPS","TARGET","TABLE","Writes"]
                ]},
            ];
            for (let batch = 0; batch < 100; ++batch) {
                // 20,000 source tables feed 2,500 writes to one high-degree target.
                const objects = Array.from({length:200}, (_,i) => ["OWNER_" + batch,"TABLE_" + i,"TABLE"]);
                const edges = [];
                for (let i = 0; i < 25; ++i) {
                    const writer = ["TRREPS","DAILY_LOAD · INSERT (line " + (batch * 25 + i + 1) + ")","STATEMENT"];
                    edges.push(["TRREPS","DAILY_LOAD","PROCEDURE",...writer,"Contains"]);
                    for (const input of objects.slice(8 * i, 8 * i + 8)) edges.push([...input,...writer,"Reads"]);
                    edges.push([...writer,"TRREPS","DAILY_TOTALS","TABLE","Writes"]);
                }
                events.push({type:"batch", objects, edges});
            }
            events.push({type:"done",completed:243,total:243,cached:0,partial:false});
            await route.fulfill({contentType:"application/x-ndjson", body:events.map(e=>JSON.stringify(e)).join("\n")+"\n"});
        });
        await page.locator("#procedureAnalyzeCatalog").click();
        await page.locator("#mapStatus").filter({hasText:"243 of 243 schemas loaded"}).waitFor();
        assert.deepEqual(mapRequest.schemas, all.names);
        assert.equal(mapRequest.include_system, false);
        assert.match(await page.locator("#mapSummary").textContent(), /22.?509 nodes · 25.?006 links/);
        assert.equal(await page.locator("#mapSchemas").getAttribute("aria-pressed"), "true");
        await page.locator("#mapObjects").click();
        await page.locator("#mapHint").filter({hasText:"Grouped"}).waitFor();
        assert.ok(await page.locator("#mapList button").count() <= 40);
        await page.locator("#mapSearch").fill("TRREPS.TARGET");
        await page.locator("#mapMatches").filter({hasText:/^1 match/}).waitFor();
        await page.locator("#mapList button").filter({hasText:"TRREPS.TARGET"}).click();
        const inspector = page.locator("#mapInspector");
        await inspector.getByRole("button", {name:"Upstream"}).click();
        const roots = page.locator("#mapOrigins");
        await roots.getByRole("button", {name:/STAGING.SOURCE.*5 links/}).click();
        await page.locator("#mapFocus").filter({hasText:/Source path.*6 nodes/}).waitFor();
        assert.doesNotMatch(await roots.textContent(),/TRREPS.OTHER/);
        for (const kind of ["SYNONYM","VIEW","MATERIALIZED VIEW","STATEMENT"]) {
            assert.match(await roots.textContent(),new RegExp(kind));
        }
        await roots.getByRole("button", {name:/TRREPS.MV_STAGE/}).click();
        await inspector.getByRole("heading", {name:"TRREPS.MV_STAGE"}).waitFor();
        await roots.getByRole("button", {name:"Show all upstream paths"}).click();
        await page.locator("#mapFocus").filter({hasText:/Upstream data/}).waitFor();
        await page.locator("#mapSearch").fill("STAGING.SOURCE");
        await page.locator("#mapList button").filter({hasText:"STAGING.SOURCE"}).click();
        await inspector.getByRole("heading", {name:"STAGING.SOURCE"}).waitFor();
        await inspector.getByRole("button", {name:"Downstream"}).click();
        await inspector.getByRole("button", {name:/Outputs/}).click();
        await inspector.getByRole("button", {name:/SRC_ALIAS/}).waitFor();
        await inspector.getByRole("button", {name:"Explain lineage"}).click();
        const mapAnswer = page.locator("#mapExplanation");
        await mapAnswer.getByRole("button", {name:"What uses it?"}).click();
        await mapAnswer.locator(".le-path").filter({hasText:"TRREPS.TARGET"}).waitFor();
        assert.doesNotMatch(await mapAnswer.textContent(), /TRREPS\.OTHER/);
        const ask = mapAnswer.getByLabel("Object name or lineage question");
        await ask.fill("Trace TRREPS.TARGET");
        await ask.press("Enter");
        await mapAnswer.getByRole("button", {name:"View path"}).click();
        await page.locator("#mapFocus").filter({hasText:/Source path.*6 nodes/}).waitFor();
        await page.locator("#mapExplain").click();
        await ask.fill("What populates TRREPS.DAILY_TOTALS?");
        await ask.press("Enter");
        await mapAnswer.locator(".le-answer").filter({hasText:"2500 INSERT"}).waitFor();
        assert.equal(await mapAnswer.locator(".le-item").count(), 8);
        await mapAnswer.getByRole("button", {name:"Where does it start?"}).click();
        await mapAnswer.locator(".le-answer").filter({hasText:/20.?000 earliest known sources/}).waitFor();
        await mapAnswer.getByRole("button", {name:"Next", exact:true}).click();
        await mapAnswer.locator(".le-pager").filter({hasText:/9–16 of 20.?000/}).waitFor();
        assert.equal(await mapAnswer.locator(".le-path").count(), 8);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true);
        await mapAnswer.getByRole("button", {name:"View graph"}).click();
        await page.locator("#mapFocus").filter({hasText:/Upstream data.*22.?501 nodes/}).waitFor();
        await page.locator("#mapFit").click();
        await page.locator("#mapHint").filter({hasText:"Grouped"}).waitFor();
        await page.reload();
        await page.locator("#procedureOracleProfile").selectOption(catalogProfile);
        assert.deepEqual(await selection(), all);
        await picker.click();
        await dialog.getByRole("checkbox", { name: /STAGING/ }).waitFor();
        assert.ok(await dialog.locator("#procedureSchemaOptions input").count() <= 150);
        assert.ok(await dialog.locator("#procedureSchemaTags button").count() < 10);
        await dialog.getByRole("searchbox").fill("owner_239");
        await last.uncheck();
        await apply.click();
        const subset = await selection();
        assert.equal(subset.all, false);
        assert.equal(subset.names.length, 242);
        assert.ok(!subset.names.includes("OWNER_239"));
        await picker.click();
        await dialog.getByRole("button", { name: "Clear all" }).click();
        assert.equal(await apply.isDisabled(), true);
        await dialog.getByRole("button", { name: "Cancel" }).click();
        assert.deepEqual(await selection(), subset);
    }
    assert.deepEqual(errors, []);
});

test("one map keeps identical names in two containers separate and flags a closed PDB", {
    skip: !user || !password || !process.env.QUERYCANVAS_PROCEDURE_CATALOG_FIXTURE,
    timeout: 35_000
}, async t => {
    const browser = await chromium.launch({channel:process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless:true});
    t.after(() => browser.close());
    const page = await browser.newPage({viewport:{width:1920,height:940}});
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const containers = ["CDB$ROOT", "RETAIL", "CLOSED"];
    let request, evidence;
    await page.route("**/procedures/containers/**", route => route.fulfill({json:{current:containers[0], containers}}));
    await page.context().route("**/procedures/map/", route => {
        request = route.request().postDataJSON();
        const events = [{type:"start",total:3}];
        for (const [index,name] of containers.entries()) {
            events.push({type:"container",name,index:index+1,total:3});
            if (name === "CLOSED") {
                events.push({type:"warning",message:"Skipped CLOSED. Closed (ORA-65024).",partial:true});
                continue;
            }
            const owner = name + ".REPORTS";
            events.push({type:"schema",owner,index:1,total:1}, {
                type:"batch", objects:[[owner,"V_TOTALS","VIEW"]],
                definitions:[[owner,"V_TOTALS","VIEW","a".repeat(64)]],
                edges:[[owner,"INPUT_" + index,"TABLE",owner,"V_TOTALS","VIEW","View input"]]
            });
        }
        events.push({type:"done",completed:2,total:2,containers:3,loaded_containers:2,cached:0,
            partial:true,skipped:["CLOSED"],closed:["CLOSED"]});
        return route.fulfill({contentType:"application/x-ndjson",body:events.map(e => JSON.stringify(e)).join("\n")+"\n"});
    });
    await page.route("**/procedures/evidence/", route => {
        evidence = route.request().postDataJSON();
        return route.fulfill({json:{text:"SELECT id FROM input_1"}});
    });
    const el = id => page.locator("#" + id);
    await page.goto(app + "/procedures/");
    await el("username").fill(user);
    await el("password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/procedures/");
    assert.ok((await el("procedureWorkbench").boundingBox()).width >= 1900);
    await el("procedureOracleProfile").selectOption(process.env.QUERYCANVAS_PROCEDURE_CATALOG_FIXTURE);
    await el("procedureChooseContainers").click();
    await el("procedureSelectAllContainers").click();
    await el("procedureApplyContainers").click();
    assert.equal(await el("procedureChooseSchemas").isVisible(), false);
    await el("procedureAnalyzeCatalog").click();
    await el("mapStatus").filter({hasText:"Skipped CLOSED (closed)"}).waitFor();
    assert.deepEqual(request.containers, containers);
    assert.equal(request.include_system, false);
    assert.match(await el("mapSummary").textContent(), /4 nodes · 2 links/);
    await el("mapList").getByRole("button",{name:"RETAIL.REPORTS.V_TOTALS · VIEW"}).waitFor();
    await el("mapList").getByRole("button",{name:"CDB$ROOT.REPORTS.V_TOTALS · VIEW"}).waitFor();
    assert.match(await el("mapNotices").textContent(), /ORA-65024/);
    await el("mapExplain").click();
    const answer = el("mapExplanation");
    const ask = answer.getByLabel("Object name or lineage question");
    await ask.fill("What populates REPORTS.V_TOTALS?");
    await ask.press("Enter");
    await answer.locator(".le-choices button").filter({hasText:"RETAIL.REPORTS.V_TOTALS"}).click();
    await answer.getByRole("button",{name:"Inspect SQL from Oracle"}).click();
    await answer.locator("pre").filter({hasText:"input_1"}).waitFor({state:"attached"});
    assert.equal(evidence.container,"RETAIL");
    assert.equal(evidence.owner,"REPORTS");
    assert.doesNotMatch(await answer.textContent(), /INPUT_0/);
    await el("procedureChooseContainers").click();
    await el("procedureDefaultContainer").click();
    assert.equal(await el("procedureChooseSchemas").isVisible(), true);
    assert.equal(await el("procedureMap").isVisible(), false);
    assert.deepEqual(errors, []);
});

test("generated SQL exposes separate alternatives, runtime values and source navigation", {
    skip: !user || !password, timeout: 35_000
}, async t => {
    const browser = await chromium.launch({channel:process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless:true});
    t.after(() => browser.close());
    const page = await browser.newPage({viewport:{width:1440,height:900}});
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(app + "/procedures/");
    await page.locator("#username").fill(user);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/procedures/");
    const source = `PROCEDURE build_report(p_kind NUMBER, p_id NUMBER) IS
  v_source VARCHAR2(50);
  v_sql CLOB;
BEGIN
  IF p_kind = 1 THEN v_source := 'stage.current_data';
  ELSE v_source := 'stage.past_data';
  END IF;
  v_sql := 'insert into daily_report(id) select id from ' || v_source || ' where id=' || p_id;
  EXECUTE IMMEDIATE v_sql;
  EXECUTE IMMEDIATE q'[BEGIN
    IF :flag = 1 THEN
      INSERT INTO final_report(id) SELECT id FROM daily_report;
      INSERT INTO final_report(id) SELECT id FROM archived_report;
    END IF;
  END;]' USING p_kind;
END;`;
    await page.locator("#procedureLocalFiles").setInputFiles({
        name:"generated.prc", mimeType:"text/plain", buffer:Buffer.from(source)
    });
    await page.locator("#procedureAnalyzeButton").click();
    await page.locator("#procedureStatus").filter({hasText:"Workspace analyzed."}).waitFor();
    await page.locator("#procedureTableSearch").fill("daily_report");
    await page.locator("#procedureTableSearch").press("Enter");
    await page.locator('[data-procedure-view="explain"]').click();
    const panel = page.locator("#procedureResults .lineage-explainer");
    await panel.getByText(/Alternative 2 of 2/).waitFor();
    assert.match(await panel.textContent(), /STAGE\.CURRENT_DATA/);
    assert.match(await panel.textContent(), /STAGE\.PAST_DATA/);
    assert.equal(await panel.locator(".le-dynamic[data-partial=true]").count(), 2);
    assert.match(await panel.textContent(), /:qc_dynamic_1 ← P_ID/);
    await page.locator("#procedureTableSearch").fill("final_report");
    await page.locator("#procedureTableSearch").press("Enter");
    await panel.getByText(/Generated block · line 3/).waitFor();
    assert.match(await panel.textContent(), /DAILY_REPORT/);
    assert.match(await panel.textContent(), /Generated block · line 2/);
    assert.match(await panel.textContent(), /Generated block · line 4 · statement 2/);
    assert.equal(await panel.getByRole("button", {name:"Line 2",exact:true}).count(), 0);
    await page.locator("#procedureTableSearch").fill("daily_report");
    await page.locator("#procedureTableSearch").press("Enter");
    await panel.getByRole("button", {name:"Line 8",exact:true}).first().click();
    const selected = await page.locator("#procedureSource").evaluate(el => el.value.slice(el.selectionStart,el.selectionEnd));
    assert.match(selected, /v_sql := 'insert into daily_report/);
    assert.deepEqual(errors, []);
});
