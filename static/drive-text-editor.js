window.createDriveTextEditor = function ({ entry, load, save, maxRecoveryBytes, onSaved, onPreview, onHistory, el, makeButton }) {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    const panel = el("section", "drive-text-editor");
    panel.setAttribute("aria-label", `Edit ${entry.name}`);
    const bar = el("div", "drive-text-editor-toolbar");
    const notice = el("p", "drive-text-editor-status");
    notice.setAttribute("role", "status");
    notice.setAttribute("aria-atomic", "true");
    const preference = el("p", "drive-text-editor-preference");
    const editArea = el("div");
    editArea.hidden = true;
    const editor = el("textarea", "drive-editable-text");
    editor.id = "driveEditableText";
    editor.setAttribute("aria-label", "File contents");
    editor.setAttribute("aria-describedby", "driveTextEditorPreference");
    editor.setAttribute("data-line-numbers", "");
    editor.setAttribute("wrap", "off");
    editor.spellcheck = false;
    editor.disabled = true;
    preference.id = "driveTextEditorPreference";
    const recoveryInput = el("input");
    recoveryInput.type = "file";
    recoveryInput.hidden = true;
    recoveryInput.setAttribute("aria-label", "Recovery file");

    const style = "button button-outline button-small";
    const saveButton = makeButton("Save", "button button-small", () => saveChanges());
    const previewButton = makeButton("Preview", style, () => { if (mayClose()) onPreview(current); });
    const historyButton = makeButton("Version history", style, () => { if (mayClose()) onHistory(current); });
    const reloadButton = makeButton("Reload saved version", style, () => { if (mayClose()) loadCurrent(); });
    const selectButton = makeButton("Select edits", style, () => { editor.focus(); editor.select(); });
    const retryButton = makeButton("Retry", style, () => loadCurrent());
    const recoverButton = makeButton("Recover from file", style, () => recoveryInput.click());
    saveButton.setAttribute("aria-keyshortcuts", "Control+S Meta+S");
    saveButton.disabled = true;
    reloadButton.hidden = selectButton.hidden = retryButton.hidden = recoverButton.hidden = true;
    bar.append(saveButton, previewButton, historyButton, reloadButton, selectButton, retryButton, recoverButton, notice);
    editArea.append(editor);
    panel.append(bar, preference, editArea, recoveryInput);

    let current = entry;
    let baseline = "";
    let newline = "\n";
    let bom = false;
    let canSave = true;
    let maxBytes = 0;
    let mode = "off";
    let delay = 1000;
    let ready = false;
    let loading = false;
    let saving = false;
    let queued = false;
    let conflicted = false;
    let loadError = null;
    let timer = 0;
    let detachLineNumbers;

    function dirty() {
        return ready && editor.value !== baseline;
    }

    function indicate(message, error = false) {
        notice.replaceChildren(message);
        notice.classList.toggle("drive-error", error);
    }

    function warnOnLeave(event) {
        event.preventDefault();
        event.returnValue = true;
    }

    function controls() {
        const pendingChanges = dirty();
        saveButton.disabled = !pendingChanges || !canSave || saving || loading || conflicted;
        reloadButton.hidden = !conflicted;
        selectButton.hidden = !conflicted;
        retryButton.hidden = !loadError || ready;
        recoverButton.hidden = loadError?.code !== "blob_missing" || ready || !current.permissions?.includes("edit");
        retryButton.disabled = recoverButton.disabled = loading || saving;
        if (pendingChanges || saving) window.addEventListener("beforeunload", warnOnLeave);
        else window.removeEventListener("beforeunload", warnOnLeave);
    }

    function cancelTimer() {
        clearTimeout(timer);
        timer = 0;
    }

    function schedule() {
        cancelTimer();
        if (mode === "after_delay" && canSave && dirty() && !conflicted) timer = setTimeout(saveChanges, delay);
    }

    async function loadCurrent() {
        cancelTimer();
        loading = true;
        editor.disabled = true;
        indicate(window.DriveProgress.spinner("Opening file…"));
        controls();
        try {
            const file = await load();
            if (controller.signal.aborted) return;
            current = file;
            const content = file.content;
            newline = "\n";
            if (content.includes("\r")) {
                if (!content.includes("\n")) newline = "\r";
                else if (!/[\r\n]/.test(content.replaceAll("\r\n", ""))) newline = "\r\n";
            }
            bom = file.utf8_bom === true;
            maxBytes = file.max_bytes;
            mode = file.editor_preferences?.mode || "off";
            delay = file.editor_preferences?.delay_ms || 1000;
            canSave = file.permissions?.includes("edit") === true;
            preference.textContent = ({
                off: "Autosave off · Ctrl+S or Command+S to save",
                after_delay: `Autosave after ${delay / 1000}s of inactivity`,
                on_focus_change: "Autosave when you leave the text field",
                on_window_change: "Autosave when you switch browser tabs or windows",
            })[mode];
            editor.value = content;
            baseline = editor.value;
            conflicted = false;
            ready = true;
            loadError = null;
            editArea.hidden = false;
            editor.disabled = false;
            editor.readOnly = !canSave;
            // Assigning textarea.value leaves the caret at the end. Focusing
            // it there can hide the source above a run of trailing blank lines.
            editor.setSelectionRange(0, 0);
            editor.focus({ preventScroll: true });
            editor.scrollTo({ top: 0, left: 0, behavior: "instant" });
            editor.dispatchEvent(new Event("input"));
            indicate(canSave ? "" : "You have read-only access.");
        } catch (error) {
            if (!controller.signal.aborted) {
                loadError = error;
                editor.disabled = !ready;
                indicate(error.message, true);
                if (!ready && error.code === "blob_missing") {
                    preference.textContent = current.permissions?.includes("edit")
                        ? "If you have a local copy, recover it as a new revision of this file."
                        : "Ask the file owner to restore a copy.";
                }
            }
        } finally {
            loading = false;
            if (!controller.signal.aborted) {
                controls();
                if (!retryButton.hidden && !retryButton.disabled) retryButton.focus({ preventScroll: true });
            }
        }
    }

    async function recoverFromFile() {
        const file = recoveryInput.files[0];
        recoveryInput.value = "";
        if (!file || recoverButton.hidden || recoverButton.disabled) return;
        if (file.size > maxRecoveryBytes) {
            indicate("This file exceeds the editor size limit.", true);
            return;
        }
        if (!window.confirm(`Save “${file.name}” as a new revision of “${current.name}”?`)) return;
        saving = true;
        controls();
        indicate(window.DriveProgress.spinner("Recovering file…"));
        try {
            const bytes = await file.arrayBuffer();
            if (controller.signal.aborted) return;
            let content;
            try {
                content = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
            } catch {
                throw new Error("Choose a UTF-8 text file.");
            }
            current = await save({ content, expected_updated_at: current.updated_at });
            if (controller.signal.aborted) return;
            onSaved(current);
            await loadCurrent();
            if (ready) indicate("Saved as a new revision");
        } catch (error) {
            if (!controller.signal.aborted) indicate(error.code === "version_conflict"
                ? "A newer revision exists. Reopen the file before recovering it." : error.message, true);
        } finally {
            saving = false;
            if (!controller.signal.aborted) controls();
        }
    }

    async function saveChanges() {
        cancelTimer();
        if (!ready || !canSave || conflicted || loading) return;
        if (saving) {
            queued = true;
            return;
        }
        if (!dirty()) return;
        const snapshot = editor.value;
        const content = (bom ? "\uFEFF" : "") + (newline === "\n" ? snapshot : snapshot.replaceAll("\n", newline));
        if (maxBytes && new TextEncoder().encode(content).length > maxBytes) {
            indicate(`This file exceeds the editor limit of ${(maxBytes / 1024 ** 2).toLocaleString()} MiB.`, true);
            return;
        }
        queued = false;
        saving = true;
        controls();
        indicate(window.DriveProgress.spinner("Saving changes…"));
        let committed = false;
        try {
            current = await save({ content, expected_updated_at: current.updated_at });
            if (controller.signal.aborted) return;
            baseline = snapshot;
            committed = true;
            onSaved(current);
            indicate(dirty() ? "Unsaved changes" : "Saved");
        } catch (error) {
            if (controller.signal.aborted) return;
            conflicted = error.code === "version_conflict";
            indicate(conflicted
                ? "A newer version is saved in Drive. Copy your edits before reloading it."
                : error.message, true);
        } finally {
            saving = false;
            if (!controller.signal.aborted) {
                controls();
                if (queued && editor.value !== snapshot && !conflicted) saveChanges();
                else if (committed && !timer) schedule();
            }
        }
    }

    function mayClose() {
        if (saving) {
            indicate("Wait for saving to finish before closing.");
            return false;
        }
        return !dirty() || window.confirm("Discard your unsaved edits?");
    }

    editor.addEventListener("input", () => {
        controls();
        if (!ready || !canSave) return;
        if (!saving && !conflicted) indicate(dirty() ? "Unsaved changes" : "");
        schedule();
    }, options);
    editor.addEventListener("blur", () => {
        if (mode === "on_focus_change") saveChanges();
    }, options);
    recoveryInput.addEventListener("change", recoverFromFile, options);
    function saveOnWindowChange() {
        if (mode === "on_window_change") saveChanges();
    }
    window.addEventListener("blur", saveOnWindowChange, options);
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) saveOnWindowChange();
    }, options);

    return {
        panel, mayClose, save: saveChanges,
        start() {
            detachLineNumbers = window.QueryCanvasLineNumbers.attach(editor);
            loadCurrent();
        },
        dispose() {
            cancelTimer();
            controller.abort();
            detachLineNumbers?.();
            window.removeEventListener("beforeunload", warnOnLeave);
        },
    };
};
