(() => {
    "use strict";

    const root = document.querySelector("[data-etl]");
    if (!root) return;
    const byId = (id) => document.getElementById(id);
    const base = root.dataset.base;
    const apiPath = (suffix) => `${base}api/${suffix}`;
    const activeStates = new Set(["queued", "running", "cancel_requested"]);
    const dateFormat = new Intl.DateTimeFormat("en-GB", {
        day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata"
    });
    const stepTypes = {
        select: ["Select", "S"], insert: ["Insert", "I"], update: ["Update", "U"], delete: ["Delete", "D"],
        merge: ["Merge", "M"], call_function: ["Oracle function", "ƒ"], call_procedure: ["Oracle procedure", "P"],
        decision: ["If / else", "◇"], loop: ["Loop", "↻"], subflow: ["Subflow", "⇢"],
        commit: ["Commit", "✓"], note: ["Note", "▤"]
    };
    const valueTypes = ["date", "timestamp", "number", "text", "boolean", "blob"];
    const dbTypes = ["select", "insert", "update", "delete", "merge"];
    const opTypes = {
        eq: "Equals", ne: "Does not equal", gt: "Greater than", gte: "At least", lt: "Less than",
        lte: "At most", is_null: "Is null", not_null: "Is set", truthy: "Is true"
    };
    const unaryOps = new Set(["is_null", "not_null", "truthy"]);
    const driveDiagramId = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

    function el(tag, props = {}, ...children) {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(props)) {
            if (key in node && !key.startsWith("aria")) node[key] = value;
            else node.setAttribute(key, value);
        }
        node.append(...children.filter((child) => child !== null && child !== undefined));
        return node;
    }

    function button(label, onClick, options = {}) {
        const control = el("button", { type: "button", className: "button button-small button-outline", ...options }, label);
        control.addEventListener("click", onClick);
        return control;
    }

    function field(name, control, help) {
        return el("label", { className: "etl-field" }, el("span", {}, name), control, help && el("small", {}, help));
    }

    function input(value, update, props = {}) {
        const control = el("input", { type: "text", ...props, value: value ?? "" });
        if (update) control.addEventListener("input", () => update(control.value));
        return control;
    }

    function select(options, value, update, props = {}) {
        const control = el("select", props);
        for (const option of options) {
            const [key, label] = Array.isArray(option) ? option : [option, option];
            control.append(el("option", { value: key }, label));
        }
        control.value = value ?? "";
        if (update) control.addEventListener("change", () => update(control.value));
        return control;
    }

    function checkbox(label, value, update, disabled) {
        const control = el("input", { type: "checkbox", checked: Boolean(value), disabled });
        if (update) control.addEventListener("change", () => update(control.checked));
        return el("label", { className: "etl-check" }, control, label);
    }

    function textArea(value, update, props = {}) {
        const control = el("textarea", { ...props, value: value ?? "" });
        if (update) control.addEventListener("input", () => update(control.value));
        return control;
    }

    function statusTag(status, label = status) {
        return el("span", { className: "etl-status", "data-status": status }, label.replaceAll("_", " ").replace(/^./, (char) => char.toUpperCase()));
    }

    function showFeedback(node, message, error = false) {
        node.textContent = message;
        node.hidden = !message;
        node.dataset.error = String(error);
    }

    async function api(suffix, payload) {
        const config = payload === undefined ? {} : {
            method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf }, body: JSON.stringify(payload)
        };
        const response = await fetch(apiPath(suffix), config);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
        return data;
    }

    function duration(ms) {
        if (ms === null || ms === undefined) return "—";
        if (ms < 1000) return `${ms} ms`;
        if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
        return `${Math.floor(ms / 60000)}m ${Math.floor((ms % 60000) / 1000)}s`;
    }

    function dateTime(value) {
        return value ? dateFormat.format(new Date(value)) : "—";
    }

    function mountDashboard() {
        const calendar = byId("etlCalendar");
        // The calendar only renders on the Run timeline tab.
        if (!calendar) return;
        const selected = calendar.dataset.selected;
        const today = calendar.dataset.today;
        const [year, month] = selected.split("-").map(Number);
        const first = new Date(Date.UTC(year, month - 1, 1));
        // Planned run days and holiday names come from the server for this month only,
        // so the marks are shown while the calendar shows the month they were drawn for.
        const readJson = (id) => { const node = byId(id); try { return node ? JSON.parse(node.textContent) : {}; } catch (error) { return {}; } };
        const marks = readJson("etlCalendarMarks");
        const holidayNames = readJson("etlCalendarHolidays");
        const markedMonth = month;
        const monthFormat = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
        const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
        function renderCalendar() {
            const header = el("div", { className: "etl-calendar-head" },
                button("‹", () => moveMonth(-1), { className: "etl-icon-btn", "aria-label": "Previous calendar month" }),
                el("strong", { "aria-live": "polite" }, monthFormat.format(first)),
                button("›", () => moveMonth(1), { className: "etl-icon-btn", "aria-label": "Next calendar month" }));
            const grid = el("div", { className: "etl-calendar-grid" });
            for (const day of ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]) grid.append(el("small", {}, day));
            const offset = (first.getUTCDay() + 6) % 7;
            for (let i = 0; i < offset; i++) grid.append(el("span", { "aria-hidden": "true" }));
            const year = first.getUTCFullYear();
            const month = first.getUTCMonth();
            const lastDay = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
            for (let n = 1; n <= lastDay; n++) {
                const date = new Date(Date.UTC(year, month, n));
                const iso = date.toISOString().slice(0, 10);
                const label = dayFormat.format(date);
                // `month` here is zero-based; the server's marks are for the month first shown.
                const shown = month + 1 === markedMonth && year === first.getUTCFullYear();
                const holiday = holidayNames[iso] || "";
                const planned = shown ? marks[iso] || 0 : 0;
                const link = el("a", { href: `?date=${iso}&tab=runs`, "aria-label": `${label}${holiday ? `, ${holiday}` : ""}${planned ? `, ${planned} planned job${planned === 1 ? "" : "s"}` : ""}` },
                    String(n), planned ? el("small", { className: "etl-calendar-runs" }, String(planned)) : null);
                if (iso === selected) link.setAttribute("aria-current", "date");
                if (iso === today) link.dataset.today = "true";
                if (holiday) { link.dataset.holiday = "true"; link.title = `Holiday: ${holiday}`; }
                if (planned) link.dataset.planned = "true";
                grid.append(link);
            }
            calendar.replaceChildren(header, grid);
        }
        function moveMonth(direction) {
            first.setUTCMonth(first.getUTCMonth() + direction);
            renderCalendar();
            calendar.querySelector(`[aria-label="${direction < 0 ? "Previous" : "Next"} calendar month"]`).focus();
        }
        renderCalendar();

        const rows = [...root.querySelectorAll("[data-run]")].filter((row) => activeStates.has(row.querySelector("[data-status]")?.dataset.status));
        let nextIndex = 0;
        async function pollRows() {
            const waiting = rows.filter((row) => activeStates.has(row.querySelector("[data-status]")?.dataset.status));
            if (!waiting.length) return;
            const offset = nextIndex % waiting.length;
            const batch = [...waiting.slice(offset), ...waiting.slice(0, offset)].slice(0, 16);
            nextIndex = offset + batch.length;
            await Promise.allSettled(batch.map(async (row) => {
                const run = await api(`runs/${row.dataset.run}/?view=summary`);
                row.querySelector("[data-status]").replaceWith(statusTag(run.status, run.status_label));
                row.querySelector("[data-last-run]").textContent = dateTime(run.started_at || run.queued_at);
                row.querySelector("[data-runtime]").textContent = duration(run.runtime_ms);
                const affected = row.querySelector("[data-affected-rows]");
                affected.hidden = run.affected_rows == null;
                if (!affected.hidden) affected.textContent = `${run.affected_rows} row${run.affected_rows === 1 ? "" : "s"} affected`;
                const rerun = row.querySelector("[data-rerun]");
                if (rerun) rerun.hidden = activeStates.has(run.status) || (run.status === "unknown" && !run.reconciled_at);
            }));
            window.setTimeout(pollRows, 3000);
        }
        if (rows.length) window.setTimeout(pollRows, 1000);
    }

    function renderGraph(canvas, parameters, steps, renderLane) {
        const chips = el("div", { className: "etl-param-chips" });
        for (const param of parameters) {
            chips.append(el("span", { className: "etl-param-chip" }, `:${param.name || "parameter"} ${param.mode?.toUpperCase()} ${param.type?.toUpperCase()}`));
        }
        const header = el("header", { className: "etl-scope-header" }, el("h3", {}, "Workflow scope"), chips);
        canvas.replaceChildren(el("div", { className: "etl-scope" }, header, renderLane(steps, "Workflow", true)));
    }

    function stepCard(step, options = {}) {
        const [label, icon] = stepTypes[step.kind] || [step.kind, "·"];
        const props = { className: "etl-step-card", "data-kind": step.kind, ...options };
        return el(options.type ? "button" : "div", props, el("span", { className: "etl-step-icon", "aria-hidden": "true" }, icon),
            el("span", { className: "etl-step-copy" }, el("strong", {}, step.title || label), el("small", {}, label)));
    }

    function nestedLanes(step, renderLane) {
        if (step.kind === "loop") {
            return el("div", { className: "etl-branch-box", "data-columns": 1 }, renderLane(step.body || [], "Loop body"));
        }
        if (step.kind === "decision") {
            return el("div", { className: "etl-branch-box" }, renderLane(step.then || [], "If true"), renderLane(step.else || [], "If false"));
        }
        return null;
    }

    function noteDiagram(step) {
        if (!driveDiagramId.test(step.diagram_file || "")) return null;
        return el("a", { href: `${root.dataset.diagram}?file=${encodeURIComponent(step.diagram_file)}`, target: "_blank", rel: "noopener" }, "Open linked Drive diagram ↗");
    }

    function mountDesigner() {
        const editor = JSON.parse(byId("etlEditorData").textContent);
        const canvas = byId("etlCanvas");
        const inspector = byId("etlInspector");
        const feedback = byId("etlEditorFeedback");
        const versionLabel = byId("etlVersion");
        const publishButton = byId("etlPublish");
        const readOnly = !editor.can_manage;
        const draft = editor.definition || { parameters: [], steps: [] };
        if (!editor.id && !draft.parameters.length) draft.parameters.push({ name: "p_repdt", type: "date", mode: "in" });
        const publishedParameters = structuredClone(draft.parameters);
        const publishedProfile = editor.profile;
        let definition = draft;
        let selected = null;
        let dragged = null;
        let undo = null;
        let dirty = false;
        let working = false;
        let readRevision = 0;
        let graph;
        let viewedRevision;
        let editorCleanups = [];
        const driveSql = new WeakMap();

        const existingProfiles = Array.isArray(editor.profiles) ? editor.profiles : Object.keys(editor.profiles || {});
        const profiles = [...new Set([editor.profile, ...existingProfiles].filter(Boolean))];
        if (!editor.profile && profiles.length === 1) editor.profile = profiles[0];
        function displayVersion() {
            versionLabel.textContent = readRevision ? `Viewing v${readRevision}` : dirty ? "Unpublished changes" : editor.revision ? `Published v${editor.revision}` : "Unpublished draft";
            if (publishButton) publishButton.disabled = working || readRevision;
        }
        function markDirty() {
            dirty = true;
            displayVersion();
        }
        function update(obj, key, value) {
            obj[key] = value;
            markDirty();
        }
        function newStep(kind) {
            const entropy = crypto.getRandomValues(new Uint32Array(2));
            const result = { id: `step-${entropy[0].toString(36)}${entropy[1].toString(36)}`, kind, title: stepTypes[kind][0] };
            if (kind === "loop") Object.assign(result, { repeat: 1, body: [] });
            if (kind === "decision") Object.assign(result, { condition: { variable: "_row_count", operator: "gt", value: 0 }, then: [], else: [] });
            if (kind === "call_function") result.return_type = "number";
            return result;
        }
        function pickStep(step, list) {
            selected = { step, list };
            for (const item of canvas.querySelectorAll("[data-step-id]")) item.setAttribute("aria-pressed", String(item.dataset.stepId === step.id));
            renderInspector();
        }
        function clearDragFeedback() {
            for (const target of canvas.querySelectorAll("[data-before],[data-drop]")) {
                delete target.dataset.before;
                delete target.dataset.drop;
            }
        }
        function containsList(step, list) {
            return [step.body, step.then, step.else].some((child) => child && (child === list || child.some((item) => containsList(item, list))));
        }
        function dropTarget(node, list, target) {
            if (readOnly || readRevision) return;
            node.addEventListener("dragover", (event) => {
                if (!dragged || target === dragged.step || containsList(dragged.step, list)) return;
                event.stopPropagation();
                event.preventDefault();
                clearDragFeedback();
                if (target) node.dataset.before = "true";
                else node.dataset.drop = "true";
                event.dataTransfer.dropEffect = "move";
            });
            node.addEventListener("drop", (event) => {
                if (!dragged || target === dragged.step || containsList(dragged.step, list)) return;
                event.stopPropagation();
                event.preventDefault();
                const { step, list: oldList } = dragged;
                dragged = null;
                oldList.splice(oldList.indexOf(step), 1);
                const index = target ? list.indexOf(target) : list.length;
                list.splice(index, 0, step);
                selected = { step, list };
                markDirty();
                renderCanvas();
                renderInspector();
            });
        }
        function renderLane(steps, title, main = false) {
            const lane = el("div", { className: "etl-lane" }, !main && el("h3", { className: "etl-lane-title" }, title) || null);
            dropTarget(lane, steps);
            steps.forEach((step, index) => {
                const item = el("div", { className: "etl-step" });
                if (index) lane.append(el("span", { className: "etl-step-arrow", "aria-hidden": "true" }, "↓"));
                const card = stepCard(step, { type: "button", "aria-pressed": String(selected?.step === step), "data-step-id": step.id });
                card.addEventListener("click", () => pickStep(step, steps));
                buttonDrag(card, step, steps);
                dropTarget(card, steps, step);
                item.append(card);
                const nested = nestedLanes(step, renderLane);
                if (nested) item.append(nested);
                lane.append(item);
            });
            if (!readOnly && !readRevision) {
                const choice = select([["", "Choose a block"], ...Object.entries(stepTypes).map(([id, [label]]) => [id, label])], "", null,
                    { "aria-label": main ? "Add a workflow block" : `Add a block to ${title}` });
                const add = button("Add block", () => {
                    if (!choice.value) return choice.focus();
                    const step = newStep(choice.value);
                    steps.push(step);
                    selected = { step, list: steps };
                    markDirty();
                    renderCanvas();
                    renderInspector();
                }, { "aria-label": main ? "Add block" : `Add block to ${title}` });
                lane.append(el("div", { className: "etl-inline etl-add" }, choice, add));
            } else if (!steps.length) lane.append(el("small", {}, "No blocks"));
            return lane;
        }
        function buttonDrag(card, step, list) {
            if (readOnly || readRevision) return;
            card.draggable = true;
            card.addEventListener("dragstart", (event) => {
                dragged = { step, list };
                event.dataTransfer.setData("text/plain", step.id);
                event.dataTransfer.effectAllowed = "move";
            });
            card.addEventListener("dragend", () => {
                dragged = null;
                clearDragFeedback();
            });
        }
        function renderCanvas() {
            renderGraph(canvas, definition.parameters, definition.steps, renderLane);
        }

        function renderFlowSettings() {
            const disabled = readOnly || readRevision;
            const view = viewedRevision || editor;
            const nameField = input(view.name, (value) => {
                update(editor, "name", value);
                byId("etlEditorTitle").textContent = value || "New Oracle workflow";
            }, { disabled, maxLength: 160 });
            const connection = el("div", { className: "etl-inline", role: "status" });
            function describeProfile(value) {
                const profile = editor.profiles?.[value];
                const states = { live: ["succeeded", "Live"], offline: ["failed", "Offline"], checking: ["running", "Checking"], stale: ["pending", "Stale"] };
                connection.replaceChildren();
                if (value) connection.append(statusTag(...(states[profile?.status] || ["pending", "Not checked"])));
                if (profile?.checked_at) connection.append(el("small", {}, dateTime(profile.checked_at)));
            }
            const profileField = select([["", "Choose a profile"], ...new Set([...profiles, view.profile].filter(Boolean))], view.profile, (value) => {
                update(editor, "profile", value);
                describeProfile(value);
            }, { disabled });
            const settings = byId("etlFlowFields");
            settings.replaceChildren(field("Workflow name", nameField), field("Oracle profile", profileField), connection);
            describeProfile(view.profile);
            if (!profiles.length) settings.append(el("small", {}, editor.profile_error || "Set up an Oracle profile to run this workflow."));
            if (root.dataset.oracleSettings) settings.append(el("a", { href: root.dataset.oracleSettings }, "Oracle connection settings"));
        }

        function driveSqlActions(step) {
            const drive = window.QueryCanvasDrive;
            if (!drive) return null;
            const fieldName = step.source_select ? "source_select" : "sql";
            const file = driveSql.get(step)?.[fieldName];
            const label = fieldName === "source_select" ? "Source SQL" : "SQL";
            function remember(saved) {
                driveSql.set(step, { ...driveSql.get(step), [fieldName]: saved });
                renderInspector();
            }

            const open = button(`Open ${label} from Drive`, () => drive.show({
                mode: "open", kind: "sql", onOpen(source) {
                    if (!source.permissions?.includes("download")) {
                        throw new Error("Download permission is required to copy this query into a workflow.");
                    }
                    update(step, fieldName, source.content);
                    remember(source);
                    showFeedback(feedback, `Loaded ${source.name} into this workflow draft.`);
                }
            }));
            const save = button(`Save ${label} to Drive`, () => {
                if (!step[fieldName]?.trim()) {
                    showFeedback(feedback, "Enter SQL before saving it to Drive.", true);
                    return;
                }
                const filename = [editor.name || "Workflow", step.title].join(" - ").replace(/[<>:"/\\|?*]/g, "-");
                drive.show({
                    mode: "save", kind: "sql", extension: ".sql",
                    filename: file?.name || `${filename.slice(0, 130)}.sql`, folderId: file?.parent,
                    update: file?.permissions?.includes("edit") ? file.id : null, version: file?.updated_at,
                    read: () => ({ content: step[fieldName], dialect: "oracle" }),
                    onSave(saved) {
                        remember(saved);
                        showFeedback(feedback, `Saved ${saved.name} to Drive.`);
                    }
                });
            });
            return el("div", { className: "etl-inline etl-actions" }, open, save);
        }

        function optionalLiteral(target, key, text, type) {
            if (text === "") delete target[key];
            else if (type === "number" && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(text.trim())) target[key] = text.trim();
            else {
                try { target[key] = JSON.parse(text); } catch { target[key] = text; }
            }
            markDirty();
        }
        function renderParameters() {
            const panel = byId("etlParameters");
            const disabled = readOnly || readRevision;
            panel.replaceChildren();
            for (const param of definition.parameters) {
                const title = el("summary", {}, param.name || "New parameter");
                const name = input(param.name, (value) => {
                    update(param, "name", value);
                    title.textContent = value || "New parameter";
                    renderCanvas();
                }, { disabled, placeholder: "p_repdt" });
                const refreshParameter = (key, value) => {
                    update(param, key, value);
                    renderCanvas();
                    if (key === "mode") renderParameters();
                };
                const details = el("details", { open: !param.name || param.name === "p_repdt" }, title,
                    field("Parameter name", name), el("div", { className: "etl-field-pair" },
                        field("Type", select(valueTypes, param.type, (value) => refreshParameter("type", value), { disabled })),
                        field("Mode", select(["in", "out", "inout"], param.mode, (value) => refreshParameter("mode", value), { disabled }))));
                if (param.name === "p_repdt") details.append(el("p", {}, "The run’s report date supplies this parameter."));
                else if (param.mode !== "out") {
                    const initial = param.default === undefined ? "" : param.type === "number" ? String(param.default) : JSON.stringify(param.default);
                    details.append(field("Default value", input(initial, (value) => optionalLiteral(param, "default", value, param.type), { disabled })),
                        checkbox("Allow null", param.nullable, (value) => update(param, "nullable", value), disabled));
                }
                if (!disabled) details.append(button("Remove parameter", () => {
                    definition.parameters.splice(definition.parameters.indexOf(param), 1);
                    markDirty();
                    renderParameters();
                    renderCanvas();
                }, { className: "etl-text-btn" }));
                panel.append(el("div", { className: "etl-card" }, details));
            }
            if (!disabled) panel.append(button("＋ Add parameter", () => {
                definition.parameters.push({ name: "", type: "text", mode: "in" });
                markDirty();
                renderParameters();
                panel.querySelectorAll('details input[type="text"]')[panel.querySelectorAll("details").length - 1]?.focus();
            }));
        }

        function mappingField(label, obj, key, disabled, help) {
            const values = Object.entries(obj[key] || {}).map(([name, variable]) => `${name} = ${variable}`).join("\n");
            return field(label, textArea(values, (value) => {
                const rows = value.split("\n").filter((row) => row.trim());
                const pairs = rows.map((row) => {
                    const index = row.indexOf("=");
                    return index < 0 ? [row.trim(), ""] : [row.slice(0, index).trim(), row.slice(index + 1).trim()];
                });
                update(obj, key, Object.fromEntries(pairs));
            }, { disabled, placeholder: "destination = source", className: "etl-sql" }), help);
        }

        function attachColumnMapping(panel, step, disabled) {
            const destination = input(step.table, null, { placeholder: "APP.DAILY_EXTRACT", disabled });
            const source = textArea(step.source_select, null, { className: "etl-sql", disabled, spellcheck: false, wrap: "off", "data-line-numbers": "", "aria-label": "Source SELECT", placeholder: "SELECT report_date, total FROM daily_source" });
            const mappingMode = select([["values", "Flow variables"], ["query", "Columns from a SELECT"]], step.source_select ? "query" : "values", null, { disabled });
            const sourceField = field("Source SELECT", source, "Use explicit column names or aliases for the values you want to insert.");
            sourceField.hidden = mappingMode.value !== "query";
            mappingMode.addEventListener("change", () => {
                sourceField.hidden = mappingMode.value !== "query";
                results.hidden = true;
            });
            const status = el("p", { role: "status", className: "etl-feedback", hidden: true });
            const results = el("div", { className: "etl-card", hidden: true });
            const load = button("Get columns", async () => {
                const name = destination.value.trim();
                if (!name || !editor.profile) {
                    showFeedback(status, "Choose an Oracle profile and enter the destination table.", true);
                    return;
                }
                const identifiers = name.split(".");
                if (identifiers.length > 2 || identifiers.some((name) => !/^[A-Za-z][\w$#]{0,127}$/.test(name))) {
                    showFeedback(status, "Enter a table name as TABLE or OWNER.TABLE.", true);
                    return;
                }
                load.disabled = true;
                results.hidden = true;
                showFeedback(status, "Waiting for Oracle table metadata…");
                try {
                    let request = await api("metadata/", { profile: editor.profile, table: name });
                    const started = Date.now();
                    while (activeStates.has(request.status) && results.isConnected && Date.now() - started < 60000) {
                        await new Promise((resolve) => window.setTimeout(resolve, 900));
                        request = await api(`metadata/${request.id}/`);
                    }
                    if (!results.isConnected) return;
                    if (request.error) throw new Error(request.error);
                    if (!request.columns?.length) throw new Error(activeStates.has(request.status) ? "The metadata request is still queued. Try again when the worker is available." : "No accessible columns found.");
                    const fromQuery = mappingMode.value === "query";
                    const mappings = request.columns.map((column) => {
                        const name = column.name || column.column_name;
                        const identifier = column.identifier || name;
                        const value = fromQuery ? step.mappings?.[identifier] : "";
                        const variable = input(value, null, { placeholder: fromQuery ? "Source column or alias" : "Flow variable" });
                        return [name, variable, identifier];
                    }).filter(([name]) => typeof name === "string");
                    const generate = button(fromQuery ? "Use mapped SELECT" : "Generate INSERT", () => {
                        const filled = mappings.filter(([, variable]) => variable.value.trim());
                        if (!filled.length) return showFeedback(status, "Map at least one destination column.", true);
                        if (fromQuery) {
                            if (!source.value.trim()) return showFeedback(status, "Enter the source SELECT statement.", true);
                            update(step, "sql", "");
                            update(step, "source_select", source.value.trim());
                            update(step, "table", name);
                            update(step, "mappings", Object.fromEntries(filled.map(([, value, identifier]) => [identifier, value.value.trim()])));
                            renderInspector();
                            return;
                        }
                        delete step.source_select;
                        delete step.table;
                        delete step.mappings;
                        const binds = {};
                        const quote = (name) => `"${name.replaceAll('"', '""')}"`;
                        filled.forEach(([, variable], index) => { binds[`mapped_${index + 1}`] = variable.value.trim().replace(/^:/, ""); });
                        const into = identifiers.map((part) => quote(part.toUpperCase())).join(".");
                        const columns = filled.map(([name]) => quote(name)).join(", ");
                        const slots = Object.keys(binds).map((name) => `:${name}`).join(", ");
                        update(step, "sql", `INSERT INTO ${into} (${columns})\nVALUES (${slots})`);
                        update(step, "binds", binds);
                        renderInspector();
                    });
                    results.replaceChildren(...mappings.map(([name, variable]) => field(name, variable)), generate);
                    results.hidden = false;
                    showFeedback(status, "");
                } catch (error) {
                    showFeedback(status, error.message, true);
                } finally {
                    load.disabled = disabled;
                }
            }, { disabled });
            panel.append(el("div", { className: "etl-card" }, el("details", {}, el("summary", {}, "Map Oracle columns"),
                field("Destination table", destination), field("Map from", mappingMode), sourceField, load, status, results)));
        }

        function renderInspector() {
            editorCleanups.forEach((cleanup) => cleanup());
            editorCleanups = [];
            if (!selected) {
                inspector.replaceChildren(el("p", { className: "etl-empty" }, "Select a block to view its settings."));
                return;
            }
            const { step, list } = selected;
            const disabled = readOnly || readRevision;
            const detailField = (label, key, help, props = {}) => field(label, input(step[key], (value) => update(step, key, value), { disabled, ...props }), help);
            const title = input(step.title, (value) => {
                update(step, "title", value);
                const card = [...canvas.querySelectorAll("[data-step-id]")].find((item) => item.dataset.stepId === step.id);
                if (card) card.querySelector("strong").textContent = value || stepTypes[step.kind][0];
            }, { disabled, maxLength: 160 });
            inspector.replaceChildren(el("h3", {}, stepTypes[step.kind]?.[0] || step.kind), field("Block name", title));
            if (dbTypes.includes(step.kind)) {
                if (step.source_select) {
                    inspector.append(el("p", { className: "etl-card" }, `Mapped SELECT → ${step.table}`),
                        el("small", {}, "The INSERT adds only the rows returned by the source SELECT for the supplied inputs."),
                        button("Switch to manual SQL", () => {
                            delete step.source_select;
                            delete step.table;
                            delete step.mappings;
                            markDirty();
                            renderInspector();
                        }, { disabled }));
                }
                inspector.append(field("Oracle SQL", textArea(step.sql, (value) => update(step, "sql", value), { disabled: disabled || !!step.source_select, rows: 7, spellcheck: false, wrap: "off", "data-line-numbers": "", "aria-label": "Oracle SQL", className: "etl-sql" })),
                    mappingField("Bind mappings", step, "binds", disabled, "One bind = variable per line. Same-name binds are automatic."),
                    detailField("Output variable", "output", step.kind === "select" ? "First column of the first row." : "Affected row count. The latest count is also available as _row_count."));
                if (!disabled) {
                    const actions = driveSqlActions(step);
                    if (actions) inspector.append(actions);
                }
                if (step.kind === "select") {
                    inspector.append(field("Scalar result type", select([["", "Infer type"], ...valueTypes], step.return_type, (value) => {
                        if (value) update(step, "return_type", value);
                        else { delete step.return_type; delete step.filename; markDirty(); }
                        renderInspector();
                    }, { disabled })));
                    if (step.return_type === "blob") inspector.append(detailField("BLOB download filename", "filename", "For an Excel export, use a filename ending in .xlsx."));
                }
                if (step.kind === "insert") attachColumnMapping(inspector, step, disabled);
                if (step.kind !== "select") {
                    inspector.append(checkbox("Require at least one affected row", step.require_rows, (value) => {
                        if (value) update(step, "require_rows", true);
                        else { delete step.require_rows; markDirty(); }
                    }, disabled));
                }
            }
            if (step.kind === "call_function" || step.kind === "call_procedure") {
                const isFunction = step.kind === "call_function";
                const typeOptions = isFunction ? valueTypes : [["", "No OUT parameter"], ...valueTypes];
                const typeSelector = select(typeOptions, step.return_type || (isFunction ? "number" : ""), (value) => {
                    if (value) update(step, "return_type", value);
                    else { delete step.return_type; delete step.output; delete step.filename; markDirty(); }
                    renderInspector();
                }, { disabled });
                inspector.append(detailField("Oracle routine", "target", "Use the schema and package name configured in the Oracle profile.", { placeholder: "APP.AS_XLSX.EXPORT_REPORT" }),
                    field("Input arguments", input((step.args || []).join(", "), (value) => update(step, "args", value.split(",").map((name) => name.trim().replace(/^:/, "")).filter(Boolean)), { disabled }), "Flow variable names in Oracle argument order."),
                    field(isFunction ? "Return type" : "Trailing OUT parameter type", typeSelector));
                if (isFunction || step.return_type) inspector.append(detailField("Output variable", "output", "Use this variable in a later block or as a workflow OUT parameter."));
                if (step.return_type === "blob") inspector.append(detailField("BLOB download filename", "filename", "For an Excel export, use a filename ending in .xlsx.", { placeholder: "daily-report.xlsx" }));
            }
            if (step.kind !== "select" && (dbTypes.includes(step.kind) || step.kind.startsWith("call_"))) {
                inspector.append(checkbox("Commit after this block", step.autocommit, (value) => update(step, "autocommit", value), disabled));
            }
            if (step.kind === "decision") {
                const condition = step.condition || (step.condition = {});
                inspector.append(field("Check variable", input(condition.variable, (value) => update(condition, "variable", value), { disabled, placeholder: "_row_count" })),
                    field("Comparison", select(Object.entries(opTypes), condition.operator, (value) => { update(condition, "operator", value); renderInspector(); }, { disabled })));
                if (!unaryOps.has(condition.operator)) {
                    const option = select([["literal", "Value"], ["variable", "Flow variable"]], Object.hasOwn(condition, "right_variable") ? "variable" : "literal", (value) => {
                        if (value === "variable") { delete condition.value; update(condition, "right_variable", ""); }
                        else { delete condition.right_variable; update(condition, "value", 0); }
                        renderInspector();
                    }, { disabled });
                    inspector.append(field("Compare with", option));
                    if (Object.hasOwn(condition, "right_variable")) inspector.append(field("Other variable", input(condition.right_variable, (value) => update(condition, "right_variable", value), { disabled })));
                    else {
                        const type = condition.variable === "_row_count" ? "number" : definition.parameters.find((param) => param.name === condition.variable)?.type;
                        const value = condition.value === undefined ? "" : type === "number" ? String(condition.value) : JSON.stringify(condition.value);
                        inspector.append(field("Comparison value", input(value, (value) => optionalLiteral(condition, "value", value, type), { disabled }), "Enter a number, true/false, null, or text."));
                    }
                }
            }
            if (step.kind === "loop") {
                inspector.append(field("Repeat count or variable", input(step.repeat, (value) => update(step, "repeat", /^\d+$/.test(value.trim()) ? Number(value.trim()) : value.trim()), { disabled }), "Use a positive whole number or a variable containing one."));
            }
            if (step.kind === "subflow") {
                const options = (editor.flows || []).filter((flow) => flow.id !== editor.id).map((flow) => [flow.id, flow.name]);
                if (step.flow && !options.some(([id]) => id === step.flow)) options.push([step.flow, "Unavailable workflow"]);
                inspector.append(field("Workflow to call", select([["", "Choose a workflow"], ...options], step.flow, (value) => update(step, "flow", value), { disabled })),
                    field("Published revision", input(step.revision, (value) => {
                        if (value) update(step, "revision", Number(value));
                        else { delete step.revision; markDirty(); }
                    }, { type: "number", min: 1, step: 1, disabled }), "Leave blank to use the current published version when you publish this flow."),
                    mappingField("Input mappings", step, "parameters", disabled, "child_parameter = parent_variable"),
                    mappingField("Output mappings", step, "outputs", disabled, "child_output = parent_variable"));
            }
            if (step.kind === "commit") inspector.append(el("small", {}, "Commits the changes made so far in the current Oracle transaction."));
            if (step.kind === "note") {
                inspector.append(field("Note", textArea(step.description, (value) => update(step, "description", value), { disabled })),
                    detailField("Drive diagram ID", "diagram_file", "Paste the file ID from its Drive diagram link."));
                const diagram = noteDiagram(step);
                if (diagram) inspector.append(diagram);
            }
            if (!disabled) {
                const index = list.indexOf(step);
                const move = (change) => {
                    list.splice(index, 1);
                    list.splice(index + change, 0, step);
                    markDirty();
                    renderCanvas();
                    renderInspector();
                };
                inspector.append(el("div", { className: "etl-inline etl-actions" },
                    button("↑ Move up", () => move(-1), { disabled: index === 0 }),
                    button("↓ Move down", () => move(1), { disabled: index >= list.length - 1 }),
                    button("Remove", () => {
                        list.splice(index, 1);
                        undo = () => { list.splice(index, 0, step); selected = { step, list }; };
                        selected = null;
                        markDirty();
                        renderCanvas();
                        renderInspector();
                    })));
            }
            if (undo && !disabled) inspector.append(button("Undo remove", () => {
                undo();
                undo = null;
                renderCanvas();
                renderInspector();
            }));
            if (window.QueryCanvasLineNumbers) {
                for (const sqlEditor of inspector.querySelectorAll("textarea[data-line-numbers]")) {
                    editorCleanups.push(window.QueryCanvasLineNumbers.attach(sqlEditor));
                }
            }
        }

        function renderRevisions() {
            const panel = byId("etlRevisions");
            const revisions = editor.revisions || [];
            panel.replaceChildren();
            if (!revisions.length) {
                panel.append(el("p", { className: "etl-empty" }, "Publish to start version history."));
                return;
            }
            const revisionOptions = revisions.map(({ number }) => [number, `Version ${number}`]);
            const detail = el("div", { className: "etl-card", hidden: true });
            const from = select(revisionOptions, revisions.at(-1).number);
            const to = select(revisionOptions, editor.revision);
            const showVersion = button("View version", async () => {
                try {
                    showVersion.disabled = true;
                    const revision = Number(to.value);
                    if (revision === editor.revision) {
                        definition = draft;
                        readRevision = 0;
                        viewedRevision = null;
                    } else {
                        const result = await api(`flows/${editor.id}/?revision=${revision}`);
                        definition = result.definition;
                        readRevision = revision;
                        viewedRevision = result;
                    }
                    selected = null;
                    displayVersion();
                    renderFlowSettings();
                    renderParameters();
                    renderCanvas();
                    renderInspector();
                    showFeedback(feedback, "");
                } catch (error) { showFeedback(feedback, error.message, true); }
                finally { showVersion.disabled = false; }
            });
            panel.append(field("Version to view", to), showVersion);
            if (revisions.length > 1) panel.append(field("Compare from version", from), button("Compare versions", async () => {
                try {
                    const comparison = await api(`flows/${editor.id}/compare/?from=${from.value}&to=${to.value}`);
                    const changes = comparison.changes || [];
                    detail.replaceChildren(el("strong", {}, `v${comparison.from} → v${comparison.to}`),
                        el("small", {}, changes.length ? `${changes.length} change${changes.length === 1 ? "" : "s"}` : "No changes"));
                    for (const change of changes) {
                        const summary = `${change.type || change.kind}: ${change.title || change.id}`;
                        const difference = el("details", {}, el("summary", {}, summary));
                        if (change.fields?.length) difference.append(el("p", {}, `Changed fields: ${change.fields.join(", ")}`));
                        if (change.sql_diff?.length) {
                            const lines = el("pre", { className: "etl-sql etl-sql-diff" });
                            for (const line of change.sql_diff) {
                                lines.append(el("span", { "data-diff": line.slice(0, 1) }, line + "\n"));
                            }
                            difference.append(lines);
                            if (change.sql_diff_truncated) difference.append(el("small", {}, "Showing the first 500 diff lines."));
                        }
                        detail.append(difference);
                    }
                    detail.hidden = false;
                } catch (error) { showFeedback(feedback, error.message, true); }
            }));
            panel.append(detail);
        }

        async function publish() {
            if (working || readRevision) return;
            if (!editor.name?.trim()) {
                showFeedback(feedback, "Enter a workflow name.", true);
                return;
            }
            working = true;
            displayVersion();
            showFeedback(feedback, "Publishing workflow…");
            try {
                const result = await api(editor.id ? `flows/${editor.id}/` : "flows/", {
                    name: editor.name.trim(), profile: editor.profile, revision: editor.revision, definition: draft
                });
                const id = result.id || result.flow?.id || editor.id;
                dirty = false;
                location.assign(`${base}designer/${id}/`);
            } catch (error) {
                showFeedback(feedback, error.message, true);
                working = false;
                displayVersion();
            }
        }

        const flowTab = byId("etlFlowTab");
        const lineageTab = byId("etlLineageTab");
        const lineage = byId("etlLineage");
        function toggleLineage(enabled) {
            flowTab.setAttribute("aria-pressed", String(!enabled));
            lineageTab.setAttribute("aria-pressed", String(enabled));
            lineage.hidden = !enabled;
            canvas.hidden = enabled;
        }
        flowTab.addEventListener("click", () => toggleLineage(false));
        lineageTab.addEventListener("click", async () => {
            if (!editor.id) return;
            toggleLineage(true);
            if (graph) {
                graph.resize();
                return;
            }
            lineage.replaceChildren(el("p", { role: "status" }, "Loading published dependencies…"));
            try {
                const result = await api(`flows/${editor.id}/lineage/`);
                const nodes = new Map((result.nodes || []).map((node) => [node.id, node]));
                const edges = (result.edges || []).filter((edge) => nodes.has(edge.source) && nodes.has(edge.target));
                if (!nodes.size) {
                    lineage.replaceChildren(el("p", { className: "etl-empty" }, "No dependencies were found."));
                    return;
                }
                const graphBox = el("div", { className: "etl-lineage-graph", "aria-label": "Workflow dependency graph" });
                const list = el("details", {}, el("summary", {}, "Dependency list"));
                list.append(el("ul", { className: "etl-lineage-items" }, ...edges.map((edge) => el("li", {},
                    `${nodes.get(edge.source).label} → ${nodes.get(edge.target).label} · ${edge.label}`))));
                if (!edges.length) list.append(el("p", {}, "This workflow has no detected links."));
                lineage.replaceChildren(graphBox, list);
                if (!window.cytoscape) { graphBox.remove(); list.open = true; return; }
                const styles = getComputedStyle(root);
                graph = window.cytoscape({
                    container: graphBox,
                    elements: [
                        ...[...nodes.values()].map(({ id, label, kind }) => ({ data: { id, label, kind } })),
                        ...edges.map(({ source, target, label }, i) => ({ data: { id: `link-${i}`, source, target, label } }))
                    ],
                    layout: { name: "breadthfirst", directed: true, padding: 25, spacingFactor: 1.5 },
                    style: [
                        { selector: "node", style: { label: "data(label)", "font-size": 11, "text-wrap": "ellipsis", "text-max-width": 175,
                            "text-valign": "center", color: styles.getPropertyValue("--ink").trim(), shape: "round-rectangle", width: 175, height: 38,
                            "background-color": styles.getPropertyValue("--workspace-tint").trim(), "border-color": styles.getPropertyValue("--blue").trim(), "border-width": 1 } },
                        { selector: "edge", style: { width: 1.2, "curve-style": "bezier", "target-arrow-shape": "triangle",
                            "line-color": styles.getPropertyValue("--muted").trim(), "target-arrow-color": styles.getPropertyValue("--muted").trim() } }
                    ],
                    minZoom: .1, maxZoom: 3
                });
            } catch (error) { lineage.replaceChildren(el("p", { role: "alert", className: "etl-feedback" }, error.message)); }
        });

        const dialog = byId("etlRunDialog");
        if (dialog) {
            const openRun = () => {
                renderRunForm();
                dialog.showModal();
            };
            byId("etlOpenRun").addEventListener("click", openRun);
            byId("etlCloseRun").addEventListener("click", () => dialog.close());
            if (editor.open_run) openRun();
        }

        function renderRunForm() {
            const box = byId("etlRunForm");
            const notices = el("p", { className: "etl-feedback", role: "status", hidden: true });
            const schedule = editor.schedule || {};
            const date = input(editor.report_date, null, { type: "date", required: true });
            const fields = [];
            const profile = editor.profiles?.[publishedProfile];
            const runInputs = el("div", { className: "etl-card" });
            if (dirty) runInputs.append(el("small", {}, "Runs and schedules use the published version. Publish your changes to use the draft."));
            if (!profile) runInputs.append(el("small", {}, "Publish this workflow with a configured Oracle profile to run it."));
            const routineParameters = publishedParameters.filter(({ name, mode }) => name.toLowerCase() !== "p_repdt" && mode !== "out");
            for (const param of routineParameters) {
                const type = { date: "date", timestamp: "datetime-local", number: "number" }[param.type] || "text";
                const supplied = schedule.inputs?.[param.name];
                const initial = supplied !== undefined ? supplied : param.default;
                const control = param.type === "boolean" ? select([["", "Default"], ["true", "True"], ["false", "False"]], initial === undefined || initial === null ? "" : String(initial))
                    : input(initial, null, { type, ...(type === "number" && { step: "any" }) });
                fields.push([param, control]);
                runInputs.append(field(param.name, control, param.type.toUpperCase()));
            }
            function serializeInputs() {
                return Object.fromEntries(fields.filter(([, control]) => control.value !== "").map(([param, control]) =>
                    [param.name, param.type === "boolean" ? control.value === "true" : control.value]));
            }
            const queue = async (mode) => {
                if (!profile || !date.reportValidity()) return;
                const buttons = [...box.querySelectorAll("button")].filter((item) => !item.disabled);
                buttons.forEach((item) => { item.disabled = true; });
                showFeedback(notices, "Queuing workflow…");
                try {
                    const result = await api(`flows/${editor.id}/run/`, { report_date: date.value, inputs: serializeInputs(), mode, revision: editor.revision });
                    location.assign(`${base}runs/${result.id || result.run?.id}/`);
                } catch (error) { showFeedback(notices, error.message, true); }
                finally { buttons.forEach((item) => { item.disabled = false; }); }
            };
            const controls = el("div", { className: "etl-inline etl-actions" },
                button("Run workflow", () => queue("execute"), { className: "button button-small", disabled: !profile }),
                button("Test workflow", () => queue("test"), { disabled: !profile?.test_available, title: profile?.test_available ? "Queue on the test profile" : "No test profile configured" }));
            const runForm = el("form", {}, el("h3", {}, `Run once · v${editor.revision}`), field("Report date", date), controls);
            runForm.addEventListener("submit", (event) => { event.preventDefault(); queue("execute"); });
            const builder = window.etlSchedule.form(schedule, { profiles: Object.keys(editor.profiles || {}), profile: publishedProfile });
            const enabled = checkbox("Enable this schedule", schedule.enabled);
            const save = el("button", { type: "submit", className: "button button-small button-outline" }, "Save schedule");
            const scope = el("form", { className: "etl-schedule-scope" }, el("h3", {}, "Schedule"), enabled,
                el("small", {}, `Saving pins this schedule to version ${editor.revision}.`),
                schedule.revision ? el("small", {}, `Current schedule: v${schedule.revision}${schedule.next_occurrence_at ? ` · Next run ${dateTime(schedule.next_occurrence_at)}` : ""}${schedule.description ? ` · ${schedule.description}` : ""}`) : null,
                schedule.warning ? el("p", { className: "etl-feedback", "data-error": "true" }, schedule.warning) : null,
                builder.element, save);
            scope.addEventListener("submit", async (event) => {
                event.preventDefault();
                if (!builder.validate()) return;
                save.disabled = true;
                try {
                    const payload = { ...builder.read(), enabled: enabled.querySelector("input").checked,
                        inputs: serializeInputs(), revision: editor.revision };
                    const updated = await api(`flows/${editor.id}/schedule/`, payload);
                    editor.schedule = updated.schedule || { ...payload, ...updated };
                    showFeedback(notices, "Schedule saved.");
                } catch (error) { showFeedback(notices, error.message, true); }
                finally { save.disabled = false; }
            });
            box.replaceChildren(...(runInputs.childElementCount ? [runInputs] : []), runForm, scope, notices);
        }

        publishButton?.addEventListener("click", publish);
        window.addEventListener("keydown", (event) => {
            if (publishButton && !dialog?.open && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
                event.preventDefault();
                publish();
            }
        });
        window.addEventListener("beforeunload", (event) => {
            if (dirty) { event.preventDefault(); event.returnValue = ""; }
        });
        displayVersion();
        renderFlowSettings();
        renderParameters();
        renderRevisions();
        renderCanvas();
        renderInspector();
    }

    function mountRun() {
        let current = JSON.parse(byId("etlRunData").textContent);
        const feedback = byId("etlRunFeedback");
        const graph = byId("etlRunGraph");
        const summary = byId("etlRunSummary");
        const status = byId("etlRunStatus");
        const cancel = byId("etlCancelRun");
        let eventStatuses = new Map();
        let eventDetailsOpen = new Set();
        const visibleAttempts = new Map();
        let pollingFailures = 0;
        let acting = false;
        let signature;

        function renderGraphStatus(run, flashSuccess) {
            const { steps = [], parameters = [] } = run.definition || {};
            const byStep = new Map();
            const nextStates = new Map();
            for (const event of run.steps || []) {
                if (!byStep.has(event.step_id)) byStep.set(event.step_id, []);
                byStep.get(event.step_id).push(event);
                nextStates.set(event.path, event.status);
            }
            function renderLane(steps, title, main = false) {
                const lane = el("div", { className: "etl-lane" }, main ? null : el("h3", { className: "etl-lane-title" }, title));
                steps.forEach((step, index) => {
                    if (index) lane.append(el("span", { className: "etl-step-arrow", "aria-hidden": "true" }, "↓"));
                    const events = byStep.get(step.id) || [];
                    const event = events.at(-1);
                    const card = stepCard(step, { "data-status": event?.status || "pending" });
                    const newlySucceeded = flashSuccess && events.some((item) => item.status === "succeeded" && eventStatuses.get(item.path) !== "succeeded");
                    if (newlySucceeded) card.dataset.flash = "true";
                    const label = event?.status || "pending";
                    const block = el("div", { className: "etl-step" }, card, el("div", { className: "etl-run-status" },
                        statusTag(label), event?.row_count == null ? null : el("small", {}, `${event.row_count} row${event.row_count === 1 ? "" : "s"}`)));
                    if (events.length && events.some((event) => event.detail || event.started_at || event.row_count != null)) {
                        const failed = run.failure?.step_id === step.id;
                        const details = el("details", { className: "etl-event-details", open: eventDetailsOpen.has(step.id) || failed, "data-failed": String(failed) },
                            el("summary", {}, events.length === 1 ? "Step details" : `${events.length} executions`));
                        const attempts = el("ol", {});
                        const earlier = button("Show earlier executions", () => {
                            visibleAttempts.set(step.id, (visibleAttempts.get(step.id) || 50) + 50);
                            renderAttempts();
                        }, { hidden: true });
                        function renderAttempts() {
                            const limit = visibleAttempts.get(step.id) || 50;
                            attempts.replaceChildren(...events.slice(-limit).map((item) => {
                                const detail = item.detail ? (typeof item.detail === "string" ? item.detail : JSON.stringify(item.detail)) : "";
                                return el("li", {}, statusTag(item.status), el("time", {}, dateTime(item.started_at)),
                                    item.duration_ms == null ? null : el("small", {}, duration(item.duration_ms)),
                                    detail && el("div", {}, detail));
                            }));
                            earlier.hidden = events.length <= limit;
                        }
                        details.addEventListener("toggle", () => {
                            if (details.open) {
                                eventDetailsOpen.add(step.id);
                                renderAttempts();
                            } else {
                                eventDetailsOpen.delete(step.id);
                            }
                        });
                        details.append(attempts, earlier);
                        if (details.open) renderAttempts();
                        block.append(details);
                    }
                    if (step.kind === "note" && step.description) block.append(el("p", { className: "etl-event-details" }, step.description));
                    const diagram = step.kind === "note" && noteDiagram(step);
                    if (diagram) block.append(diagram);
                    const nested = nestedLanes(step, renderLane);
                    if (nested) block.append(nested);
                    lane.append(block);
                });
                return lane;
            }
            const { scrollLeft, scrollTop } = graph;
            renderGraph(graph, parameters, steps, renderLane);
            graph.scrollLeft = scrollLeft;
            graph.scrollTop = scrollTop;
            eventStatuses = nextStates;
        }

        function renderDetails(run) {
            const items = [
                ["Mode", run.mode === "test" ? "Test" : "Execute"],
                ["Started by", run.group_run_url ? el("span", {}, "A job group · ", el("a", { href: run.group_run_url }, "open the group run"))
                    : run.triggered_by_schedule ? "Its schedule" : "A user"],
                ["Queued", dateTime(run.created_at || run.queued_at)],
                ["Started", dateTime(run.started_at)], ["Finished", dateTime(run.finished_at)],
                ["Run time", duration(run.runtime_ms ?? run.duration_ms)],
            ];
            if (run.attempt > 1) items.push(["Try", `${run.attempt} · an automatic retry`]);
            if (run.affected_rows != null) items.push(["Rows affected", run.affected_rows.toLocaleString()]);
            const details = el("dl", { className: "etl-dl" });
            for (const [label, value] of items) details.append(el("dt", {}, label), el("dd", {}, value));
            summary.replaceChildren(details);
            if (run.failure?.step_id) {
                summary.append(el("div", { className: "etl-failure-card", role: "alert" },
                    el("strong", {}, `Failed at step ${run.failure.index} of ${run.failure.total}: ${run.failure.title}`),
                    el("p", {}, run.failure.error || "")));
            }
            if (run.error) summary.append(el("p", { className: "etl-feedback", "data-error": true }, run.error));
            if (run.status === "succeeded" && run.affected_rows === 0) {
                summary.append(el("p", { className: "etl-feedback" },
                    "Oracle completed the write statements and reported zero affected rows. Check the source data and filters for this report date."));
            }
            if (run.status === "succeeded" && run.mode === "test") {
                summary.append(el("p", {}, "Test rolled back ordinary SQL changes in the sandbox."));
            }
            const outputs = Object.entries(run.outputs || {});
            if (outputs.length) {
                const values = el("dl", { className: "etl-dl" });
                for (const [name, value] of outputs) {
                    const artifact = run.artifacts?.find((file) => file.id === value?.artifact_id);
                    const formatted = artifact ? el("a", { href: artifact.url }, artifact.filename)
                        : value && typeof value === "object" ? JSON.stringify(value) : value === null ? "NULL" : String(value);
                    values.append(el("dt", {}, name), el("dd", {}, formatted));
                }
                summary.append(el("h3", {}, "Outputs"), values);
            }
            if (run.artifacts?.length) {
                summary.append(el("h3", {}, "Download files"));
                for (const file of run.artifacts) summary.append(el("a", { href: file.url }, file.filename));
            }
            if (run.children?.length) {
                summary.append(el("h3", {}, "Subflow runs"));
                for (const child of run.children) summary.append(el("div", { className: "etl-inline" },
                    el("a", { href: child.url || `${base}runs/${child.id}/` }, child.flow), statusTag(child.status)));
            }
            if (run.reconciled_at) summary.append(el("h3", {}, "Reconciled"),
                el("p", {}, dateTime(run.reconciled_at)), el("p", {}, run.reconciliation_note || ""));
            else if (run.status === "unknown" && cancel) {
                const note = textArea("", null, { placeholder: "Describe the Oracle changes you verified", required: true, maxLength: 1200 });
                const reconcile = button("Record reconciliation", async () => {
                    if (!note.value.trim()) { note.focus(); return; }
                    reconcile.disabled = true;
                    try {
                        const result = await api(`runs/${run.id}/reconcile/`, { note: note.value.trim() });
                        render({ ...current, ...result }, false);
                        showFeedback(feedback, "Reconciliation recorded.");
                    } catch (error) { showFeedback(feedback, error.message, true); }
                    finally { reconcile.disabled = false; }
                });
                summary.append(el("h3", {}, "Reconcile this run"), field("Oracle verification note", note), reconcile);
            }
        }

        function render(run, flashSuccess) {
            current = run;
            const next = JSON.stringify(run);
            if (signature === next) return;
            signature = next;
            status.replaceChildren(statusTag(run.status, run.status_label));
            if (cancel) cancel.hidden = cancel.dataset.unavailable === "true" || run.can_cancel === false || !activeStates.has(run.status) || run.cancel_requested;
            renderGraphStatus(run, flashSuccess);
            renderDetails(run);
        }
        async function poll() {
            try {
                render({ ...current, ...await api(`runs/${current.id}/?view=progress`) }, true);
                if (pollingFailures) showFeedback(feedback, "");
                pollingFailures = 0;
            } catch (error) {
                pollingFailures++;
                showFeedback(feedback, `${error.message} Reconnecting…`, true);
            }
            if (activeStates.has(current.status)) window.setTimeout(poll, Math.min(800 * (2 ** pollingFailures), 12000));
        }
        cancel?.addEventListener("click", async () => {
            if (acting) return;
            acting = true;
            cancel.disabled = true;
            try {
                const result = await api(`runs/${current.id}/cancel/`, {});
                render({ ...current, ...result, ...await api(`runs/${current.id}/?view=progress`) }, false);
                showFeedback(feedback, "Cancellation requested.");
            } catch (error) { showFeedback(feedback, error.message, true); }
            finally { acting = false; cancel.disabled = false; }
        });

        render(current, false);
        if (activeStates.has(current.status)) window.setTimeout(poll, 700);
    }

    if (root.dataset.etl === "dashboard") mountDashboard();
    if (root.dataset.etl === "designer") mountDesigner();
    if (root.dataset.etl === "run") mountRun();
})();
