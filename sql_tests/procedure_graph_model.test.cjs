const assert = require("node:assert/strict");
const test = require("node:test");
const { buildGraph, tableOptions } = require("../static/procedure-graph-model.js");

const routine = (id, name, steps = [], calls = []) => ({
    id, qualified_name: name, file_id: "file-1", start_line: 1, steps, calls,
});
const step = (kind, line, reads = [], writes = []) => ({ kind, line, reads, writes });

test("generated SQL alternatives fork and rejoin at the next routine step", () => {
    const options = ["SALES", "ARCHIVE"].map((name, i) => ({
        ...step("INSERT", 5, [name], ["TOTAL"]), sql: true, dynamic: true,
        dynamic_sql: {resolution: "resolved", variant: i + 1, variants: 2},
    }));
    const load = routine("load", "LOAD", [step("ASSIGN", 2), ...options, step("UPDATE", 6)]);
    const {nodes, edges} = buildGraph({routines: [load]}, "routines", load.id);
    const ids = load.steps.map((_, index) => nodes.find(node => node.stepIndex === index).id);
    const links = edges.filter(edge => edge.type === "sequence" && ids.includes(edge.source));
    assert.deepEqual(links.map(edge => [ids.indexOf(edge.source), ids.indexOf(edge.target)]),
        [[0, 1], [0, 2], [1, 3], [2, 3]]);
    assert.deepEqual(links.slice(0, 2).map(edge => edge.label), ["Alternative 1", "Alternative 2"]);
});

const generated = (kind, branch_path) => ({
    ...step(kind, 5), sql: true, dynamic: true,
    dynamic_sql: {resolution: "resolved", branch_path, variant: branch_path.at(-1)?.[1] || 1,
        variants: branch_path.at(-1)?.[2] || 1},
});

function sequenceLinks(steps) {
    const load = routine("load", "LOAD", steps);
    const {nodes, edges} = buildGraph({routines: [load]}, "routines", load.id);
    const indexes = new Map(nodes.map(node => [node.id, node.stepIndex ?? -1]));
    return edges.filter(edge => edge.type === "sequence")
        .map(edge => [indexes.get(edge.source), indexes.get(edge.target), edge.label]);
}

test("each generated block executes its own statements in source order before rejoining", () => {
    const links = sequenceLinks([
        step("ASSIGN", 2),
        generated("INSERT", [[1, 1, 2]]),
        generated("DELETE", [[1, 1, 2]]),
        generated("UPDATE", [[1, 2, 2]]),
        step("SELECT", 6),
    ]);
    assert.deepEqual(links, [
        [-1, 0, "Source order"], [0, 1, "Alternative 1"], [1, 2, "Source order"],
        [0, 3, "Alternative 2"], [2, 4, "Source order"], [3, 4, "Source order"],
    ]);
});

test("nested generated alternatives rejoin their own branch before the next execution site", () => {
    const left = [1, 1, 2], right = [1, 2, 2];
    const links = sequenceLinks([
        generated("INSERT", [left]),
        generated("UPDATE", [left, [2, 1, 2]]),
        generated("MERGE", [left, [2, 2, 2]]),
        generated("DELETE", [left]),
        generated("SELECT", [right, [3, 1, 2]]),
        generated("UPDATE", [right, [3, 2, 2]]),
        generated("INSERT", [[4, 1, 2]]),
        generated("MERGE", [[4, 2, 2]]),
        generated("DELETE", []),
    ]);
    assert.deepEqual(links.map(([from, to]) => [from, to]), [
        [-1, 0], [0, 1], [0, 2], [1, 3], [2, 3], [-1, 4], [-1, 5],
        [3, 6], [4, 6], [5, 6], [3, 7], [4, 7], [5, 7], [6, 8], [7, 8],
    ]);
});

