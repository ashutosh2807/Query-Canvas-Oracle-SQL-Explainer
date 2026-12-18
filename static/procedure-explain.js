(() => {
    "use strict";
    const text = (tag, value = "", style = "") => {
        const el = document.createElement(tag);
        el.textContent = value;
        if (style) el.className = style;
        return el;
    };
    function button(label, action, style = "tool-button") {
        const el = text("button", label, style);
        el.type = "button";
        el.addEventListener("click", action);
        return el;
    }
    const nameOf = node => node.owner ? node.owner + "." + node.name : node.name;
    const isObject = n => ["TABLE","RELATION","VIEW","MATERIALIZED VIEW","SYNONYM"].includes(n.kind);
    const prompts = {
        writers:"How is it populated?", origins:"Where does it start?",
        impact:"What uses it?", columns:"How are columns derived?", routine:"What does it do?"
    };
    const example = [
        ["What populates ", "writers"], ["What uses ", "impact"], ["Trace ", "origins"], ["Explain ", "routine"]
    ];
    function parse(input) {
        const clean = input.trim().replace(/[?]+$/, "").trim();
        const templates = [
            ["origins", /^(?:trace(?: the lineage of)?|(?:earliest |upstream )?sources? (?:for|of)|origins? of)\s+(.+)$/i],
            ["origins", /^where (?:do|does) (?:the data (?:in|for) )?(.+?) (?:come from|originate|start)$/i],
            ["impact", /^(?:(?:what|who|which (?:tables|reports|procedures|objects|views)) (?:uses?|reads?|depends? on|consumes?)|impact of|downstream of)\s+(.+)$/i],
            ["impact", /^where is (.+?) (?:read|used)$/i],
            ["writers", /^(?:what|who|which (?:procedures?|routines?|tables?|packages?)) (?:populates?|loads?|writes? (?:to|into)|updates?|inserts? into|feeds?)\s+(.+)$/i],
            ["writers", /^how is (.+?) (?:populated|loaded|updated|built|filled|refreshed)$/i],
            ["columns", /^(?:columns (?:of|in|for)|column lineage (?:for|of))\s+(.+)$/i],
            ["routine", /^what does (.+?) (?:do|read|write|populate)$/i],
            ["routine", /^explain\s+(.+)$/i]
        ];
        const field = /^(?:where does|how is)\s+(?:column )?(\S+) (?:in|of|on) (.+?) (?:come from|derived|calculated|populated)$/i.exec(clean);
        if (field) return {term:field[2], question:"columns", column:field[1]};
        for (const [question, regex] of templates) {
            const match = regex.exec(clean);
            if (match) return {term:match[1].trim().replace(/^(?:the )?(?:table|view|procedure|synonym|package)\s+/i, ""), question};
        }
        return {term:clean};
    }

    function create(worker, options) {
        const panel = text("section", "", "lineage-explainer");
        panel.setAttribute("aria-label", "Lineage explainer");
        const bar = text("form", "", "le-search");
        const input = text("input");
        input.type = "search";
        input.placeholder = "Enter an object or ask “What populates NOSTGPB?”";
        input.setAttribute("aria-label", "Object name or lineage question");
        input.required = true;
        input.maxLength = 550;
        input.autocomplete = "off";
        const go = text("button", "Explain", "button button-small");
        go.type = "submit";
        const back = button("← Back", () => {
            const previous = history.pop();
            if (previous) request(previous, false);
        });
        back.disabled = true;
        bar.append(back, input, go);
        const body = text("div", "", "le-body");
        const status = text("div", "", "le-status");
        status.setAttribute("role", "status");
        const context = text("div", "", "le-scope");
        panel.append(bar, context, status, body);
        const cache = new Map(), history = [];
        const controller = new AbortController();
        let current, serial = 0, pending, subject;
        const scope = message => { context.textContent = message; };
        scope(options.scope);

        function welcome() {
            body.replaceChildren(text("h3", "Follow data through your database"),
                text("p", "Choose an object on the left or type a name above. You can also start with a question.", "le-muted"));
            const list = text("div", "", "le-choices");
            for (const [prefix, key] of example) {
                const suffix = key === "routine" ? "a procedure" : "a table or view";
                list.append(button(prefix + suffix + " →", () => {
                    input.value = prefix;
                    input.focus();
                }, "procedure-relation"));
            }
            body.append(list);
        }
        function request(params, remember = true) {
            if (remember && current && JSON.stringify(current) !== JSON.stringify(params)) {
                if (history.length >= 40) history.shift();
                history.push(current);
            }
            back.disabled = !history.length;
            current = params;
            pending = ++serial;
            body.replaceChildren();
            status.textContent = params.term ? "Searching the loaded objects…" : "Tracing the loaded sources…";
            panel.setAttribute("aria-busy","true");
            worker.postMessage({...params, type:params.term ? "explain-search" : "explain-query", request:pending});
        }
        function open(ref, question, column) {
            request({...ref, question, column, offset:0});
        }
        const jump = (ref, label = nameOf(ref)) => {
            const action = button(label, () => open({id:ref.id}), "le-object");
            action.title = ref.kind + " · " + nameOf(ref);
            return action;
        };
        function pager(data) {
            if (data.total <= data.pageSize) return;
            const {total, pageSize, offset} = data;
            const strip = text("div", "", "le-pager");
            const change = page => request({...current, offset:page}, false);
            const prev = button("Previous", () => change(offset-pageSize));
            const next = button("Next", () => change(offset+pageSize));
            prev.disabled = !offset;
            next.disabled = offset + pageSize >= total;
            strip.append(prev, text("span", (offset+1) + "–" + Math.min(total, offset+pageSize) +
                " of " + total.toLocaleString()), next);
            body.append(strip);
        }
        function matches(data) {
            const {question, column, term} = current;
            if (data.total === 1 && data.items.length) {
                request({id:data.items[0].id, question, column}, false);
                return;
            }
            input.value = current.input || term;
            if (!data.total) {
                const parts = term.match(/^(.+)\.([^.]+)$/);
                if (parts && !column && ["origins","columns"].includes(question)) {
                    request({term:parts[1], question:"columns", column:parts[2], input:current.input}, false);
                    return;
                }
                status.textContent = "No matching object in the loaded sources for “" + term + "”.";
                welcome();
                return;
            }
            status.textContent = "Choose the object you mean. " + data.total.toLocaleString() + " matches.";
            const choices = text("div", "", "le-choices");
            for (const ref of data.items) {
                const option = button(nameOf(ref), () => open({id:ref.id}, question, column), "procedure-relation");
                option.append(text("small", [ref.kind, ref.location].filter(Boolean).join(" · ")));
                choices.append(option);
            }
            body.append(choices);
            pager(data);
        }
        bar.onsubmit = event => {
            event.preventDefault();
            const params = parse(input.value);
            if (params.term) request({...params, input:input.value});
        };

        function refs(container, label, nodes) {
            if (!nodes?.length) return;
            const line = text("div", "", "le-row");
            line.append(text("span", label, "le-caption"));
            const links = text("div", "", "le-links");
            let pos = 0;
            const more = button("Show more", add, "procedure-link");
            function add() {
                more.remove();
                for (const ref of nodes.slice(pos, pos+12)) links.append(jump(ref));
                pos += 12;
                if (pos < nodes.length) links.append(more);
            }
            add();
            line.append(links);
            container.append(line);
        }
        function path(container, item, result) {
            const chain = text("div", "", "le-path");
            for (const ref of item.path) {
                chain.append(jump(ref));
                if (ref.skippedAfter) chain.append(text("small", "… " + ref.skippedAfter + " steps …"));
                else if (ref.label) chain.append(text("small", ref.label + " →"));
            }
            if (options.map && result.question === "origins" && item.distance > 0) {
                chain.append(button("View path", () => options.graph(result.subject, "path", item.node.id)));
            }
            container.append(chain);
        }

        function details(label, content) {
            const group = text("details");
            group.append(text("summary", label), content);
            return group;
        }
        function assignments(branch) {
            const section = text("section", "", "le-branch");
            const label = [branch.branch, branch.action].filter(Boolean).join(" → ");
            section.append(text("strong", label));
            if (branch.condition) section.append(text("pre", branch.condition, "procedure-code"));
            if (branch.note) section.append(text("p", branch.note, "le-note"));
            const values = branch.assignments || [];
            if (!values.length) return section;
            if (!values.some(v => v.expression)) {
                section.append(text("p", values.map(v => v.column).join(", "), "le-columns"));
                return section;
            }
            const table = text("table", "", "le-columns");
            const head = table.createTHead().insertRow();
            head.append(text("th", "Target column"), text("th", "Value or calculation"));
            const tbody = table.createTBody();
            for (const value of values) {
                const row = tbody.insertRow();
                row.append(text("td", value.column || "Implicit target"));
                const cell = row.insertCell();
                cell.append(text("code", value.expression));
                if (value.derivation) cell.append(text("div", value.derivation, "le-derived"));
                if (value.sources?.length) cell.append(text("small", "From " + value.sources.join(", ")));
            }
            const group = details(values.length + (values.length === 1 ? " assignment" : " assignments"), table);
            group.open = values.length <= 3;
            section.append(group);
            return section;
        }
        function sqlDetails(container, evidence) {
            if (evidence.controls?.length) {
                const block = text("div", "", "le-conditions");
                block.append(text("strong", "Enclosing PL/SQL branches"));
                for (const control of evidence.controls) {
                    const row = text("div");
                    const label = "Line " + control.line;
                    row.append(evidence.file_id ? button(label, () => options.source(evidence.file_id, control.line), "procedure-link")
                        : text("span", label), text("code", (control.skipped ? "Skipped · " : "") + control.text));
                    block.append(row);
                }
                container.append(block);
            }
            for (const branch of evidence.write_details || []) container.append(assignments(branch));
            if (evidence.column_lineage?.length && !evidence.write_details?.length) {
                const fields = text("div", "", "le-fields");
                for (const field of evidence.column_lineage.slice(0, 128)) {
                    fields.append(text("div", field.output + " ← " + field.sources.join(", ")));
                }
                if (evidence.column_lineage.length > 128) fields.append(text("small", "First 128 outputs shown."));
                container.append(details("Query output columns", fields));
            }
            if (evidence.dynamic) container.append(text("p", "Extracted from a literal dynamic SQL statement.", "le-note"));
            if (evidence.warning) container.append(text("p", evidence.warning, "le-note"));
            if (evidence.notes?.length) container.append(details("Column notes", text("p", evidence.notes.join(" "), "le-note")));
            if (evidence.text) {
                const code = text("div");
                code.append(text("pre", evidence.text, "procedure-code"));
                if (evidence.text.length <= 100000) code.append(button("View SQL graph ↗", () => options.sql(evidence.text)));
                const group = details("SQL statement", code);
                group.open = options.map && !evidence.write_details?.length;
                container.append(group);
            }
        }
        function evidenceBlock(container, evidence, identity) {
            const box = text("div", "", "le-evidence");
            container.append(box);
            const key = identity && JSON.stringify(identity);
            const saved = cache.get(key);
            sqlDetails(box, saved || evidence);
            if (!identity || saved) return;
            const inspect = button("Inspect SQL from Oracle", async () => {
                inspect.disabled = true;
                inspect.textContent = "Reading Oracle source…";
                error.textContent = "";
                try {
                    const data = await options.inspect(identity, controller.signal);
                    const full = {...evidence, ...data};
                    if (cache.size >= 20) cache.delete(cache.keys().next().value);
                    cache.set(key, full);
                    box.replaceChildren();
                    sqlDetails(box, full);
                } catch (err) {
                    inspect.disabled = false;
                    inspect.textContent = "Retry Oracle lookup";
                    error.textContent = err.message;
                }
            });
            const error = text("span", "", "le-note");
            box.append(inspect, error);
        }
        function evidenceRow(item, result) {
            const row = text("article", "", "le-item");
            const heading = text("div", "", "le-heading");
            if (item.action) {
                const badge = text("span", item.action, "le-action");
                badge.dataset.action = item.action;
                heading.append(badge);
            }
            heading.append(text("h4", item.title));
            const ev = item.evidence;
            if (ev?.file_id) heading.append(button(ev.file_name + " · line " + ev.line, () =>
                options.source(ev.file_id, ev.line), "procedure-link"));
            row.append(heading, text("p", item.explanation));
            if (item.path) path(row, item, result);
            if (item.type === "dependency" || item.type === "reference") {
                refs(row, "Explore", [item.node]);
            } else if (ev) {
                refs(row, item.action === "DELETE" ? "Filter inputs" : "SQL inputs", item.sources);
                refs(row, "Existing rows", item.existing);
                refs(row, "Targets", item.targets);
                refs(row, "Via synonym", item.aliases);
                if (item.routine && result.subject.id !== item.routine.id) refs(row, "Routine", [item.routine]);
                const identity = options.map && ev.statement_hash ? {
                    owner:item.node.owner, name:ev.unit_name, kind:ev.unit_kind, line:ev.line, digest:ev.statement_hash
                } : null;
                evidenceBlock(row, ev, identity);
                if (options.map && !identity) row.append(text("p", "Refresh the map to enable SQL inspection for this older entry.", "le-note"));
            }
            return row;
        }
        function answer(data) {
            subject = data.subject;
            const title = text("div", "", "le-subject");
            title.append(text("span", subject.kind === "RELATION" ? "SQL REFERENCE" : subject.kind, "le-caption"),
                text("h3", nameOf(subject)));
            const graph = options.graph && options.graphLink(subject);
            if (graph) title.append(button("View graph", () => options.graph(subject, data.question)));
            input.value = nameOf(subject);
            options.select?.(subject);
            const controls = text("div", "", "procedure-result-tabs le-questions");
            const keys = isObject(subject) ? ["writers","origins","impact","columns"] : ["routine"];
            for (const key of keys) {
                const caption = key === "writers" && subject.kind === "SYNONYM" ? "What does it point to?" : prompts[key];
                const tab = button(caption, () => open({id:subject.id}, key), "");
                tab.setAttribute("aria-pressed", String(key === data.question));
                controls.append(tab);
            }
            body.append(title, controls);
            if (data.question === "columns") {
                const filter = text("form", "", "le-filter");
                const field = text("input");
                field.type = "search";
                field.placeholder = "Filter target columns";
                field.setAttribute("aria-label", field.placeholder);
                field.value = data.column || "";
                const submit = text("button", "Find column", "tool-button");
                submit.type = "submit";
                filter.append(field, submit);
                if (field.value) filter.append(button("Clear", () => open({id:subject.id}, "columns")));
                filter.onsubmit = e => { e.preventDefault(); open({id:subject.id}, "columns", field.value.trim()); };
                body.append(filter);
            }
            body.append(text("p", data.summary, "le-answer"));
            if (data.cycle) body.append(text("p", "The trace contains a loop. Repeated objects appear once.", "le-note"));
            if (subject.external && subject.owner !== "PUBLIC") body.append(text("p",
                "This owner is outside the loaded schemas. Only references visible in this analysis are available.", "le-note"));
            if (data.definition) {
                const block = text("div");
                block.append(text("pre", data.definition, "procedure-code"), button("View SQL graph ↗", () => options.sql(data.definition)));
                body.append(details("View definition", block));
            } else if (options.map && subject.definitionHash) {
                evidenceBlock(body, {}, {owner:subject.owner, name:subject.name, kind:subject.kind, digest:subject.definitionHash});
            } else if (options.map && subject.kind.includes("VIEW")) {
                body.append(text("p", "The definition is unavailable in this scan. Refresh to check for newer evidence.", "le-note"));
            }
            if (data.question === "columns" && !data.total) {
                const label = subject.kind === "SYNONYM" ? "Show synonym target" : "Show inputs and writes";
                body.append(button(label, () => open({id:subject.id}, "writers")));
            }
            let changes = false;
            for (const item of data.items) {
                if (item.otherChange && !changes) {
                    changes = true;
                    body.append(text("h3", "Deletes and other changes", "le-changes"));
                }
                body.append(evidenceRow(item, data));
            }
            pager(data);
            status.textContent = "";
            body.scrollTop = 0;
        }
        function receive({data}) {
            if (data.type !== "explanation" || data.request !== pending) return;
            panel.removeAttribute("aria-busy");
            if (!data.result) {
                status.textContent = data.error || "Choose a table, view, synonym or routine from the loaded sources.";
                welcome();
            } else if (current.term) matches(data.result);
            else answer(data.result);
        }
        worker.addEventListener("message", receive);
        worker.addEventListener("error", () => {
            panel.removeAttribute("aria-busy");
            status.textContent = "The lineage worker stopped. Reload the analysis and try again.";
        }, {signal:controller.signal});
        welcome();
        return {panel, open, scope,
            get subject() { return subject; },
            refresh() { if (current) request(current, false); },
            destroy() {
                controller.abort();
                worker.removeEventListener("message", receive);
                panel.remove();
            }
        };
    }
    window.QueryCanvasLineage = {create};
})();
