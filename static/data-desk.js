(() => {
    "use strict";

    const desk = document.getElementById("dataDesk");
    if (!desk) return;
    const get = (id) => document.getElementById(id);
    const profile = get("dataProfile");
    const csrf = desk.querySelector('[name="csrfmiddlewaretoken"]').value;
    const status = get("dataDeskStatus");
    const fields = [...desk.querySelectorAll("[data-query]")];
    const queryName = get("dataQueryName");
    const fileInput = get("dataImportFile");
    const queryFolderInput = get("dataQueryFolderInput");
    const MAX_BATCH_QUERIES = 50;
    const MAX_SQL_LENGTH = 512_000;
    const MAX_FOLDER_DEPTH = 8;
    const collapsedQueryFolders = new Set();
    const formatExtensions = [".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".txt"];
    const importFields = {
        sheet: "dataImportSheet", header_row: "dataImportHeaderRow", headers: "dataImportHeaders",
        combine_sections: "dataImportSections", delimiter: "dataImportDelimiter", encoding: "dataImportEncoding",
        enclosure: "dataImportQuote", table: "dataTargetTable",
    };
    const queryDefaults = {
        name: "", sql: "", folder: "", format: "xlsx", date_mode: "none", layout: "combined", start: "", end: "",
        month_end: false, from_bind: "p_from_date", to_bind: "p_to_date", report_date_column: "query",
        headers: true, delimiter: "", enclosure: "minimal", extension: "", excel_method: "auto", oracle_arguments: "",
        source_kind: "query", object_owner: "", object_name: "", sheet_name: "", excel_date_format: "dd/mm/yyyy",
        excel_auto_filter: true, excel_table_style: "TableStyleLight8",
    };
    const importDefaults = { sheet: "", header_row: 1, headers: true, combine_sections: false, delimiter: "", encoding: "utf-8-sig", enclosure: true, table: "" };
    const selectedWorkflow = { import: null, export: null };
    const workflowNames = { import: "", export: "" };
    let workflows = [];
    let queries = [];
    let selectedQuery = 0;
    let starterQuery = null;
    let nameEdit = null;
    let view = "export";
    let driveFile = null;
    let sourcePreview = null;
    let renderedPreview = null;
    let oracleColumns = [];
    let mapping = Object.create(null);
    let savedSheet = "";
    let running = false;
    let jobRequest = false;
    let jobPage = 1;
    let jobsSignature = "";
    const deleteDialog = get("dataJobDeleteDialog");
    let deletingJob = null;
    let importRevision = 0;
    let targetRevision = 0;

    function make(tag, text, className) {
        const element = document.createElement(tag);
        if (text != null) element.textContent = text;
        if (className) element.className = className;
        return element;
    }

    function button(label, handler) {
        const element = make("button", label, "tool-button");
        element.type = "button";
        element.addEventListener("click", handler);
        return element;
    }

    function showStatus(message, error = false) {
        status.textContent = message;
        status.dataset.error = String(error);
    }

    async function request(url, body, method = body ? "POST" : "GET") {
        const multipart = body instanceof FormData;
        const headers = { Accept: "application/json" };
        if (method !== "GET") headers["X-CSRFToken"] = csrf;
        if (body && !multipart) headers["Content-Type"] = "application/json";
        const response = await fetch(url, {
            method, headers, credentials: "same-origin",
            body: body ? (multipart ? body : JSON.stringify(body)) : undefined,
        });
        if (response.status === 204) return null;
        if (response.redirected) throw new Error("Sign in again to use Data Desk.");
        const data = await response.json().catch(() => null);
        if (!response.ok) throw new Error(data?.error || "Data Desk could not complete this action.");
        return data;
    }

    async function action(label, work) {
        if (running) return;
        running = true;
        updateActions();
        showStatus(label);
        try { await work(); }
        catch (error) { showStatus(error.message, true); }
        finally { running = false; updateActions(); }
    }

    function updateActions() {
        const canConnect = !running && Boolean(profile.value);
        const option = profile.selectedOptions[0];
        const reportRestricted = option?.hasAttribute("data-report-restricted");
        const state = option?.dataset.state || "unknown";
        const health = get("dataConnectionState");
        health.hidden = !profile.value;
        health.dataset.state = state;
        health.textContent = { live: "Live", offline: "Offline", stale: "Check expired", checking: "Checking" }[state] || "Unchecked";
        health.title = option?.dataset.checked ? `Last checked ${new Date(option.dataset.checked).toLocaleString()}` : "";
        get("dataQueueExport").disabled = !canConnect || !queries.length || reportRestricted;
        get("dataReportConnectionNotice").hidden = !reportRestricted;
        get("dataPreview").disabled = running || !(fileInput.files.length || driveFile);
        get("dataInspectTable").disabled = !canConnect || !get("dataTargetTable").value.trim();
        get("dataQueueImport").disabled = !canConnect || !sourcePreview || !oracleColumns.length || !Object.values(mapping).some(Boolean);
        get("dataPlan").disabled = running || !queries.length;
        get("dataAddQuery").disabled = running || queries.length >= MAX_BATCH_QUERIES;
        get("dataImportQueryFolder").disabled = get("dataAddQuery").disabled;
        get("dataRemoveQuery").disabled = running || !queries.length;
        for (const control of desk.querySelectorAll("[data-rename-query], [data-remove-query]")) control.disabled = running;
        const query = queries[selectedQuery];
        get("dataFindBinds").disabled = running || !query?.sql.trim() || query.source_kind === "object";
        get("dataNewWorkflow").disabled = running;
        get("dataSaveWorkflow").disabled = running || (view === "export" && !queries.length);
        get("dataLoadWorkflow").disabled = running || !get("dataWorkflow").value;
        get("dataRemoveWorkflow").disabled = get("dataLoadWorkflow").disabled;
    }

    function showView(next) {
        view = next;
        for (const tab of desk.querySelectorAll("[data-desk-view]")) tab.setAttribute("aria-pressed", String(tab.dataset.deskView === next));
        for (const pane of desk.querySelectorAll("[data-desk-pane]")) pane.hidden = pane.dataset.deskPane !== next;
        get("dataWorkflows").hidden = next === "jobs";
        if (next === "jobs") loadJobs(true);
        else {
            get("dataWorkflowName").value = workflowNames[next];
            renderWorkflows();
        }
    }

    function nextQueryName() {
        let number = 1;
        const names = new Set(queries.map(({ name }) => name.trim().toLowerCase()));
        while (names.has(`query ${number}`)) number += 1;
        return `Query ${number}`;
    }

    function editQuery(index) {
        selectedQuery = index;
        const query = queries[index];
        get("dataQueryDetail").hidden = !query;
        get("dataQuerySettings").hidden = !query;
        get("dataQueryEmpty").hidden = Boolean(query);
        if (query) {
            for (const field of fields) {
                const value = query[field.dataset.query];
                if (field.type === "checkbox") field.checked = Boolean(value);
                else field.value = value ?? "";
            }
            get("dataQuerySql").dispatchEvent(new Event("input"));
            queryOptions();
            renderBinds();
        }
        renderQueries();
        updateActions();
    }

    const folderParts = (path) => path.split(/[\\/]/).map((part) => part.trim()).filter(Boolean);

    function renderQueries() {
        const list = get("dataQueries");
        const root = { folders: new Map(), indices: [] };
        queries.forEach((query, index) => {
            let folder = root;
            const parts = folderParts(query.folder);
            for (const name of parts.length <= MAX_FOLDER_DEPTH ? parts : [query.folder]) {
                if (!folder.folders.has(name)) folder.folders.set(name, { folders: new Map(), indices: [] });
                folder = folder.folders.get(name);
            }
            folder.indices.push(index);
        });
        function renderFolder(folder, output, parentPath = "") {
            for (const [name, subfolder] of folder.folders) {
                const path = parentPath ? `${parentPath}/${name}` : name;
                const entry = make("li");
                const details = make("details", null, "data-query-folder");
                details.open = !collapsedQueryFolders.has(path);
                details.addEventListener("toggle", () => {
                    if (!details.isConnected) return;
                    if (details.open) collapsedQueryFolders.delete(path);
                    else collapsedQueryFolders.add(path);
                });
                const label = make("summary", name);
                label.title = path;
                const children = make("ul");
                renderFolder(subfolder, children, path);
                details.append(label, children);
                entry.append(details);
                output.append(entry);
            }
            for (const index of folder.indices) output.append(renderQueryRow(index));
        }
        function renderQueryRow(index) {
            const query = queries[index];
            const name = query.name.trim() || "Untitled query";
            const row = make("li", null, "data-query-row");
            const item = button(name, () => {
                editQuery(index);
                focusSelectedQuery();
            });
            item.classList.add("data-query-select");
            if (index === selectedQuery) item.setAttribute("aria-current", "true");
            const mode = { single: "single date", daily: "daily", range: "two date binds" }[query.date_mode];
            item.append(make("small", query.source_kind === "object" ? "XLSX · Oracle object"
                : `${query.format.toUpperCase()}${mode ? ` · ${mode}` : ""}`));
            const rename = button("✎", () => {
                if (index !== selectedQuery) editQuery(index);
                queryName.focus();
                queryName.select();
            });
            rename.dataset.renameQuery = "";
            rename.setAttribute("aria-label", `Rename ${name}`);
            rename.title = `Rename ${name}`;
            rename.disabled = running;
            const remove = button("×", () => removeQuery(index));
            remove.dataset.removeQuery = "";
            remove.setAttribute("aria-label", `Remove ${name}`);
            remove.title = `Remove ${name} from this batch`;
            remove.disabled = running;
            row.append(item, rename, remove);
            return row;
        }
        list.replaceChildren();
        renderFolder(root, list);
    }

    function queryOptions() {
        const query = queries[selectedQuery];
        const object = query.source_kind === "object";
        const format = object ? "xlsx" : query.format;
        const method = object ? "package" : query.excel_method;
        for (const field of desk.querySelectorAll("[data-sql-only], [data-object-only]")) {
            field.hidden = field.hasAttribute("data-sql-only") ? object : !object;
        }
        for (const [key, value] of [["format", format], ["excel_method", method]]) {
            const field = desk.querySelector(`[data-query="${key}"]`);
            field.disabled = object;
            field.value = value;
        }
        const ranges = ["range", "daily"].includes(query.date_mode);
        const show = {
            start: query.date_mode !== "none", end: ranges, month_end: ranges, layout: query.date_mode === "daily",
            from_bind: query.date_mode === "range", to_bind: query.date_mode === "range", report_date_column: ranges,
        };
        for (const label of desk.querySelectorAll("[data-date-field]")) label.hidden = !show[label.dataset.dateField];
        get("dataStartDateLabel").textContent = query.date_mode === "single" ? "Report date" : "From date";
        get("dataEndDateLabel").textContent = "To date";
        get("dataKeepQueryColumns").hidden = query.date_mode === "daily" && query.report_date_column !== "query";
        get("dataReportDateHelp").hidden = query.report_date_column !== "include";
        get("dataReportDateHelp").textContent = query.date_mode === "daily"
            ? "Adds the date used for each run as the first column."
            : "Uses the From date if SQL returns no REPORT_DATE column.";
        const exportFields = { excel: format === "xlsx", delimited: ["csv", "txt"].includes(format),
            arguments: format === "xlsx" && ["auto", "oracle"].includes(method), package: format === "xlsx" && method === "package" };
        for (const label of desk.querySelectorAll("[data-export-field]")) label.hidden = !exportFields[label.dataset.exportField];
        const sheets = desk.querySelector('[data-query="layout"] option[value="sheets"]');
        sheets.disabled = query.format !== "xlsx";
        if (sheets.disabled && query.layout === "sheets") {
            query.layout = "combined";
            sheets.parentNode.value = "combined";
        }
        const history = get("dataQueryHistory");
        history.hidden = object || !query.drive;
        if (query.drive) {
            const url = new URL(desk.dataset.drive, location.href);
            if (query.drive.parent) url.searchParams.set("folder", query.drive.parent);
            url.searchParams.set("entry", query.drive.id);
            history.href = url;
        }
    }

    const makeQuery = (name, sql = "", folder = "") => ({ ...queryDefaults, name, sql, folder, bindRows: [] });

    function newQuery({ starter = false } = {}) {
        const query = makeQuery(nextQueryName());
        if (starter) starterQuery = query;
        queries.push(query);
        editQuery(queries.length - 1);
        get("dataFileTree").hidden = true;
    }

    function focusSelectedQuery() {
        const selected = get("dataQueries").querySelector('[aria-current="true"]');
        const collapsed = selected?.closest("details:not([open])");
        (collapsed?.querySelector("summary") || selected || get("dataAddQuery")).focus();
    }

    function removeQuery(index) {
        if (running || !queries[index]) return;
        queries.splice(index, 1);
        const selection = index < selectedQuery ? selectedQuery - 1 : selectedQuery;
        editQuery(Math.min(selection, queries.length - 1));
        get("dataFileTree").hidden = true;
        focusSelectedQuery();
    }

    function existingDrafts() {
        return queries.filter((query) => query !== starterQuery || query.name !== "Query 1" || query.drive
            || query.bindRows.length || Object.entries(queryDefaults).some(([key, value]) => key !== "name" && query[key] !== value));
    }

    async function readQueryFile(file) {
        if (file.size > MAX_SQL_LENGTH * 4 + 4) throw new Error(`${file.name} exceeds the limit of 512,000 SQL characters.`);
        const bytes = new Uint8Array(await file.arrayBuffer());
        const bom = bytes[0] * 256 + bytes[1];
        const encoding = bom === 0xfeff ? "utf-16be" : bom === 0xfffe ? "utf-16le" : "utf-8";
        let sql;
        try { sql = new TextDecoder(encoding, { fatal: true }).decode(bytes); }
        catch (_) { throw new Error(`${file.name} is not valid UTF-8 or BOM-marked UTF-16.`); }
        if (sql.length > MAX_SQL_LENGTH) throw new Error(`${file.name} exceeds the limit of 512,000 SQL characters.`);
        const path = folderParts(file.webkitRelativePath || file.name);
        path.pop();
        if (path.length > MAX_FOLDER_DEPTH) throw new Error(`${file.name} exceeds the limit of ${MAX_FOLDER_DEPTH} output folder levels.`);
        return makeQuery(file.name.slice(0, -4) || file.name, sql, path.join("/"));
    }

    async function importQueryFolder(files) {
        const order = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
        const sqlFiles = files.filter((file) => /\.sql$/i.test(file.name)).sort((left, right) =>
            order.compare(left.webkitRelativePath || left.name, right.webkitRelativePath || right.name));
        if (!sqlFiles.length) throw new Error("The selected folder contains no .sql files.");
        const checkCapacity = (drafts) => {
            if (drafts.length + sqlFiles.length > MAX_BATCH_QUERIES) {
                throw new Error(`Found ${sqlFiles.length} SQL files. This batch has space for ${MAX_BATCH_QUERIES - drafts.length} more. Choose a smaller folder or remove queries.`);
            }
        };
        checkCapacity(existingDrafts());
        const imported = [];
        for (const file of sqlFiles) imported.push(await readQueryFile(file));
        const drafts = existingDrafts();
        checkCapacity(drafts);
        for (const query of imported) {
            const folders = folderParts(query.folder);
            folders.forEach((_, index) => collapsedQueryFolders.delete(folders.slice(0, index + 1).join("/")));
        }
        queries = drafts.concat(imported);
        editQuery(drafts.length);
        get("dataFileTree").hidden = true;
        const skipped = files.length - imported.length;
        showStatus(`Imported ${imported.length} SQL ${imported.length === 1 ? "file" : "files"}.${skipped ? ` Skipped ${skipped} non-SQL ${skipped === 1 ? "file" : "files"}.` : ""}`);
    }

    const usesReportDate = (query) => ["single", "daily"].includes(query.date_mode);
    const bindKey = (name) => name.trim().replace(/^:/, "").toLowerCase();
    const newBind = (name = "", purpose = "fixed") => ({ name, purpose, type: "text", value: "" });

    function restoreBindRows(query) {
        const rows = Object.entries(query.binds || {}).map(([name, value]) => {
            const row = newBind(`:${bindKey(name)}`);
            if (value && typeof value === "object") return { ...row, type: value.type, value: String(value.value) };
            row.type = value === null ? "null" : typeof value === "string" ? "text" : typeof value;
            row.value = value === null ? "" : String(value);
            return row;
        });
        if (usesReportDate(query)) rows.unshift(newBind(`:${bindKey(query.date_bind || "p_repdt")}`, "report_date"));
        return rows;
    }

    function setSuggestedDateRow(query) {
        if (!usesReportDate(query) || query.bindRows.some((row) => row.purpose === "report_date")) return;
        const defaultBind = query.bindRows.find((row) => bindKey(row.name) === "p_repdt");
        if (defaultBind) defaultBind.purpose = "report_date";
        else query.bindRows.unshift({ ...newBind(":p_repdt", "report_date"), suggested: true });
    }

    function renderBinds(focusRow = null, focusField = "[data-bind-name]") {
        const query = queries[selectedQuery];
        const dates = usesReportDate(query);
        const container = get("dataBindRows");
        get("dataBindHint").hidden = !dates;
        container.replaceChildren();
        for (const row of query.bindRows) {
            if (!dates && row.purpose === "report_date") continue;
            const item = get("dataBindRowTemplate").content.firstElementChild.cloneNode(true);
            const name = item.querySelector("[data-bind-name]");
            const purpose = item.querySelector("[data-bind-purpose]");
            const type = item.querySelector("[data-bind-type]");
            const value = item.querySelector("[data-bind-value]");
            const boolean = item.querySelector("[data-bind-boolean]");
            const fixed = row.purpose === "fixed";
            name.value = row.name;
            purpose.value = row.purpose;
            purpose.options[1].hidden = !dates;
            type.value = row.type;
            value.type = row.type === "date" ? "date" : "text";
            value.inputMode = row.type === "number" ? "decimal" : "text";
            value.value = row.value;
            if (row.type === "boolean") value.remove();
            else boolean.remove();
            boolean.value = row.value === "true" ? "true" : "false";
            item.querySelector("[data-bind-fixed]").hidden = !fixed;
            item.querySelector("[data-bind-value-label]").hidden = !fixed || row.type === "null";
            const changed = () => { get("dataFileTree").hidden = true; };
            name.addEventListener("input", () => { row.name = name.value; row.suggested = false; changed(); });
            purpose.addEventListener("change", () => {
                row.purpose = purpose.value;
                row.suggested = false;
                if (row.purpose === "report_date") {
                    const previous = query.bindRows.find((entry) => entry !== row && entry.purpose === "report_date");
                    if (previous?.suggested) query.bindRows = query.bindRows.filter((entry) => entry !== previous);
                    else if (previous) previous.purpose = "fixed";
                }
                changed();
                renderBinds(row, "[data-bind-purpose]");
            });
            type.addEventListener("change", () => {
                row.type = type.value;
                if (row.type === "boolean" && row.value !== "true") row.value = "false";
                changed();
                renderBinds(row, "[data-bind-type]");
            });
            value.addEventListener("input", () => { row.value = value.value; changed(); });
            boolean.addEventListener("change", () => { row.value = boolean.value; changed(); });
            item.querySelector("[data-remove-bind]").addEventListener("click", () => {
                query.bindRows = query.bindRows.filter((entry) => entry !== row);
                changed();
                renderBinds();
                get("dataAddBind").focus();
            });
            container.append(item);
            if (row === focusRow) item.querySelector(focusField).focus();
        }
    }

    function fixedBindValue(row) {
        if (row.type === "null") return null;
        if (row.type === "boolean") return row.value === "true";
        if (row.type === "date") {
            if (!row.value) throw new Error(`Enter a date for ${row.name}.`);
            return { type: "date", value: row.value };
        }
        if (row.type === "number") {
            const text = row.value.trim();
            if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(text)) throw new Error(`Enter a number for ${row.name}.`);
            const number = Number(text);
            return /^[+-]?\d+$/.test(text) && Number.isSafeInteger(number) ? number : { type: "number", value: text };
        }
        return row.value;
    }

    function reportBinds(query) {
        const dates = usesReportDate(query);
        const names = new Set();
        const binds = Object.create(null);
        let dateBind;
        for (const row of query.bindRows) {
            if (!dates && row.purpose === "report_date") continue;
            const name = bindKey(row.name);
            if (!/^(?:[a-z_][a-z0-9_$#]{0,127}|[0-9]{1,16})$/.test(name)) throw new Error("Enter a valid name in each bind row.");
            if (names.has(name)) throw new Error(`:${name} is listed more than once.`);
            names.add(name);
            if (row.purpose === "report_date") dateBind = name;
            else binds[name] = fixedBindValue(row);
        }
        if (dates && !dateBind) throw new Error("Choose a bind row for the report date.");
        return { binds, date_bind: dateBind };
    }

    function decode(text, label, allowArray = false) {
        if (!text.trim()) return undefined;
        let value;
        try { value = JSON.parse(text); }
        catch (_) { throw new Error(`${label} must be valid JSON.`); }
        if (!value || typeof value !== "object" || (Array.isArray(value) && !allowArray)) throw new Error(`${label} needs a JSON object${allowArray ? " or array" : ""}.`);
        return value;
    }

    const configName = () => get("dataExportName").value.trim() || "Reports";
    function exportConfig() {
        return { name: configName(), zip: get("dataMakeZip").checked, queries: queries.map((query) => {
            const { drive, bindRows, binds, date_bind, from_bind, to_bind, report_date_column, include_report_date,
                object_owner, object_name, sheet_name, excel_date_format, excel_auto_filter, excel_table_style, ...fields } = query;
            const packageSettings = { sheet_name: sheet_name.trim(), excel_date_format: excel_date_format.trim(),
                excel_auto_filter, excel_table_style: excel_table_style.trim() };
            if (query.source_kind === "object") {
                return { source_kind: "object", name: query.name.trim(), folder: query.folder, headers: query.headers,
                    object_owner: object_owner.trim(), object_name: object_name.trim(), format: "xlsx",
                    excel_method: "package", date_mode: "none", ...packageSettings };
            }
            const ranges = ["range", "daily"].includes(fields.date_mode);
            const usePackage = fields.format === "xlsx" && fields.excel_method === "package";
            const hasOracleArgs = fields.format === "xlsx" && ["oracle", "auto"].includes(fields.excel_method);
            return {
                ...fields, ...(usePackage ? packageSettings : {}), name: fields.name.trim(),
                ...reportBinds(query),
                from_bind: fields.date_mode === "range" ? from_bind : undefined,
                to_bind: fields.date_mode === "range" ? to_bind : undefined,
                include_report_date: ranges && report_date_column !== "query" ? report_date_column === "include" : undefined,
                extension: ["csv", "txt"].includes(fields.format) ? fields.extension : "",
                delimiter: fields.delimiter === "\\t" || !fields.delimiter && fields.format === "txt" ? "\t" : fields.delimiter || ",",
                excel_method: fields.format === "xlsx" ? fields.excel_method : "auto",
                oracle_arguments: hasOracleArgs ? decode(fields.oracle_arguments, `Oracle arguments for ${fields.name}`, true) : undefined,
            };
        }) };
    }

    const importSourceName = () => fileInput.files[0]?.name || driveFile?.name || "";
    const isExcelSource = () => /\.xls[xm]?$/i.test(importSourceName());

    function importConfig(forQueue = false) {
        const fields = forQueue ? oracleColumns.map(({ name }) => name) : Object.keys(mapping);
        const config = { mapping: Object.fromEntries(fields.filter((name) => mapping[name]).map((name) => [name, mapping[name]])) };
        for (const [key, id] of Object.entries(importFields)) {
            const field = get(id);
            config[key] = field.type === "checkbox" ? field.checked : field.type === "number" ? field.valueAsNumber || null : field.value;
        }
        if (config.delimiter === "\\t") config.delimiter = "\t";
        if (sourcePreview) config.source_columns = sourcePreview.columns;
        return config;
    }

    function importPayload(kind) {
        const payload = new FormData();
        if (fileInput.files[0]) payload.set("file", fileInput.files[0]);
        else if (driveFile) payload.set("drive_id", driveFile.id);
        const config = importConfig(Boolean(kind));
        if (!config.headers || !isExcelSource()) {
            config.header_row = null;
            config.combine_sections = false;
        }
        if (!isExcelSource()) config.sheet = "";
        payload.set("config", JSON.stringify(config));
        if (kind) {
            payload.set("kind", kind);
            payload.set("profile", profile.value);
        }
        return payload;
    }

    function columnPages(controls, columns, size, render) {
        controls.replaceChildren();
        const previous = button("Previous columns", () => display(start - size));
        const next = button("Next columns", () => display(start + size));
        const range = make("span");
        let start = 0;
        function display(offset) {
            start = offset;
            const end = Math.min(columns.length, start + size);
            previous.disabled = start === 0;
            next.disabled = end === columns.length;
            range.textContent = columns.length ? `${start + 1}–${end} of ${columns.length} columns` : "No matching columns";
            render(columns.slice(start, end), start, end);
        }
        if (columns.length > size) controls.append(previous, range, next);
        else if (!columns.length) controls.append(range);
        display(0);
    }

    // Keep the whole mapping in memory, but only build choices for the
    // active wide select. A 1,000 by 1,000 mapping otherwise needs 1M options.
    function mappingSelect(column, sources) {
        const select = make("select");
        select.setAttribute("aria-label", `Source for ${column.name}`);
        const populate = (options) => {
            select.replaceChildren(new Option("Skip column", ""), ...options.map(name => new Option(name, name)));
            select.value = mapping[column.name];
        };
        if (sources.length > 128) {
            const compact = () => populate(mapping[column.name] ? [mapping[column.name]] : []);
            const expand = () => { if (select.options.length <= 2) populate(sources); };
            compact();
            select.addEventListener("pointerdown", expand);
            select.addEventListener("focus", expand);
            select.addEventListener("blur", compact);
        } else populate(sources);
        select.addEventListener("change", () => { mapping[column.name] = select.value; updateActions(); });
        return select;
    }

    function renderPreview() {
        if (renderedPreview === sourcePreview) return;
        renderedPreview = sourcePreview;
        const table = get("dataPreviewTable");
        const pages = get("dataPreviewPages");
        get("dataPreviewPanel").hidden = !sourcePreview;
        if (!sourcePreview) {
            table.replaceChildren();
            pages.replaceChildren();
            return;
        }
        get("dataPreviewCount").textContent = sourcePreview.total_rows == null ? `${sourcePreview.rows.length} preview rows`
            : `${sourcePreview.rows.length} of ${sourcePreview.total_rows} rows`;
        columnPages(pages, sourcePreview.columns, 50, (columns, start, end) => {
            const heading = make("tr");
            for (const column of columns) heading.append(make("th", column));
            const head = make("thead");
            head.append(heading);
            const body = make("tbody");
            for (const values of sourcePreview.rows) {
                const row = make("tr");
                for (const value of values.slice(start, end)) row.append(make("td", value ?? ""));
                body.append(row);
            }
            table.replaceChildren(head, body);
            table.parentElement.scrollLeft = table.parentElement.scrollTop = 0;
        });
    }

    function renderImport() {
        get("dataImportSource").textContent = driveFile ? `Drive · ${driveFile.name}` : "";
        const sourceChosen = Boolean(importSourceName());
        const excel = isExcelSource();
        for (const id of ["dataImportSheet", "dataImportHeaderRow", "dataImportSections"]) {
            const requiresHeaders = id !== "dataImportSheet";
            get(id).disabled = (sourceChosen && !excel) || (requiresHeaders && !get("dataImportHeaders").checked);
        }
        for (const id of ["dataImportDelimiter", "dataImportEncoding", "dataImportQuote"]) {
            get(id).disabled = excel;
        }
        renderPreview();
        const help = get("dataMappingHelp");
        help.hidden = Boolean(sourcePreview && oracleColumns.length);
        const sourceNames = sourcePreview?.columns || [];
        const target = get("dataMapping");
        const filter = get("dataMappingFilter");
        const pages = get("dataMappingPages");
        const pageSize = 25;
        filter.value = "";
        filter.oninput = null;
        get("dataMappingTools").hidden = !sourcePreview || oracleColumns.length <= pageSize;
        pages.replaceChildren();
        target.replaceChildren();
        if (sourcePreview && oracleColumns.length) {
            const available = new Set(sourceNames);
            const names = new Map(sourceNames.map((name) => [name.trim().toUpperCase(), name]));
            for (const column of oracleColumns) {
                if (!Object.hasOwn(mapping, column.name)) mapping[column.name] = names.get(column.name.toUpperCase()) || "";
                if (!available.has(mapping[column.name])) mapping[column.name] = "";
            }
            filter.oninput = () => {
                const term = filter.value.trim().toUpperCase();
                const matches = oracleColumns.filter(column => column.name.toUpperCase().includes(term));
                columnPages(pages, matches, pageSize, columns => {
                    target.replaceChildren(...columns.map(column => {
                        const label = make("label");
                        const name = make("span", `${column.name} · ${column.data_type}${column.required ? " · required" : ""}`);
                        label.append(name, mappingSelect(column, sourceNames));
                        return label;
                    }));
                    target.scrollTop = 0;
                });
            };
            filter.oninput();
        }
        updateActions();
    }

    function clearPreview() { importRevision += 1; sourcePreview = null; renderImport(); }
    function changeSource(file = null) {
        if (sourcePreview) get("dataImportSheet").replaceChildren(new Option("First worksheet", ""));
        driveFile = file;
        clearPreview();
    }
    function clearTarget() {
        targetRevision += 1;
        oracleColumns = [];
        mapping = Object.create(null);
        renderImport();
    }

    function applyImport(config) {
        fileInput.value = "";
        driveFile = null;
        savedSheet = config.sheet || "";
        get("dataImportSheet").replaceChildren(new Option(savedSheet || "First worksheet", savedSheet));
        for (const [key, id] of Object.entries(importFields)) {
            const input = get(id);
            const value = Object.hasOwn(config, key) ? config[key] : importDefaults[key];
            if (input.type === "checkbox") input.checked = value;
            else input.value = value === "\t" ? "\\t" : value ?? "";
        }
        importRevision += 1;
        sourcePreview = null;
        clearTarget();
        Object.assign(mapping, config.mapping);
    }

    function renderFileTree(paths) {
        const tree = new Map();
        for (const path of paths) {
            let entries = tree;
            for (const part of path.split("/")) {
                if (!entries.has(part)) entries.set(part, new Map());
                entries = entries.get(part);
            }
        }
        function render(entries) {
            const list = make("ul");
            for (const [name, children] of entries) {
                const row = make("li", name + (children.size ? "/" : ""));
                if (children.size) row.append(render(children));
                list.append(row);
            }
            return list;
        }
        const panel = get("dataFileTree");
        panel.hidden = false;
        panel.replaceChildren(make("h3", "Planned output"), render(tree));
    }

    function renderWorkflows() {
        const selector = get("dataWorkflow");
        selector.replaceChildren(new Option("Choose a workflow", ""));
        for (const workflow of workflows.filter((item) => item.kind === view)) selector.append(new Option(workflow.name, workflow.id));
        selector.value = selectedWorkflow[view] || "";
        updateActions();
    }

    async function loadWorkflows() {
        workflows = (await request(desk.dataset.workflows)).workflows;
        if (view !== "jobs") renderWorkflows();
    }

    function setWorkflow(workflow) {
        selectedWorkflow[view] = workflow?.id || null;
        workflowNames[view] = workflow?.name || "";
        get("dataWorkflowName").value = workflowNames[view];
        const previousProfile = profile.value;
        if (workflow?.profile && [...profile.options].some((option) => option.value === workflow.profile)) profile.value = workflow.profile;
        else if (workflow?.profile) {
            profile.value = "";
            showStatus(`The saved Oracle connection ${workflow.profile} is unavailable. Choose a connection to run the workflow.`, true);
        }
        const config = workflow?.config || {};
        if (view === "export") {
            if (profile.value !== previousProfile) clearTarget();
            collapsedQueryFolders.clear();
            queries = (config.queries || []).map((query) => ({
                ...queryDefaults, ...query, delimiter: query.delimiter === "\t" ? "\\t" : query.delimiter,
                layout: query.layout ?? "separate",
                report_date_column: typeof query.include_report_date === "boolean" ? (query.include_report_date ? "include" : "hide") : "query",
                bindRows: restoreBindRows(query),
                oracle_arguments: query.oracle_arguments ? JSON.stringify(query.oracle_arguments) : "",
            }));
            if (queries.length) editQuery(0);
            else newQuery({ starter: true });
            get("dataExportName").value = config.name || "Reports";
            get("dataMakeZip").checked = config.zip ?? true;
            get("dataFileTree").hidden = true;
        } else applyImport(config);
        renderWorkflows();
    }
    desk.querySelector('[data-query="folder"]').addEventListener("change", renderQueries);

    async function loadJobs(force = false) {
        if (jobRequest || document.hidden && !force) return;
        jobRequest = true;
        try {
            const url = new URL(desk.dataset.jobs, location.href);
            url.searchParams.set("page", jobPage);
            const data = await request(url);
            jobPage = data.page || 1;
            get("dataJobCount").textContent = data.jobs.filter((job) => ["queued", "running"].includes(job.status)).length || "";
            const signature = JSON.stringify(data);
            if (signature !== jobsSignature) {
                jobsSignature = signature;
                renderJobs(data);
            }
        } catch (error) { if (force) showStatus(error.message, true); }
        finally { jobRequest = false; }
    }

    function renderJobs(data) {
        const list = get("dataJobs");
        const rowList = data.jobs.map((job) => {
            const row = make("article", null, "data-job");
            row.dataset.jobId = job.id;
            const head = make("div", null, "data-job-head");
            const state = make("span", job.status === "unknown" ? "Needs review" : job.status.replaceAll("_", " "));
            state.dataset.status = job.status;
            head.append(make("strong", job.name), state);
            const date = job.created_at ? new Date(job.created_at).toLocaleString() : "";
            row.append(head, make("small", `${job.kind} · ${job.profile}${date ? ` · ${date}` : ""}`));
            if (job.message) row.append(make("p", job.message));
            if (["queued", "running"].includes(job.status)) {
                const progress = make("progress");
                progress.setAttribute("aria-label", `Progress for ${job.name}`);
                if (job.total > 0) {
                    progress.max = job.total;
                    progress.value = job.done;
                    row.append(make("small", `${Math.min(100, Math.floor(100 * job.done / job.total))}%`));
                }
                row.append(progress);
            }
            const controls = make("div", null, "data-desk-actions");
            if (job.cancel_url) controls.append(button("Cancel", () => action("Cancelling job…", async () => {
                await request(job.cancel_url, {});
                showStatus("Cancellation requested.");
                await loadJobs(true);
            })));
            if (job.retry_url) controls.append(button("Run again", () => action("Queueing job…", async () => {
                await request(job.retry_url, {});
                showStatus("Transfer queued.");
                jobPage = 1;
                await loadJobs(true);
            })));
            if (job.delete_url) {
                const remove = button("Delete", () => {
                    deletingJob = job;
                    get("dataJobDeleteName").textContent = job.name;
                    deleteDialog.showModal();
                });
                remove.classList.add("data-job-delete");
                remove.setAttribute("aria-label", `Delete ${job.name}`);
                controls.append(remove);
            }
            if (controls.childElementCount) row.append(controls);
            if (job.files?.length) {
                const files = make("ul");
                for (const file of job.files) {
                    const item = make("li");
                    const link = make("a", file.name);
                    link.href = file.url;
                    item.append(link, " ", button("Save to Drive", () => action("Saving to Drive…", async () => {
                        await request(file.save_url, {});
                        showStatus(`Saved ${file.filename || file.name} to Drive.`);
                    })));
                    files.append(item);
                }
                row.append(files);
            }
            return row;
        });
        if (!rowList.length) rowList.push(make("p", "No transfers queued yet."));
        if (data.pages > 1) {
            const pages = make("div", null, "data-desk-actions");
            const previous = button("Previous", () => { jobPage -= 1; loadJobs(true); });
            const next = button("Next", () => { jobPage += 1; loadJobs(true); });
            previous.disabled = data.page <= 1;
            next.disabled = data.page >= data.pages;
            pages.append(previous, make("span", `Page ${data.page} of ${data.pages}`), next);
            rowList.push(pages);
        }
        list.replaceChildren(...rowList);
    }

    get("dataJobKeep").addEventListener("click", () => deleteDialog.close());
    deleteDialog.addEventListener("close", () => { deletingJob = null; });
    get("dataJobDeleteForm").addEventListener("submit", (event) => {
        event.preventDefault();
        const job = deletingJob;
        if (!job || running) return;
        deleteDialog.close();
        action("Deleting job…", async () => {
            await request(job.delete_url, null, "DELETE");
            const row = [...get("dataJobs").querySelectorAll("[data-job-id]")].find((item) => item.dataset.jobId === job.id);
            row?.remove();
            showStatus(`Deleted ${job.name}.`);
            await loadJobs(true);
        });
    });

    for (const tab of desk.querySelectorAll("[data-desk-view]")) tab.addEventListener("click", () => showView(tab.dataset.deskView));
    for (const field of fields) field.addEventListener("input", () => {
        const key = field.dataset.query;
        const query = queries[selectedQuery];
        query[key] = field.type === "checkbox" ? field.checked : field.value;
        if (key === "date_mode") {
            setSuggestedDateRow(query);
            if (query.date_mode === "daily" && query.report_date_column === "query") {
                query.report_date_column = "include";
                desk.querySelector('[data-query="report_date_column"]').value = "include";
            }
            renderBinds();
        }
        if (key === "sql" || key === "source_kind") updateActions();
        if (["name", "format", "date_mode", "source_kind"].includes(key)) renderQueries();
        if (["format", "date_mode", "report_date_column", "source_kind", "excel_method"].includes(key)) queryOptions();
        get("dataFileTree").hidden = true;
    });
    queryName.addEventListener("focus", () => {
        nameEdit = { query: queries[selectedQuery], previous: queryName.value };
    });
    queryName.addEventListener("keydown", (event) => {
        if (event.isComposing || !["Enter", "Escape"].includes(event.key)) return;
        if (!nameEdit || nameEdit.query !== queries[selectedQuery]) return;
        event.preventDefault();
        const name = event.key === "Escape" ? nameEdit.previous : queryName.value.trim() || nameEdit.previous;
        if (queryName.value !== name) {
            queryName.value = name;
            queryName.dispatchEvent(new Event("input"));
        }
        focusSelectedQuery();
    });
    get("dataAddBind").addEventListener("click", () => {
        const row = newBind();
        queries[selectedQuery].bindRows.push(row);
        get("dataFileTree").hidden = true;
        renderBinds(row);
    });
    get("dataFindBinds").addEventListener("click", () => action("Reading bind variables…", async () => {
        const query = queries[selectedQuery];
        const sql = query.sql;
        const { names } = await request(desk.dataset.binds, { sql });
        if (query !== queries[selectedQuery] || sql !== query.sql) {
            showStatus("The query changed. Find binds again to refresh the list.");
            return;
        }
        const dates = usesReportDate(query);
        const found = new Set(names);
        if (dates) query.bindRows = query.bindRows.filter((row) => !row.suggested || found.has(bindKey(row.name)));
        const known = new Set(query.bindRows.filter((row) => dates || row.purpose === "fixed").map((row) => bindKey(row.name)));
        if (query.date_mode === "range") {
            known.add(bindKey(query.from_bind));
            known.add(bindKey(query.to_bind));
        }
        for (const name of names) {
            if (!known.has(name)) query.bindRows.push(newBind(`:${name}`));
        }
        if (dates && !query.bindRows.some((row) => row.purpose === "report_date")) {
            const defaultBind = query.bindRows.find((row) => bindKey(row.name) === "p_repdt");
            if (defaultBind) defaultBind.purpose = "report_date";
        }
        get("dataFileTree").hidden = true;
        renderBinds();
        showStatus(names.length ? `Found ${names.length} ${names.length === 1 ? "bind" : "binds"} in SQL.` : "SQL contains no bind variables.");
    }));
    profile.addEventListener("change", clearTarget);
    get("dataAddQuery").addEventListener("click", () => newQuery());
    get("dataRemoveQuery").addEventListener("click", () => removeQuery(selectedQuery));
    get("dataImportQueryFolder").addEventListener("click", () => queryFolderInput.click());
    queryFolderInput.addEventListener("change", () => {
        const files = [...queryFolderInput.files];
        queryFolderInput.value = "";
        if (files.length) action("Reading SQL folder…", () => importQueryFolder(files));
    });
    get("dataOpenQuery").addEventListener("click", () => window.QueryCanvasDrive.show({ mode: "open", kind: "sql", onOpen(file) {
        Object.assign(queries[selectedQuery], { name: file.name.replace(/\.sql$/i, ""), sql: file.content, drive: file });
        editQuery(selectedQuery);
        get("dataFileTree").hidden = true;
        showStatus(`Opened ${file.name} from Drive.`);
    } }));
    get("dataSaveQuery").addEventListener("click", () => {
        const query = queries[selectedQuery];
        if (!query.sql.trim()) { showStatus("Enter SQL before saving the query.", true); return; }
        window.QueryCanvasDrive.show({
            mode: "save", kind: "sql", filename: query.name, extension: ".sql", folderId: query.drive?.parent,
            update: query.drive?.permissions?.includes("edit") ? query.drive.id : null, version: query.drive?.updated_at,
            allowCopy: !query.drive || query.drive.permissions?.includes("download"),
            read: () => ({ content: query.sql, dialect: "oracle" }),
            onSave(file) { query.drive = file; editQuery(selectedQuery); showStatus(`Saved ${file.name} to Drive.`); },
        });
    });
    fileInput.addEventListener("change", () => changeSource());
    get("dataPickImport").addEventListener("click", () => window.QueryCanvasDrive.show({ mode: "pick", extensions: formatExtensions, onOpen(file) {
        fileInput.value = "";
        changeSource(file);
    } }));
    for (const [key, id] of Object.entries(importFields)) {
        get(id).addEventListener("input", key === "table" ? clearTarget : clearPreview);
    }
    get("dataPreview").addEventListener("click", () => action("Reading source file…", async () => {
        const revision = importRevision;
        const result = await request(desk.dataset.preview, importPayload());
        if (revision !== importRevision) { showStatus("Source settings changed. Preview the file again."); return; }
        sourcePreview = result;
        savedSheet = result.sheet || "";
        const select = get("dataImportSheet");
        select.replaceChildren(new Option("First worksheet", ""), ...(result.sheets || []).map((name) => new Option(name, name)));
        select.value = savedSheet;
        renderImport();
        showStatus("Source preview ready.");
    }));
    get("dataInspectTable").addEventListener("click", () => action("Reading Oracle column metadata…", async () => {
        const revision = targetRevision;
        const result = await request(desk.dataset.target, { profile: profile.value, table: get("dataTargetTable").value });
        if (revision !== targetRevision) { showStatus("Target settings changed. Load the columns again."); return; }
        oracleColumns = result.columns;
        renderImport();
        showStatus(`Loaded ${oracleColumns.length} Oracle columns.`);
    }));
    get("dataPlan").addEventListener("click", () => action("Planning output…", async () => {
        renderFileTree((await request(desk.dataset.plan, { config: exportConfig() })).files);
        showStatus("");
    }));
    async function enqueue(kind, payload) {
        await request(desk.dataset.jobs, payload);
        showStatus(`${kind === "import" ? "Import" : "Export"} queued. You can keep working while it runs.`);
        jobPage = 1;
        showView("jobs");
    }
    get("dataQueueExport").addEventListener("click", () => action("Queueing export…", () => enqueue("export", { kind: "export", profile: profile.value, config: exportConfig() })));
    get("dataQueueImport").addEventListener("click", () => {
        const missing = oracleColumns.filter((column) => column.required && !mapping[column.name]);
        if (missing.length) { showStatus(`Map the required columns ${missing.map(({ name }) => name).join(", ")}.`, true); return; }
        const sources = Object.values(importConfig(true).mapping);
        if (new Set(sources).size < sources.length) { showStatus("Map each source column only once.", true); return; }
        if (window.confirm(`Queue an import into ${get("dataTargetTable").value.trim()} on ${profile.value}?`)) {
            action("Queueing import…", () => enqueue("import", importPayload("import")));
        }
    });
    get("dataWorkflow").addEventListener("change", updateActions);
    get("dataWorkflowName").addEventListener("input", (event) => { workflowNames[view] = event.target.value; });
    get("dataLoadWorkflow").addEventListener("click", () => action("Loading workflow…", async () => {
        const workflow = workflows.find(({ id }) => id === get("dataWorkflow").value);
        if (!workflow) return;
        const kind = view;
        const detail = await request(workflow.url);
        if (kind !== view) { showStatus(""); return; }
        showStatus("Workflow loaded.");
        setWorkflow(detail);
    }));
    get("dataNewWorkflow").addEventListener("click", () => { setWorkflow(null); get("dataWorkflowName").focus(); });
    get("dataSaveWorkflow").addEventListener("click", () => action("Saving workflow…", async () => {
        const kind = view;
        const result = await request(desk.dataset.workflows, {
            id: selectedWorkflow[kind] || undefined, kind, profile: profile.value, name: workflowNames[kind].trim(),
            config: kind === "export" ? exportConfig() : importConfig(),
        });
        selectedWorkflow[kind] = (result.workflow || result).id;
        await loadWorkflows();
        showStatus("Saved workflow.");
    }));
    get("dataRemoveWorkflow").addEventListener("click", () => {
        const id = get("dataWorkflow").value;
        const workflow = workflows.find((item) => item.id === id);
        if (!workflow || !window.confirm(`Remove saved workflow ${workflow.name}?`)) return;
        action("Removing workflow…", async () => {
            await request(workflow.url || `${desk.dataset.workflows}${encodeURIComponent(id)}/`, null, "DELETE");
            if (selectedWorkflow[workflow.kind] === id) selectedWorkflow[workflow.kind] = null;
            await loadWorkflows();
            showStatus("Removed saved workflow.");
        });
    });
    get("dataRefreshJobs").addEventListener("click", () => loadJobs(true));
    for (const id of ["dataExportName", "dataMakeZip"]) get(id).addEventListener("input", () => { get("dataFileTree").hidden = true; });
    newQuery({ starter: true });
    updateActions();
    loadWorkflows().catch((error) => showStatus(error.message, true));
    loadJobs();
    window.setInterval(loadJobs, 2500);
})();