const writer = routine("writer", "REPORTS.REFRESH", [
    step("SELECT", 3, ["GUARD_TABLE"]),
    step("DELETE", 4, ["REPORT_SUM", "CALENDAR"], ["REPORT_SUM"]),
    step("INSERT", 5, ["SALES", "ACCOUNTS"], ["REPORT_SUM"]),
]);
const downstream = routine("reader", "REPORTS.PUBLISH", [step("SELECT", 9, ["REPORT_SUM"])]);
const table = {
    name: "REPORT_SUM", written_by: [writer.id], read_by: [writer.id, downstream.id],
    write_steps: [
        { routine_id: writer.id, step_index: 1, sources: [], filter_sources: ["CALENDAR"], reads_target: true },
        { routine_id: writer.id, step_index: 2, sources: ["SALES", "ACCOUNTS"] },
    ],
    read_steps: [
        { routine_id: writer.id, step_index: 1, existing_rows: true, explicit: false },
        { routine_id: downstream.id, step_index: 0, explicit: true },
    ],
};

test("table graph crosses procedures and stops at the foreign schema", () => {
    const stageWriter = routine("stage", "TRREPS.LOAD_STAGE", [step("INSERT", 3)]);
    const foreignWriter = routine("foreign", "STAGING.LOAD_SALES", [step("INSERT", 4)]);
    table.write_steps[1].populates = true;
    const analysis = { home_schema: "TRREPS", routines: [writer, downstream, stageWriter, foreignWriter], tables: [
        table,
        { name: "SALES", write_steps: [
            { routine_id: stageWriter.id, step_index: 0, populates: true, sources: ["STAGING.RAW_SALES"] },
        ] },
        { name: "STAGING.RAW_SALES", write_steps: [
            { routine_id: foreignWriter.id, step_index: 0, populates: true, sources: ["HIDDEN_INPUT"] },
        ] },
    ] };
    const { nodes, edges, lanes, deepest } = buildGraph(analysis, "tables", "REPORT_SUM");
    const focus = nodes.find((node) => node.focus);
    const sales = nodes.find((node) => node.tableName === "SALES");
    const external = nodes.find((node) => node.tableName === "STAGING.RAW_SALES");
    const insert = nodes.find((node) => node.stepIndex === 2);
    assert.equal(deepest, 2);
    assert.equal(focus.tableName, "REPORT_SUM");
    assert.equal(external.boundary, "Foreign schema");
    assert.equal(insert.line, 5);
    assert.equal(insert.writesData, true);
    assert.equal(insert.fileId, writer.file_id);
    assert.ok(lanes.indexOf(external.lane) < lanes.indexOf(sales.lane));
    assert.ok(lanes.indexOf(sales.lane) < lanes.indexOf(insert.lane));
    assert.ok(edges.some((edge) => edge.source === sales.id && edge.target === insert.id && edge.type === "read"));
    assert.ok(edges.some((edge) => edge.source === insert.id && edge.target === focus.id && edge.type === "write"));
    assert.equal(nodes.find((node) => node.tableName === "ACCOUNTS").boundary, "No writer found");
    for (const name of ["CALENDAR", "GUARD_TABLE", "HIDDEN_INPUT"]) {
        assert.ok(!nodes.some((node) => node.tableName === name));
    }
    assert.ok(!nodes.some((node) => node.routineId === "reader" || node.routineId === "foreign"));
    assert.ok(!nodes.some((node) => node.stepIndex === 1));
});

test("cycles and self-reading writes terminate without duplicating table nodes", () => {
    const a = routine("writer-a", "TRREPS.WRITE_A", [step("MERGE", 12)]);
    const b = routine("writer-b", "TRREPS.WRITE_B", [step("INSERT", 30)]);
    const graph = buildGraph({ routines: [a, b], tables: [
        { name: "TRREPS.A", write_steps: [{ routine_id: a.id, step_index: 0, populates: true, sources: ["TRREPS.A", "TRREPS.B"] }] },
        { name: "TRREPS.B", write_steps: [{ routine_id: b.id, step_index: 0, populates: true, sources: ["TRREPS.A", "TRREPS.X@SOURCE.WORLD"] }] },
    ] }, "tables", "TRREPS.A");
    assert.equal(graph.nodes.filter((node) => node.type === "table").length, 3);
    assert.equal(graph.hasCycles, true);
    assert.equal(graph.edges.filter((edge) => edge.type === "cycle").length, 1);
    assert.ok(graph.edges.some((edge) => edge.type === "write" && edge.existingRows));
    assert.equal(graph.nodes.find((node) => node.tableName.endsWith("@SOURCE.WORLD")).boundary, "Database link");
});

