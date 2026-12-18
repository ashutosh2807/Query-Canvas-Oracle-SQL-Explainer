// Run against an isolated local server with the upload scanner enabled.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { mkdir, mkdtemp, rmdir, unlink, writeFile } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { chromium } = require(process.env.QUERYCANVAS_PLAYWRIGHT_MODULE || "playwright-core");

const app = process.env.QUERYCANVAS_URL || "http://127.0.0.1:8000";

async function openDrive(t) {
    const browser = await chromium.launch({ channel: process.env.QUERYCANVAS_BROWSER_CHANNEL || "chrome", headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    t.after(() => assert.deepEqual(errors, []));
    const username = "folder-ui-" + randomUUID().slice(0, 12);
    const password = "Folder-Upload-Test!" + randomUUID();
    await page.goto(app + "/register");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/login");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("form button[type=submit]").click();
    await page.waitForURL("**/dashboard");
    await page.goto(app + "/drive/");
    await page.locator("#driveNewFolder:enabled").waitFor();
    return page;
}

async function chooseFolder(page, path) {
    const button = page.getByRole("button", { name: "Upload folder", exact: true });
    await button.waitFor();
    const chooser = page.waitForEvent("filechooser");
    await button.click();
    const input = await chooser;
    assert.equal(await input.element().getAttribute("id"), "driveFolderInput");
    assert.notEqual(await input.element().getAttribute("webkitdirectory"), null);
    await input.setFiles(path);
}

test("Drive uploads a real local directory and preserves empty dropped folders", {
    timeout: 75000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const root = await mkdtemp(join(tmpdir(), "querycanvas-folder-upload-"));
    const project = join(root, "Plan fixture");
    const docs = join(project, "Documentation");
    const reports = join(project, "Reports");
    const sourceFiles = [
        [join(docs, "notes.txt"), "Review the draft"],
        [join(reports, "notes.txt"), "Prepare the totals"]
    ];
    t.after(async () => {
        for (const [filename] of sourceFiles) await unlink(filename).catch(ignoreMissing);
        for (const directory of [docs, reports, project, root]) await rmdir(directory).catch(ignoreMissing);
    });
    await mkdir(project);
    await mkdir(docs);
    await mkdir(reports);
    for (const [filename, contents] of sourceFiles) await writeFile(filename, contents);

    const page = await openDrive(t);
    await chooseFolder(page, project);
    const dialog = page.locator("#driveActionDialog");
    const uploaded = page.waitForResponse((response) => response.url().endsWith("/drive/api/upload/"));
    await dialog.getByRole("button", { name: "Check and upload", exact: true }).click();
    const response = await uploaded;
    assert.equal(response.status(), 201, await response.text());
    assert.deepEqual((await response.json()).entries.map(({ name, kind }) => [name, kind]), [["Plan fixture", "folder"]]);

    await page.getByRole("link", { name: "Plan fixture", exact: true }).click();
    await page.getByRole("link", { name: "Documentation", exact: true }).click();
    await page.getByRole("button", { name: "notes.txt", exact: true }).click();
    await dialog.getByText("Review the draft", { exact: true }).waitFor();
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    await page.getByRole("navigation", { name: "Directory path" }).getByRole("link", { name: "Plan fixture" }).click();
    await page.getByRole("link", { name: "Reports", exact: true }).click();
    await page.getByRole("button", { name: "notes.txt", exact: true }).click();
    await dialog.getByText("Prepare the totals", { exact: true }).waitFor();

    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    await page.locator("#driveRootLink").click();
    await page.getByRole("heading", { name: "All files", exact: true }).waitFor();
    await page.locator("#driveDropZone").evaluate((target) => {
        const directory = (name, children = []) => ({
            name, isDirectory: true,
            createReader() {
                let read = false;
                return {
                    readEntries(callback) {
                        const entries = read ? [] : children;
                        read = true;
                        callback(entries);
                    }
                };
            }
        });
        const transfer = new DataTransfer();
        const entry = directory("Dropped project", [directory("Empty subfolder")]);
        // Playwright cannot drag a local OS directory into the page. The test
        // supplies the same directory entry interface as Chromium's drop event.
        Object.defineProperties(transfer, {
            types: { value: ["Files"] },
            items: { value: [{ kind: "file", webkitGetAsEntry: () => entry }] }
        });
        target.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: transfer }));
    });
    const dropped = page.waitForResponse((response) => response.url().endsWith("/drive/api/upload/"));
    await dialog.getByRole("button", { name: "Check and upload", exact: true }).click();
    const dropResponse = await dropped;
    assert.equal(dropResponse.status(), 201, await dropResponse.text());
    await page.getByRole("link", { name: "Dropped project", exact: true }).click();
    await page.getByRole("link", { name: "Empty subfolder", exact: true }).click();
    await page.locator("#driveEmpty").waitFor();
});

