(() => {
    "use strict";
    const el = id => document.getElementById("procedure" + id);
    const picker = el("ContainerPicker");
    if (!picker) return;
    const profile = el("OracleProfile"), choose = el("ChooseContainers");
    const list = el("ContainerOptions"), message = el("ContainerMessage");
    const apply = el("ApplyContainers"), all = el("SelectAllContainers"), clear = el("ClearContainers");
    const key = () => `querycanvas.containers.v1.${el("Workbench").dataset.workspaceKey}.${profile.value}`;
    let selected = [], pending;
    function display() {
        el("ChosenContainers").textContent = selected.length > 1 ? `${selected.length} containers`
            : selected[0] || "Connection default";
        choose.title = selected.join(", ");
    }
    function restore() {
        selected = [];
        try {
            const saved = JSON.parse(localStorage.getItem(key()));
            if (Array.isArray(saved) && saved.every(x => typeof x === "string")) selected = saved;
        } catch (_) { /* Storage can be disabled. */ }
        display();
    }
    function save(names) {
        selected = names;
        try { localStorage.setItem(key(), JSON.stringify(selected)); } catch (_) { /* Per-tab only. */ }
        display();
        picker.close();
        choose.dispatchEvent(new Event("change"));
    }
    function update() {
        const count = list.querySelectorAll(":checked").length;
        message.textContent = `${count} of ${list.childElementCount} selected`;
        apply.disabled = clear.disabled = !count;
        all.disabled = count === list.childElementCount;
    }
    async function discover() {
        pending?.abort();
        pending = new AbortController();
        const {signal} = pending;
        const draft = new Set(list.childElementCount ? checked() : selected);
        list.replaceChildren();
        message.textContent = "Reading containers from Oracle…";
        apply.disabled = all.disabled = clear.disabled = true;
        const url = new URL(picker.dataset.url, location.href);
        url.searchParams.set("oracle_profile", profile.value);
        try {
            const response = await fetch(url, {signal, credentials:"same-origin"});
            if (response.redirected) throw new Error("Sign in again to list containers.");
            const data = await response.json();
            if (signal.aborted) return;
            if (!response.ok) throw new Error(data.error || "Could not load containers.");
            const rows = document.createDocumentFragment();
            for (const name of data.containers) {
                const row = document.createElement("label");
                const box = document.createElement("input");
                box.type = "checkbox";
                box.value = name;
                box.checked = draft.size ? draft.has(name) : name === data.current;
                row.append(box, name);
                if (name === data.current) {
                    const tag = document.createElement("small");
                    tag.textContent = "Connected";
                    row.append(tag);
                }
                rows.append(row);
            }
            list.append(rows);
            update();
        } catch (error) {
            if (!signal.aborted) message.textContent = error.message;
        }
    }
    const checked = () => Array.from(list.querySelectorAll(":checked"), input => input.value);
    choose.onclick = () => {
        el("ContainerProfile").textContent = profile.value;
        list.replaceChildren();
        picker.showModal();
        discover();
    };
    list.onchange = update;
    for (const button of [all, clear]) button.onclick = () => {
        for (const input of list.querySelectorAll("input")) input.checked = button === all;
        update();
    };
    picker.onclose = () => pending?.abort();
    el("ReloadContainers").onclick = discover;
    el("CancelContainers").onclick = () => picker.close();
    el("DefaultContainer").onclick = () => save([]);
    apply.onclick = () => save(checked());
    profile.addEventListener("change", restore);
    restore();
    window.QueryCanvasProcedureContainers = { get selected() { return selected.slice(); } };
})();