test("a table without any statements remains selectable in the graph", () => {
    const graph = buildGraph({ tables: [{ name: "EMPTY" }] }, "tables", "EMPTY");
    assert.equal(graph.nodes.length, 1);
    assert.equal(graph.nodes[0].focus, true);
    assert.deepEqual(graph.edges, []);
});

test("catalog lineage follows synonyms and view definitions to foreign and database-link terminals", () => {
    const dependency = (name, kind, source = "catalog") => ({ name, kind, source });
    const object = (name, object_type, ...object_dependencies) => ({ name, object_type, object_dependencies });
    const stageWriter = routine("stage-writer", "TRREPS.LOAD_STAGE", [step("INSERT", 8)]);
    const localAlias = object("TRREPS.STAGE_ALIAS", "SYNONYM", dependency("TRREPS.SNAPSHOT", "synonym"));
    const publicAlias = object("PUBLIC.ACCOUNT_ALIAS", "SYNONYM", dependency("FINANCE.ACCOUNTS", "synonym"));
    const analysis = { home_schema: "TRREPS", routines: [stageWriter], tables: [
        { name: "TRREPS.STAGE", object_type: "TABLE", write_steps: [
            { routine_id: stageWriter.id, step_index: 0, populates: true, sources: [localAlias.name] },
        ] },
        localAlias,
        object("TRREPS.SNAPSHOT", "MATERIALIZED VIEW", dependency("TRREPS.ACCOUNTS_VIEW", "materialized_view")),
        object("TRREPS.ACCOUNTS_VIEW", "VIEW", dependency(publicAlias.name, "view", "definition"),
            dependency("TRREPS.RAW@SOURCE.WORLD", "view", "definition")),
        publicAlias,
        object("FINANCE.ACCOUNTS", "VIEW", dependency("FINANCE.HIDDEN", "view", "definition")),
        object("TRREPS.RAW@SOURCE.WORLD", "VIEW", dependency("TRREPS.HIDDEN", "view", "definition")),
    ] };
    const { nodes, edges, deepest, hasCycles } = buildGraph(analysis, "tables", "TRREPS.STAGE");
    const nodeByName = new Map(nodes.map((node) => [node.tableName, node]));
    assert.equal(deepest, 5);
    assert.equal(hasCycles, false);
    assert.equal(nodeByName.get("TRREPS.SNAPSHOT").objectType, "MATERIALIZED VIEW");
    assert.equal(nodeByName.get("TRREPS.ACCOUNTS_VIEW").objectType, "VIEW");
    assert.equal(nodeByName.get(publicAlias.name).objectType, "SYNONYM");
    assert.equal(nodeByName.get("FINANCE.ACCOUNTS").boundary, "Foreign schema");
    assert.equal(nodeByName.get("TRREPS.RAW@SOURCE.WORLD").boundary, "Database link");
    assert.ok(!nodeByName.has("FINANCE.HIDDEN") && !nodeByName.has("TRREPS.HIDDEN"));
    const operation = nodes.find((node) => node.routineId === stageWriter.id);
    assert.ok(edges.some((edge) => edge.type === "read" && edge.source === nodeByName.get(localAlias.name).id
        && edge.target === operation.id));
    assert.ok(edges.some((edge) => edge.type === "write" && edge.source === operation.id
        && edge.target === nodeByName.get("TRREPS.STAGE").id));
    assert.deepEqual(edges.filter((edge) => edge.type === "object").map((edge) => [
        edge.dependency.name, edge.tableName, edge.dependency.kind, edge.dependency.source,
    ]), [
        ["TRREPS.SNAPSHOT", localAlias.name, "synonym", "catalog"],
        ["TRREPS.ACCOUNTS_VIEW", "TRREPS.SNAPSHOT", "materialized_view", "catalog"],
        [publicAlias.name, "TRREPS.ACCOUNTS_VIEW", "view", "definition"],
        ["TRREPS.RAW@SOURCE.WORLD", "TRREPS.ACCOUNTS_VIEW", "view", "definition"],
        ["FINANCE.ACCOUNTS", publicAlias.name, "synonym", "catalog"],
    ]);
    assert.ok(tableOptions(analysis).some((option) => option.id === publicAlias.name));
    assert.ok(!tableOptions(analysis).some((option) => option.id === "FINANCE.ACCOUNTS"));
});

