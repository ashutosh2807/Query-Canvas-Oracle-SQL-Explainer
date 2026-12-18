(() => {
    const sql = document.getElementById("sql") || document.getElementById("editableSqlQuery");
    if (!sql) return;
    const sqlReport = document.getElementById("saveAnalyzedQueryToDrive");
    const sourcePanel = sql.closest("details");
    const dialect = sql.form.elements.namedItem("dialect");
    const status = document.getElementById("queryDriveStatus");
    const drive = window.QueryCanvasDrive;
    const saveToDriveButton = sqlReport || document.getElementById("saveQueryToDrive");
    const saveDiagram = document.getElementById("saveAnalyzedDiagramToDrive");
    const browserSave = document.getElementById("saveQuery");
    const sourceId = sql.form.elements.namedItem("drive_sql_file");
    const sourceVersion = sql.form.elements.namedItem("drive_sql_version");
    let activeFile = null;
    let loadingFile = false;

    const metadataControl = sql.form.querySelector("[data-oracle-metadata]");
    if (metadataControl) {
        const profile = metadataControl.querySelector("select");
        const syncMetadataControl = () => {
            const enabled = dialect.value === "oracle";
            metadataControl.hidden = profile.disabled = !enabled;
        };
        dialect.addEventListener("change", syncMetadataControl);
        syncMetadataControl();
    }

    function useDriveFile(file, version = file?.updated_at || "") {
        activeFile = file;
        if (sourceId) sourceId.value = file?.id || "";
        if (sourceVersion) sourceVersion.value = version;
        if (!sourcePanel && drive) {
            const url = new URL(location.href);
            if (file) url.searchParams.set("file", file.id);
            else url.searchParams.delete("file");
            history.replaceState(null, "", url);
        }
        updatePolicyControls();
    }

    function announce(text, error = false) {
        if (sourcePanel) sourcePanel.open = true;
        status.textContent = text;
        status.classList.toggle("is-error", error);
    }

    function fill(file) {
        if (sourcePanel) sourcePanel.open = true;
        sql.value = file.content;
        sql.dispatchEvent(new Event("input", { bubbles: true }));
        if (file.dialect && (!dialect.options || [...dialect.options].some((option) => option.value === file.dialect))) {
            dialect.value = file.dialect;
            dialect.dispatchEvent(new Event("change", { bubbles: true }));
        }
        sql.focus();
    }

    function openDriveFile(file) {
        useDriveFile(file);
        fill(file);
        announce(`Opened ${file.name} from Drive.`);
    }

    const canCopy = () => !activeFile || activeFile.permissions?.includes("download") === true;
    const canUpdate = () => activeFile?.permissions?.includes("edit") && Boolean(sourceVersion?.value);

    function updatePolicyControls() {
        if (browserSave) browserSave.disabled = loadingFile || !canCopy();
        if (saveToDriveButton) saveToDriveButton.disabled = loadingFile || (!canUpdate() && !canCopy());
        if (saveDiagram) saveDiagram.disabled = loadingFile || !canCopy();
    }

    function saveToDrive() {
        if (!sql.value.trim()) {
            announce("Enter SQL before saving.", true);
            sql.focus();
            return;
        }
        drive.show({
            mode: "save", kind: "sql", extension: ".sql",
            filename: activeFile?.name || "query.sql", folderId: activeFile?.parent,
            update: canUpdate() ? activeFile.id : null,
            version: sourceVersion?.value,
            allowCopy: canCopy(),
            read: () => ({ content: sql.value, dialect: dialect.value }),
            onSave(file) { useDriveFile(file); announce(`Saved ${file.name} to Drive.`); }
        });
    }

    if (drive) {
        saveToDriveButton?.addEventListener("click", saveToDrive);
        document.getElementById("openQueryFromDrive")?.addEventListener("click", () => drive.show({
            mode: "open", kind: "sql", onOpen: openDriveFile
        }));
        const fileId = sourcePanel ? sourceId?.value : new URLSearchParams(location.search).get("file");
        const version = sourceVersion?.value;
        if (fileId) {
            loadingFile = true;
            updatePolicyControls();
            drive.openFile(fileId, "sql").then((file) => {
                if (activeFile) return;
                if (sourcePanel) {
                    if (sourceId?.value === fileId) useDriveFile(file, version);
                } else if (new URLSearchParams(location.search).get("file") === fileId) {
                    openDriveFile(file);
                }
            }).catch((error) => announce(error.message, true)).finally(() => {
                loadingFile = false;
                updatePolicyControls();
            });
        }
    }

    const localFile = document.getElementById("localSqlFile");
    document.getElementById("openLocalSql")?.addEventListener("click", () => localFile.click());
    localFile?.addEventListener("change", async () => {
        const file = localFile.files[0];
        localFile.value = "";
        if (!file) return;
        try {
            if (file.size > 400000) throw new Error("Choose a SQL file with at most 100,000 characters.");
            const content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
            if (!content.trim() || content.includes("\0") || content.length > 100000) {
                throw new Error("Choose a nonempty UTF-8 SQL file with at most 100,000 characters.");
            }
            useDriveFile(null);
            fill({ content });
            announce(`Opened ${file.name}. Choose Save to Drive to keep a server copy when signed in.`);
        } catch (error) { announce(error.message, true); }
    });
    document.getElementById("loadQuery")?.addEventListener("click", () => useDriveFile(null));
})();
