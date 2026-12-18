(() => {
    const library = document.getElementById("queryLibrary");
    if (!library) return;
    const key = `querycanvas.queries.v1.${library.dataset.libraryKey}`;
    const open = document.getElementById("openQueryLibrary");
    const form = document.getElementById("saveQueryForm");
    const input = document.getElementById("savedQueryName");
    const select = document.getElementById("savedQueryList");
    const sql = document.getElementById("sql");
    const dialect = document.getElementById("dialect");
    const status = document.getElementById("savedQueryStatus");
    const save = document.getElementById("saveQuery");
    const load = document.getElementById("loadQuery");
    const remove = document.getElementById("removeQuery");

    function showStatus(message, isError = false) {
        status.classList.toggle("is-error", isError);
        status.textContent = message;
    }

    function read() {
        try {
            const entries = JSON.parse(localStorage.getItem(key) ?? "[]");
            if (!Array.isArray(entries)) throw new TypeError("Invalid saved query library");
            return entries.filter((entry) => typeof entry?.name === "string" && entry.name && typeof entry.sql === "string");
        } catch (_) {
            showStatus("Couldn’t read saved queries from this browser.", true);
            return null;
        }
    }

    function updateActions() {
        const hasSelection = Boolean(select.value);
        load.disabled = !hasSelection;
        remove.disabled = !hasSelection;
    }

    function display(entries, selected = select.value) {
        const options = entries.map(({ name }) => new Option(name, name));
        select.replaceChildren(...(options.length ? options : [new Option("No saved queries", "")]));
        select.selectedIndex = Math.max(0, entries.findIndex((entry) => entry.name === selected));
        select.disabled = !entries.length;
        updateActions();
    }

    function write(entries, message, selected) {
        try {
            localStorage.setItem(key, JSON.stringify(entries));
        } catch (_) {
            showStatus("Couldn’t update saved queries. Check this browser’s storage settings.", true);
            return false;
        }
        display(entries, selected);
        showStatus(message);
        return true;
    }

    library.addEventListener("toggle", () => open.setAttribute("aria-expanded", String(library.open)));
    open.addEventListener("click", () => {
        library.open = true;
        input.focus();
    });
    select.addEventListener("change", updateActions);

    form.addEventListener("submit", (event) => {
        event.preventDefault();
        const name = input.value.trim();
        if (!name) {
            showStatus("Enter a query name before saving.", true);
            input.focus();
            return;
        }
        if (!sql.value.trim()) {
            showStatus("Enter SQL in the editor before saving.", true);
            sql.focus();
            return;
        }
        let entries = read();
        if (!entries) return;
        if (entries.some((entry) => entry.name === name)) {
            if (!window.confirm(`Replace the saved query “${name}”?`)) return;
            entries = read();
            if (!entries) return;
        }
        const existing = entries.findIndex((entry) => entry.name === name);
        const entry = { name, sql: sql.value, dialect: dialect.value };
        if (existing >= 0) entries[existing] = entry;
        else entries.push(entry);
        if (write(entries, `Saved “${name}”.`, name)) input.value = name;
    });
    load.addEventListener("click", () => {
        const entries = read();
        if (!entries) return;
        const entry = entries.find((item) => item.name === select.value);
        if (!entry) {
            display(entries);
            showStatus("This query is no longer saved in this browser.", true);
            return;
        }
        sql.value = entry.sql;
        sql.dispatchEvent(new Event("input", { bubbles: true }));
        if ([...dialect.options].some((option) => option.value === entry.dialect)) {
            dialect.value = entry.dialect;
            dialect.dispatchEvent(new Event("change", { bubbles: true }));
        }
        input.value = entry.name;
        showStatus(`Loaded “${entry.name}”.`);
        sql.focus();
    });
    remove.addEventListener("click", () => {
        const name = select.value;
        if (!name || !window.confirm(`Delete the saved query “${name}”?`)) return;
        const entries = read();
        if (!entries) return;
        if (!entries.some((entry) => entry.name === name)) {
            display(entries);
            showStatus("This query is no longer saved in this browser.", true);
            return;
        }
        write(entries.filter((entry) => entry.name !== name), `Deleted “${name}”.`);
    });
    window.addEventListener("storage", (event) => {
        if (event.key !== key && event.key !== null) return;
        const entries = read();
        if (!entries) return;
        display(entries);
        showStatus("");
    });

    display(read() ?? []);
    open.disabled = false;
    save.disabled = false;
})();
