// Query the loaded map in the worker. Only materialize evidence for the visible page.
(() => {
    "use strict";

    const pageSize = 8;
    const linkPageSize = 12;
    const cached = new WeakMap();
    const nameOf = node => node.owner ? node.owner + "." + node.name : node.name;
    const count = (n, one, many = one + "s") => n.toLocaleString() + " " + (n === 1 ? one : many);
    const writeLabels = new Set(["Writes", "Deletes", "Modifies"]);
    const statementLabel = /^(.+) · (.+) \(line (\d+)\)(?: #(\d+))?$/;

    function operation(node) {
        return node.evidence?.kind || statementLabel.exec(node.name)?.[2] || "";
    }

    function population(edge) {
        return edge.label === "Writes";
    }

    function inputList(nodes) {
        const first = nodes.slice(0, 2).map(nameOf);
        return nodes.length > 2 ? first.join(", ") + " and " + (nodes.length - 2) + " more" : first.join(" and ");
    }

    // A single fan-in statement may have more inputs than the rest of
    // the answer combined. Send only the visible links to the document.
    function linkPage(graph, nodes, offset = 0) {
        return {offset, pageSize:linkPageSize, total:nodes.length,
            items:nodes.slice(offset, offset + linkPageSize).map(node => graph.info(node))};
    }

    function related(graph, node) {
        const inputs = [], existing = [], targets = [], aliases = [];
        for (const {label, source} of node.incoming) {
            if (label === "Reads") inputs.push(source);
            if (label === "Existing rows") existing.push(source);
        }
        for (const {label, target} of node.outgoing) {
            if (writeLabels.has(label)) (target.kind === "SYNONYM" ? aliases : targets).push(target);
        }
        return {inputs, existing, targets, aliases};
    }

    function statement(graph, node, type = "statement") {
        const parent = node.incoming.find(edge => edge.label === "Contains")?.source;
        const label = statementLabel.exec(node.name);
        const evidence = node.evidence || {};
        const line = evidence.line || label?.[3];
        const writer = evidence.routine || (parent ? nameOf(parent) : label ? nameOf({...node, name:label[1]}) : nameOf(node));
        const {inputs, existing, targets, aliases} = related(graph, node);
        const writes = node.outgoing.filter(e => writeLabels.has(e.label));
        const destination = inputList(targets.length ? targets : aliases);
        const action = operation(node) || (writes[0]?.label === "Deletes" ? "DELETE" : "SQL");
        const title = [writer, line && "line " + line,
            !evidence.dynamic_sql?.variants && label?.[4] && "#" + label[4]].filter(Boolean).join(" · ");
        const sentences = [];
        if (destination) {
            const verb = {
                INSERT: "Inserts rows into", UPDATE: "Updates existing rows in", DELETE: "Deletes rows from",
                MERGE: "Matches incoming rows against", TRUNCATE: "Clears all rows from", DROP: "Drops",
                ALTER: "Alters", CREATE: "Creates"
            }[action.split(" ")[0]] || "Writes to";
            sentences.push(verb + " " + destination + (aliases.length && targets.length ? " via " + inputList(aliases) : "") + ".");
            if (action === "MERGE") {
                const actions = new Set(evidence.write_details?.map(branch => branch.action));
                if (actions.has("UPDATE")) sentences.push("Matched rows can be updated.");
                if (actions.has("INSERT")) sentences.push("Unmatched rows can be inserted.");
                if (actions.has("DELETE")) sentences.push("Updated rows can be deleted.");
            }
        }
        if (inputs.length) {
            const verb = evidence.record_inputs?.length ? "Uses cursor rows from " :
                action === "DELETE" ? "The deletion reads " : "Reads ";
            sentences.push(verb + inputList(inputs) + ".");
        } else if (evidence.dynamic_sql?.resolution === "partial") {
            sentences.push("No table input could be confirmed from the available SQL fragments.");
        } else if (!destination || writes.some(population)) {
            sentences.push(existing.length ? "No other table input was identified." : "No table input was identified.");
        }
        return {type, title, action, explanation:sentences.join(" "), node:graph.info(node),
            routine:parent && graph.info(parent), evidence:{kind:action, routine:writer, line:line && Number(line),
                controls:evidence.controls, text:evidence.text, notes:evidence.notes, warning:evidence.warning,
                record_inputs:evidence.record_inputs,
                file_id:evidence.file_id, file_name:evidence.file_name, dynamic:evidence.dynamic, dynamic_sql:evidence.dynamic_sql,
                statement_hash:evidence.statement_hash, unit_name:evidence.unit_name, unit_kind:evidence.unit_kind,
                write_details:evidence.write_details,
                column_lineage:evidence.write_details?.length ? undefined : evidence.column_lineage?.slice(0,129)},
            inputs:linkPage(graph,inputs), existing:linkPage(graph,existing),
            targets:linkPage(graph,targets), aliases:linkPage(graph,aliases)};
    }

    function dependency(graph, edge) {
        const {source, target, label} = edge;
        const from = nameOf(source), to = nameOf(target);
        const explanation = {
            "Synonym target": to + " is another name for " + from + ". Follow the target to see how its data is populated.",
            "View input": "The defining query of " + to + " reads " + from + ".",
            "Materialized view input": "The refresh query for " + to + " reads " + from + ".",
            "Oracle dependency": "Oracle lists " + from + " as a dependency of " + to + ". The exact SQL usage is unresolved.",
            "Trigger target": to + " is a trigger on " + from + ". This link identifies what can fire the trigger.",
            "Calls": from + " calls " + to + ". Open the called routine to inspect its own SQL."
        }[label];
        const other = label === "Calls" ? target : source;
        const type = ["Calls","Trigger target","Oracle dependency"].includes(label) ? "reference" : "dependency";
        return {type, title:label + " · " + nameOf(other), explanation, node:graph.info(other)};
    }

    function writers(graph, subject) {
        const populationSteps = [], changes = [], inputs = [];
        for (const edge of subject.incoming) {
            if (writeLabels.has(edge.label)) (population(edge) ? populationSteps : changes).push(edge.source);
            else if (graph.dataLink(edge)) inputs.push(edge);
        }
        const items = [...inputs, ...populationSteps, ...changes.map(step => ({change:step}))];
        const facts = [];
        if (inputs.length) {
            if (subject.kind === "SYNONYM") facts.push(nameOf(subject) + " points to " + nameOf(inputs[0].source) + ".");
            else facts.push(nameOf(subject) + " depends on " + inputList(inputs.map(edge => edge.source)) + ".");
        }
        if (populationSteps.length) {
            const writers = new Set(), sources = new Set(), operations = new Map();
            let alternatives = false, partial = false;
            for (const step of populationSteps) {
                if (step.evidence?.dynamic_sql?.variants > 1) alternatives = true;
                if (step.evidence?.dynamic_sql?.resolution === "partial") partial = true;
                const action = operation(step) || "write";
                operations.set(action, (operations.get(action) || 0) + 1);
                for (const input of step.incoming) {
                    if (input.label === "Contains") writers.add(input.source);
                    if (input.label === "Reads" && input.source !== subject) sources.add(input.source);
                }
            }
            const kinds = [...operations].map(([kind, n]) => n + " " + kind).join(", ");
            const who = writers.size ? inputList([...writers]) : "The loaded SQL";
            const conditional = alternatives || partial;
            const verb = conditional ? " can write to " : writers.size > 1 ? " write to " : " writes to ";
            facts.push(who + verb + nameOf(subject) + " (" + kinds + ").");
            if (sources.size) facts.push((conditional ? "Possible inputs include " : "These statements read ") + inputList([...sources]) + ".");
            if (alternatives) facts.push("The SQL used depends on which branch runs.");
            if (partial) facts.push("Runtime input may add other dependencies.");
        }
        if (changes.length) facts.push("The scan also found " + count(changes.length, "other change") + " listed separately below.");
        let summary = facts.join(" ");
        if (!populationSteps.length && !inputs.length) {
            const gap = subject.kind === "SYNONYM" ? "The synonym target is unavailable" :
                subject.kind.includes("VIEW") ? "No defining input was found" : "No statement populating this object was found";
            summary = (summary ? summary + " " : "") + gap + " in this scan.";
        }
        return {summary, items, render:item => item.change ? {...statement(graph, item.change), otherChange:true} :
            item.kind === "STATEMENT" ? statement(graph, item) : dependency(graph, item)};
    }

    function routine(graph, subject) {
        const containers = new Set([subject]), steps = new Set(), references = [];
        // Oracle lists the package specification and implementation separately.
        if (subject.kind === "PACKAGE") {
            const body = graph.byKey.get(subject.owner + "\0" + subject.name + "\0PACKAGE BODY");
            if (body) containers.add(body);
        }
        for (const unit of containers) {
            if (unit.kind === "STATEMENT") {
                steps.add(unit);
                continue;
            }
            for (const edge of unit.outgoing) {
                if (edge.label === "Contains") containers.add(edge.target);
                if (edge.label === "Calls") references.push(edge);
            }
            for (const edge of unit.incoming) {
                if (edge.label === "Trigger target" || edge.label === "Oracle dependency") references.push(edge);
            }
        }
        const used = new Set();
        let changes = 0;
        for (const step of steps) {
            if (step.outgoing.some(e => writeLabels.has(e.label))) changes++;
            for (const edge of step.incoming) if (edge.label !== "Contains") used.add(edge.source);
            for (const edge of step.outgoing) used.add(edge.target);
        }
        const links = references.filter(e => e.label !== "Oracle dependency" || (!used.has(e.source) && !containers.has(e.source)));
        const summary = steps.size
            ? nameOf(subject) + " contains " + count(steps.size, "SQL statement") + ". " + count(changes, "statement") +
                (changes === 1 ? " changes" : " change") + " data or objects."
            : "No SQL statements were resolved for " + nameOf(subject) + " in the loaded sources.";
        return {summary, items:[...steps, ...links], render:item => item.kind === "STATEMENT" ?
            statement(graph, item) : dependency(graph, item)};
    }

    // Keep both ends visible even on exceptionally long paths. The label on
    // each object identifies its outgoing edge in the original data direction.
    function pathInfo(graph, node, links, distance, reverse) {
        const path = [], omitted = Math.max(0, distance + 1 - 12);
        for (let i = 0; i <= distance; ++i) {
            const position = reverse ? distance - i : i;
            const edge = links.get(node);
            if (!omitted || position < 6 || position > distance - 6) {
                const label = reverse ? path.at(-1)?.incoming : edge?.label;
                const ref = graph.info(node);
                if (omitted && position === 5) ref.skippedAfter = omitted;
                else if (label) ref.label = label;
                if (reverse) ref.incoming = edge?.label;
                path.push(ref);
            }
            node = reverse ? edge?.source : edge?.target;
        }
        if (reverse) {
            path.reverse();
            for (const ref of path) delete ref.incoming;
        }
        return {distance, path, omitted};
    }

    function origins(graph, subject) {
        const {origins:items, cycle, next} = graph.sources(subject);
        const summary = items.length === 1 && !items[0].distance
            ? "The trace stops at " + nameOf(subject) + ". No upstream data source is visible in this scan."
            : items.length
            ? count(items.length, "earliest known source") + " for " + nameOf(subject) + ". Each result shows a shortest known path."
            : "All visible paths into " + nameOf(subject) + " lead back into a loop. No starting point is visible.";
        return {summary, items, cycle, render:({node, distance}) => {
            const ref = graph.info(node);
            const explanation = node.name.includes("@") ? "A database link leads outside this scan." :
                ref.external && node.owner !== "PUBLIC" ? "This schema is outside the loaded selection." :
                node.kind === "SYNONYM" ? "The synonym target is unavailable." :
                node.kind.includes("VIEW") ? "No defining input was found for this view." :
                node.evidence?.dynamic_sql?.resolution === "partial" ? "The trace stops at SQL assembled with runtime input." :
                node.kind === "STATEMENT" ? "No earlier table input was identified for this SQL statement." :
                "No earlier writer was identified in the loaded sources.";
            return {type:"path", title:nameOf(node), explanation, node:ref, ...pathInfo(graph, node, next, distance, false)};
        }};
    }

    function impact(graph, subject) {
        const queue = [{node:subject, distance:0, alias:true}];
        const previous = new Map([[subject, null]]), degrees = new Map([[subject, 0]]);
        const objects = [], readers = [];
        for (const {node, distance, alias} of queue) {
            for (const edge of node.outgoing) {
                if (!graph.dataLink(edge)) continue;
                const other = edge.target;
                degrees.set(other, (degrees.get(other) || 0) + 1);
                if (previous.has(other)) continue;
                previous.set(other, edge);
                const entry = {node:other, distance:distance + 1, alias:alias && edge.label === "Synonym target"};
                queue.push(entry);
                if (other.kind !== "STATEMENT") objects.push(entry);
                else if (alias && edge.label === "Reads") readers.push(entry);
            }
        }
        // Shared descendants are common. Only a cycle prevents topological removal.
        const ready = [];
        for (const [node, degree] of degrees) if (!degree) ready.push(node);
        for (const node of ready) {
            for (const edge of node.outgoing) {
                if (!graph.dataLink(edge)) continue;
                const degree = degrees.get(edge.target) - 1;
                degrees.set(edge.target, degree);
                if (!degree) ready.push(edge.target);
            }
        }
        const summary = objects.length || readers.length
            ? nameOf(subject) + " has " + count(objects.length, "downstream object") + " and " +
                count(readers.length, "direct SQL reader") + " in this scan."
            : "No downstream data use was identified for " + nameOf(subject) + " in this scan.";
        return {summary, cycle:ready.length < degrees.size, items:[...objects, ...readers], render:({node, distance}) => {
            const trace = pathInfo(graph, node, previous, distance, true);
            if (node.kind === "STATEMENT") return {...statement(graph, node, "reader"), ...trace};
            const edge = previous.get(node);
            const explanation = edge.label === "Writes" ? nameOf(edge.source) + " writes to this object." :
                dependency(graph, edge).explanation;
            return {type:"path", title:nameOf(node), explanation, node:graph.info(node), ...trace};
        }};
    }

    function queryLineage(graph, {id, question, offset = 0, links}) {
        const subject = graph.get(id);
        if (subject?.kind === "STATEMENT" && ["inputs", "existing", "targets", "aliases"].includes(links)) {
            return linkPage(graph, related(graph, subject)[links], offset);
        }
        const build = {writers, origins, impact, routine}[question];
        if (!subject || subject.members || !build) throw new Error("Choose a database object and a lineage question.");
        let answer = cached.get(graph);
        if (answer?.id !== id || answer.question !== question || answer.revision !== graph.revision) {
            // graph.sources caches a path index used to draw the active canvas.
            // Give the explainer its own index while sharing the underlying graph.
            const trace = Object.create(graph);
            trace.sourceIndex = null;
            answer = {id, question, revision:graph.revision, ...build(trace, subject)};
            cached.set(graph, answer);
        }
        const {summary, items, cycle = false, render} = answer;
        offset = Number.isSafeInteger(offset) && offset > 0 ? offset : 0;
        return {subject:graph.info(subject), question, summary, cycle, offset, pageSize, total:items.length,
            definition:subject.definition, items:items.slice(offset, offset + pageSize).map(render)};
    }

    if (typeof module !== "undefined") module.exports = {queryLineage};
    else self.queryLineage = queryLineage;
})();