test("Drive uploads large mixed folders and retries the unfinished batch", {
    timeout: 180000, skip: !process.env.QUERYCANVAS_TEST_SCANNER
}, async (t) => {
    const root = await mkdtemp(join(tmpdir(), "querycanvas-folder-batches-"));
    const project = join(root, "Large upload fixture");
    const sources = join(project, "Sources");
    const nested = join(sources, "Nested");
    const allowed = Array.from({ length: 65 }, (_, index) => [`module_${index}.py`, "VALUE = 7\n"]);
    allowed.push(["__init__.py", ""], ["check.sql", "SELECT 7 FROM dual"]);
    const sourceFiles = [...allowed, ["unsupported.pyc", "Compiled file placeholder"]];
    t.after(async () => {
        for (const [name] of sourceFiles) await unlink(join(nested, name)).catch(ignoreMissing);
        for (const directory of [nested, sources, project, root]) await rmdir(directory).catch(ignoreMissing);
    });
    await mkdir(nested, { recursive: true });
    await Promise.all(sourceFiles.map(([name, contents]) => writeFile(join(nested, name), contents)));

    const page = await openDrive(t);
    let requests = 0;
    await page.route("**/drive/api/upload/", (route) => {
        if (++requests === 2) {
            return route.fulfill({ status: 503, json: { error: "Temporary test interruption." } });
        }
        return route.continue();
    });
    await chooseFolder(page, project);
    const dialog = page.locator("#driveActionDialog");
    const submit = dialog.locator("#driveActionSubmit");
    await dialog.getByText(/67 files ready.*1 skipped/).waitFor();
    const skipped = dialog.locator(".drive-upload-list li").filter({ hasText: "unsupported.pyc" });
    await skipped.getByText("Unsupported file type", { exact: false }).waitFor();
    const initial = page.waitForResponse((response) => response.url().endsWith("/drive/api/upload/"), { timeout: 120000 });
    await submit.click();
    const response = await initial;
    assert.equal(response.status(), 201, await response.text());
    const created = await response.json();
    assert.deepEqual(created.entries.map(({ name, kind }) => [name, kind]), [["Large upload fixture", "folder"]]);
    const folder = created.folders["Large upload fixture/Sources/Nested"];
    assert.match(folder, /^[a-f0-9-]{36}$/i);
    await dialog.waitFor({ state: "hidden" });
    const job = page.locator("#driveTransfersPanel .drive-transfer-job").filter({ hasText: "Upload Large upload fixture" });
    await job.locator(".drive-transfer-job-detail").filter({ hasText: /64 of 67 files uploaded/ }).waitFor({ timeout: 90000 });
    await job.getByText("Temporary test interruption.", { exact: false }).waitFor();
    assert.equal(requests, 2);

    async function uploadedNames() {
        return page.evaluate(async (id) => {
            const response = await fetch(`/drive/api/entries/?folder=${encodeURIComponent(id)}`);
            if (!response.ok) throw new Error(await response.text());
            return (await response.json()).entries.map(({ name }) => name).sort();
        }, folder);
    }

    const partial = await uploadedNames();
    assert.equal(partial.length, 64);
    assert.ok(!partial.includes("unsupported.pyc"));

    await job.getByRole("button", { name: "Retry", exact: true }).click();
    await page.locator("#driveStatus").filter({ hasText: /67 files uploaded.*1 file skipped/ }).waitFor();
    assert.equal(requests, 3);
    assert.deepEqual(await uploadedNames(), allowed.map(([name]) => name).sort());
    assert.equal(await page.getByRole("link", { name: "Large upload fixture", exact: true }).count(), 1);
});

function ignoreMissing(error) {
    if (error.code !== "ENOENT") throw error;
}
