(() => {
    const app = document.getElementById("driveApp");
    if (!app) return;

    const byId = (id) => document.getElementById(id);
    const root = new URL(app.dataset.rootUrl, window.location.origin);
    const api = new URL("api/", root);
    const params = new URLSearchParams(window.location.search);
    const csrf = app.querySelector('[name="csrfmiddlewaretoken"]').value;
    const permissionLabels = { view: "View", edit: "Edit", download: "Download", delete: "Delete", delegate: "Share further" };
    const sectionLabels = { drive: "Drive", query: "QueryCanvas", designer: "Workflow Designer", flow: "Flow Manager", bi: "Business Intelligence" };
    const nameFormat = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
    const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
    const timeFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
    let currentFolder = params.get("folder") || "";
    const files = byId("driveItems");
    const detailsRows = byId("driveRows");
    const cards = byId("driveCards");
    const viewControls = byId("driveViewOptions");
    const fileViewKey = "querycanvas.drive.file-view";
    let fileView = "details";
    let rows = detailsRows;
    const status = byId("driveStatus");
    const dropZone = byId("driveDropZone");
    const action = byId("driveActionDialog");
    const actionBody = byId("driveActionBody");
    const actionError = byId("driveActionError");
    const listProgress = byId("driveListProgress");
    const actionProgress = byId("driveActionProgress");
    const progress = window.DriveProgress;
    const actionSubmit = byId("driveActionSubmit");
    const share = byId("driveShareDialog");
    const shareStatus = byId("driveShareStatus");
    const selected = new Set();
    let listed = [];
    let entriesById = new Map();
    let selectionAnchor = null;
    let keyboardRangeAnchor = null;
    let state = null;
    let dragged = null;
    let dropRow = null;
    let currentShare = null;
    let submitAction = null;
    let textEditor = null;
    let refreshVersion = 0;
    let navigationVersion = 0;
    let dialogRevision = 0;
    let returnFocus = null;
    let uploadParent;
    const uploadLimits = {
        files: Number(app.dataset.uploadMaxFiles),
        folders: Number(app.dataset.uploadMaxFolders),
        depth: Number(app.dataset.uploadMaxDepth),
        fileBytes: Number(app.dataset.uploadMaxFileBytes),
        batchBytes: Number(app.dataset.uploadMaxBatchBytes),
        textBytes: Number(app.dataset.uploadMaxTextBytes),
        extensions: new Set(byId("driveFileInput").accept.split(",").filter(Boolean)),
        textExtensions: new Set(app.dataset.uploadTextExtensions.split(",").filter(Boolean)),
    };
    const previews = window.createDrivePreviewTools({ dialog: action, el, makeButton, formatSize });
    const transferPanel = window.createDriveTransferPanel({
        onCancel: (id) => transferQueue.cancel(id),
        onRetry: (id) => transferQueue.retry(id),
        onClear: () => transferQueue.clear(),
    });
    const transferQueue = window.createDriveTransferQueue({
        render: transferPanel.render,
        notify: (message) => refresh(message),
        getStep: (token, signal) => request(`transfers/${encodeURIComponent(token)}/`, { signal }),
        cancelStep: (token, signal) => request(`transfers/${encodeURIComponent(token)}/cancel/`, { method: "POST", signal }),
    });

    function el(tag, className = "", text = "") {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (text) element.textContent = text;
        return element;
    }

    function makeButton(text, className = "", handler) {
        const button = el("button", className, text);
        button.type = "button";
        button.addEventListener("click", handler);
        return button;
    }

    function makeLink(text, href, className = "") {
        const link = el("a", className, text);
        link.href = href;
        return link;
    }

    function notify(target, message, isError = false) {
        target.textContent = message;
        target.classList.toggle("drive-error", isError);
        if (target === actionError) target.hidden = !message;
    }

    function showProgress(container, element) {
        container.replaceChildren(...(element ? [element] : []));
        container.hidden = !element;
    }

    function directoryURL({ folder = "", entry = "" } = {}) {
        const url = new URL(root);
        if (folder) url.searchParams.set("folder", folder);
        if (entry) url.searchParams.set("entry", entry);
        return url;
    }

    function itemEndpoint(id, tail = "") {
        return `entries/${encodeURIComponent(id)}/${tail}`;
    }

    function listEndpoint(folder) {
        return folder ? `entries/?folder=${encodeURIComponent(folder)}` : "entries/";
    }

    async function request(endpoint, { method = "GET", data, token, signal } = {}) {
        const headers = { Accept: "application/json" };
        if (method !== "GET") headers["X-CSRFToken"] = csrf;
        if (data !== undefined) headers["Content-Type"] = "application/json";
        if (token) headers["X-Drive-Transfer"] = token;
        let response;
        try {
            response = await fetch(new URL(endpoint, api), {
                method, headers, signal, credentials: "same-origin", body: data === undefined ? undefined : JSON.stringify(data)
            });
        } catch {
            throw signal?.reason || new DOMException("Could not connect to the directory. Try again.", "NetworkError");
        }
        if (response.redirected && new URL(response.url).pathname.includes("/login")) {
            throw new Error("Your session ended. Sign in again to continue.");
        }
        let payload = null;
        if (response.headers.get("Content-Type")?.includes("application/json")) {
            try {
                payload = await response.json();
            } catch (error) {
                if (signal?.aborted) throw signal.reason;
                if (error instanceof TypeError) throw new DOMException("The connection closed before the response finished.", "NetworkError");
                throw error;
            }
        }
        if (!response.ok) {
            const error = new Error(payload?.error || `The directory could not complete the request (${response.status}).`);
            error.code = payload?.code;
            error.status = response.status;
            throw error;
        }
        return payload;
    }

    const has = (entry, permission) => entry?.permissions?.includes(permission) ?? false;
    const allowCreate = () => state?.folder ? has(state.folder, "edit") : Boolean(state?.can_create ?? state);
    const canDownload = (entry) => has(entry, "download");
    const canMove = (entry) => has(entry, "move");
    const canDelete = (entry) => has(entry, "delete");
    const entryById = (id) => entriesById.get(id);

    function formatSize(bytes) {
        const number = Number(bytes);
        if (!Number.isFinite(number) || number < 0) return "—";
        if (number < 1024) return `${number} B`;
        const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
        const index = Math.min(units.length - 1, Math.floor(Math.log(number) / Math.log(1024)));
        return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(number / 1024 ** index)} ${units[index]}`;
    }

    function formatDate(value, withTime = false) {
        if (!value) return "—";
        const date = new Date(value);
        return Number.isFinite(date.getTime()) ? (withTime ? timeFormat : dateFormat).format(date) : "—";
    }

    function renderPath() {
        const home = byId("driveRootLink");
        if (state.folder) home.removeAttribute("aria-current");
        else home.setAttribute("aria-current", "page");
        const breadcrumbs = state.breadcrumbs || [];
        for (const shortcut of app.querySelectorAll("[data-workspace-root]")) {
            const id = state.roots?.[shortcut.dataset.workspaceRoot];
            shortcut.hidden = !id;
            if (!id) continue;
            shortcut.href = directoryURL({ folder: id });
            if (state.folder?.id === id || breadcrumbs.some((entry) => entry.id === id)) {
                shortcut.setAttribute("aria-current", "location");
            } else shortcut.removeAttribute("aria-current");
        }
        const path = [{ id: "", name: "All files" }, ...breadcrumbs];
        if (state.folder && path.at(-1).id !== state.folder.id) path.push(state.folder);
        const trail = byId("driveBreadcrumbs");
        trail.parentElement.hidden = !state.folder;
        trail.replaceChildren(...path.map(({ id, name }, index) => {
            const item = el("li");
            if (index === path.length - 1) {
                const label = el("span", "", name);
                label.setAttribute("aria-current", "page");
                item.append(label);
            } else {
                const link = makeLink(name, directoryURL({ folder: id }));
                if (!id) link.dataset.driveRootDrop = "";
                item.append(link);
            }
            return item;
        }));
        byId("driveFolderTitle").textContent = state.folder?.name || "All files";
    }

    function renderQuota() {
        const storage = byId("driveQuota");
        const quota = state.quota;
        storage.hidden = !quota;
        if (!quota) return;
        const bar = byId("driveQuotaBar");
        const ring = byId("driveQuotaRing");
        const capacity = quota.limit;
        const limited = capacity != null;
        const ratio = capacity > 0 ? quota.used / capacity : 0;
        let severity = "normal";
        let message = "";
        if (limited && (capacity === 0 || ratio >= .95)) {
            severity = "critical";
            if (capacity === 0) message = "No storage allocated";
            else if (quota.used > capacity) message = "Storage limit exceeded";
            else if (quota.used === capacity) message = "Storage limit reached";
            else message = "Storage nearly full";
        } else if (limited && ratio >= .8) {
            severity = "warning";
            message = "Storage is filling up";
        }
        storage.dataset.usage = severity;
        const usage = limited
            ? `${formatSize(quota.used)} of ${formatSize(capacity)} used`
            : `${formatSize(quota.used)} used`;
        byId("driveQuotaText").textContent = usage;
        const indicator = byId("driveQuotaWarning");
        indicator.hidden = !message;
        if (indicator.textContent !== message) indicator.textContent = message;
        ring.hidden = !limited;
        bar.hidden = !limited || capacity === 0;
        if (!limited) return;
        const percentage = Math.min(100, quota.used * 100 / (capacity || 1));
        ring.style.setProperty("--drive-usage", `${capacity === 0 ? 100 : percentage}%`);
        byId("driveQuotaPercent").textContent = capacity === 0 ? "—"
            : percentage > 0 && percentage < 1 ? "<1%" : `${Math.floor(percentage)}%`;
        if (!bar.hidden) {
            bar.max = capacity;
            bar.value = Math.min(quota.used, capacity);
            bar.setAttribute("aria-valuetext", usage);
        }
    }

    function fileType(entry) {
        if (entry.kind === "folder") return { kind: "folder", label: "Folder" };
        if (entry.kind === "sql") return isProcedureSource(entry)
            ? { kind: "sql", label: "PL/SQL source", badge: "PLS" }
            : { kind: "sql", label: "SQL query", badge: "SQL" };
        if (entry.kind === "diagram") return { kind: "diagram", label: "Workflow diagram", badge: "FLOW" };
        const extension = /\.([a-z0-9]{1,8})$/i.exec(entry.name)?.[1].toLowerCase();
        const formats = {
            pdf: ["pdf", "PDF document"], txt: ["text", "Plain text"], log: ["text", "Log file"],
            csv: ["data", "CSV data"], tsv: ["data", "Tab-separated data"], json: ["data", "JSON data"],
            xlsx: ["data", "Excel workbook"], xls: ["data", "Excel workbook"], ods: ["data", "Spreadsheet"],
            md: ["text", "Markdown"], xml: ["data", "XML data"], docx: ["office", "Word document"],
            sqlite: ["data", "SQLite database"], sqlite3: ["data", "SQLite database"],
            pptx: ["office", "PowerPoint presentation"], zip: ["archive", "ZIP archive"],
            jpg: ["image", "JPEG image"], jpeg: ["image", "JPEG image"], png: ["image", "PNG image"],
            gif: ["image", "GIF image"], webp: ["image", "WebP image"], bmp: ["image", "Bitmap image"]
        };
        const [kind, label] = formats[extension] || ["file", "File"];
        return { kind, label, badge: extension?.slice(0, 4).toUpperCase() || "FILE" };
    }

    function itemIcon(entry) {
        const { kind, badge } = fileType(entry);
        const icon = el("span", "drive-kind-icon", badge);
        icon.dataset.kind = kind;
        icon.setAttribute("aria-hidden", "true");
        return icon;
    }

    function withActionIcon(control, glyph) {
        const icon = el("span", "drive-menu-icon", glyph);
        icon.setAttribute("aria-hidden", "true");
        control.prepend(icon);
        return control;
    }

    function isProcedureSource(entry) {
        return entry.kind === "sql" && !entry.name.toLowerCase().endsWith(".sql");
    }

    function fileURL(entry, route) {
        if (!route) return null;
        const url = new URL(route, root);
        url.searchParams.set("file", entry.id);
        return url;
    }

    function editorURL(entry) {
        const route = entry.kind === "sql" && !isProcedureSource(entry) ? app.dataset.queryUrl
            : entry.kind === "diagram" ? app.dataset.designerUrl : "";
        return fileURL(entry, route);
    }

    function procedureURL(entry) {
        return entry.kind === "sql" ? fileURL(entry, app.dataset.procedureUrl) : null;
    }

    function itemMenu(entry) {
        const menu = el("details", "drive-item-menu");
        const trigger = el("summary", "", "⋯");
        trigger.setAttribute("aria-label", `Actions for ${entry.name}`);
        const items = el("ul");
        const add = (child, glyph) => {
            const row = el("li");
            row.append(withActionIcon(child, glyph));
            items.append(row);
        };
        const button = (text, handler, key, glyph) => {
            const control = makeButton(text, "", () => {
                if (key !== "zip") returnFocus = trigger;
                menu.open = false;
                handler();
            });
            if (key) control.dataset.action = key;
            add(control, glyph);
        };
        if (entry.kind === "folder") {
            add(makeLink("Open folder", directoryURL({ folder: entry.id })), "↪");
        } else {
            button("Preview / details", () => openEntryDetails(entry), "preview", "◉");
            const openIn = editorURL(entry);
            if (openIn) add(makeLink(entry.kind === "sql" ? "Open in QueryCanvas" : "Open in Designer", openIn), "↗");
            const procedure = procedureURL(entry);
            if (procedure) add(makeLink("Open in Procedure Workbench", procedure), "↗");
        }
        if (canDownload(entry)) {
            if (entry.kind === "folder") button("Download ZIP", () => submitZip([entry.id]), "zip", "↓");
            else add(makeLink("Download", new URL(itemEndpoint(entry.id, "download/"), api)), "↓");
            button("Copy to folder", () => selectTransferDestination([entry], "copy"), "copy", "▣");
        }
        if (has(entry, "edit") && !entry.system_folder) button("Rename", () => renameEntry(entry), "rename", "✎");
        if (canMove(entry)) button("Move to folder", () => selectTransferDestination([entry], "move"), "move", "→");
        if (has(entry, "delegate")) button("Share access", () => openShares(entry), "share", "⇄");
        if (has(entry, "delete")) button("Delete", () => deleteEntry(entry), "delete", "×");
        menu.append(trigger, items);
        menu.addEventListener("toggle", () => {
            if (!menu.open) return;
            app.querySelectorAll(".drive-item-menu[open]").forEach((other) => { if (other !== menu) other.open = false; });
            const scrolls = getComputedStyle(dropZone).overflowY === "auto";
            const pane = dropZone.getBoundingClientRect();
            const anchor = trigger.getBoundingClientRect();
            const top = scrolls ? dropZone.querySelector(".drive-file-head").getBoundingClientRect().bottom : 0;
            const bottom = scrolls ? Math.min(pane.bottom, window.innerHeight) : window.innerHeight;
            const above = Math.max(0, anchor.top - top - 5);
            const below = Math.max(0, bottom - anchor.bottom - 5);
            const openUp = below < items.scrollHeight && above > below;
            menu.classList.toggle("drive-menu-up", openUp);
            menu.classList.toggle("drive-menu-start", anchor.right - items.offsetWidth < Math.max(0, pane.left));
            items.style.maxHeight = `${Math.min(420, Math.max(36, openUp ? above : below))}px`;
        });
        return menu;
    }

    function renderItem(entry) {
        const details = fileView === "details";
        const row = el(details ? "tr" : "li", "drive-item");
        row.dataset.entry = entry.id;
        if (canMove(entry) || canDownload(entry)) {
            row.draggable = true;
            row.addEventListener("dragstart", (event) => {
                const entries = selected.has(entry.id) ? listed.filter((item) => selected.has(item.id)) : [entry];
                const move = entries.every(canMove);
                const copy = entries.every(canDownload);
                if (!(move || copy)) {
                    event.preventDefault();
                    return;
                }
                dragged = { entries, move, copy };
                event.dataTransfer.setData("application/x-querycanvas-entries", "drag");
                event.dataTransfer.effectAllowed = move && copy ? "copyMove" : move ? "move" : "copy";
                const ids = new Set(entries.map((item) => item.id));
                for (const candidate of rows.children) {
                    if (ids.has(candidate.dataset.entry)) candidate.dataset.dragging = "true";
                }
            });
        }
        const check = el(details ? "td" : "div", "drive-check");
        const box = el("input");
        box.type = "checkbox";
        box.setAttribute("aria-label", `Select ${entry.name}`);
        box.dataset.entryCheck = entry.id;
        box.checked = selected.has(entry.id);
        box.addEventListener("click", (event) => {
            if (event.shiftKey) selectRange(entry.id, box.checked);
            else setSelected(entry.id, box.checked);
        });
        check.append(box);
        const name = el(details ? "td" : "div", "drive-item-name");
        const content = el("div", "drive-name");
        const file = entry.kind === "folder"
            ? makeLink(entry.name, directoryURL({ folder: entry.id }))
            : makeButton(entry.name, "", () => { returnFocus = file; openEntryDetails(entry); });
        file.title = `${entry.name} · ${fileType(entry).label}`;
        file.draggable = false;
        const icon = itemIcon(entry);
        if (fileView === "grid") {
            file.prepend(icon);
            content.append(file, el("small", "drive-card-type", fileType(entry).label));
        } else content.append(icon, file);
        name.append(content);
        const actions = el(details ? "td" : "div", "drive-actions-column");
        actions.append(itemMenu(entry));
        row.append(check, name);
        if (details) {
            const owner = el("td", "drive-owner", entry.owner || "—");
            owner.title = entry.owner || "";
            const date = el("td", "drive-date", formatDate(entry.updated_at));
            date.title = formatDate(entry.updated_at, true);
            const size = el("td", "drive-size", entry.kind === "folder" ? "—" : formatSize(entry.size));
            row.append(owner, date, size);
        }
        row.append(actions);
        return row;
    }

    function setSelected(id, value) {
        if (value) selected.add(id);
        else selected.delete(id);
        selectionAnchor = id;
        renderSelection();
    }

    function selectRange(id, value = true, replace = false) {
        const end = listed.findIndex((entry) => entry.id === id);
        const from = listed.findIndex((entry) => entry.id === selectionAnchor);
        if (end === -1) return;
        if (replace) selected.clear();
        if (from === -1) {
            setSelected(id, value);
            return;
        }
        for (const entry of listed.slice(Math.min(from, end), Math.max(from, end) + 1)) {
            if (value) selected.add(entry.id);
            else selected.delete(entry.id);
        }
        renderSelection();
    }

    function clearSelection() {
        selected.clear();
        selectionAnchor = null;
        keyboardRangeAnchor = null;
        renderSelection();
    }

    function renderSelection() {
        const boxes = rows.querySelectorAll("[data-entry-check]");
        const total = listed.length;
        for (const box of boxes) {
            box.checked = selected.has(box.dataset.entryCheck);
            box.closest("[data-entry]").dataset.selected = String(box.checked);
        }
        const selectAll = byId("driveSelectAll");
        selectAll.checked = total > 0 && total === selected.size;
        selectAll.disabled = !total;
        selectAll.indeterminate = selected.size > 0 && selected.size < total;
        byId("driveSelectionBar").hidden = selected.size === 0;
        byId("driveSelectionCount").textContent = `${selected.size} selected`;
        const entries = [...selected].map(entryById);
        byId("driveSelectionZip").disabled = !entries.length || !entries.every(canDownload);
        byId("driveSelectionCopy").disabled = !entries.length || !entries.every(canDownload);
        byId("driveSelectionMove").disabled = !entries.length || !entries.every(canMove);
        byId("driveSelectionDelete").disabled = !entries.length || !entries.every(canDelete);
    }

    function renderFiles() {
        const focused = files.contains(document.activeElement) ? document.activeElement.closest("[data-entry]") : null;
        const details = fileView === "details";
        rows = details ? detailsRows : cards;
        (details ? cards : detailsRows).replaceChildren();
        const entries = document.createDocumentFragment();
        let replacement = null;
        for (const entry of listed) {
            const row = renderItem(entry);
            if (entry.id === focused?.dataset.entry) replacement = row;
            entries.append(row);
        }
        rows.replaceChildren(entries);
        byId("driveTableWrap").hidden = !details || listed.length === 0;
        cards.hidden = details || listed.length === 0;
        renderSelection();
        if (focused) (replacement?.querySelector("summary") || byId("driveFolderTitle")).focus({ preventScroll: true });
    }

    function setFileView(value) {
        const buttons = [...viewControls.querySelectorAll("[data-drive-view]")];
        if (!buttons.some((control) => control.dataset.driveView === value)) return;
        fileView = value;
        app.dataset.fileView = value;
        for (const control of buttons) control.setAttribute("aria-pressed", String(control.dataset.driveView === value));
        renderFiles();
    }

    function render() {
        renderPath();
        renderQuota();
        listed = [...state.entries].sort((a, b) => (a.kind === "folder" ? 0 : 1) - (b.kind === "folder" ? 0 : 1) || nameFormat.compare(a.name, b.name));
        entriesById = new Map(listed.map((entry) => [entry.id, entry]));
        for (const id of selected) if (!entriesById.has(id)) selected.delete(id);
        if (!entriesById.has(selectionAnchor)) selectionAnchor = null;
        renderFiles();
        byId("driveItemCount").textContent = `${listed.length} ${listed.length === 1 ? "item" : "items"}`;
        byId("driveEmpty").hidden = listed.length > 0;
        byId("driveEmptyText").textContent = allowCreate() ? "Upload files or create a folder to get started." : "Files you have permission to view will appear here.";
        byId("driveNewFolder").disabled = !allowCreate();
        byId("driveUpload").disabled = !allowCreate();
        byId("driveUploadFolder").disabled = !allowCreate();
        byId("driveDropHint").hidden = !allowCreate() && !listed.length;
    }

    async function refresh(message = "") {
        const version = ++refreshVersion;
        showProgress(listProgress, progress.spinner(state ? "Refreshing files…" : "Loading files…"));
        try {
            const listing = await request(listEndpoint(currentFolder));
            if (version !== refreshVersion) return;
            state = listing;
            render();
            notify(status, message);
        } catch (error) {
            if (version === refreshVersion) notify(status, error.message, true);
        } finally {
            if (version === refreshVersion) showProgress(listProgress);
        }
    }

    async function navigateFolder(folder, { historyMode = "pushState" } = {}) {
        const version = ++navigationVersion;
        if (folder === currentFolder && state) {
            if (historyMode === "replaceState") window.history.replaceState(null, "", directoryURL({ folder }));
            showProgress(listProgress);
            return;
        }
        const pending = progress.spinner("Opening folder…");
        showProgress(listProgress, pending);
        try {
            let listing;
            let listingVersion;
            do {
                listingVersion = refreshVersion;
                listing = await request(listEndpoint(folder));
                if (version !== navigationVersion) return;
                // A concurrent change may have refreshed the folder we are leaving.
            } while (listingVersion !== refreshVersion);
            refreshVersion++;
            currentFolder = folder;
            state = listing;
            clearSelection();
            render();
            if (historyMode) window.history[historyMode](null, "", directoryURL({ folder }));
            notify(status, "");
            dropZone.scrollTop = 0;
            byId("driveFolderTitle").focus({ preventScroll: true });
        } catch (error) {
            if (version !== navigationVersion) return;
            if (!historyMode) window.history.replaceState(null, "", directoryURL({ folder: currentFolder }));
            notify(status, error.message, true);
        } finally {
            if (version === navigationVersion) showProgress(listProgress);
        }
    }

    function field(labelText, input) {
        const label = el("label", "", labelText);
        label.append(input);
        return label;
    }

    function nameField(value = "") {
        const input = el("input");
        input.type = "text";
        input.required = true;
        input.maxLength = 160;
        input.value = value;
        return input;
    }

    function restoreFocus() {
        if (returnFocus?.isConnected) returnFocus.focus();
        else byId("driveFolderTitle").focus();
        returnFocus = null;
    }

    function openAction({ title, body, submitText, submit, focus, busyText }) {
        dialogRevision++;
        returnFocus ||= document.activeElement;
        byId("driveActionTitle").textContent = title;
        actionBody.replaceChildren(...body);
        submitAction = submit;
        showProgress(actionProgress);
        notify(actionError, "");
        actionSubmit.hidden = !submit;
        actionSubmit.disabled = !submit;
        actionSubmit.textContent = submitText || "";
        actionSubmit.dataset.busyText = busyText || "";
        const cancel = action.querySelector(".drive-dialog-foot [data-drive-close]");
        cancel.textContent = submit ? "Cancel" : "Close";
        if (!action.open) action.showModal();
        (focus || cancel).focus();
    }

    function newFolder() {
        if (!allowCreate()) return;
        const name = nameField();
        const parent = state.folder;
        openAction({ title: "New folder", body: [field("Name", name)],
            submitText: "Create folder", focus: name, submit: async () => {
                await request("entries/", { method: "POST", data: {
                    kind: "folder", name: name.value.trim(), parent: parent?.id || null
                } });
                return "Folder created.";
            }
        });
    }

    function renameEntry(entry) {
        const name = nameField(entry.name);
        openAction({ title: "Rename item", body: [field("Name", name)], submitText: "Save name", focus: name, submit: async () => {
            await request(itemEndpoint(entry.id), { method: "PATCH", data: { name: name.value.trim() } });
            return "Name updated.";
        } });
        name.select();
    }

    function deleteEntry(entry) {
        confirmDelete([entry]);
    }

    function confirmDelete(entries) {
        if (!entries.length || !entries.every(canDelete)) return;
        const count = entries.length;
        if (count > 256) {
            notify(status, "Select at most 256 items to delete at a time.", true);
            return;
        }
        const subject = count === 1 ? `“${entries[0].name}”` : `${count} selected items`;
        const includesFolders = entries.some((entry) => entry.kind === "folder");
        const detail = el("p", "", `Delete ${subject}${includesFolders ? " and all contents of selected folders" : ""}?`);
        const warning = el("p", "", "This action is permanent.");
        warning.dataset.closeWarning = "true";
        openAction({ title: count === 1 ? "Delete item" : "Delete selected items", body: [detail, warning],
            submitText: "Delete", busyText: "Deleting…", submit: async () => {
            const result = await request("delete/", { method: "POST", data: { ids: entries.map((entry) => entry.id) } });
            for (const entry of entries) selected.delete(entry.id);
            renderSelection();
            return `${result.deleted} ${result.deleted === 1 ? "item" : "items"} deleted.`;
        } });
    }

    function showDocumentPreview(preview, result) {
        const sections = result.sections.map((part) => {
            const section = el("section", "drive-preview-section");
            section.append(el("h3", "", part.title));
            if (part.text !== undefined) {
                const text = el("pre", "", part.text);
                text.tabIndex = 0;
                section.append(text);
                return section;
            }
            const wrap = el("div", "drive-preview-table");
            wrap.tabIndex = 0;
            wrap.setAttribute("role", "region");
            wrap.setAttribute("aria-label", part.title);
            const table = el("table");
            const headings = table.createTHead().insertRow();
            for (const column of part.columns) {
                const heading = el("th", "", column);
                heading.scope = "col";
                headings.append(heading);
            }
            const body = table.createTBody();
            for (const record of part.rows) {
                const row = body.insertRow();
                for (let index = 0; index < part.columns.length; index += 1) {
                    row.insertCell().textContent = record[index] ?? "";
                }
            }
            wrap.append(table);
            section.append(wrap);
            return section;
        });
        preview.replaceChildren(...sections);
        if (result.truncated) preview.append(el("p", "drive-preview-note", "Showing part of this file."));
        previews.textTools(preview);
    }

    function showPdfPreview(preview, url, name, textEndpoint) {
        const toolbar = el("div", "drive-pdf-reader-toolbar");
        const navigation = el("div", "drive-pdf-navigation");
        navigation.setAttribute("role", "group");
        navigation.setAttribute("aria-label", "PDF page navigation");
        const documentView = previews.pdfViewport();
        const status = el("span", "drive-pdf-status");
        status.setAttribute("role", "status");
        const busy = el("div", "drive-pdf-loading");
        const spinner = window.DriveProgress?.spinner("Rendering page");
        busy.append(spinner || el("span", "", "Rendering page…"));
        const failure = el("div", "drive-pdf-error");
        const errorMessage = el("p", "drive-error");
        const controller = new AbortController();
        action.addEventListener("close", () => controller.abort(), { once: true });
        let page = 0;
        let count = 0;
        let requested = 1;
        let renderVersion = 0;
        let loading = false;
        const textTools = previews.pdfTextTools(
            (data) => request(textEndpoint, { method: "POST", data }), () => page,
            (target) => { if (target !== (loading ? requested : page)) loadPage(target); },
            documentView.highlight
        );
        const previous = makeButton("‹", "button button-outline button-small", () => loadPage(page - 1));
        const next = makeButton("›", "button button-outline button-small", () => loadPage(page + 1));
        const retry = makeButton("Retry preview", "button button-outline button-small", () => loadPage(requested));
        previous.setAttribute("aria-label", "Previous PDF page");
        next.setAttribute("aria-label", "Next PDF page");
        previous.title = "Previous page";
        next.title = "Next page";
        navigation.append(previous, status, next);
        toolbar.append(navigation, textTools.toolbar, textTools.copyPage);
        failure.append(errorMessage, retry);
        failure.hidden = true;
        documentView.stage.append(busy, failure);
        preview.classList.add("drive-pdf-reader");
        preview.removeAttribute("aria-live");
        preview.replaceChildren(toolbar, textTools.output, documentView.stage);

        async function loadPage(target) {
            const attempt = ++renderVersion;
            requested = target;
            loading = true;
            previous.disabled = next.disabled = true;
            textTools.update(true);
            status.textContent = `Loading page ${target}…`;
            documentView.viewport.setAttribute("aria-busy", "true");
            busy.hidden = false;
            failure.hidden = true;
            const pageUrl = new URL(url);
            pageUrl.searchParams.set("page", String(target));
            let objectURL;
            try {
                const response = await fetch(pageUrl, { credentials: "same-origin", signal: controller.signal });
                if (!response.ok) {
                    const body = await response.json().catch(() => null);
                    throw new Error(body?.error || "This PDF page could not be loaded.");
                }
                const pages = Number(response.headers.get("X-Drive-Page-Count"));
                if (!Number.isSafeInteger(pages) || pages < target || response.headers.get("Content-Type") !== "image/png") {
                    throw new Error("The PDF page could not be displayed.");
                }
                const bytes = await response.blob();
                if (attempt !== renderVersion || controller.signal.aborted || !preview.isConnected) return;
                objectURL = URL.createObjectURL(bytes);
                const image = el("img", "drive-pdf-page");
                image.alt = `Page ${target} of ${name}`;
                image.src = objectURL;
                await image.decode();
                if (attempt !== renderVersion || controller.signal.aborted || !preview.isConnected) return;
                documentView.show(image);
                page = target;
                count = pages;
            } catch (error) {
                if (attempt !== renderVersion || controller.signal.aborted) return;
                errorMessage.textContent = error.message;
                failure.hidden = false;
            } finally {
                if (objectURL) URL.revokeObjectURL(objectURL);
                if (attempt === renderVersion && !controller.signal.aborted) {
                    loading = false;
                    busy.hidden = true;
                    documentView.viewport.setAttribute("aria-busy", "false");
                    status.textContent = page ? `Page ${page} of ${count}` : "PDF preview";
                    previous.disabled = page <= 1;
                    next.disabled = page >= count;
                    textTools.update(false);
                }
            }
        }

        loadPage(1);
    }

    function disposeTextEditor() {
        textEditor?.dispose();
        textEditor = null;
    }

    function openVersionHistory(entry) {
        const history = window.createDriveVersionHistory({
            entry, el, makeButton, request, itemEndpoint, previews, dateFormat: timeFormat,
            onBack: () => openEntryDetails(entry),
        });
        openAction({ title: `Version history · ${entry.name}`, body: [history.panel], focus: history.back });
        history.start();
    }

    function editEntry(entry) {
        textEditor = window.createDriveTextEditor({
            entry, el, makeButton, maxRecoveryBytes: uploadLimits.textBytes,
            load: () => request(itemEndpoint(entry.id, "text/")),
            save: (data) => request(itemEndpoint(entry.id), { method: "PATCH", data }),
            onSaved: () => refresh(),
            onPreview: (current) => {
                disposeTextEditor();
                openEntryDetails(current);
            },
            onHistory: (current) => {
                disposeTextEditor();
                openVersionHistory(current);
            },
        });
        openAction({ title: entry.name, body: [textEditor.panel] });
        textEditor.start();
    }

    async function openEntryDetails(entry) {
        const metadata = [fileType(entry).label, formatSize(entry.size), `Modified ${formatDate(entry.updated_at)}`];
        if (entry.owner) metadata.push(`Owned by ${entry.owner}`);
        const info = el("p", "", metadata.join(" · "));
        const links = el("div", "drive-dialog-links");
        const linkOutput = el("div", "drive-preview-note");
        const editor = editorURL(entry);
        if (entry.editable && has(entry, "edit")) {
            links.append(makeButton("Edit file", "button button-small", () => editEntry(entry)));
            links.append(previews.button("Version history", () => openVersionHistory(entry)));
        }
        if (editor) links.append(makeLink(entry.kind === "sql" ? "Open in QueryCanvas" : "Open in Designer", editor, "button button-small"));
        const procedure = procedureURL(entry);
        if (procedure) links.append(makeLink("Open in Procedure Workbench", procedure, "button button-small button-outline"));
        if (canDownload(entry)) links.append(makeLink("Download", new URL(itemEndpoint(entry.id, "download/"), api), "button button-outline button-small"));
        links.append(previews.button("Copy link", () => previews.copy(directoryURL({ entry: entry.id }).href, linkOutput)));
        if (has(entry, "delegate")) links.append(previews.button("Share", () => {
            action.close();
            action.addEventListener("close", () => openShares(entry), { once: true });
        }));
        if (canDelete(entry)) links.append(previews.button("Delete file", () => deleteEntry(entry)));
        const preview = el("div", "drive-preview");
        preview.append(progress.spinner("Loading preview…"));
        preview.setAttribute("aria-live", "polite");
        openAction({ title: entry.name, body: [info, links, linkOutput, preview] });
        action.classList.add("drive-preview-dialog");
        try {
            const result = await request(itemEndpoint(entry.id, "preview/"));
            if (!preview.isConnected || !action.open) return;
            if (result.kind === "text") {
                preview.replaceChildren(previews.numberedText(result.text));
                if (result.truncated) preview.append(el("p", "drive-preview-note", "Showing the beginning of this file."));
                previews.textTools(preview);
            } else if (result.kind === "document") {
                showDocumentPreview(preview, result);
            } else if (result.kind === "archive") {
                previews.browseArchive(preview, result, entry.name, (path, page, query) => {
                    const params = new URLSearchParams({ path, page, q: query });
                    return request(`${itemEndpoint(entry.id, "preview/")}?${params}`);
                });
            } else if (result.kind === "image" || result.kind === "pdf") {
                const url = new URL(result.url, root);
                const entryUrl = new URL(itemEndpoint(entry.id), api);
                if (url.origin !== entryUrl.origin || !url.pathname.startsWith(entryUrl.pathname)) {
                    throw new Error("This preview link is unavailable.");
                }
                if (result.kind === "pdf") {
                    showPdfPreview(preview, url, entry.name, result.text_url);
                    return;
                }
                const canvas = el("div", "drive-visual-preview");
                canvas.append(progress.spinner("Loading image…"));
                const zoom = previews.zoomTools(canvas);
                const image = el("img");
                image.alt = entry.name;
                image.addEventListener("load", () => zoom.show(image));
                image.addEventListener("error", () => { preview.textContent = "This image preview is unavailable."; });
                preview.replaceChildren(zoom.toolbar, canvas);
                image.src = url.href;
            } else {
                preview.textContent = result.message || "A preview is unavailable for this file type.";
            }
        } catch (error) {
            preview.textContent = error.message;
        }
    }

    function mayTransfer(entries, operation, folder, writable, chain = []) {
        if (!writable || !entries.length) return false;
        if (folder && operation === "move" && entries.some((item) => item.owner !== folder.owner)) return false;
        const ancestors = new Set([...chain, folder].filter(Boolean).map((item) => item.id));
        if (entries.some((item) => ancestors.has(item.id))) return false;
        return operation === "copy" || entries.some((item) => (item.parent || "") !== (folder?.id || ""));
    }

    function queueTransfer(entries, folder, operation, destinationName) {
        const copying = operation === "copy";
        const ids = entries.map((entry) => entry.id);
        let count = 0;
        transferQueue.enqueue({
            title: `${copying ? "Copy" : "Move"} ${entries.length === 1 ? entries[0].name : `${entries.length} items`} to ${destinationName}`,
            stepCount: 1,
            runStep: (_index, { token, signal, report }) => {
                report(copying ? "Copying items…" : "Moving items…");
                return request("transfer/", { method: "POST", data: { ids, parent: folder || null, operation }, token, signal });
            },
            acceptStep: (result) => {
                count = result.entries.length;
                for (const id of ids) selected.delete(id);
                selectionAnchor = null;
                renderSelection();
            },
            completeMessage: () => `${count} ${count === 1 ? "item" : "items"} ${copying ? "copied" : "moved"}.`,
            cancelMessage: () => copying ? "Copy cancelled." : "Move cancelled.",
        });
        transferPanel.show();
    }

    function selectTransferDestination(entries, operation) {
        const noun = entries.length === 1 ? `“${entries[0].name}”` : `${entries.length} items`;
        const label = operation === "copy" ? "Copy" : "Move";
        const description = el("p", "", `Choose a folder for ${noun}.`);
        const navigation = el("div", "drive-move-nav");
        const location = el("strong", "", "All files");
        const up = withActionIcon(makeButton("Go up", "drive-quiet-button", () => load(ancestor)), "↑");
        const folders = el("ul", "drive-move-folders");
        const folderLabels = new Map();
        let target = "";
        let ancestor = "";
        let version = 0;
        navigation.append(location, up);
        openAction({
            title: `${label} ${entries.length === 1 ? "item" : "items"}`, body: [description, navigation, folders],
            submitText: `${label} here`, submit: () => queueTransfer(entries, target, operation, location.textContent)
        });
        async function load(folder) {
            const thisVersion = ++version;
            actionSubmit.disabled = true;
            up.disabled = true;
            notify(actionError, "");
            const loading = el("li", "drive-move-empty");
            loading.append(progress.spinner("Loading folders…"));
            folders.replaceChildren(loading);
            try {
                const listing = await request(folder ? listEndpoint(folder) : "entries/?managed=1");
                if (thisVersion !== version || !folders.isConnected || !action.open) return;
                target = listing.folder?.id || "";
                const chain = listing.breadcrumbs || [];
                ancestor = chain.at(-1)?.id === target ? chain.at(-2)?.id || "" : chain.at(-1)?.id || "";
                location.textContent = folderLabels.get(target) || listing.folder?.name || "All files";
                up.disabled = !target;
                const writable = listing.can_create ?? (!listing.folder || has(listing.folder, "edit"));
                actionSubmit.disabled = !mayTransfer(entries, operation, listing.folder, writable, chain);
                const ids = new Set(entries.map((entry) => entry.id));
                const choices = listing.entries.filter((item) => item.kind === "folder" && !ids.has(item.id))
                    .sort((left, right) => nameFormat.compare(left.name, right.name));
                const foldersByName = new Map();
                for (const folder of choices) {
                    const matches = foldersByName.get(folder.name) || [];
                    matches.push(folder);
                    foldersByName.set(folder.name, matches);
                }
                folders.replaceChildren(...(choices.length ? choices.map((item) => {
                    const matches = foldersByName.get(item.name);
                    let label = item.name;
                    if (matches.length > 1) {
                        label += ` · ${item.owner} · ${sectionLabels[item.section] || "Drive"}`;
                        if (matches.some((other) => other.id !== item.id && other.owner === item.owner && other.section === item.section)) {
                            label += ` · ${formatDate(item.updated_at, true)} · ${item.id.slice(0, 8)}`;
                        }
                    }
                    folderLabels.set(item.id, label);
                    const row = el("li");
                    const button = makeButton(label, "", () => load(item.id));
                    button.prepend(itemIcon(item));
                    row.append(button);
                    return row;
                }) : [el("li", "drive-move-empty", "No subfolders here.")]));
            } catch (error) {
                if (thisVersion !== version || !folders.isConnected || !action.open) return;
                folders.replaceChildren();
                notify(actionError, error.message, true);
                up.disabled = false;
            }
        }
        load("");
    }

    function uploadFiles(files, parent, directory, { token, signal, report }, phase = "") {
        const payload = new FormData();
        for (const file of files) payload.append("files", file);
        if (parent) payload.set("parent", parent);
        if (directory) {
            payload.set("paths", JSON.stringify(directory.paths));
            if (directory.folders?.length) payload.set("folders", JSON.stringify(directory.folders));
        }
        return new Promise((resolve, reject) => {
            const upload = new XMLHttpRequest();
            const sending = `${files.length ? "Uploading files" : "Creating folders"}${phase}`;
            const abort = () => upload.abort();
            signal.addEventListener("abort", abort, { once: true });
            upload.addEventListener("loadend", () => signal.removeEventListener("abort", abort), { once: true });
            report(sending, 0);
            upload.upload.addEventListener("progress", (event) => {
                if (event.lengthComputable && event.total > 0) report(sending, Math.min(99, event.loaded / event.total * 100));
            });
            upload.upload.addEventListener("load", () => {
                report(`${files.length ? "Checking files and saving" : "Saving folders"}${phase}…`);
            });
            upload.addEventListener("load", () => {
                if (upload.status >= 200 && upload.status < 300 && upload.response?.entries) {
                    resolve(upload.response);
                } else if (upload.responseURL && new URL(upload.responseURL).pathname.endsWith("/login")) {
                    reject(new Error("Your session ended. Sign in again to continue."));
                } else {
                    const error = new Error(upload.response?.error || `The directory could not complete the upload (${upload.status}).`);
                    error.code = upload.response?.code;
                    error.status = upload.status;
                    reject(error);
                }
            });
            upload.addEventListener("error", () => reject(new DOMException("Could not connect to the directory.", "NetworkError")));
            upload.addEventListener("timeout", () => reject(new DOMException("The upload connection timed out.", "TimeoutError")));
            upload.addEventListener("abort", () => reject(signal.reason || new DOMException("The transfer was interrupted.", "AbortError")));
            upload.open("POST", new URL("upload/", api));
            upload.responseType = "json";
            upload.timeout = 15 * 60 * 1000;
            upload.setRequestHeader("Accept", "application/json");
            upload.setRequestHeader("X-CSRFToken", csrf);
            upload.setRequestHeader("X-Drive-Transfer", token);
            upload.send(payload);
        });
    }

    function chooseUpload(parent = state?.folder, folder = false) {
        dialogRevision++;
        uploadParent = parent;
        byId(folder ? "driveFolderInput" : "driveFileInput").click();
    }

    function openUpload() {
        if (!allowCreate()) return;
        const browse = makeButton("Choose files", "button button-small", () => chooseUpload());
        openAction({
            title: "Upload files",
            body: [el("p", "", "Choose one or more files from your device. Files are checked before saving."), browse],
            focus: browse
        });
    }

    function fileCount(count) {
        return `${count} ${count === 1 ? "file" : "files"}`;
    }

    function uploadPreview(items, skipInvalid = false) {
        const list = el("ul", "drive-upload-list");
        const showMore = makeButton("Show more files", "drive-quiet-button drive-upload-change", append);
        let seen = 0;
        function append() {
            const next = items.slice(seen, seen + 64);
            for (const { file, path, reason } of next) {
                const row = el("li");
                const explanation = skipInvalid && reason ? `${reason} · skipped` : reason;
                const note = el("small", reason ? "drive-error" : "", explanation || formatSize(file.size));
                row.append(itemIcon({ name: file.name, kind: "file" }), el("strong", "", path || file.name), note);
                list.append(row);
            }
            seen += next.length;
            showMore.hidden = seen >= items.length;
        }
        append();
        return [list, showMore];
    }

    function queueFolderUpload(plan, parent) {
        let completed = 0;
        let locations = new Map();
        const roots = plan.steps[0].directory.folders.filter((path) => !path.includes("/"));
        transferQueue.enqueue({
            title: `Upload ${roots.length === 1 ? roots[0] : `${roots.length} folders`}`,
            stepCount: plan.steps.length,
            runStep: (index, controls) => {
                const batch = plan.steps[index];
                const destination = batch.directory ? parent : locations.get(batch.parentPath);
                if (!batch.directory && !destination) throw new Error("A folder from this upload could not be found.");
                const phase = plan.steps.length > 1 ? ` · Batch ${index + 1} of ${plan.steps.length}` : "";
                return uploadFiles(batch.items.map(({ file }) => file), destination, batch.directory, controls, phase);
            },
            acceptStep: (response, index) => {
                if (index === 0) locations = new Map(Object.entries(response.folders || {}));
                completed += plan.steps[index].items.length;
            },
            describe: () => completed ? `${completed} of ${fileCount(plan.total)} uploaded. ` : "",
            completeMessage: () => `Folder upload completed.${plan.total ? ` ${fileCount(plan.total)} uploaded.` : ""}${plan.skipped ? ` ${fileCount(plan.skipped)} skipped.` : ""}`,
            cancelMessage: (index) => index
                ? `Upload cancelled. ${completed ? `${fileCount(completed)} already saved in Drive.` : "Folders already created stay in Drive."}`
                : "Upload cancelled.",
        });
        transferPanel.show();
    }

    function beginUpload(files, parent = state?.folder, directory = null) {
        if ((!files.length && !directory?.folders?.length) || !state || (parent && !has(parent, "edit"))) return;
        const details = el("p", "", `Destination: ${parent?.name || "All files"}. Files are checked before saving.`);
        const browse = makeButton(directory ? "Choose another folder" : "Choose different files",
            "drive-quiet-button drive-upload-change", () => chooseUpload(parent, Boolean(directory)));
        let body;
        let error;
        let submit;
        if (directory) {
            try {
                const plan = window.DriveFolderUpload.plan(files, directory, uploadLimits);
                const ready = plan.total ? fileCount(plan.total) : `${plan.folders} ${plan.folders === 1 ? "folder" : "folders"}`;
                const summary = `${ready} ready${plan.skipped ? ` · ${plan.skipped} skipped` : ""}`;
                const items = plan.all.filter(({ reason }) => reason).concat(plan.all.filter(({ reason }) => !reason));
                body = [details, el("p", "", summary), ...(items.length ? uploadPreview(items, true) : []), browse];
                if (!plan.steps.length) error = "This folder has no files that Drive can upload.";
                submit = () => queueFolderUpload(plan, parent?.id);
            } catch (problem) {
                body = [details, browse];
                error = problem.message;
            }
        } else {
            const items = files.map((file) => ({ file, reason: window.DriveFolderUpload.fileProblem(file, uploadLimits) }));
            body = [details, ...uploadPreview(items), browse];
            if (files.length > uploadLimits.files) error = `Choose up to ${uploadLimits.files} files per upload.`;
            else if (items.some(({ reason }) => reason)) error = "Choose files with supported types and sizes.";
            else if (files.reduce((bytes, file) => bytes + file.size, 0) > uploadLimits.batchBytes) error = "These files exceed the upload batch size limit.";
            submit = () => {
                transferQueue.enqueue({
                    title: `Upload ${files.length === 1 ? files[0].name : fileCount(files.length)}`,
                    stepCount: 1,
                    runStep: (_index, controls) => uploadFiles(files, parent?.id, null, controls),
                    acceptStep: () => {},
                    completeMessage: () => files.length === 1 ? "File uploaded." : `${fileCount(files.length)} uploaded.`,
                    cancelMessage: () => "Upload cancelled.",
                });
                transferPanel.show();
            };
        }
        openAction({
            title: directory ? "Upload folder" : `Upload ${fileCount(files.length)}`,
            body, submitText: "Check and upload", busyText: "Uploading…", submit,
            focus: error ? browse : actionSubmit
        });
        if (error) {
            notify(actionError, error, true);
            actionSubmit.disabled = true;
        }
    }

    async function readDroppedFolders(roots) {
        const files = [];
        const paths = [];
        const folders = [];
        async function visit(entry, parent, depth) {
            if (depth > uploadLimits.depth) throw new Error("The folder is nested too deeply to upload.");
            const path = parent ? `${parent}/${entry.name}` : entry.name;
            if (entry.isDirectory) {
                if (folders.length === uploadLimits.folders) throw new Error(`Choose up to ${uploadLimits.folders} folders per upload.`);
                folders.push(path);
                const children = entry.createReader();
                while (true) {
                    const batch = await new Promise((resolve, reject) => children.readEntries(resolve, reject));
                    if (!batch.length) return;
                    for (const child of batch) await visit(child, path, depth + 1);
                }
            } else if (entry.isFile) {
                files.push(await new Promise((resolve, reject) => entry.file(resolve, reject)));
                paths.push(path);
            }
        }
        for (const rootEntry of roots) await visit(rootEntry, "", 1);
        return { files, paths, folders };
    }

    function submitZip(ids) {
        if (!ids.length) return;
        if (ids.length > 256) {
            notify(status, "Select at most 256 items per ZIP file.", true);
            return;
        }
        // Use the browser's download stream rather than fetching a ZIP into a Blob.
        const form = el("form");
        form.hidden = true;
        form.method = "post";
        form.action = new URL("zip/", api);
        const transport = el("iframe");
        transport.name = `drive-zip-${Date.now()}-${Math.random().toString(36).slice(2)}`;
        transport.title = "ZIP download";
        transport.hidden = true;
        form.target = transport.name;
        transport.addEventListener("load", () => {
            if (transport.contentDocument?.URL !== form.action) return;
            try {
                const body = JSON.parse(transport.contentDocument.body.textContent);
                if (body.error) notify(status, body.error, true);
            } catch {
                notify(status, "The archive could not be downloaded.", true);
            }
            transport.remove();
        });
        for (const [name, value] of [["csrfmiddlewaretoken", csrf], ...ids.map((id) => ["ids", id])]) {
            const input = el("input");
            input.type = "hidden";
            input.name = name;
            input.value = value;
            form.append(input);
        }
        document.body.append(transport, form);
        notify(status, "ZIP requested. Check your browser’s downloads.");
        form.submit();
        form.remove();
        window.setTimeout(() => transport.remove(), 30 * 60 * 1000);
    }

    function permissionOptions(entry) {
        return Object.entries(permissionLabels).filter(([key]) => has(entry, key)).map(([key, label]) => {
            const checkbox = el("input");
            checkbox.type = "checkbox";
            checkbox.name = "permission";
            checkbox.value = key;
            if (key === "view") {
                checkbox.checked = true;
                checkbox.disabled = true;
            }
            const line = el("label");
            line.append(checkbox, label);
            return line;
        });
    }

    async function refreshGrants(entry) {
        const list = byId("driveShareList");
        try {
            const { shares } = await request(itemEndpoint(entry.id, "shares/"));
            if (currentShare !== entry) return;
            list.replaceChildren(...shares.map((grant) => {
                const row = el("li");
                const detail = el("div");
                detail.append(el("strong", "", grant.group ? `Group: ${grant.group}` : grant.username));
                const labels = grant.permissions.map((permission) => permissionLabels[permission] || permission);
                if (grant.expires_at) labels.push(new Date(grant.expires_at) <= new Date() ? "Expired" : `Expires ${formatDate(grant.expires_at, true)}`);
                if (grant.active === false && (!grant.expires_at || new Date(grant.expires_at) > new Date())) labels.push("Inactive");
                if (grant.granted_by) labels.push(`Granted by ${grant.granted_by}`);
                detail.append(el("small", "", labels.join(" · ")));
                row.append(detail);
                if (grant.can_revoke) {
                    const revoke = makeButton("Revoke", "drive-quiet-button", async () => {
                        revoke.disabled = true;
                        try {
                            await request(itemEndpoint(entry.id, `shares/${encodeURIComponent(grant.id)}/`), { method: "DELETE" });
                            notify(shareStatus, "Access revoked.");
                            await refreshGrants(entry);
                        } catch (error) {
                            notify(shareStatus, error.message, true);
                            revoke.disabled = false;
                        }
                    });
                    revoke.setAttribute("aria-label", `Revoke access for ${grant.username || grant.group}`);
                    row.append(revoke);
                }
                return row;
            }));
            if (!shares.length) list.append(el("li", "drive-empty-share", "No direct grants to display."));
        } catch (error) {
            if (currentShare === entry) {
                list.replaceChildren();
                notify(shareStatus, error.message, true);
            }
        }
    }

    function openShares(entry) {
        dialogRevision++;
        currentShare = entry;
        returnFocus ||= document.activeElement;
        byId("driveShareForm").reset();
        byId("driveRecipientLabel").textContent = "Username";
        byId("driveShareDescription").textContent = entry.name;
        byId("driveSharePermissions").replaceChildren(...permissionOptions(entry));
        byId("driveShareLink").value = directoryURL(entry.kind === "folder"
            ? { folder: entry.id } : { entry: entry.id }).href;
        const loading = el("li", "drive-empty-share");
        loading.append(progress.spinner("Loading access grants…"));
        byId("driveShareList").replaceChildren(loading);
        notify(shareStatus, "");
        share.showModal();
        byId("driveRecipient").focus();
        refreshGrants(entry);
    }

    function resetDrop() {
        if (dropRow) delete dropRow.dataset.dropTarget;
        dropRow = null;
        byId("driveDropOverlay").hidden = true;
    }

    function dropDestination(event, files) {
        const home = event.target.closest("[data-drive-root-drop]");
        const row = event.target.closest("[data-entry]");
        const entry = entryById(row?.dataset.entry);
        if (!home && !(entry?.kind === "folder" && has(entry, "edit"))) return null;
        if (home && !state) return null;
        if (files) return { node: home || row, entry: home ? null : entry, operation: "copy" };
        if (!dragged) return null;
        const folder = home ? null : entry;
        const preferCopy = event.ctrlKey || event.metaKey || !dragged.move;
        const operation = preferCopy ? "copy" : "move";
        if (!dragged[operation] || !mayTransfer(dragged.entries, operation, folder, true)) return null;
        return { node: home || row, entry: folder, operation };
    }

    app.addEventListener("dragover", (event) => {
        const files = event.dataTransfer.types.includes("Files");
        const target = dropDestination(event, files);
        const uploadHere = files && dropZone.contains(event.target) && !event.target.closest("[data-entry]") && allowCreate();
        if ((!dragged && !files) || (!target && !uploadHere)) { resetDrop(); return; }
        event.preventDefault();
        event.dataTransfer.dropEffect = target?.operation || "copy";
        if (dropRow !== target?.node) resetDrop();
        if (target) {
            dropRow = target.node;
            dropRow.dataset.dropTarget = target.operation;
        } else byId("driveDropOverlay").hidden = false;
    });

    app.addEventListener("dragleave", (event) => {
        if (!event.relatedTarget || !app.contains(event.relatedTarget)) resetDrop();
    });

    app.addEventListener("drop", async (event) => {
        const files = [...event.dataTransfer.files];
        const external = event.dataTransfer.types.includes("Files");
        const droppedEntries = external ? [...event.dataTransfer.items]
            .filter((item) => item.kind === "file").map((item) => item.webkitGetAsEntry?.()).filter(Boolean) : [];
        const target = dropDestination(event, external);
        const uploadHere = dropZone.contains(event.target) && !event.target.closest("[data-entry]") && allowCreate();
        const destination = target ? target.entry : state?.folder;
        resetDrop();
        if (dragged && target && !external) {
            event.preventDefault();
            queueTransfer(dragged.entries, target.entry?.id, target.operation, target.entry?.name || "All files");
        } else if (external) {
            event.preventDefault();
            if (!target && !uploadHere) return;
            if (!droppedEntries.some((entry) => entry.isDirectory)) {
                beginUpload(files, destination);
                return;
            }
            if (droppedEntries.some((entry) => !entry.isDirectory)) {
                notify(status, "Drop folders separately from individual files.", true);
                return;
            }
            const activity = progress.spinner("Reading folder contents…");
            showProgress(listProgress, activity);
            try {
                const revision = ++dialogRevision;
                const directory = await readDroppedFolders(droppedEntries);
                if (revision === dialogRevision) beginUpload(directory.files, destination, directory);
            } catch (error) {
                notify(status, error.message || "This folder could not be read.", true);
            } finally {
                if (listProgress.contains(activity)) showProgress(listProgress);
            }
        }
    });

    document.addEventListener("dragend", () => {
        dragged = null;
        resetDrop();
        rows.querySelectorAll('[data-dragging="true"]').forEach((row) => delete row.dataset.dragging);
    });

    document.addEventListener("dragover", (event) => {
        if (event.dataTransfer.types.includes("Files")) event.preventDefault();
    });
    document.addEventListener("drop", (event) => {
        if (event.dataTransfer.types.includes("Files")) event.preventDefault();
    });

    document.addEventListener("click", (event) => {
        app.querySelectorAll(".drive-item-menu[open]").forEach((menu) => {
            if (!menu.contains(event.target)) menu.open = false;
        });
    });
    app.addEventListener("click", (event) => {
        if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const link = event.target.closest("a[href]");
        if (!link || link.target || link.hasAttribute("download")) return;
        const destination = new URL(link.href);
        if (destination.origin !== root.origin || destination.pathname !== root.pathname || destination.searchParams.has("entry")) return;
        event.preventDefault();
        app.querySelectorAll(".drive-item-menu[open]").forEach((menu) => { menu.open = false; });
        navigateFolder(destination.searchParams.get("folder") || "");
    });
    window.addEventListener("popstate", () => {
        navigateFolder(new URLSearchParams(window.location.search).get("folder") || "", { historyMode: null });
    });
    document.addEventListener("keydown", (event) => {
        if (["Delete", "Backspace"].includes(event.key) && !event.repeat && !action.open && !share.open
                && app.contains(event.target) && !event.target.closest("textarea,[contenteditable],input:not([type='checkbox'])")
                && !event.ctrlKey && !event.metaKey && !event.altKey) {
            const row = entryById(event.target.closest("[data-entry]")?.dataset.entry);
            const entries = selected.size ? listed.filter((entry) => selected.has(entry.id)) : row ? [row] : [];
            if (entries.length) {
                event.preventDefault();
                if (entries.every(canDelete)) confirmDelete(entries);
                else notify(status, "You do not have permission to delete every selected item.", true);
            }
        }
        if (event.key !== "Escape" || action.open || share.open) return;
        const menu = app.querySelector(".drive-item-menu[open]");
        if (menu) {
            menu.open = false;
            menu.querySelector("summary")?.focus();
        } else if (selected.size && app.contains(event.target)) {
            clearSelection();
        }
    });

    files.addEventListener("focusout", () => { keyboardRangeAnchor = null; });
    files.addEventListener("click", (event) => {
        keyboardRangeAnchor = null;
        const id = event.target.closest("[data-entry]")?.dataset.entry;
        if (!id || event.target.closest("input, .drive-item-menu")) return;
        if (event.shiftKey || event.ctrlKey || event.metaKey) {
            event.preventDefault();
            event.stopPropagation();
            if (event.shiftKey) selectRange(id, true, !(event.ctrlKey || event.metaKey));
            else setSelected(id, !selected.has(id));
        } else if (!event.target.closest("a, button")) {
            selected.clear();
            setSelected(id, true);
            event.target.closest("[data-entry]")?.querySelector("[data-entry-check]")?.focus({ preventScroll: true });
        }
    }, true);

    files.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a" && !event.target.closest(".drive-item-menu")) {
            event.preventDefault();
            keyboardRangeAnchor = null;
            for (const entry of listed) selected.add(entry.id);
            renderSelection();
            return;
        }
        if (!event.target.matches("[data-entry-check]")) return;
        const row = event.target.closest("[data-entry]");
        const grid = fileView === "grid";
        const columns = grid ? getComputedStyle(cards).gridTemplateColumns.split(" ").length : 1;
        const offsets = { ArrowUp: -columns, ArrowDown: columns, ...(grid && { ArrowLeft: -1, ArrowRight: 1 }) };
        if (!Object.hasOwn(offsets, event.key)) return;
        const index = listed.findIndex((entry) => entry.id === row.dataset.entry);
        const next = rows.children[index + offsets[event.key]];
        const box = next?.querySelector("[data-entry-check]");
        if (!box) return;
        event.preventDefault();
        if (event.shiftKey) {
            selectionAnchor = keyboardRangeAnchor ?? row.dataset.entry;
            selectRange(box.dataset.entryCheck, true, !(event.ctrlKey || event.metaKey));
        } else selectionAnchor = next.dataset.entry;
        box.focus();
        keyboardRangeAnchor = event.shiftKey ? selectionAnchor : null;
    });

    try { setFileView(localStorage.getItem(fileViewKey)); } catch (_) { /* Keep the default view. */ }
    viewControls.addEventListener("click", (event) => {
        const control = event.target.closest("[data-drive-view]");
        if (!control || control.dataset.driveView === fileView) return;
        setFileView(control.dataset.driveView);
        try { localStorage.setItem(fileViewKey, fileView); } catch (_) { /* The current view remains usable. */ }
    });

    byId("driveNewFolder").addEventListener("click", newFolder);
    byId("driveUpload").addEventListener("click", () => chooseUpload());
    byId("driveUploadFolder").addEventListener("click", () => chooseUpload(undefined, true));
    byId("driveFileInput").addEventListener("change", (event) => {
        const files = [...event.target.files];
        event.target.value = "";
        beginUpload(files, uploadParent);
        uploadParent = undefined;
    });
    byId("driveFolderInput").addEventListener("change", (event) => {
        const files = [...event.target.files];
        event.target.value = "";
        if (files.length) beginUpload(files, uploadParent, { paths: files.map((file) => file.webkitRelativePath) });
        else notify(status, "Drag an empty folder into Drive to upload it.");
        uploadParent = undefined;
    });
    byId("driveSelectAll").addEventListener("change", (event) => {
        selected.clear();
        selectionAnchor = null;
        if (event.target.checked) listed.forEach((entry) => selected.add(entry.id));
        renderSelection();
    });
    byId("driveSelectionClear").addEventListener("click", () => {
        clearSelection();
        byId("driveSelectAll").focus();
    });
    byId("driveSelectionZip").addEventListener("click", () => submitZip([...selected]));
    byId("driveSelectionDelete").addEventListener("click", () => confirmDelete(listed.filter((entry) => selected.has(entry.id))));
    for (const [id, operation] of [["driveSelectionCopy", "copy"], ["driveSelectionMove", "move"]]) {
        byId(id).addEventListener("click", () => selectTransferDestination(listed.filter((entry) => selected.has(entry.id)), operation));
    }

    for (const dialog of [action, share]) {
        dialog.querySelectorAll("[data-drive-close]").forEach((button) => button.addEventListener("click", () => {
            if (dialog !== action || !textEditor || textEditor.mayClose()) dialog.close();
        }));
        dialog.addEventListener("close", restoreFocus);
    }
    action.addEventListener("cancel", (event) => {
        if (textEditor && !textEditor.mayClose()) event.preventDefault();
    });
    action.addEventListener("keydown", (event) => {
        if (!textEditor || !(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== "s") return;
        event.preventDefault();
        textEditor.save();
    });
    byId("driveActionForm").addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!submitAction || actionSubmit.disabled) return;
        actionSubmit.disabled = true;
        const submitted = submitAction;
        const label = actionSubmit.textContent;
        const busyText = actionSubmit.dataset.busyText || "Saving changes…";
        actionSubmit.textContent = busyText;
        const report = (element) => {
            if (submitAction === submitted && action.open) showProgress(actionProgress, element);
        };
        report(progress.spinner(busyText));
        notify(actionError, "");
        try {
            const message = await submitted(report);
            if (submitAction === submitted && action.open) action.close();
            if (message !== undefined) await refresh(message);
        } catch (error) {
            if (submitAction === submitted && action.open) notify(actionError, error.message, true);
            else notify(status, error.message, true);
        } finally {
            if (submitAction === submitted) {
                actionSubmit.disabled = false;
                actionSubmit.textContent = label;
                showProgress(actionProgress);
            }
        }
    });

    action.addEventListener("close", () => {
        if (action.open) return;
        disposeTextEditor();
        action.classList.remove("drive-preview-dialog");
        actionBody.replaceChildren();
        showProgress(actionProgress);
    });

    share.addEventListener("close", () => { currentShare = null; });
    byId("driveRecipientKind").addEventListener("change", (event) => {
        byId("driveRecipientLabel").textContent = event.target.value === "group" ? "Group name" : "Username";
    });
    byId("driveCopyShareLink").addEventListener("click", async () => {
        const link = byId("driveShareLink");
        try {
            await navigator.clipboard.writeText(link.value);
            notify(shareStatus, "Link copied.");
        } catch {
            link.select();
            notify(shareStatus, "Press Ctrl+C or Command+C to copy the link.");
        }
    });
    byId("driveShareForm").addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!currentShare) return;
        const entry = currentShare;
        const button = byId("driveShareSubmit");
        const expiration = byId("driveShareExpiry").value;
        const expires = expiration ? new Date(expiration) : null;
        if (expires && (!Number.isFinite(expires.getTime()) || expires <= new Date())) {
            notify(shareStatus, "Choose a future expiration time.", true);
            return;
        }
        const recipientField = byId("driveRecipient");
        const recipient = recipientField.value.trim();
        if (!recipient) { notify(shareStatus, "Enter a user or group name.", true); return; }
        button.disabled = true;
        const activity = progress.spinner("Granting access…");
        activity.removeAttribute("role");
        shareStatus.replaceChildren(activity);
        const permissions = [...event.currentTarget.querySelectorAll('[name="permission"]:checked')].map((control) => control.value);
        try {
            await request(itemEndpoint(entry.id, "shares/"), { method: "POST", data: {
                [byId("driveRecipientKind").value]: recipient, permissions, expires_at: expires?.toISOString() ?? null
            } });
            if (currentShare !== entry) return;
            recipientField.value = "";
            notify(shareStatus, "Access granted.");
            await refreshGrants(entry);
        } catch (error) {
            if (currentShare === entry) notify(shareStatus, error.message, true);
        } finally {
            button.disabled = false;
        }
    });

    (async () => {
        await refresh();
        const id = params.get("entry");
        if (!id) {
            if (params.get("upload") === "1") openUpload();
            return;
        }
        try {
            const entry = await request(itemEndpoint(id));
            if (entry.kind === "folder") navigateFolder(entry.id, { historyMode: "replaceState" });
            else openEntryDetails(entry);
        } catch (error) {
            notify(status, error.message, true);
        }
    })();
})();
