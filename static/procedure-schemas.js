(() => {
    "use strict";

    const byId = (id) => document.getElementById(id);
    const picker = byId("procedureSchemaPicker");
    if (!picker) return;
    const profile = byId("procedureOracleProfile");
    const choose = byId("procedureChooseSchemas");
    const search = byId("procedureSchemaSearch");
    const options = byId("procedureSchemaOptions");
    const message = byId("procedureSchemaMessage");
    const tags = byId("procedureSchemaTags");
    const selectAll = byId("procedureSelectAllSchemas");
    const systemToggle = byId("procedureSystemSchemas");
    let includeSystem = false;
    let systems = new Set();
    const clear = byId("procedureClearSchemas");
    const apply = byId("procedureApplySchemas");
    const reload = byId("procedureReloadSchemas");
    const previousPage = byId("procedureSchemaPrevious");
    const nextPage = byId("procedureSchemaNext");
    const pageSize = 150;
    const user = byId("procedureWorkbench").dataset.workspaceKey;
    const storageKey = () => `querycanvas.procedure-schemas.v1.${user}.${profile.value}`;
    const schemaLists = new Map();
    let selection = [];
    let allSelected = false;
    let draft = new Set();
    let draftAll = false;
    let visible = [];
    let page = 0;
    let current = "";
    let pending;

    function displaySelection() {
        const label = allSelected ? `All schemas (${selection.length})`
            : selection.length > 3 ? `${selection.length} schemas selected` : selection.join(", ") || "Choose schemas";
        byId("procedureChosenSchemas").textContent = label;
        choose.title = label;
    }

    function restore() {
        selection = [];
        allSelected = false;
        includeSystem = false;
        try {
            const saved = JSON.parse(localStorage.getItem(storageKey()));
            // Older workspaces stored the array of names directly.
            const names = Array.isArray(saved) ? saved : saved?.names;
            if (Array.isArray(names) && names.length && names.every(name => typeof name === "string" && name)) {
                selection = [...new Set(names)];
                allSelected = saved.allSelected === true;
                includeSystem = saved.includeSystem === true;
            }
        } catch (_) { /* The picker also works without browser storage. */ }
        displaySelection();
    }

    function updateSelection() {
        for (const input of options.querySelectorAll("input")) {
            input.checked = draft.has(input.value);
        }
        byId("procedureSchemaCount").textContent = visible.length
            ? `${draft.size} of ${visible.length} selected` : `${draft.size} selected`;
        selectAll.disabled = !visible.length || draftAll;
        clear.disabled = apply.disabled = !draft.size || !visible.length;
        tags.replaceChildren();
        if (draftAll || !visible.length) return;
        // Keep both the search results and the tag list small, even when
        // selecting every owner except a handful on a very large database.
        for (const name of draft) {
            if (tags.childElementCount === 4) {
                tags.append(`+${draft.size - 4} more`);
                break;
            }
            const tag = document.createElement("button");
            tag.type = "button";
            tag.textContent = name + " ×";
            tag.setAttribute("aria-label", "Remove " + name);
            tag.addEventListener("click", () => {
                draft.delete(name);
                updateSelection();
                search.focus();
            });
            tags.append(tag);
        }
    }

    function renderOptions() {
        const term = search.value.trim().toLowerCase();
        const matches = term ? visible.filter(name => name.toLowerCase().includes(term)) : visible;
        const pages = Math.ceil(matches.length / pageSize);
        byId("procedureSchemaPaging").hidden = pages <= 1;
        byId("procedureSchemaPage").textContent = pages > 1 ? `${page + 1} / ${pages}` : "";
        previousPage.disabled = page === 0;
        nextPage.disabled = page + 1 >= pages;
        message.textContent = !matches.length ? "No matching schemas." : "";
        options.replaceChildren();
        for (const name of matches.slice(page * pageSize, (page + 1) * pageSize)) {
            const label = document.createElement("label");
            const input = document.createElement("input");
            input.type = "checkbox";
            input.value = name;
            input.addEventListener("change", () => {
                draftAll = false;
                if (input.checked) draft.add(name);
                else draft.delete(name);
                updateSelection();
            });
            label.append(input, name);
            if (name === current || systems.has(name)) {
                const hint = document.createElement("small");
                hint.textContent = systems.has(name) ? "System" : "Current";
                label.append(hint);
            }
            options.append(label);
        }
        options.scrollTop = 0;
        updateSelection();
    }

    async function discover(initial) {
        pending?.abort();
        const controller = new AbortController();
        pending = controller;
        const url = new URL(picker.dataset.url, location.href);
        const connection = profile.value;
        url.searchParams.set("oracle_profile", connection);
        if (!initial) schemaLists.delete(connection);
        const previous = initial ? selection : [...draft];
        visible = [];
        systemToggle.parentElement.hidden = true;
        page = 0;
        byId("procedureSchemaPaging").hidden = true;
        options.replaceChildren();
        search.value = "";
        search.readOnly = reload.disabled = true;
        message.textContent = "Looking up available schemas…";
        updateSelection();
        try {
            let data = schemaLists.get(connection);
            if (!data) {
                const response = await fetch(url, { signal: controller.signal, headers: { Accept: "application/json" } });
                data = await response.json().catch(() => null);
                if (controller.signal.aborted) return;
                if (response.redirected) throw new Error("Sign in again to look up schemas.");
                if (!response.ok || !data?.schemas?.length) throw new Error(data?.error || "No schemas available for this connection.");
                schemaLists.set(connection, data);
            }
            systems = new Set(data.system_schemas || []);
            systemToggle.parentElement.hidden = !systems.size;
            systemToggle.parentElement.querySelector("span").textContent = `(${systems.size})`;
            visible = data.schemas.filter(name => systemToggle.checked || !systems.has(name));
            current = data.current_schema;
            const available = new Set(visible);
            draft = new Set(previous.filter(name => available.has(name)));
            if (draftAll) {
                for (const name of visible) draft.add(name);
            } else if (initial && !previous.length && available.has(current)) draft.add(current);
            renderOptions();
            if (!visible.length) message.textContent = "No application schemas are visible to this connection.";
            if (!draftAll && draft.size < previous.length) message.textContent = "Some earlier selections are no longer visible. Check the selection below.";
        } catch (error) {
            if (!controller.signal.aborted) message.textContent = error.message;
        } finally {
            if (!controller.signal.aborted) {
                search.readOnly = !visible.length;
                reload.disabled = false;
                pending = null;
            }
        }
    }

    choose.addEventListener("click", () => {
        byId("procedureSchemaProfile").textContent = "Oracle connection · " + profile.value;
        draft = new Set(selection);
        draftAll = allSelected;
        systemToggle.checked = includeSystem;
        picker.showModal();
        discover(true);
    });
    picker.addEventListener("close", () => { if (!picker.open) pending?.abort(); });
    reload.addEventListener("click", () => discover(false));
    systemToggle.addEventListener("change", () => {
        visible = schemaLists.get(profile.value).schemas.filter(name => systemToggle.checked || !systems.has(name));
        if (!systemToggle.checked) for (const name of systems) draft.delete(name);
        if (draftAll) for (const name of visible) draft.add(name);
        page = 0;
        renderOptions();
    });
    search.addEventListener("input", () => { page = 0; renderOptions(); });
    previousPage.addEventListener("click", () => { page--; renderOptions(); });
    nextPage.addEventListener("click", () => { page++; renderOptions(); });
    selectAll.addEventListener("click", () => {
        for (const name of visible) draft.add(name);
        draftAll = true;
        updateSelection();
    });
    clear.addEventListener("click", () => { draftAll = false; draft.clear(); updateSelection(); });
    byId("procedureCancelSchemas").addEventListener("click", () => picker.close());
    apply.addEventListener("click", () => {
        picker.close();
        const next = [...draft];
        if (includeSystem === systemToggle.checked && allSelected === draftAll && next.length === selection.length && next.every((name, i) => name === selection[i])) return;
        selection = next;
        allSelected = draftAll;
        includeSystem = systemToggle.checked;
        try { localStorage.setItem(storageKey(), JSON.stringify({ names: selection, allSelected, includeSystem })); }
        catch (_) { /* Keep the current tab's selection. */ }
        displaySelection();
        choose.dispatchEvent(new Event("change"));
    });
    profile.addEventListener("change", restore);
    restore();
    window.QueryCanvasProcedureSchemas = {
        get selected() { return selection.slice(); },
        get count() { return selection.length; },
        get includeSystem() { return includeSystem; },
        get allSelected() { return allSelected; }
    };
})();
