(() => {
    const dialog = document.getElementById("driveDocumentDialog");
    if (!dialog) return;
    const form = document.getElementById("driveDocumentForm");
    const api = new URL(dialog.dataset.api, location.href);
    const entries = document.getElementById("driveDocumentEntries");
    const path = document.getElementById("driveDocumentLocation");
    const up = document.getElementById("driveDocumentUp");
    const name = document.getElementById("driveDocumentName");
    const save = document.getElementById("driveDocumentSave");
    const replace = document.getElementById("driveDocumentReplace");
    const status = document.getElementById("driveDocumentStatus");
    const csrf = form.querySelector('input[name="csrfmiddlewaretoken"]').value;
    let session = null;
    let sequence = 0;
    let pending = false;

    function showStatus(message, error = false) {
        status.textContent = message;
        status.classList.toggle("is-error", error);
    }

    function showBusy(message) {
        const activity = window.DriveProgress?.spinner(message);
        if (!activity) {
            showStatus(message);
            return;
        }
        activity.removeAttribute("role");
        status.replaceChildren(activity);
        status.classList.remove("is-error");
    }

    async function request(url, method = "GET", payload = null) {
        const response = await fetch(url, {
            method, credentials: "same-origin",
            headers: payload ? { "Content-Type": "application/json", "X-CSRFToken": csrf } : {},
            body: payload ? JSON.stringify(payload) : undefined
        });
        let data;
        try { data = await response.json(); }
        catch (_) { throw new Error("The Drive session could not be read. Sign in again and retry."); }
        if (!response.ok) throw new Error(data.error || data.detail || "Drive could not complete this action.");
        return data;
    }

    const entryUrl = (id, action = "") => new URL(`${encodeURIComponent(id)}/${action}`, api);
    async function openFile(id, kind) {
        if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) throw new Error("This Drive link is invalid.");
        const file = await request(entryUrl(id, "text/"));
        if (file.kind !== kind) throw new Error("This file cannot be opened in this editor.");
        return file;
    }

    function setBusy(busy) {
        pending = busy;
        document.getElementById("closeDriveDocument").disabled = busy;
        actionState();
    }

    function actionState() {
        const canSave = session?.mode === "save";
        save.hidden = !canSave || session?.allowCopy === false;
        save.disabled = pending || !session?.ready || !session.canCreate;
        replace.hidden = !canSave || !session?.update;
        replace.disabled = pending;
        up.disabled = pending || !session?.ready || !session.folder;
    }

    async function list(folderId = null, defaultFolder = "") {
        const current = session;
        const attempt = ++sequence;
        current.ready = false;
        entries.replaceChildren();
        actionState();
        showBusy("Reading folder…");
        const url = new URL(api);
        if (folderId) url.searchParams.set("folder", folderId);
        else url.searchParams.set("managed", "1");
        if (current.mode === "open") url.searchParams.set("kind", current.kind);
        try {
            const data = await request(url);
            if (attempt !== sequence || current !== session || !dialog.open) return;
            if (defaultFolder && data.defaults?.[defaultFolder]) return list(data.defaults[defaultFolder]);
            current.folder = data.folder;
            current.upId = (data.breadcrumbs || []).at(-2)?.id || null;
            current.ready = true;
            current.canCreate = data.can_create;
            const folders = (data.breadcrumbs || []).map((crumb) => crumb.name).filter(Boolean);
            path.textContent = ["Drive", ...folders].join(" / ");
            for (const item of data.entries) {
                if (item.kind !== "folder") {
                    if (current.mode === "save" || (current.mode === "open" && item.kind !== current.kind)) continue;
                    if (current.mode === "pick" && (!item.permissions?.includes("download")
                        || !current.extensions.some((extension) => item.name.toLowerCase().endsWith(extension)))) continue;
                }
                const row = document.createElement("li");
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = (item.kind === "folder" ? "▣  " : "▤  ") + item.name;
                button.addEventListener("click", () => {
                    if (pending) return;
                    if (item.kind === "folder") list(item.id);
                    else choose(item, current);
                });
                row.append(button);
                entries.append(row);
            }
            if (!entries.childElementCount) {
                const empty = document.createElement("li");
                empty.className = "drive-picker-empty";
                empty.textContent = current.mode === "save" ? "No subfolders." : "No matching files in this folder.";
                entries.append(empty);
            }
            showStatus("");
        } catch (error) {
            if (attempt === sequence) showStatus(error.message, true);
        } finally {
            if (attempt === sequence) actionState();
        }
    }

    async function choose(entry, current) {
        setBusy(true);
        showBusy("Opening file…");
        try {
            const file = current.mode === "pick" ? entry : await openFile(entry.id, current.kind);
            await current.onOpen(file);
            dialog.close();
        } catch (error) { showStatus(error.message, true); }
        finally { setBusy(false); }
    }

    async function saveDocument(update = false) {
        const current = session;
        if (!current || pending || current.mode !== "save") return;
        if (update ? !current.update : !current.ready || save.disabled || current.allowCopy === false) return;
        let filename = name.value.trim();
        if (!update && !filename) {
            showStatus("Enter a file name.", true);
            name.focus();
            return;
        }
        const allowedExtensions = current.extensions || [current.extension];
        if (filename && current.extension && !allowedExtensions.some((suffix) => filename.toLowerCase().endsWith(suffix))) {
            filename += current.extension;
        }
        setBusy(true);
        showBusy("Saving to Drive…");
        try {
            const document = current.read();
            const payload = { content: document.content, dialect: document.dialect };
            const data = update
                ? await request(entryUrl(current.update), "PATCH", { ...payload, expected_updated_at: current.version })
                : await request(api, "POST", { ...payload, name: filename, parent: current.folder?.id || null,
                    kind: current.kind });
            await current.onSave?.(data.entry || data);
            dialog.close();
        } catch (error) { showStatus(error.message, true); }
        finally { setBusy(false); }
    }

    up.addEventListener("click", () => list(session.upId));
    form.addEventListener("submit", (event) => { event.preventDefault(); saveDocument(); });
    replace.addEventListener("click", () => saveDocument(true));
    document.getElementById("closeDriveDocument").addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", (event) => { if (pending) event.preventDefault(); });
    dialog.addEventListener("close", () => { sequence += 1; session = null; });

    window.QueryCanvasDrive = {
        openFile,
        show(options) {
            if (dialog.open || pending) return;
            session = { ...options, folder: null, ready: false };
            document.getElementById("driveDocumentTitle").textContent = options.mode === "save" ? "Save to Drive" : "Open from Drive";
            document.getElementById("driveDocumentSaveFields").hidden = options.mode !== "save";
            name.value = options.filename || "";
            path.textContent = "Drive";
            dialog.showModal();
            const defaultFolder = options.kind === "sql" ? "queries" : "user_data";
            list(options.folderId || null, options.folderId ? "" : defaultFolder);
            if (options.mode === "save") name.focus();
        }
    };
})();
