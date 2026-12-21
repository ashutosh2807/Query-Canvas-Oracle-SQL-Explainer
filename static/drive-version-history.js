window.createDriveVersionHistory = function ({ entry, request, itemEndpoint, onBack, el, makeButton, previews, dateFormat }) {
    const panel = el("section", "drive-version-history");
    panel.setAttribute("aria-label", `Versions of ${entry.name}`);
    const toolbar = el("div", "drive-version-toolbar");
    const retention = el("p", "drive-version-note");
    const listing = el("div", "drive-version-list");
    const details = el("div", "drive-version-details");
    const versionButtons = [];
    const button = (label, work) => makeButton(label, "button button-outline button-small", work);
    const endpoint = itemEndpoint(entry.id, "versions/");
    const progress = window.DriveProgress;
    const graphHistory = entry.kind === "diagram" && window.QueryCanvasGraphComparison;
    const views = graphHistory
        ? [["graph", "Graph changes"], ["diff", "Source changes"], ["text", "Saved text"]]
        : [["diff", "Changes"], ["text", "Saved text"]];
    const snapshots = new Map();
    let versionPage;
    let selection = null;
    let pageRequest = 0;
    let detailRequest = 0;

    const back = button("Back to preview", onBack);
    toolbar.append(back, retention);
    panel.append(toolbar, listing, details);

    function versionEndpoint(version) {
        return `${endpoint}${encodeURIComponent(version.id)}/`;
    }

    async function snapshot(version) {
        if (snapshots.has(version.id)) return snapshots.get(version.id);
        const saved = await request(versionEndpoint(version));
        // Large diagrams stay eligible for comparison without occupying the cache.
        if (saved.content.length <= 4 * 1024 * 1024) {
            if (snapshots.size >= 2) snapshots.delete(snapshots.keys().next().value);
            snapshots.set(version.id, saved);
        }
        return saved;
    }

    async function precedingVersion(version) {
        const page = versionPage;
        const previousNumber = version.number - 1;
        const previous = page.versions.find((item) => item.number === previousNumber);
        if (previous || previousNumber < 1 || page.page >= page.pages) return previous;
        const older = await request(`${endpoint}?page=${page.page + 1}`);
        return older.versions.find((item) => item.number === previousNumber);
    }

    function diffRows(hunks) {
        const wrap = el("div", "drive-version-diff");
        wrap.tabIndex = 0;
        wrap.setAttribute("role", "region");
        wrap.setAttribute("aria-label", "Line-by-line changes");
        const table = el("table");
        const heading = table.createTHead().insertRow();
        for (const title of ["Before", "After", "Change"]) {
            const field = el("th", "", title);
            field.scope = "col";
            heading.append(field);
        }
        const body = table.createTBody();
        hunks.forEach((hunk, index) => {
            if (index) {
                const separator = body.insertRow();
                separator.className = "drive-version-gap";
                const cell = separator.insertCell();
                cell.colSpan = 3;
                cell.textContent = "…";
            }
            for (const line of hunk.rows) {
                const row = body.insertRow();
                row.dataset.change = line.kind;
                row.insertCell().textContent = line.old_line ?? "";
                row.insertCell().textContent = line.new_line ?? "";
                const content = row.insertCell();
                const marker = el("span", "drive-diff-marker", { add: "+", remove: "−", context: " " }[line.kind]);
                if (line.kind !== "context") {
                    const label = line.kind === "add" ? "Added" : "Removed";
                    marker.title = label;
                    marker.setAttribute("aria-label", label);
                }
                content.append(marker, el("code", "", line.text));
                if (line.no_newline) content.append(el("span", "drive-version-eol", "No final newline"));
                else if (line.line_ending === "crlf" || line.line_ending === "cr") {
                    content.append(el("span", "drive-version-eol", line.line_ending.toUpperCase()));
                }
            }
        });
        wrap.append(table);
        return wrap;
    }

    async function show(version, view = views[0][0], focusView = false) {
        const attempt = ++detailRequest;
        selection = version;
        for (const control of versionButtons) {
            control.setAttribute("aria-pressed", String(control.dataset.version === String(version.id)));
        }
        const title = el("h3", "", `Version ${version.number}`);
        if (version.available === false) {
            details.replaceChildren(title, el("p", "drive-version-note", "The saved contents of this version are unavailable."));
            return;
        }
        let previous;
        try {
            if (view !== "text") previous = await precedingVersion(version);
        } catch (error) {
            if (attempt !== detailRequest || !panel.isConnected) return;
            details.replaceChildren(title, el("p", "drive-error", error.message),
                button("Retry", () => show(version, view)), button("Saved text", () => show(version, "text")));
            return;
        }
        if (attempt !== detailRequest || !panel.isConnected) return;
        const missingPrevious = previous?.available === false;
        if (missingPrevious) view = "text";
        const controls = el("div", "drive-version-tabs");
        for (const [key, label] of views) {
            const control = button(label, () => {
                if (key !== view) show(version, key, true);
            });
            control.setAttribute("aria-pressed", String(key === view));
            control.disabled = missingPrevious && key !== "text";
            controls.append(control);
        }
        const output = el("div", "drive-version-result");
        output.replaceChildren(progress.spinner(view === "text" ? "Opening saved text…" : "Comparing versions…"));
        details.replaceChildren(title, controls, output);
        if (missingPrevious) controls.after(el("p", "drive-version-note",
            `Version ${version.number - 1} is unavailable for comparison. Showing the saved text.`));
        if (focusView) controls.querySelector('[aria-pressed="true"]').focus();
        try {
            if (view === "graph") {
                if (!previous) {
                    output.replaceChildren(el("p", "drive-version-note", "This is the earliest available version."));
                    return;
                }
                const [before, after] = await Promise.all([snapshot(previous), snapshot(version)]);
                if (attempt !== detailRequest || !panel.isConnected) return;
                output.replaceChildren(graphHistory.render(before.content, after.content, {
                    beforeLabel: `Version ${previous.number}`,
                    afterLabel: `Version ${version.number}`,
                }));
                return;
            }
            const result = view === "diff" ? await request(versionEndpoint(version) + "diff/") : await snapshot(version);
            if (attempt !== detailRequest || !panel.isConnected) return;
            output.replaceChildren();
            if (view === "text") {
                const snapshot = result.content;
                const sample = snapshot.slice(0, 131072);
                const notice = el("div", "drive-version-note");
                output.append(button("Copy saved text", () => previews.copy(snapshot, notice)), notice, previews.numberedText(sample));
                if (sample.length < snapshot.length) output.append(el("p", "drive-version-note", "Showing the beginning of the saved text."));
                return;
            }
            const diff = result.diff || result;
            if (result.previous === null) {
                output.append(el("p", "drive-version-note", "This is the earliest available version."));
                return;
            }
            if (result.previous?.number) output.append(el("p", "drive-version-note", `Compared with version ${result.previous.number}.`));
            if (diff.unavailable_reason) {
                output.append(el("p", "drive-version-note", diff.unavailable_reason));
                return;
            }
            if (diff.identical) output.append(el("p", "drive-version-note", "No text changes."));
            if (diff.hunks?.length) output.append(diffRows(diff.hunks));
            if (diff.truncated) output.append(el("p", "drive-version-note",
                "This comparison reached the display limits. Choose Saved text to read the version."));
        } catch (error) {
            if (attempt !== detailRequest || !panel.isConnected) return;
            output.replaceChildren(el("p", "drive-error", error.message), button("Retry", () => show(version, view)));
        }
    }

    async function load(page = 1) {
        const attempt = ++pageRequest;
        detailRequest++;
        listing.replaceChildren(progress.spinner("Loading version history…"));
        details.replaceChildren();
        try {
            const result = await request(`${endpoint}?page=${page}`);
            if (attempt !== pageRequest || !panel.isConnected) return;
            versionPage = result;
            retention.textContent = `Up to ${result.max_versions} versions per file, subject to the owner's history storage limit.`;
            const list = el("ul");
            versionButtons.length = 0;
            for (const [index, version] of result.versions.entries()) {
                const label = result.page === 1 && index === 0 ? `Version ${version.number} · Current` : `Version ${version.number}`;
                const control = makeButton("", "drive-version-item", () => show(version));
                control.dataset.version = version.id;
                const summary = el("strong", "", version.available === false ? label + " · Unavailable" : label);
                const meta = el("span", "", `${version.author || "Author unavailable"} · ${dateFormat.format(new Date(version.created_at))}`);
                control.append(summary, meta);
                const row = el("li");
                row.append(control);
                list.append(row);
                versionButtons.push(control);
            }
            const pages = el("div", "drive-version-paging");
            const newer = button("Newer", () => load(result.page - 1));
            const older = button("Older", () => load(result.page + 1));
            newer.disabled = result.page <= 1;
            older.disabled = result.page >= result.pages;
            if (result.pages > 1) pages.append(newer, el("span", "", `Page ${result.page} of ${result.pages}`), older);
            if (result.versions.length) {
                listing.replaceChildren(list, pages);
                show(result.versions.find((version) => version.id === selection?.id) || result.versions[0]);
            } else {
                listing.replaceChildren(el("p", "drive-version-note", "Saved versions will appear here after the first edit."));
            }
        } catch (error) {
            if (attempt !== pageRequest || !panel.isConnected) return;
            listing.replaceChildren(el("p", "drive-error", error.message), button("Retry", () => load(page)));
        }
    }

    return { panel, start: load, back };
};
