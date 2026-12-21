(() => {
    "use strict";

    const list = (value) => Array.isArray(value) ? value : [];
    const routineName = (routine) => routine.qualified_name || routine.name || routine.id;

    function diagram(title, lanes) {
        const nodes = new Map();
        const edges = new Map();
        return {
            node(key, label, type, lane, data = {}) {
                if (!nodes.has(key)) nodes.set(key, { id: `${type}-${nodes.size + 1}`, label, type, lane, ...data });
                return nodes.get(key).id;
            },
            edge(source, target, label, type, data = {}) {
                const key = JSON.stringify([source, target, type, data.routineId, data.callIndex]);
                if (!edges.has(key)) edges.set(key, { source, target, label, type, ...data });
            },
            result() {
                const values = [...nodes.values()];
                const occupied = new Set(values.map((node) => node.lane));
                return { nodes: values, edges: [...edges.values()], lanes: lanes.filter((lane) => occupied.has(lane)), title };
            },
        };
    }

    function tableNode(graph, name, lane, data = {}) {
        return graph.node(JSON.stringify(["table", lane, name]), name, "table", lane, { tableName: name, ...data });
    }

    function routineNode(graph, routine, lane, data = {}) {
        return graph.node(JSON.stringify(["routine", routine.id]), routineName(routine), "routine", lane, {
            routineId: routine.id,
            fileId: routine.file_id,
            line: routine.start_line,
            caption: routine.declaration_only ? "Declaration" : routine.kind,
            ...data,
        });
    }

    function stepNode(graph, routine, index, lane, showRoutineName = false, compact = true) {
        const step = list(routine.steps)[index];
        if (!step) return null;
        const kind = step.kind || "Statement";
        const location = step.line ? `Line ${step.line}` : "";
        const info = step.dynamic_sql;
        const caption = step.dynamic ? [
            info?.resolution === "partial" ? "Dynamic · Partial" : "Dynamic SQL",
            showRoutineName && kind, info?.variants > 1 && `${info.variant}/${info.variants}`,
            step.line && "L" + step.line
        ].filter(Boolean).join(" · ") : showRoutineName && location ? `${kind} · ${location}` : location;
        return graph.node(JSON.stringify(["step", routine.id, index]), showRoutineName ? routineName(routine) : kind, "step", lane, {
            routineId: routine.id, stepIndex: index, fileId: routine.file_id, line: step.line, caption,
            writesData: showRoutineName || list(step.writes).length > 0,
            ...(step.dynamic && { dynamic: true, partial: info?.resolution === "partial" }),
            ...(showRoutineName && compact && { compactLabel: routine.name || routineName(routine) }),
        });
    }

    function schemaScope(analysis) {
        return new Set(list(analysis.schemas).length ? analysis.schemas : [analysis.home_schema || "TRREPS"]);
    }

    function terminal(name, schemas) {
        if (name.replace(/"(?:[^"]|"")*"/g, "").includes("@")) return "Database link";
        if (name === "DUAL" || name === "SYS.DUAL") return "Oracle row source";
        const prefix = name.match(/^("(?:[^"]|"")*"|[^."@]+)\./)?.[1];
        const owner = prefix?.startsWith('"') ? prefix.slice(1, -1).replaceAll('""', '"') : prefix;
        return owner && !schemas.has(owner) ? "Foreign schema" : "";
    }

    function tableOptions(analysis) {
        const schemas = schemaScope(analysis);
        const entries = list(analysis.tables).filter((table) => !terminal(table.name, schemas)
            || (table.object_type === "SYNONYM" && table.name.startsWith("PUBLIC.")));
        const hasInputs = (table) => Number(list(table.write_steps).some((step) => step.populates)
            || list(table.object_dependencies).length > 0);
        return entries.map((table) => ({ id: table.name, label: table.name, objectType: table.object_type, priority: hasInputs(table) }))
            .sort((a, b) => b.priority - a.priority || a.label.localeCompare(b.label));
    }

    function tableGraph(focus, tables, routines, schemas) {
        const maxNodes = 800;
        const maxEdges = 2400;
        const entryFor = (name) => ({ name, writes: [], dependencies: [], inputs: new Map(), depth: 0 });
        const entries = new Map([[focus, entryFor(focus)]]);
        const operations = new Map();
        let limited = false;
        let edgeCount = 0;

        // The iterator visits newly discovered tables once, including shared inputs.
        for (const entry of entries.values()) {
            const record = tables.get(entry.name);
            const publicAlias = record?.object_type === "SYNONYM" && entry.name.startsWith("PUBLIC.");
            entry.boundary = publicAlias ? "" : terminal(entry.name, schemas);
            if (entry.boundary) continue;
            const writes = list(record?.write_steps).filter((evidence) => evidence.populates);
            for (const dependency of list(record?.object_dependencies)) {
                const name = dependency.name;
                if (!name || (!entries.has(name) && entries.size + operations.size >= maxNodes) || edgeCount >= maxEdges) {
                    limited = true;
                    continue;
                }
                if (!entries.has(name)) entries.set(name, entryFor(name));
                if (!entry.inputs.has(name)) entry.inputs.set(name, new Set());
                entry.dependencies.push(dependency);
                edgeCount++;
            }
            if (!writes.length && !entry.dependencies.length) entry.boundary = "No writer found";
            for (const evidence of writes) {
                const routine = routines.get(evidence.routine_id);
                const step = routine?.steps[evidence.step_index];
                if (!step) continue;
                const key = [routine.id, evidence.step_index].join(":");
                let write = operations.get(key);
                if ((!write && entries.size + operations.size >= maxNodes) || edgeCount >= maxEdges) {
                    limited = true;
                    break;
                }
                if (!write) {
                    write = { routine, step, index: evidence.step_index, depth: Infinity, inputs: new Map() };
                    operations.set(key, write);
                }
                const sources = list(evidence.sources);
                entry.writes.push({ write, existingRows: evidence.reads_target || sources.includes(entry.name),
                    viaSynonyms: list(evidence.via_synonyms) });
                edgeCount += 1;
                for (const name of sources) {
                    if (name === entry.name) continue;
                    if ((!entries.has(name) && entries.size + operations.size >= maxNodes)
                        || (!write.inputs.has(name) && edgeCount >= maxEdges)) {
                        limited = true;
                        continue;
                    }
                    if (!entries.has(name)) entries.set(name, entryFor(name));
                    if (!write.inputs.has(name)) {
                        edgeCount += 1;
                        write.inputs.set(name, false);
                    }
                    if (!entry.inputs.has(name)) entry.inputs.set(name, new Set());
                    entry.inputs.get(name).add(write);
                }
            }
        }

        // Iterative DFS leaves cyclic inputs visible and orders the remaining dependencies.
        const visited = new Set([focus]);
        const active = new Set([focus]);
        const ordered = [];
        const stack = [[entries.get(focus), entries.get(focus).inputs.keys()]];
        const backEdges = new Map();
        while (stack.length) {
            const [entry, inputs] = stack[stack.length - 1];
            const next = inputs.next();
            if (next.done) {
                active.delete(entry.name);
                ordered.push(entry);
                stack.pop();
            } else if (active.has(next.value)) {
                if (!backEdges.has(entry.name)) backEdges.set(entry.name, new Set());
                backEdges.get(entry.name).add(next.value);
            } else if (!visited.has(next.value)) {
                const source = entries.get(next.value);
                visited.add(source.name);
                active.add(source.name);
                stack.push([source, source.inputs.keys()]);
            }
        }
        for (const entry of ordered.reverse()) {
            for (const { write } of entry.writes) write.depth = Math.min(write.depth, entry.depth);
            for (const [name, writes] of entry.inputs) {
                if (backEdges.get(entry.name)?.has(name)) {
                    for (const write of writes) write.inputs.set(name, true);
                } else {
                    const source = entries.get(name);
                    source.depth = Math.max(source.depth, entry.depth + 1);
                }
            }
        }

        const deepest = Math.max(...[...entries.values()].map(({ depth }) => depth));
        const tableLane = (depth) => depth === 0 ? "Selected object" : "Upstream " + depth;
        const writeLane = (depth) => depth === 0 ? "Target writes" : "Level " + depth + " writes";
        const lanes = [];
        for (let depth = deepest; depth >= 0; depth -= 1) lanes.push(writeLane(depth), tableLane(depth));
        const graph = diagram(focus, lanes);
        const writerNode = (write) => stepNode(graph, write.routine, write.index, writeLane(write.depth), true, schemas.size === 1);
        const nodes = new Map();
        for (const entry of entries.values()) {
            const objectType = tables.get(entry.name)?.object_type;
            nodes.set(entry.name, tableNode(graph, entry.name, tableLane(entry.depth), {
                focus: entry.name === focus, boundary: entry.boundary,
                objectType,
                caption: entry.boundary || (objectType && !["TABLE", "RELATION"].includes(objectType) ? objectType
                    : entry.name === focus ? "Selected table" : "Upstream table"),
            }));
        }
        for (const entry of entries.values()) {
            for (const dependency of entry.dependencies) {
                const cycle = backEdges.get(entry.name)?.has(dependency.name);
                const label = { synonym: "Synonym target", view: "View input", materialized_view: "Materialized view input" }[dependency.kind] || "Object input";
                graph.edge(nodes.get(dependency.name), nodes.get(entry.name), cycle ? "Cycle input" : label,
                    cycle ? "cycle" : "object", { dependency, tableName: entry.name });
            }
            for (const { write, existingRows, viaSynonyms } of entry.writes) {
                const operation = writerNode(write);
                graph.edge(operation, nodes.get(entry.name), write.step.kind, "write", { existingRows, viaSynonyms });
            }
        }
        for (const write of operations.values()) {
            const operation = writerNode(write);
            for (const [name, cycle] of write.inputs) {
                graph.edge(nodes.get(name), operation, cycle ? "Cycle input" : "SQL input", cycle ? "cycle" : "read");
            }
        }
        return { ...graph.result(), limited, hasCycles: backEdges.size > 0, deepest };
    }

    function branchPath(info, index) {
        if (info?.branch_path?.length) return info.branch_path;
        // Older snapshots have one statement per alternative. The offset
        // identifies a single group even when two execution sites are adjacent.
        return info?.variants > 1 ? [["legacy-" + (index - info.variant + 1), info.variant]] : [];
    }

    function routineGraph(routine, tables) {
        const graph = diagram(routineName(routine), ["Read tables", "Routine steps", "Written tables"]);
        let previous = [routineNode(graph, routine, "Routine steps", { focus: true })];
        const forks = [];
        list(routine.steps).forEach((step, index) => {
            const operation = stepNode(graph, routine, index, "Routine steps");
            const path = branchPath(step.dynamic_sql, index);
            // Keep common ancestors, including the fork whose branch changes.
            let shared = 0;
            while (shared < forks.length && forks[shared].site === path[shared]?.[0]) {
                const sameBranch = forks[shared].variant === path[shared][1];
                shared++;
                if (!sameBranch) break;
            }
            // Rejoin completed nested alternatives before switching an outer branch.
            while (forks.length > shared) previous = forks.pop().exits.concat(previous);
            const alternatives = [];
            for (const [level, [site, variant]] of path.entries()) {
                const fork = forks[level];
                if (fork?.variant === variant) continue;
                if (fork) {
                    fork.exits.push(...previous);
                    previous = fork.entry;
                    fork.variant = variant;
                } else {
                    forks.push({ site, variant, entry: previous, exits: [] });
                }
                alternatives.push(variant);
            }
            const label = alternatives.length ? "Alternative " + alternatives.join(".") : "Source order";
            for (const prior of previous) {
                graph.edge(prior, operation, label, "sequence");
            }
            previous = [operation];
            const sources = rowsForStep(step);
            for (const name of sources) {
                const filterOnly = list(step.filter_sources).includes(name);
                const objectType = tables.get(name)?.object_type;
                graph.edge(tableNode(graph, name, "Read tables", { objectType, caption: objectType }), operation, filterOnly ? "Filters rows" : "Reads", filterOnly ? "filter" : "read");
            }
            for (const name of list(step.target_reads)) {
                graph.edge(tableNode(graph, name, "Read tables"), operation, "Reads existing rows", "read-target");
            }
            for (const name of list(step.writes)) {
                const objectType = tables.get(name)?.object_type;
                graph.edge(operation, tableNode(graph, name, "Written tables", { objectType, caption: objectType }), "Writes", "write");
            }
        });
        return graph.result();
    }

    function rowsForStep(step) {
        return Array.isArray(step.source_tables)
            ? [...new Set([...step.source_tables, ...list(step.filter_sources)])]
            : list(step.reads).filter((name) => !list(step.target_reads).includes(name));
    }

    const resolutionLabels = {
        ambiguous: "Ambiguous overload",
        arity: "Argument count mismatch",
        declaration: "Implementation unavailable",
        external: "Definition not loaded",
        member: "Object or collection method",
        oracle: "Oracle-supplied routine",
    };

    function callGraph(routine, routines) {
        const graph = diagram(routineName(routine), ["Callers", "Selected routine", "Called routines"]);
        const focus = routineNode(graph, routine, "Selected routine", { focus: true });
        function connect(caller, from, call, index, target, callIndices) {
            const evidence = { routineId: caller.id, callIndex: index, fileId: caller.file_id, line: call.line, callIndices };
            const caption = Object.hasOwn(resolutionLabels, call.resolution) ? resolutionLabels[call.resolution] : "Unresolved call";
            const nodeType = call.resolution === "oracle" ? "oracle" : "external";
            const to = target ?? graph.node(JSON.stringify([nodeType, caller.id, index]), call.name, nodeType, "Called routines", {
                caption, ...evidence,
            });
            const edgeType = target ? "call" : nodeType === "oracle" ? "oracle" : "unresolved";
            graph.edge(from, to, call.resolution === "declaration" ? "Calls declaration" : "Calls", edgeType, evidence);
        }
        for (const caller of routines.values()) {
            if (caller.id === routine.id) continue;
            list(caller.calls).forEach((call, index) => {
                if (call.target_id !== routine.id) return;
                connect(caller, routineNode(graph, caller, "Callers"), call, index, focus);
            });
        }
        const oracleCalls = new Map();
        const calls = list(routine.calls);
        calls.forEach((call, index) => {
            if (call.resolution === "oracle") {
                if (!oracleCalls.has(call.name)) oracleCalls.set(call.name, []);
                oracleCalls.get(call.name).push(index);
                return;
            }
            const callee = routines.get(call.target_id);
            connect(routine, focus, call, index, callee ? routineNode(graph, callee, "Called routines") : null);
        });
        for (const indices of oracleCalls.values()) {
            const [index] = indices;
            connect(routine, focus, calls[index], index, null, indices);
        }
        return graph.result();
    }

    function buildGraph(analysis, view, focus) {
        const routines = new Map(list(analysis?.routines).map((routine) => [routine.id, routine]));
        const tables = new Map(list(analysis?.tables).map((item) => [item.name, item]));
        if (view === "tables") {
            const name = tables.has(focus) ? focus : tableOptions(analysis)[0]?.id;
            return name ? tableGraph(name, tables, routines, schemaScope(analysis)) : diagram("Table lineage", []).result();
        }
        const routine = routines.get(focus) || [...routines.values()].find((item) => !item.declaration_only) || routines.values().next().value;
        if (!routine) return diagram("Routine lineage", []).result();
        return view === "calls" ? callGraph(routine, routines) : routineGraph(routine, tables);
    }

    const api = { buildGraph, tableOptions };
    if (typeof module === "object" && module.exports) module.exports = api;
    if (typeof window === "object") window.QueryCanvasProcedureGraphModel = api;
})();