test("a private and public synonym cycle renders one node for each alias", () => {
    const left = "TRREPS.LEFT_ALIAS";
    const right = "PUBLIC.RIGHT_ALIAS";
    const synonym = (name, target) => ({ name, object_type: "SYNONYM", object_dependencies: [
        { name: target, kind: "synonym", source: "catalog" },
    ] });
    const { nodes, edges, hasCycles, limited } = buildGraph({ home_schema: "TRREPS", tables: [
        synonym(left, right), synonym(right, left),
    ] }, "tables", left);
    assert.ok(hasCycles);
    assert.equal(limited, false);
    assert.deepEqual(nodes.map((node) => node.tableName), [left, right]);
    assert.deepEqual(edges.map((edge) => edge.type).sort(), ["cycle", "object"]);
});

test("object picker keeps same-name objects in each chosen schema and excludes remote objects", () => {
    const options = tableOptions({
        home_schema: "FINANCE",
        schemas: ["FINANCE", "STAGING", "Ops.Team"],
        tables: [
            { name: "FINANCE.ACCOUNTS", object_type: "TABLE" },
            { name: "STAGING.ACCOUNTS", object_type: "VIEW" },
            { name: '"Ops.Team".ACCOUNTS', object_type: "TABLE" },
            { name: "TRREPS.ACCOUNTS", object_type: "TABLE" },
            { name: "STAGING.ACCOUNTS@REMOTE", object_type: "TABLE" },
            { name: "PUBLIC.LOOKUP", object_type: "SYNONYM" },
            { name: "SYS.DUAL", object_type: "TABLE" },
        ],
    });
    assert.deepEqual(options.map(({ id }) => id).sort(),
        ['"Ops.Team".ACCOUNTS', "FINANCE.ACCOUNTS", "PUBLIC.LOOKUP", "STAGING.ACCOUNTS"]);
    assert.ok(options.every(({ label, id }) => label === id));
});

test("lineage follows a public synonym into a second selected schema and stops at the next boundary", () => {
    const load = (id, owner) => ({
        ...routine(id, owner + ".BATCH.LOAD", [step("INSERT", 4)]), name: "LOAD",
    });
    const reports = load("report", "REPORTS");
    const stage = load("stage", "STAGING");
    const analysis = {
        home_schema: "REPORTS", schemas: ["REPORTS", "STAGING"], routines: [reports, stage],
        tables: [
            { name: "REPORTS.TOTALS", write_steps: [
                { routine_id: reports.id, step_index: 0, populates: true, sources: ["PUBLIC.INPUTS"] },
            ] },
            { name: "PUBLIC.INPUTS", object_type: "SYNONYM", object_dependencies: [
                { name: "STAGING.TOTALS", kind: "synonym", source: "catalog" },
            ] },
            { name: "STAGING.TOTALS", write_steps: [
                { routine_id: stage.id, step_index: 0, populates: true, sources: ["RAW.TOTALS", "STAGING.TOTALS@LOG"] },
            ] },
            { name: "RAW.TOTALS", object_dependencies: [{ name: "REPORTS.HIDDEN", kind: "view" }] },
        ],
    };
    const { nodes, edges } = buildGraph(analysis, "tables", "REPORTS.TOTALS");
    const tables = new Map(nodes.filter(node => node.type === "table").map(node => [node.tableName, node]));
    assert.equal(tables.get("STAGING.TOTALS").boundary, "");
    assert.equal(tables.get("RAW.TOTALS").boundary, "Foreign schema");
    assert.equal(tables.get("STAGING.TOTALS@LOG").boundary, "Database link");
    assert.ok(!tables.has("REPORTS.HIDDEN"));
    assert.ok(edges.some(edge => edge.source === tables.get("STAGING.TOTALS").id
        && edge.target === tables.get("PUBLIC.INPUTS").id));
    const writers = nodes.filter(node => node.type === "step");
    assert.deepEqual(writers.map(node => node.compactLabel || node.label),
        ["REPORTS.BATCH.LOAD", "STAGING.BATCH.LOAD"]);
});

