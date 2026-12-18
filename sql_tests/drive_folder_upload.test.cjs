const assert = require("node:assert/strict");
const { test } = require("node:test");
const { plan } = require("../static/drive-folder-upload.js");

const limits = {
    files: 2, folders: 16, depth: 32, fileBytes: 160, batchBytes: 200, textBytes: 80,
    extensions: new Set([".py", ".sql", ".sqlite3", ".json"]),
    textExtensions: new Set([".py", ".sql", ".json"]),
};

test("folder uploads group the remaining files by parent and honor the byte limit", () => {
    const files = [
        { name: "main.py", size: 100 },
        { name: "db.sqlite3", size: 140 },
        { name: "update.py", size: 120 },
        { name: "run.py", size: 110 },
    ];
    const directory = { paths: [
        "Project/main.py", "Project/Data/db.sqlite3", "Project/Data/update.py", "Project/run.py",
    ] };
    const upload = plan(files, directory, limits);
    assert.deepEqual(upload.steps.map(({ items }) => items.map(({ file }) => file.name)), [
        ["main.py"], ["db.sqlite3"], ["update.py"], ["run.py"],
    ]);
    assert.deepEqual(upload.steps[0].directory, {
        folders: ["Project", "Project/Data"], paths: ["Project/main.py"],
    });
    assert.deepEqual(upload.steps.slice(1).map(({ parentPath }) => parentPath), ["Project/Data", "Project/Data", "Project"]);
});

test("folder uploads distinguish empty source files and excluded files", () => {
    const files = [
        { name: "__init__.py", size: 0 },
        { name: "cache.pyc", size: 10 },
        { name: "invalid.json", size: 0 },
        { name: "oversize.sql", size: 81 },
    ];
    const directory = { paths: files.map(({ name }) => `Project/Cafe\u0301/${name}`), folders: ["Project/Empty"] };
    const upload = plan(files, directory, limits);
    assert.equal(upload.total, 1);
    assert.equal(upload.skipped, 3);
    assert.deepEqual(upload.all.map(({ reason }) => reason), [
        "", "Unsupported file type", "Empty file", "File exceeds the editor size limit",
    ]);
    assert.deepEqual(upload.steps[0].directory, {
        paths: ["Project/Café/__init__.py"], folders: ["Project", "Project/Empty", "Project/Café"],
    });
});
