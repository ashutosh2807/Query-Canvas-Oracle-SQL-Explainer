(() => {
    "use strict";

    const workspace = document.getElementById("procedureWorkbench");
    if (!workspace) return;

    const byId = (id) => document.getElementById(id);
    const form = byId("procedureAnalyzeForm");
    const csrf = form.querySelector('[name="csrfmiddlewaretoken"]').value;
    const editor = byId("procedureSource");
    const filename = byId("procedureFileName");
    const fileList = byId("procedureFiles");
    const routineList = byId("procedureRoutines");
    const filter = byId("procedureFilter");
    const routineSearch = byId("procedureRoutineSearch");
    const tableSearch = byId("procedureTableSearch");
    const tableList = byId("procedureTables");
    const moreTables = byId("procedureMoreTables");
    const toggleSource = byId("procedureToggleSource");
    const tabs = byId("procedureEditorTabs");
    const results = byId("procedureResults");
    const summary = byId("procedureSummary");
    const status = byId("procedureStatus");
    const openDriveButton = byId("procedureOpenDrive");
    const saveDriveButton = byId("procedureSaveDrive");
    const analyzeButton = byId("procedureAnalyzeButton");
    const catalogButton = byId("procedureAnalyzeCatalog");
    const refreshCatalogButton = byId("procedureRefreshCatalog");
    const catalogState = byId("procedureCatalogState");
    const oracleProfile = byId("procedureOracleProfile");
    const chooseSchemas = byId("procedureChooseSchemas");
    const chooseContainers = byId("procedureChooseContainers");
    const selectedContainers = () => window.QueryCanvasProcedureContainers?.selected || [];
    const catalogMode = byId("procedureCatalogMode");
    const schemaPicker = window.QueryCanvasProcedureSchemas;
    const databaseMap = window.QueryCanvasProcedureMap;
    const selectedSchemas = () => window.QueryCanvasProcedureSchemas?.selected || [];
    let preferredMode = new URL(location.href).searchParams.get("mode") === "map" ? "map" : null;
    function defaultMode() {
        if (!catalogMode) return;
        const combined = selectedContainers().length > 0;
        catalogMode.value = combined || schemaPicker?.allSelected ? "map"
            : preferredMode || (schemaPicker?.count > 2 ? "map" : "detail");
        for (const field of [chooseSchemas, catalogMode, byId("procedureCatalogHint"),
            ...workspace.querySelectorAll("label[for='procedureChooseSchemas'],label[for='procedureCatalogMode']")]) {
            field.hidden = combined;
        }
        byId("procedureContainerHint").hidden = !combined;
    }
    defaultMode();
    const analysisScope = () => analysis.schemas?.join(", ") || analysis.home_schema;
    const objectTypeFilter = byId("procedureObjectType");
    const localFiles = byId("procedureLocalFiles");
    const drive = window.QueryCanvasDrive;
    const driveExtensions = [".sql", ".pls", ".plsql", ".pks", ".pkb", ".prc", ".fnc"];
    const maxFiles = 100;
    const maxBytes = 1024 * 1024;
    const maxTotalBytes = 4 * maxBytes;
    const pageStorageKey = `querycanvas.procedure-workspace.v1.${workspace.dataset.workspaceKey}`;
    const directDriveId = workspace.dataset.driveFile;
    const documents = new Map();
    const catalogFiles = new Map();
    const textBytes = new TextEncoder();
    let activeDocumentId = null;
    let nextDocument = 0;
    let revision = 0;
    let analyzedRevision = -1;
    let analysis = null;
    let selectedRoutineId = null;
    let view = "tables";
    let analyzing = false;
    let loading = false;
    let selectedTable = "";
    let availableTables = [];
    let tablesByName = new Map();
    let tableLimit = 80;
    const tableHistory = [];
    let showDetails = true;
    let activeGraph = null;
    let explainer, explanationWorker, explanationFocus;

    function element(tag, className, text) {
        const item = document.createElement(tag);
        if (className) item.className = className;
        if (text !== undefined) item.textContent = text;
        return item;
    }

    function button(label, action, className = "procedure-link") {
        const item = element("button", className, label);
        item.type = "button";
        item.addEventListener("click", action);
        return item;
    }

    function announce(message, error = false) {
        status.textContent = message;
        status.dataset.error = String(error);
    }

    const getFile = (id) => documents.get(id) || catalogFiles.get(id);
    const getDocument = () => getFile(activeDocumentId);
    const canEdit = (file) => file && !file.catalog && (!file.drive || file.drive.permissions?.includes("edit"));
    const canCopy = (file) => !file.drive || file.drive.permissions?.includes("download");
    const isDirty = (file) => !file.catalog && (file.source !== file.savedSource || file.name !== file.savedName);
    const isCurrent = () => analysis && (analysis.catalog || revision === analyzedRevision);
    const rows = (value) => Array.isArray(value) ? value : [];
    const countLabel = (count, label) => `${count} ${label}${count === 1 ? "" : "s"}`;
    const normalizeSql = (text) => text.replace(/\r\n?/g, "\n").replace(/^\uFEFF/, "");

    function setControls() {
        const active = getDocument();
        const hasCode = [...documents.values()].some(({ source }) => source.trim());
        saveDriveButton.disabled = loading || !drive || !active || !active.source.trim()
            || (!canEdit(active) && !canCopy(active)) || (active.catalog && documents.size >= maxFiles);
        saveDriveButton.textContent = active?.catalog ? "Save copy to Drive" : "Save to Drive";
        analyzeButton.disabled = loading || analyzing || !hasCode;
        if (oracleProfile) {
            oracleProfile.disabled = chooseContainers.disabled = chooseSchemas.disabled = loading || analyzing;
            catalogMode.disabled = loading || analyzing;
            catalogButton.disabled = refreshCatalogButton.disabled = loading || analyzing ||
                (!schemaPicker?.count && !selectedContainers().length) || !!databaseMap?.busy;
        }
        openDriveButton.disabled = loading || !drive;
        byId("procedureNewFile").disabled = loading || documents.size >= maxFiles;
        byId("procedureOpenLocal").disabled = loading || documents.size >= maxFiles;
        byId("procedureCloseFile").disabled = loading || !active;
        editor.readOnly = loading || !canEdit(active);
        filename.readOnly = loading || !active || Boolean(active.drive || active.catalog);
    }

    function persistDriveFiles() {
        if (!pageStorageKey) return;
        const fileIds = [...documents.values()].map((file) => file.drive?.id).filter(Boolean);
        try { localStorage.setItem(pageStorageKey, JSON.stringify(fileIds)); }
        catch (_) { /* Drive files remain available even if browser storage is blocked. */ }
    }

    function forgetDirectLink() {
        if (!new URLSearchParams(location.search).has("file")) return;
        const url = new URL(location.href);
        url.searchParams.delete("file");
        history.replaceState(null, "", url);
    }

    function createDocument({ name, source = "", driveFile = null } = {}) {
        if (documents.size >= maxFiles) throw new Error(`Open up to ${maxFiles} files in one workspace.`);
        const id = `file-${++nextDocument}`;
        const actualName = name || (nextDocument === 1 ? "Untitled.sql" : `Untitled-${nextDocument}.sql`);
        const sql = normalizeSql(source);
        documents.set(id, {
            id, name: actualName, source: sql, savedSource: driveFile ? sql : "",
            savedName: actualName, drive: driveFile, top: 0, left: 0, start: 0, end: 0
        });
        return id;
    }

    function announceWorkspaceChange() {
        revision += 1;
        if (!isCurrent()) clearExplanation();
        renderExplorer();
        renderResults();
        setControls();
    }

    function rememberEditor() {
        const previous = getDocument();
        if (!previous || form.hidden) return;
        previous.top = editor.scrollTop;
        previous.left = editor.scrollLeft;
        previous.start = editor.selectionStart;
        previous.end = editor.selectionEnd;
    }

    function showSource(open, focus = false) {
        const opening = open && form.hidden;
        if (!open) rememberEditor();
        form.hidden = !open;
        workspace.dataset.sourceOpen = String(open);
        toggleSource.setAttribute("aria-expanded", String(open));
        if (opening) {
            const active = getDocument();
            if (active) editor.scrollTo({ top: active.top, left: active.left, behavior: "instant" });
        }
        if (open && focus) {
            form.scrollIntoView({ block: "nearest" });
            editor.focus({ preventScroll: true });
        } else if (!open) toggleSource.focus({ preventScroll: true });
    }

    function activateDocument(id, focus = false) {
        const selected = getFile(id);
        if (!selected) return;
        if (activeDocumentId !== id) {
            rememberEditor();
            activeDocumentId = id;
            editor.value = selected.source;
            editor.setSelectionRange(selected.start, selected.end);
            editor.scrollTo({ top: selected.top, left: selected.left, behavior: "instant" });
            editor.dispatchEvent(new Event("input"));
        }
        filename.value = selected.name;
        byId("procedureSourceLocation").textContent = selected.catalog ? "Oracle catalog · Read only" : selected.drive
            ? (canEdit(selected) ? "Drive file" : "Drive file · Read only")
            : "Local editor";
        if (focus) showSource(true, true);
        renderExplorer();
        setControls();
        updateCursor();
    }

    function closeFile() {
        const file = getDocument();
        if (!file) return;
        if (file.catalog) {
            activateDocument(documents.keys().next().value);
            return;
        }
        if (isDirty(file) && !window.confirm(`Close ${file.name} and discard its unsaved changes?`)) return;
        documents.delete(file.id);
        if (file.drive?.id === directDriveId) forgetDirectLink();
        if (!documents.size) createDocument();
        activeDocumentId = null;
        activateDocument(documents.keys().next().value);
        persistDriveFiles();
        announceWorkspaceChange();
        editor.focus({ preventScroll: true });
    }

    function updateCursor() {
        const before = editor.value.slice(0, editor.selectionEnd);
        const sameLine = before.lastIndexOf("\n");
        const line = before.split("\n").length;
        byId("procedureCursor").textContent = `Ln ${line}, Col ${before.length - sameLine}`;
    }

    function navigateSource(fileId, line) {
        if (!getFile(fileId)) return;
        showSource(true);
        activateDocument(fileId);
        let offset = 0;
        let remaining = Math.max(0, Number(line) - 1);
        while (remaining > 0) {
            const newline = editor.value.indexOf("\n", offset);
            if (newline < 0) break;
            offset = newline + 1;
            remaining -= 1;
        }
        const next = editor.value.indexOf("\n", offset);
        form.scrollIntoView({ block: "nearest" });
        editor.focus({ preventScroll: true });
        editor.setSelectionRange(offset, next < 0 ? editor.value.length : next);
        const lineHeight = Number.parseFloat(getComputedStyle(editor).lineHeight) || 20;
        editor.scrollTo({ top: Math.max(0, ((Number(line) || 1) - 4) * lineHeight), left: 0, behavior: "instant" });
        updateCursor();
    }

    function showDriveFile(file) {
        if (!file || typeof file.content !== "string") throw new Error("The Drive file does not contain text.");
        const existing = [...documents.values()].find((item) => item.drive?.id === file.id);
        if (existing) return existing.id;
        if (textBytes.encode(file.content).length > maxBytes) throw new Error(`${file.name} exceeds the 1 MiB per file limit.`);
        const empty = documents.size === 1 && !getDocument()?.drive && !getDocument()?.source && !isDirty(getDocument());
        if (empty) documents.clear();
        return createDocument({ name: file.name, source: file.content, driveFile: file });
    }

    function openFromDrive() {
        drive.show({
            mode: "open", kind: "sql",
            onOpen(file) {
                const existing = [...documents.values()].some((item) => item.drive?.id === file.id);
                setExplorerView("sources");
                activateDocument(showDriveFile(file), true);
                persistDriveFiles();
                if (!existing) announceWorkspaceChange();
                announce(`Opened ${file.name} from Drive.`);
            }
        });
    }

    function saveToDrive() {
        const file = getDocument();
        if (!file || saveDriveButton.disabled) return;
        const existing = file.drive;
        const source = file.source;
        if (textBytes.encode(source).length > maxBytes) {
            announce("Save a file of up to 1 MiB.", true);
            return;
        }
        drive.show({
            mode: "save", kind: "sql", filename: file.name, extension: ".sql", extensions: driveExtensions,
            folderId: existing?.parent, update: canEdit(file) ? existing?.id : null,
            version: existing?.updated_at, allowCopy: canCopy(file),
            read: () => ({ content: source, dialect: "oracle" }),
            onSave(saved) {
                if (file.catalog) {
                    activateDocument(createDocument({ name: saved.name, source, driveFile: saved }));
                    persistDriveFiles();
                    announce(`Saved ${saved.name} to Drive.`);
                    return;
                }
                const previousName = file.name;
                Object.assign(file, { name: saved.name, savedName: saved.name, savedSource: source, drive: saved });
                if (existing?.id === directDriveId && existing.id !== saved.id) forgetDirectLink();
                persistDriveFiles();
                activateDocument(file.id);
                if (previousName !== file.name) announceWorkspaceChange();
                announce(`Saved ${saved.name} to Drive.`);
            }
        });
    }

    async function openLocalFiles() {
        const files = [...localFiles.files];
        localFiles.value = "";
        if (!files.length || loading) return;
        let opened = 0;
        const problems = [];
        const decoder = new TextDecoder("utf-8", { fatal: true });
        loading = true;
        setControls();
        try {
            for (const file of files) {
                try {
                    if (file.size > maxBytes) throw new Error("file exceeds 1 MiB");
                    const source = decoder.decode(await file.arrayBuffer());
                    if (source.includes("\0")) throw new Error("file must contain UTF-8 text");
                    const active = getDocument();
                    if (!opened && documents.size === 1 && !active.drive && !active.source && !isDirty(active)) documents.clear();
                    activateDocument(createDocument({ name: file.name, source }));
                    opened += 1;
                } catch (error) {
                    problems.push(`${file.name}: ${error.message}`);
                }
            }
            if (opened) {
                setExplorerView("sources");
                showSource(true, true);
                announceWorkspaceChange();
            }
            const detail = problems.length > 0 ? ` ${problems.slice(0, 3).join("; ")}${problems.length > 3 ? `; ${problems.length - 3} more` : ""}` : "";
            announce(`Opened ${opened} of ${files.length} files.${detail}`, problems.length > 0);
        } finally {
            loading = false;
            setControls();
        }
    }

    async function restoreDriveFiles() {
        if (!drive) return;
        let remembered = [];
        if (pageStorageKey) {
            try { remembered = rows(JSON.parse(localStorage.getItem(pageStorageKey))); }
            catch (_) { /* Ignore invalid or inaccessible browser storage. */ }
        }
        const ids = [...new Set([directDriveId, ...remembered])]
            .filter((id) => typeof id === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id))
            .slice(0, maxFiles);
        if (!ids.length) return;
        loading = true;
        setControls();
        let unavailable = 0;
        let first = null;
        announce("Opening workspace files from Drive…");
        try {
            for (let index = 0; index < ids.length; index += 6) {
                const fetched = await Promise.allSettled(ids.slice(index, index + 6).map((id) => drive.openFile(id, "sql")));
                for (const result of fetched) {
                    if (result.status === "rejected") { unavailable += 1; continue; }
                    try {
                        const id = showDriveFile(result.value);
                        first ||= id;
                        if (first === id) activateDocument(id);
                    } catch (_) { unavailable += 1; }
                }
            }
            if (first) {
                if (directDriveId) {
                    setExplorerView("sources");
                    showSource(true, true);
                }
                announceWorkspaceChange();
            }
            if (!unavailable) persistDriveFiles();
            announce(unavailable
                ? `Opened ${ids.length - unavailable} files. ${unavailable} could not be opened from Drive.`
                : `Opened ${ids.length} files from Drive.`, Boolean(unavailable));
        } finally {
            loading = false;
            setControls();
        }
    }

    function selectRoutine(routine, jump = false) {
        selectedRoutineId = routine.id;
        if (view === "explain" && !jump) {
            explanationFocus = routine.id;
            renderResults();
        } else setView("routines");
        if (jump) navigateSource(routine.file_id, routine.start_line);
    }

    function setExplorerView(next) {
        for (const tab of workspace.querySelectorAll("[data-explorer-view]")) {
            tab.setAttribute("aria-pressed", String(tab.dataset.explorerView === next));
        }
        for (const pane of workspace.querySelectorAll("[data-explorer-pane]")) pane.hidden = pane.dataset.explorerPane !== next;
    }

    function focusTable(name, recordHistory = true) {
        if (!isCurrent() || !availableTables.some((table) => table.id === name)) return;
        if (recordHistory && selectedTable && selectedTable !== name) {
            if (tableHistory.length >= 40) tableHistory.shift();
            tableHistory.push(selectedTable);
        }
        if (selectedTable === name && view === "tables") return;
        selectedTable = name;
        if (view === "explain") {
            explanationFocus = name;
            renderResults();
        } else setView("tables");
    }

    function matchingTables() {
        if (!isCurrent()) return [];
        const words = tableSearch.value.trim().toLocaleLowerCase().split(/\s+/);
        return availableTables.filter(({ label, objectType }) => (!objectTypeFilter.value || objectTypeFilter.value === (objectType || "TABLE"))
            && words.every((word) => label.toLocaleLowerCase().includes(word)));
    }

    function renderTables() {
        const matching = matchingTables();
        const activeName = document.activeElement?.dataset.tableName;
        const entries = document.createDocumentFragment();
        let focused;
        for (const { id, label, objectType } of matching.slice(0, tableLimit)) {
            const item = element("li");
            const entry = button("", () => focusTable(id), "procedure-table-entry");
            entry.dataset.tableName = id;
            entry.title = label;
            const localName = !(analysis.schemas?.length > 1) && label.startsWith(analysis.home_schema + ".")
                ? label.slice(analysis.home_schema.length + 1) : label;
            const record = tablesByName.get(id);
            const writes = rows(record?.write_steps).filter((step) => step.populates).length;
            const inputs = rows(record?.object_dependencies).length;
            const type = { "MATERIALIZED VIEW": "Materialized view", SYNONYM: "Synonym", VIEW: "View", RELATION: "SQL reference" }[objectType] || "Table";
            const activity = writes ? countLabel(writes, "write") : inputs ? countLabel(inputs, "input") : "No writer found";
            entry.dataset.written = String(writes > 0);
            entry.setAttribute("aria-label", `${label}, ${activity.toLowerCase()}`);
            entry.append(element("span", "procedure-table-name", localName),
                element("small", "", `${type} · ${activity}`));
            if (id === selectedTable) entry.setAttribute("aria-current", "true");
            if (id === activeName) focused = entry;
            item.append(entry);
            entries.append(item);
        }
        if (!matching.length) entries.append(element("li", "procedure-empty", isCurrent()
            ? "No matching objects." : "Load the Oracle catalog or analyze open files."));
        tableList.replaceChildren(entries);
        focused?.focus({ preventScroll: true });
        moreTables.hidden = matching.length <= tableLimit;
        byId("procedureTableCount").textContent = isCurrent()
            ? `${matching.length}${matching.length === availableTables.length ? "" : ` of ${availableTables.length}`} ${matching.length === 1 ? "object" : "objects"}`
            : "";
    }

    function renderExplorer() {
        renderTables();
        const search = filter.value.trim().toLocaleLowerCase();
        const matches = (text) => text?.toLocaleLowerCase().includes(search);
        const files = document.createDocumentFragment();
        const editorTabs = document.createDocumentFragment();
        for (const file of documents.values()) {
            const active = file.id === activeDocumentId;
            const label = file.name + (isDirty(file) ? " •" : "");
            const activate = () => activateDocument(file.id, true);
            const tab = button(label, activate, "");
            if (active) tab.setAttribute("aria-current", "true");
            tab.title = file.name;
            editorTabs.append(tab);
            if (!matches(file.name)) continue;
            const item = element("li");
            const entry = button(label, activate, "");
            if (active) entry.setAttribute("aria-current", "true");
            item.append(entry);
            files.append(item);
        }
        if (!files.childElementCount) files.append(element("li", "procedure-empty", "No matching files."));
        fileList.replaceChildren(files);
        const catalogEntries = document.createDocumentFragment();
        for (const file of catalogFiles.values()) {
            const activate = () => activateDocument(file.id, true);
            if (matches(file.name)) {
                const item = element("li");
                item.append(button(file.name, activate, ""));
                catalogEntries.append(item);
            }
            if (file.id === activeDocumentId) {
                const tab = button(file.name, activate, "");
                tab.setAttribute("aria-current", "true");
                editorTabs.append(tab);
            }
        }
        byId("procedureCatalogSection").hidden = catalogFiles.size === 0;
        byId("procedureCatalogFiles").replaceChildren(catalogEntries);
        tabs.replaceChildren(editorTabs);
        byId("procedureFileCount").textContent = String(documents.size);

        const routines = document.createDocumentFragment();
        if (isCurrent()) {
            const routineQuery = routineSearch.value.trim().toLocaleLowerCase();
            for (const routine of rows(analysis.routines)) {
                if (!routine.qualified_name.toLocaleLowerCase().includes(routineQuery)
                    && !routine.file_name.toLocaleLowerCase().includes(routineQuery)) continue;
                const item = element("li");
                const entry = button(routine.qualified_name, () => selectRoutine(routine), "");
                entry.dataset.routineId = routine.id;
                if (routine.id === selectedRoutineId) entry.setAttribute("aria-current", "true");
                entry.append(element("small", "", `${routine.file_name}:${routine.start_line}`));
                item.append(entry);
                routines.append(item);
            }
        }
        if (!routines.childElementCount) routines.append(element("li", "procedure-empty", isCurrent() ? "No matching routines." : "Analyze workspace to list routines."));
        routineList.replaceChildren(routines);
    }

    function setView(next, explainId) {
        if (next === "explain" && explainId) explanationFocus = explainId;
        else if (next === "explain" && view !== next && view !== "diagnostics") {
            explanationFocus = view === "tables" ? selectedTable : selectedRoutineId;
        }
        view = next;
        if (view === "tables") setExplorerView("tables");
        else if (view === "routines" || view === "calls") setExplorerView("routines");
        for (const tab of workspace.querySelectorAll("[data-procedure-view]")) {
            tab.setAttribute("aria-pressed", String(tab.dataset.procedureView === view));
        }
        renderResults();
        renderExplorer();
    }

    function sourceLink(fileId, fileName, line) {
        return button(`${fileName}:${line}`, () => navigateSource(fileId, line));
    }

    function openStatement(sql) {
        const request = element("form");
        request.method = "post";
        request.action = workspace.dataset.queryUrl;
        request.target = "_blank";
        request.rel = "noopener";
        request.hidden = true;
        for (const [name, value] of Object.entries({ csrfmiddlewaretoken: csrf, dialect: "oracle", sql })) {
            const field = element("input");
            field.type = "hidden";
            field.name = name;
            field.value = value;
            request.append(field);
        }
        document.body.append(request);
        request.submit();
        request.remove();
    }

    function clearExplanation() {
        explainer?.destroy();
        explanationWorker?.terminate();
        explainer = explanationWorker = explanationFocus = null;
    }

    function renderExplanation(byRoutine, warningCount) {
        if (!explainer) {
            const {tables, routines, schemas, home_schema} = analysis;
            const isTable = ref => tablesByName.has(ref.detailId);
            const snapshot = analysis.catalog?.loaded_at;
            const scope = [snapshot ? "Snapshot " + new Date(snapshot).toLocaleString() : "Analyzed workspace",
                "Based on object definitions and SQL reconstructed from source. Execution history is excluded.",
                snapshot && (analysis.catalog.lineage_version || 0) < 4 ? "Refresh this catalog to include generated PL/SQL blocks and SQL passed through helpers." : "",
                warningCount ? "Some sources are incomplete. Review Diagnostics." : ""].filter(Boolean).join(" · ");
            explanationWorker = new Worker(workspace.dataset.worker);
            explainer = window.QueryCanvasLineage.create(explanationWorker, {
                scope, source:navigateSource, sql:openStatement,
                select(ref) {
                    if (view !== "explain") return;
                    if (isTable(ref)) selectedTable = ref.detailId;
                    if (byRoutine.has(ref.detailId)) selectedRoutineId = ref.detailId;
                    // Changing questions should not rebuild the entire file tree.
                    const list = isTable(ref) ? tableList : routineList;
                    const key = isTable(ref) ? "data-table-name" : "data-routine-id";
                    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
                    if (ref.detailId) list.querySelector("[" + key + '="' + CSS.escape(ref.detailId) + '"]')?.setAttribute("aria-current", "true");
                },
                graphLink:ref => byRoutine.has(ref.detailId) || availableTables.some(t => t.id === ref.detailId),
                graph:ref => setView(isTable(ref) ? "tables" : "routines")
            });
            explanationWorker.postMessage({type:"explain-init", analysis:{tables, routines, schemas, home_schema}});
        }
        results.append(explainer.panel);
        if (explanationFocus) explainer.open({detailId:explanationFocus});
        explanationFocus = null;
    }


    function inspectorContent(inspector, item, isEdge, byNode, byRoutine, connections) {
        inspector.replaceChildren();
        if (!item) {
            inspector.append(element("p", "procedure-empty", "Select a node or arrow to see the source behind it."));
            return;
        }
        const source = isEdge ? byNode.get(item.source) : null;
        const target = isEdge ? byNode.get(item.target) : null;
        const evidence = item.stepIndex != null || item.callIndex != null ? item
            : [source, target].find((node) => node?.stepIndex != null) || item;
        const routine = byRoutine.get(evidence.routineId);
        const step = routine?.steps[evidence.stepIndex];
        const call = routine?.calls[evidence.callIndex];
        const header = element("div", "procedure-inspector-heading");
        header.append(element("div", "procedure-inspector-type", isEdge ? item.label : item.caption || item.type),
            element("h3", "", isEdge ? [source?.label, target?.label].filter(Boolean).join(" → ") : item.label));
        inspector.append(header);
        const catalogObject = tablesByName.get(item.tableName || (item.dependency && target?.tableName));
        const isOtherObject = ["VIEW", "MATERIALIZED VIEW", "SYNONYM"].includes(catalogObject?.object_type);
        if (!isEdge && item.boundary && isOtherObject) {
            inspector.append(element("p", "procedure-inspector-context", catalogObject.object_type));
        }
        if (item.dependency?.source) inspector.append(element("p", "procedure-inspector-context",
            item.dependency.source === "definition" ? "Evidence from the object definition" : "Evidence from the Oracle catalog"));
        const actions = element("div", "procedure-links");
        const line = evidence.line || step?.line || call?.line || routine?.start_line;
        const fileId = evidence.fileId || routine?.file_id;
        const fileName = getFile(fileId)?.name || routine?.file_name;
        if (fileId && fileName && line) actions.append(sourceLink(fileId, fileName, line));
        if (fileId && fileName && routine && evidence.callIndices) {
            const otherLines = new Set(evidence.callIndices.map((index) => routine.calls[index]?.line));
            otherLines.delete(line);
            otherLines.delete(undefined);
            for (const callLine of otherLines) actions.append(sourceLink(fileId, fileName, callLine));
        }
        if (step?.sql && step.text.length <= 100000 && step.dynamic_sql?.resolution !== "partial") {
            actions.append(button("View SQL graph", () => openStatement(step.text)));
        }
        if (catalogObject || routine) {
            actions.append(button("Explain lineage", () => setView("explain", catalogObject?.name || routine.id)));
        }
        if (item.tableName && (view !== "tables" || selectedTable !== item.tableName)
            && availableTables.some(({ id }) => id === item.tableName)) {
            actions.append(button(isOtherObject ? "Trace this object" : "Trace this table", () => focusTable(item.tableName)));
        }
        if (routine && (view !== "routines" || selectedRoutineId !== routine.id)) {
            actions.append(button("Explain routine", () => selectRoutine(routine)));
        }
        if (actions.childElementCount) inspector.append(actions);
        if (item.boundary === "No writer found") {
            inspector.append(element("p", "procedure-empty", isOtherObject
                ? "The analyzed sources and catalog do not show inputs for this object."
                : "No population statement was found for this table in the analyzed sources."));
        } else if (item.boundary) {
            const reason = item.boundary === "Database link" ? "Upstream tracing stops at this database link."
                : item.boundary === "Oracle row source" ? "Oracle provides this row source."
                : analysis.schemas?.length > 1 ? "This source is outside the selected schemas."
                : `Upstream tracing stops here at the ${analysis.home_schema} boundary.`;
            inspector.append(element("p", "procedure-empty", reason));
        }
        if (catalogObject?.definition) {
            const definition = element("details", "procedure-object-definition");
            definition.append(element("summary", "", "Oracle object definition"), element("pre", "procedure-code", catalogObject.definition));
            inspector.append(definition);
        }
        if (step) {
            if (routine) inspector.append(element("p", "procedure-inspector-context", routine.qualified_name));
            if (item.existingRows) inspector.append(element("p", "procedure-inspector-context", "This write also reads existing target rows."));
            if (item.viaSynonyms?.length) inspector.append(element("p", "procedure-inspector-context",
                "Written through " + item.viaSynonyms.join(", ")));
            if (step.dynamic) inspector.append(window.QueryCanvasLineage.dynamicEvidence(step,
                fileId ? line => navigateSource(fileId, line) : null));
            if (step.text) inspector.append(element("pre", "procedure-code", step.text));
            if (step.warning) inspector.append(element("p", "procedure-warning", step.warning));
            for (const note of rows(step.notes)) inspector.append(element("p", "procedure-inspector-context", note));
        } else if (call?.resolution === "oracle") {
            inspector.append(element("p", "procedure-inspector-context", "This routine is part of an Oracle-supplied package."));
        } else if (call?.resolution && call.resolution !== "resolved") {
            inspector.append(element("p", "procedure-warning", "Call resolution · " + call.resolution));
        } else if (routine && !isEdge && !item.tableName) {
            if (routine.signature) inspector.append(element("pre", "procedure-code", routine.signature));
            for (const location of rows(routine.locations).slice(1)) {
                inspector.append(sourceLink(location.file_id, location.file_name, location.line));
            }
            if (routine.declaration_only) inspector.append(element("p", "procedure-warning", "This source location is a declaration."));
        }
        if (view === "tables" && !isEdge) {
            const adjacent = connections.get(item.id);
            const upstreamTitle = item.tableName ? (isOtherObject ? "Object inputs" : "Statements that write this table") : "SQL inputs";
            for (const [title, ids] of [[upstreamTitle, adjacent?.inputs],
                [item.tableName ? "Used by" : "Writes to", adjacent?.outputs]]) {
                if (!ids?.size) continue;
                const group = element("section", "procedure-relations");
                group.append(element("h4", "", title));
                const list = element("ul");
                for (const id of ids) {
                    const connected = byNode.get(id);
                    const row = element("li");
                    const inspect = button("", () => activeGraph?.select(id), "procedure-relation");
                    inspect.append(element("span", "", connected.label));
                    if (connected.caption) inspect.append(element("small", "", connected.caption));
                    row.append(inspect);
                    list.append(row);
                }
                group.append(list);
                inspector.append(group);
            }
        }
    }

    function graphToolbar(kind, options, focus, change) {
        const toolbar = element("div", "procedure-graph-toolbar");
        const selector = element("select");
        selector.id = "procedureGraphFocus";
        selector.setAttribute("aria-label", kind === "tables" ? "Focus table" : "Focus routine");
        for (const { id, label } of options) selector.append(new Option(label, id));
        selector.value = focus;
        selector.addEventListener("change", () => change(selector.value));
        if (kind === "tables" && tableHistory.length) {
            const back = button("←", () => focusTable(tableHistory.pop(), false), "tool-button");
            back.title = "Back to previous table";
            back.setAttribute("aria-label", back.title);
            toolbar.append(back);
        }
        toolbar.append(selector);
        return toolbar;
    }

    function renderRelationshipGraph(byRoutine) {
        const builder = window.QueryCanvasProcedureGraphModel;
        const renderer = window.QueryCanvasProcedureGraph;
        if (!builder || !renderer || !window.cytoscape) {
            results.append(element("p", "procedure-warning", "The graph could not load. Refresh this page and analyze again."));
            return;
        }
        const options = view === "tables"
            ? availableTables
            : rows(analysis.routines).map((routine) => ({
                id: routine.id, label: routine.qualified_name + (routine.declaration_only ? " (declaration)" : "")
            }));
        let focus = view === "tables" ? selectedTable : selectedRoutineId;
        if (!options.some((option) => option.id === focus)) focus = options[0]?.id;
        if (!focus) {
            results.append(element("p", "procedure-empty", view === "tables"
                ? `No objects were found in ${analysisScope()}.`
                : "There are no relationships to show here. Review the analysis diagnostics."));
            return;
        }
        if (view === "tables") selectedTable = focus;
        else selectedRoutineId = focus;
        const model = builder.buildGraph(analysis, view, focus);
        const graphView = view;
        const toolbar = graphToolbar(graphView, options, focus, (id) => {
            if (graphView === "tables") focusTable(id);
            else {
                selectedRoutineId = id;
                renderExplorer();
                renderResults();
            }
        });
        const section = element("section", "procedure-graph");
        const canvas = element("div", "procedure-graph-canvas");
        canvas.id = "procedureGraphCanvas";
        canvas.dataset.nodes = String(model.nodes.length);
        canvas.dataset.edges = String(model.edges.length);
        canvas.setAttribute("aria-label", model.title);
        const inspector = element("aside", "procedure-graph-inspector");
        inspector.id = "procedureGraphInspector";
        inspector.setAttribute("aria-label", "Graph selection details");
        const card = element("div", "procedure-graph-layout");
        const heading = element("h3", "procedure-graph-title", model.title);
        const overview = element("div", "procedure-graph-overview");
        overview.append(heading);
        if (graphView === "tables") {
            const record = tablesByName.get(focus);
            const writeCount = rows(record?.write_steps).filter((write) => write.populates).length;
            const catalogInputs = rows(record?.object_dependencies).length;
            const boundaryCount = model.nodes.filter(({ boundary }) => boundary && boundary !== "No writer found").length;
            const counts = catalogInputs ? countLabel(catalogInputs, "catalog input") : `${countLabel(writeCount, "write")} to this table`;
            overview.append(element("p", "procedure-trace-counts", [counts, countLabel(model.deepest, "upstream level"),
                countLabel(boundaryCount, "external source")].join(" · ")));
            const legend = element("div", "procedure-graph-legend");
            legend.setAttribute("aria-label", "Arrow legend");
            const keys = [["read", "SQL input"], ["write", "Writes to table"],
                ["dashed", analysis.schemas?.length > 1 ? "Outside selected schemas" : `Boundary outside ${analysis.home_schema}`]];
            if (model.edges.some(({ type }) => type === "object")) keys.push(["object", "Oracle object dependency"]);
            if (model.hasCycles) keys.push(["cycle", "Cycle input"]);
            for (const [kind, label] of keys) {
                const key = element("span", "", label);
                key.dataset.kind = kind;
                legend.append(key);
            }
            section.append(overview);
            if (model.limited) section.append(element("p", "procedure-scope",
                "This trace reached the graph size limit. Focus an upstream object to explore its inputs."));
            toolbar.append(legend);
        } else {
            section.append(overview);
        }
        const picker = element("select");
        picker.id = "procedureGraphNode";
        picker.setAttribute("aria-label", "Inspect graph node");
        picker.append(new Option("Inspect graph node", ""));
        for (const node of model.nodes) {
            picker.append(new Option(node.caption ? `${node.caption} · ${node.label}` : node.label, node.id));
        }
        picker.addEventListener("change", () => {
            if (!showDetails) toggleDetails();
            activeGraph?.select(picker.value);
        });
        const zoomOut = button("−", () => activeGraph?.zoom(1 / 1.2), "tool-button");
        const zoomIn = button("+", () => activeGraph?.zoom(1.2), "tool-button");
        const fit = button("Fit", () => activeGraph?.fit(), "tool-button");
        zoomOut.setAttribute("aria-label", "Zoom out");
        zoomIn.setAttribute("aria-label", "Zoom in");
        fit.setAttribute("aria-label", "Fit graph");
        const detailToggle = button("", toggleDetails, "tool-button");
        detailToggle.id = "procedureToggleDetails";
        detailToggle.setAttribute("aria-controls", inspector.id);
        function syncDetails() {
            inspector.hidden = !showDetails;
            card.dataset.details = String(showDetails);
            detailToggle.textContent = showDetails ? "Hide details" : "Show details";
            detailToggle.setAttribute("aria-expanded", String(showDetails));
        }
        function toggleDetails() {
            showDetails = !showDetails;
            syncDetails();
        }
        syncDetails();
        const tools = element("div", "procedure-graph-tools");
        tools.append(picker, zoomOut, zoomIn, fit, detailToggle);
        toolbar.append(tools);
        card.append(canvas, inspector);
        section.append(toolbar, card);
        results.append(section);
        if (!model.nodes.length) {
            canvas.append(element("p", "procedure-empty", "No relationships were found for this selection."));
            return;
        }
        const byNode = new Map(model.nodes.map((node) => [node.id, node]));
        const connections = new Map(model.nodes.map((node) => [node.id, { inputs: new Set(), outputs: new Set() }]));
        for (const edge of model.edges) {
            connections.get(edge.target)?.inputs.add(edge.source);
            connections.get(edge.source)?.outputs.add(edge.target);
        }
        activeGraph = renderer.mount(canvas, model, (item, isEdge) => {
            picker.value = item && !isEdge ? item.id : "";
            inspectorContent(inspector, item, isEdge, byNode, byRoutine, connections);
        }, { compactEdges: graphView === "tables" });
    }

    function isExternalImplementation(item) {
        return item.code === "external_implementation" || item.code === "external_routine" ||
            (item.code === "procedure_source" && / calls (Java|C) code\. Its internal SQL/.test(item.message));
    }

    function isAnalysisLimit(item) {
        // Older cached catalogs used procedure_source for all parser findings.
        return isExternalImplementation(item) || item.code === "dynamic_sql" ||
            (item.code === "procedure_source" &&
                /^(Dynamic SQL is assembled at runtime|Dynamic PL\/SQL block retained as logic)/.test(item.message));
    }

    function diagnosticLocations(locations) {
        const links = element("div", "procedure-links");
        const more = button("", () => append(25));
        let index = 0;
        function append(batch) {
            const end = Math.min(index + batch, locations.length);
            for (; index < end; index++) {
                const item = locations[index];
                const link = sourceLink(item.file_id, item.file_name, item.line);
                if (index && locations[index - 1].file_id === item.file_id) {
                    link.setAttribute("aria-label", link.textContent);
                    link.title = link.textContent;
                    link.textContent = "Line " + item.line;
                }
                links.append(link);
            }
            if (index < locations.length) {
                more.textContent = "Show " + Math.min(25, locations.length - index) + " more";
                links.append(more);
            } else more.remove();
        }
        append(4);
        return links;
    }

    function renderDiagnostics(warnings, limits, notes) {
        if (!warnings.length && !notes.length && !limits.length) {
            results.append(element("p", "procedure-empty", "The analyzer reported no diagnostics for these sources."));
            return;
        }
        const controls = element("div", "procedure-diagnostic-controls");
        const filter = element("select");
        filter.setAttribute("aria-label", "Diagnostic category");
        filter.append(new Option("All diagnostics", ""));
        const search = element("input");
        search.type = "search";
        search.placeholder = "Find message, routine or file";
        search.setAttribute("aria-label", "Filter diagnostics");
        const count = element("span");
        count.setAttribute("role", "status");
        controls.append(filter, search, count);
        const diagnostics = element("div", "procedure-diagnostics");
        const categories = [
            ["warning", "Warnings", warnings.filter(item => item.code !== "call_ambiguous")],
            ["ambiguous", "Ambiguous calls", warnings.filter(item => item.code === "call_ambiguous"),
                "Several routines match these calls. Check the argument types at each source line before relying on a dependency."],
            ["limits", "Analysis limits", limits, [
                limits.some(item => !isExternalImplementation(item))
                    ? "The graph shows the tables found in reconstructed SQL. If names depend on runtime input, check the final SQL text in QueryCanvas." : "",
                limits.some(isExternalImplementation)
                    ? "For Java or C calls, check the external implementation for database access." : "",
            ].filter(Boolean).join(" ")],
            ["info", "Column lineage notes", notes],
        ].filter(([, , items]) => items.length);
        for (const [key, title, items] of categories) filter.append(new Option(`${title} (${items.length})`, key));

        function showMatches() {
            const query = search.value.trim().toLowerCase();
            diagnostics.replaceChildren();
            diagnostics.scrollTop = 0;
            let matches = 0;
            for (const [key, title, items, hint] of categories) {
                if (filter.value && filter.value !== key) continue;
                const groups = new Map();
                for (const item of items) {
                    if (query && !`${item.message} ${item.file_name}:${item.line}`.toLowerCase().includes(query)) continue;
                    if (!groups.has(item.message)) groups.set(item.message, new Map());
                    groups.get(item.message).set(`${item.file_id}:${item.line}`, item);
                }
                if (!groups.size) continue;
                const section = element("section");
                const heading = element("h3", "", title);
                heading.id = `procedureDiagnosticHeading-${key}`;
                section.setAttribute("aria-labelledby", heading.id);
                section.dataset.category = key;
                const list = element("ul");
                let locations = 0;
                for (const lines of groups.values()) locations += lines.size;
                matches += locations;
                const header = element("header");
                header.append(heading, element("span", "", countLabel(locations, "location")));
                section.append(header);
                if (hint) section.append(element("p", "procedure-diagnostic-hint", hint));
                section.append(list);
                const entries = groups.entries();
                const more = button("Show more messages", showMore);
                let remaining = groups.size;
                function showMore() {
                    for (let n = 0; n < 30 && remaining; n++, remaining--) {
                        const [message, locations] = entries.next().value;
                        const row = element("li");
                        row.append(element("p", "", message), diagnosticLocations([...locations.values()]));
                        list.append(row);
                    }
                    if (remaining) section.append(more);
                    else more.remove();
                }
                showMore();
                diagnostics.append(section);
            }
            count.textContent = countLabel(matches, "finding");
            if (!matches) diagnostics.append(element("p", "procedure-empty", "No matching diagnostics."));
        }
        filter.addEventListener("change", showMatches);
        search.addEventListener("input", showMatches);
        showMatches();
        results.append(controls, diagnostics);
    }

    function renderResults() {
        activeGraph?.destroy();
        activeGraph = null;
        results.replaceChildren();
        byId("procedureAlerts").replaceChildren();
        const badge = byId("procedureActiveScope");
        badge.hidden = !isCurrent();
        if (!isCurrent()) {
            summary.textContent = analysis ? "Sources changed" : "Static analysis";
            const welcome = element("div", "procedure-start");
            const containers = selectedContainers();
            const ready = schemaPicker?.count > 0 || containers.length;
            welcome.append(element("h2", "", analysis ? "Refresh table lineage" : "Where does the data come from?"),
                element("p", "", analysis ? "Analyze the workspace again to refresh lineage after editing the sources."
                    : containers.length ? "Load one map of all non-system schemas in the selected containers. Search by object name or container.schema.object."
                    : ready ? "Load the selected schemas to explore dependencies, or analyze open PL/SQL files."
                    : oracleProfile ? "Choose Schemas → Select all for a database map. Search for a table, view or synonym and choose Upstream to trace its sources."
                    : "Analyze PL/SQL, then choose a table to follow each write to its inputs and source line."));
            if (!analysis) {
                if (view === "explain") {
                    welcome.querySelector("h2").textContent = "Lineage explainer";
                    welcome.querySelector("p").textContent = oracleProfile
                        ? "Load a catalog or analyze open files. Then ask what populates a table, trace its sources or see what uses it."
                        : "Analyze open files to ask what populates a table, trace its sources or see what uses it.";
                }
                const actions = element("div", "procedure-actions");
                if (ready) actions.append(button(containers.length ? "Load combined map" : "Load selected schemas", () => catalogButton.click(), "button button-small"));
                else if (chooseSchemas) actions.append(button("Browse Oracle schemas", () => chooseSchemas.click(), "button button-small"));
                actions.append(button("Paste PL/SQL", () => showSource(true, true), "button button-small button-outline"));
                welcome.append(actions);
            }
            results.append(welcome);
            return;
        }
        const counts = analysis.summary;
        const warnings = [];
        const limits = [];
        const notes = [];
        for (const item of rows(analysis.diagnostics)) {
            const group = isAnalysisLimit(item) ? limits : item.severity === "info" ? notes : warnings;
            group.push(item);
        }
        badge.textContent = analysis.schemas?.length > 1 ? countLabel(analysis.schemas.length, "schema") : analysisScope();
        badge.title = analysisScope();
        const scope = analysis.catalog ? `${analysis.oracle_profile} · ${analysisScope()}` : `Open files · ${analysisScope()}`;
        summary.textContent = [scope, countLabel(counts.files, "file"), countLabel(counts.routines, "routine"),
            countLabel(counts.tables, "object"), countLabel(counts.statements, "SQL statement")].join(" · ");
        if (analysis.catalog) {
            for (const warning of rows(analysis.catalog.warnings)) results.append(element("p", "procedure-warning", warning));
            if (databaseMap && rows(analysis.catalog.warnings).some(message => /limit|omitted/i.test(message))) {
                results.append(button("Load the selected schemas as a database map", () => {
                    if (catalogButton.disabled) return;
                    catalogMode.value = preferredMode = "map";
                    catalogButton.click();
                }, "tool-button"));
            }
        }
        if (view !== "diagnostics" && (warnings.length || limits.length || notes.length)) {
            const label = warnings.length ? `Review ${warnings.length} ${warnings.length === 1 ? "warning" : "warnings"}`
                : limits.length ? "View analysis limits" : "View column lineage notes";
            byId("procedureAlerts").append(button(label, () => setView("diagnostics"), "procedure-diagnostic-link"));
        }
        const routinesById = new Map(rows(analysis.routines).map((routine) => [routine.id, routine]));
        if (view === "diagnostics") renderDiagnostics(warnings, limits, notes);
        else if (view === "explain") renderExplanation(routinesById, warnings.length + limits.length);
        else renderRelationshipGraph(routinesById);
    }

    async function analyzeWorkspace(event) {
        event.preventDefault();
        if (analyzeButton.disabled) return;
        const files = [...documents.values()].filter((file) => file.source.trim());
        let total = 0;
        for (const file of files) {
            const bytes = textBytes.encode(file.source).length;
            if (bytes > maxBytes) { announce(`${file.name} exceeds the 1 MiB per file limit.`, true); return; }
            total += bytes;
        }
        if (total > maxTotalBytes) { announce("Analyze up to 4 MiB across the workspace at a time.", true); return; }
        await requestAnalysis({ files: files.map(({ id, name, source }) => ({ id, name: name.trim() || "Untitled.sql", source })) });
    }

    async function requestAnalysis(payload) {
        const fromOracle = Object.hasOwn(payload, "oracle_profile");
        const containers = fromOracle ? selectedContainers() : [];
        const schemas = containers.length ? [] : selectedSchemas();
        if (containers.length) payload.containers = containers;
        else if (schemas.length) payload.schemas = schemas;
        if (fromOracle && catalogMode.value === "map") {
            if (!databaseMap) return announce("The map could not load. Refresh the page and try again.", true);
            if ((!schemas.length && !containers.length) || databaseMap.busy) return;
            if (getDocument()?.catalog) activateDocument(documents.keys().next().value);
            catalogFiles.clear();
            clearExplanation();
            catalogState.hidden = true;
            analysis = null;
            tablesByName.clear();
            availableTables = [];
            renderExplorer();
            renderResults();
            announce("");
            if (!form.hidden) showSource(false);
            databaseMap.open({...payload, schemas, include_system: !containers.length && schemaPicker.includeSystem}, csrf, setControls,
                openStatement, view === "explain");
            return;
        }
        databaseMap?.close();
        const requestedRevision = revision;
        const busyButton = fromOracle ? (payload.refresh_catalog ? refreshCatalogButton : catalogButton) : analyzeButton;
        const label = busyButton.textContent;
        analyzing = true;
        results.setAttribute("aria-busy", "true");
        setControls();
        busyButton.textContent = fromOracle ? (payload.refresh_catalog ? "Refreshing…" : "Loading…") : "Analyzing…";
        announce(fromOracle ? "Loading Oracle source and object lineage…" : "Analyzing workspace…");
        try {
            const response = await fetch(workspace.dataset.analyzeUrl, {
                method: "POST", credentials: "same-origin",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, "Accept": "application/json" },
                body: JSON.stringify(payload)
            });
            if (response.redirected) throw new Error("Sign in again to analyze this workspace.");
            if (response.status === 403) throw new Error("Your account does not currently have access to this analysis.");
            const data = await response.json().catch(() => null);
            if (!response.ok || !data?.summary) throw new Error(data?.error || "The workspace could not be analyzed.");
            if (getDocument()?.catalog) activateDocument(documents.keys().next().value);
            catalogFiles.clear();
            for (const file of rows(data.catalog?.files)) {
                catalogFiles.set(file.id, { ...file, source: normalizeSql(file.source), catalog: true, top: 0, left: 0, start: 0, end: 0 });
            }
            clearExplanation();
            analysis = data;
            if (fromOracle) {
                tableSearch.value = filter.value = routineSearch.value = objectTypeFilter.value = "";
                byId("procedureTableScroll").scrollTop = 0;
            }
            availableTables = window.QueryCanvasProcedureGraphModel?.tableOptions(data) || [];
            tablesByName = new Map(rows(data.tables).map((table) => [table.name, table]));
            if (!tablesByName.has(selectedTable)) selectedTable = availableTables[0]?.id || "";
            tableHistory.length = 0;
            tableLimit = 80;
            analyzedRevision = requestedRevision;
            selectedRoutineId = data.routines.find((routine) => !routine.declaration_only)?.id || data.routines[0]?.id;
            if (isCurrent() && !form.hidden) showSource(false);
            if (view === "explain") explanationFocus = selectedTable || selectedRoutineId;
            setView(view === "explain" ? "explain" : "tables");
            if (fromOracle) {
                const catalog = data.catalog || {};
                const timestamp = catalog.loaded_at ? new Date(catalog.loaded_at).toLocaleString() : "";
                catalogState.textContent = `${catalog.cached ? "Cached snapshot" : "Oracle snapshot"}${timestamp ? ` · ${timestamp}` : ""}`;
                if (catalog.cached && (catalog.lineage_version || 0) < 4) {
                    catalogState.textContent += " · Refresh to include generated PL/SQL blocks and SQL passed through helpers.";
                }
                catalogState.hidden = false;
                const location = catalog.cached ? "Loaded from cache" : "Loaded from Oracle";
                const coverage = data.summary.files || availableTables.length
                    ? `${countLabel(data.summary.files, "source file")} · ${countLabel(availableTables.length, "object")}`
                    : `No source or objects visible in ${analysisScope()}`;
                announce(catalog.refresh_error ? `Refresh failed. Showing the previous snapshot. ${catalog.refresh_error}`
                    : `${location} · ${coverage}`,
                    Boolean(catalog.refresh_error));
            } else {
                if (catalogState) catalogState.hidden = true;
                announce(isCurrent() ? "Workspace analyzed." : "Sources changed during analysis. Analyze again to refresh lineage.");
            }
        } catch (error) {
            announce(error.message, true);
        } finally {
            analyzing = false;
            results.setAttribute("aria-busy", "false");
            busyButton.textContent = label;
            setControls();
        }
    }

    byId("procedureNewFile").addEventListener("click", () => {
        setExplorerView("sources");
        activateDocument(createDocument(), true);
        announceWorkspaceChange();
    });
    byId("procedureCloseFile").addEventListener("click", closeFile);
    toggleSource.addEventListener("click", () => showSource(form.hidden, form.hidden));
    byId("procedureHideSource").addEventListener("click", () => showSource(false));
    byId("procedureOpenLocal").addEventListener("click", () => localFiles.click());
    localFiles.addEventListener("change", openLocalFiles);
    openDriveButton.addEventListener("click", openFromDrive);
    saveDriveButton.addEventListener("click", saveToDrive);
    filter.addEventListener("input", renderExplorer);
    routineSearch.addEventListener("input", renderExplorer);
    function filterObjects() {
        tableLimit = 80;
        byId("procedureTableScroll").scrollTop = 0;
        renderTables();
    }
    tableSearch.addEventListener("input", filterObjects);
    objectTypeFilter.addEventListener("change", filterObjects);
    tableSearch.addEventListener("keydown", (event) => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        const [first] = matchingTables();
        if (first) focusTable(first.id);
    });
    moreTables.addEventListener("click", () => {
        tableLimit += 80;
        renderTables();
    });
    for (const tab of workspace.querySelectorAll("[data-explorer-view]")) {
        tab.addEventListener("click", () => setExplorerView(tab.dataset.explorerView));
    }
    form.addEventListener("submit", analyzeWorkspace);
    catalogButton?.addEventListener("click", () => requestAnalysis({ oracle_profile: oracleProfile.value }));
    refreshCatalogButton?.addEventListener("click", () => requestAnalysis({ oracle_profile: oracleProfile.value, refresh_catalog: true }));
    function changeScope() {
        databaseMap?.close();
        clearExplanation();
        defaultMode();
        if (getDocument()?.catalog) activateDocument(documents.keys().next().value);
        catalogFiles.clear();
        catalogState.hidden = true;
        analysis = null;
        selectedTable = "";
        availableTables = [];
        tablesByName.clear();
        tableHistory.length = 0;
        renderExplorer();
        renderResults();
        setControls();
        announce("");
    }
    oracleProfile?.addEventListener("change", changeScope);
    chooseSchemas?.addEventListener("change", changeScope);
    chooseContainers?.addEventListener("change", changeScope);
    catalogMode?.addEventListener("change", () => {
        preferredMode = catalogMode.value;
        databaseMap?.close();
        renderResults();
        setControls();
    });
    filename.addEventListener("input", () => {
        const file = getDocument();
        if (canEdit(file) && !file.drive && file.name !== filename.value) {
            file.name = filename.value;
            announceWorkspaceChange();
        }
    });
    editor.addEventListener("input", () => {
        const file = getDocument();
        if (canEdit(file) && file.source !== editor.value) {
            file.source = editor.value;
            announceWorkspaceChange();
        }
        updateCursor();
    });
    for (const event of ["click", "keyup", "select"]) editor.addEventListener(event, updateCursor);
    for (const tab of workspace.querySelectorAll("[data-procedure-view]")) {
        tab.addEventListener("click", () => setView(tab.dataset.procedureView));
    }
    workspace.addEventListener("keydown", (event) => {
        if (!event.ctrlKey && !event.metaKey) return;
        if (event.key.toLowerCase() === "s") { event.preventDefault(); saveToDrive(); }
        else if (event.key === "Enter") { event.preventDefault(); form.requestSubmit(); }
    });
    window.addEventListener("beforeunload", (event) => {
        if ([...documents.values()].some(isDirty)) event.preventDefault();
    });
    activateDocument(createDocument());
    renderResults();
    restoreDriveFiles();
})();
