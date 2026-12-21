// A detail scan and a streaming database scan share the same graph query API.
// This file runs in the map worker. No source text leaves the current workspace.
(() => {
    "use strict";

    const dataKinds = new Set(["TABLE", "VIEW", "MATERIALIZED VIEW", "SYNONYM", "RELATION"]);
    const codeKinds = new Set(["PROCEDURE", "FUNCTION", "TRIGGER", "PACKAGE", "PACKAGE BODY",
        "ANONYMOUS", "INITIALIZATION", "STATEMENT", "TYPE", "TYPE BODY"]);
    const qualify = (full, fallback) => {
        const prefix = /^("(?:[^"]|"")*"|[^."@]+)\./.exec(full);
        if (!prefix) return [fallback, full];
        const owner = prefix[1];
        return [owner.startsWith('"') ? owner.slice(1, -1).replaceAll('""', '"') : owner, full.slice(prefix[0].length)];
    };

    function indexProcedureDetails(graph, analysis) {
        const home = analysis.home_schema || "";
        const objects = new Map(), routines = new Map();
        graph.detailIndex = new Map();
        const relation = (full, kind = "RELATION") => {
            if (objects.has(full)) return objects.get(full);
            const [owner, name] = qualify(full, full === "DUAL" ? "SYS" : home);
            const node = graph.object(owner, name, kind);
            node.detailId = full;
            graph.detailIndex.set(full, node);
            objects.set(full, node);
            return node;
        };
        for (const table of analysis.tables) {
            const node = relation(table.name, table.object_type);
            node.definition = table.definition;
            node.columns = table.column_lineage;
        }
        for (const table of analysis.tables) {
            for (const input of table.object_dependencies || []) {
                const label = input.kind === "synonym" ? "Synonym target" : input.source === "catalog" ?
                    "Oracle dependency" : input.kind === "materialized_view" ? "Materialized view input" : "View input";
                graph.connect(relation(input.name), relation(table.name), label);
            }
        }
        for (const routine of analysis.routines) {
            const [owner, unitName] = qualify(routine.unit_name, home);
            const name = unitName + routine.qualified_name.slice(routine.unit_name.length);
            // Overloads and several SQL statements on the same line need distinct identities.
            const node = graph.object(owner, name, routine.kind, routine.id);
            node.detailId = routine.id;
            node.location = routine.file_name + " · line " + routine.start_line;
            routines.set(routine.id, node);
            graph.detailIndex.set(routine.id, node);
            if (routine.unit_kind === "PACKAGE BODY" || routine.unit_kind === "PACKAGE") {
                graph.connect(graph.object(owner, unitName, routine.unit_kind), node, "Contains");
            }
            routine.steps.forEach((step, index) => {
                if (!step.sql) return;
                const statement = graph.object(owner, name + " · " + step.kind + " (line " + step.line + ")",
                    "STATEMENT", routine.id + "/" + index);
                statement.evidence = {...step, routine:owner + "." + name, routine_id:routine.id,
                    file_name:routine.file_name, file_id:routine.file_id, step_index:index};
                graph.connect(node, statement, "Contains");
                for (const input of step.source_tables || step.reads || []) graph.connect(relation(input), statement, "Reads");
                for (const target of step.target_reads || []) graph.connect(relation(target), statement, "Existing rows");
                const change = step.kind === "DELETE" ? "Deletes" :
                    /^(DROP|TRUNCATE|ALTER)\b/.test(step.kind) ||
                    (step.kind === "CREATE" && !step.source_tables?.length && !step.write_details?.length) ? "Modifies" : "Writes";
                for (const target of step.writes || []) {
                    graph.connect(statement, relation(target), change);
                    for (const alias of step.write_synonyms?.[target] || []) graph.connect(statement, relation(alias), change);
                }
            });
        }
        for (const routine of analysis.routines) {
            for (const call of routine.calls || []) {
                const target = routines.get(call.target_id);
                if (target) graph.connect(routines.get(routine.id), target, "Calls");
            }
        }
        graph.revision++;
    }

    // Match known objects before falling back to partial names. Ambiguous
    // identifiers must be disambiguated by the user, including procedure overloads.
    function search(graph, term, offset) {
        const key = term.trim().toLowerCase();
        const words = key.split(/\s+/);
        const size = 20;
        let rank = 0, total = 0;
        const items = [];
        for (const node of graph.nodes) {
            if ((!dataKinds.has(node.kind) && !codeKinds.has(node.kind)) || node.kind === "STATEMENT") continue;
            const name = node.name.toLowerCase();
            const score = node.search === key ? 4 :
                name === key ? 3 : node.search.endsWith("." + key) ? 2 :
                words.every(word => node.search.includes(word)) ? 1 : 0;
            if (!score || score < rank) continue;
            if (score > rank) {
                total = 0;
                rank = score;
                items.length = 0;
            }
            if (total++ >= offset && items.length < size) items.push({...graph.info(node), location:node.location});
        }
        return {items, total, offset, pageSize:size, term};
    }

    function columns(graph, subject, column, offset) {
        const filter = (column || "").trim().toUpperCase();
        const rows = [];
        const pageSize = 12;
        let total = 0, hidden = 0, wildcard = false, legacy = false;
        // A shared reporting table may have thousands of statements with
        // many assignments each. Keep only the requested page of matches.
        function collect(node, assignment, branch) {
            if (filter && !assignment.column.toUpperCase().includes(filter)) return;
            if (total++ >= offset && rows.length < pageSize) rows.push({node, assignment, branch});
        }
        for (const field of subject.columns || []) {
            if (!field.output || field.output === "*" || field.output.endsWith(".*")) {
                wildcard = true;
                continue;
            }
            collect(subject, {column:field.output, sources:field.sources});
        }
        for (const edge of subject.incoming) {
            if (edge.label !== "Writes") continue;
            const node = edge.source;
            if (!node.evidence) legacy = true;
            const branches = node.evidence?.write_details || [];
            let named = false;
            for (const branch of branches) {
                for (const assignment of branch.assignments || []) {
                    if (!assignment.column) continue;
                    named = true;
                    collect(node, assignment, branch);
                }
            }
            if (!named || branches.some(b => b.action !== "DELETE" && (!b.assignments?.length ||
                    b.assignments.some(a => !a.column)))) hidden++;
        }
        let summary = total ? total.toLocaleString() + (total === 1 ? " named mapping" : " named mappings") +
            (filter ? " matching “" + column + "”." : " found in this analysis.") : "No named column mapping was found" +
            (filter ? " for “" + column + "”." : ".");
        if (legacy) summary += " Refresh the map to load target columns for older entries.";
        else if (hidden) summary += " " + hidden + (hidden === 1 ? " write has" : " writes have") +
            " incomplete target names. Inspect the write SQL for wildcards or omitted column lists.";
        if (wildcard) summary += " The view includes a wildcard that could not be expanded.";
        if (subject.kind === "SYNONYM") summary += " Follow the synonym target to see its columns.";
        if (subject.definitionHash) summary += " Inspect the Oracle definition for its output columns.";
        const items = rows.map(({node, assignment, branch}) => {
            const title = branch ? [branch.branch, branch.action].filter(Boolean).join(" · ") : "View output";
            const e = node.evidence;
            const output = assignment.column;
            const source = assignment.sources?.join(", ");
            const explanation = source ? output + " uses " + source + "." :
                assignment.expression ? output + " is assigned the expression below." : "The scan identifies this target column. Inspect SQL for the expression.";
            return {type:"column", node:graph.info(node), title:output + " · " + title, explanation,
                evidence:e ? {line:e.line, file_name:e.file_name, file_id:e.file_id, controls:e.controls,
                    statement_hash:e.statement_hash, unit_name:e.unit_name, unit_kind:e.unit_kind, text:e.text,
                    notes:e.notes, warning:e.warning, dynamic:e.dynamic, dynamic_sql:e.dynamic_sql, record_inputs:e.record_inputs,
                    write_details:[{...branch, assignments:[assignment]}]} : undefined};
        });
        return {subject:graph.info(subject), question:"columns", column, summary, offset, pageSize,
            total, items, definition:subject.definition};
    }

    function explainRequest(graph, data) {
        const {id, detailId, question, term, column, offset = 0} = data;
        if (data.type === "explain-search") return search(graph, term, offset);
        if (data.type === "explain-links") return self.queryLineage(graph, data);
        const subject = detailId ? graph.detailIndex?.get(detailId) : graph.get(id);
        if (!subject || subject.members || !dataKinds.has(subject.kind) && !codeKinds.has(subject.kind)) return null;
        if (!dataKinds.has(subject.kind)) return self.queryLineage(graph, {id:subject.id, question:"routine", offset});
        if (question === "columns") return columns(graph, subject, column, offset);
        const selected = ["writers", "origins", "impact"].includes(question) ? question : "writers";
        return self.queryLineage(graph, {id:subject.id, question:selected, offset});
    }

    Object.assign(self, {indexProcedureDetails, explainRequest});
})();