test("very deep chains return an explicitly limited graph without using recursive calls", () => {
    const routines = [];
    const tables = [];
    for (let index = 0; index < 1500; index += 1) {
        const id = `write-${index}`;
        routines.push(routine(id, id, [step("INSERT", 3)]));
        tables.push({ name: `TRREPS.T_${index}`, write_steps: [
            { routine_id: id, step_index: 0, populates: true, sources: [`TRREPS.T_${index + 1}`] },
        ] });
    }
    const graph = buildGraph({ routines, tables }, "tables", "TRREPS.T_0");
    assert.equal(graph.limited, true);
    assert.equal(graph.nodes.length, 800);
    assert.ok(graph.deepest > 300);
    assert.equal(graph.nodes.filter((node) => node.focus).length, 1);
    assert.equal(graph.hasCycles, false);
});

test("routine flow shows steps in source order with separate table reads and writes", () => {
    const { nodes, edges } = buildGraph({ routines: [writer] }, "routines", writer.id);
    const steps = nodes.filter((node) => node.type === "step");
    assert.deepEqual(steps.map((node) => node.line), [3, 4, 5]);
    assert.deepEqual(steps.map((node) => node.writesData), [false, true, true]);
    assert.equal(nodes.find((node) => node.focus).routineId, writer.id);
    assert.equal(edges.filter((edge) => edge.type === "sequence").length, 3);
    assert.ok(edges.some((edge) => edge.type === "read" && edge.target === steps[2].id));
    assert.ok(edges.some((edge) => edge.type === "write" && edge.source === steps[2].id));
});

test("call graph includes both directions and places unresolved calls at their source lines", () => {
    const selected = routine("selected", "REFRESH", [], [{ name: "NEXT_JOB", line: 8, resolution: "external" }]);
    const caller = routine("caller", "BATCH", [], [{ name: "REFRESH", line: 6, target_id: selected.id, resolution: "resolved" }]);
    const { nodes, edges } = buildGraph({ routines: [selected, caller] }, "calls", selected.id);
    const focus = nodes.find((node) => node.focus);
    const external = nodes.find((node) => node.type === "external");
    assert.equal(external.line, 8);
    assert.equal(external.callIndex, 0);
    assert.ok(edges.some((edge) => edge.target === focus.id && edge.type === "call" && edge.line === 6));
    assert.ok(edges.some((edge) => edge.source === focus.id && edge.target === external.id && edge.type === "unresolved"));
});

test("Oracle-supplied calls are informational and repeated uses keep their source links", () => {
    const main = routine("main", "REFRESH", [], [
        { name: "DBMS_OUTPUT.PUT_LINE", line: 6, resolution: "oracle" },
        { name: "DBMS_OUTPUT.PUT_LINE", line: 9, resolution: "oracle" },
        { name: "CUSTOM_JOBS.COPY_DATA", line: 10, resolution: "external" },
    ]);
    const { nodes, edges } = buildGraph({ routines: [main] }, "calls", main.id);
    const oracle = nodes.filter((node) => node.type === "oracle");
    assert.equal(oracle.length, 1);
    assert.equal(oracle[0].caption, "Oracle-supplied routine");
    assert.deepEqual(oracle[0].callIndices, [0, 1]);
    assert.ok(edges.some((edge) => edge.target === oracle[0].id && edge.type === "oracle"));
    assert.equal(edges.filter((edge) => edge.type === "unresolved").length, 1);
});
