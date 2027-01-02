/* DATACanvas · Job board
   A drag-and-drop canvas where jobs are arranged into ordered groups, each
   group's run order is visible, and the overall job order is assigned. Also
   drives the group-run page. Requires etl-schedule.js for the schedule form. */
(() => {
    "use strict";
    const root = document.querySelector("[data-etl='board'], [data-etl='group-run']");
    if (!root) return;
    const base = root.dataset.base;
    const canManage = root.dataset.canManage === "true";
    const clockFormat = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });
    const ACTIVE = new Set(["queued", "running"]);

    const el = (tag, props = {}, ...children) => {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(props)) {
            if (key in node && !key.startsWith("aria")) node[key] = value;
            else node.setAttribute(key, value);
        }
        node.append(...children.filter((child) => child !== null && child !== undefined));
        return node;
    };
    const when = (value) => value ? clockFormat.format(new Date(value)) : "—";
    const statusTag = (status, label) => el("span", { className: "etl-status", "data-status": status }, label || status.replace(/^./, (c) => c.toUpperCase()));
    let feedback = el("p", { className: "etl-feedback", role: "status", hidden: true });
    function say(message, error = false) { feedback.textContent = message; feedback.hidden = !message; feedback.dataset.error = String(error); }

    async function api(suffix, payload) {
        const config = payload === undefined ? {} : {
            method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf || "" }, body: JSON.stringify(payload),
        };
        const response = await fetch(`${base}api/${suffix}`, config);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
        return data;
    }

    function button(label, onClick, className = "button button-small button-outline") {
        const control = el("button", { type: "button", className, disabled: !canManage }, label);
        control.addEventListener("click", onClick);
        return control;
    }

    const labeled = (name, control, help) => el("label", { className: "etl-field" }, el("span", {}, name), control, help && el("small", {}, help));
    const input = (props, onChange) => { const control = el("input", props); if (onChange) control.addEventListener("input", () => onChange(control.value)); return control; };
    const select = (list, value, onChange) => {
        const control = el("select", {});
        for (const [key, label] of list) control.append(el("option", { value: String(key), selected: String(key) === String(value) }, label));
        control.value = String(value ?? "");
        if (onChange) control.addEventListener("change", () => onChange(control.value));
        return control;
    };

    // ---------------------------------------------------------------- board ----
    if (root.dataset.etl === "board") mountBoard();
    else mountGroupRun();

    function mountBoard() {
        const data = JSON.parse(document.getElementById("etlBoardData").textContent);
        const lanes = document.getElementById("etlGroups");
        const pool = document.getElementById("etlPool");
        const order = document.getElementById("etlOrder");
        const recent = document.getElementById("etlRecentGroupRuns");
        const newGroup = document.getElementById("etlNewGroup");
        const byId = new Map(data.flows.map((flow) => [flow.id, flow]));
        const groupsOf = new Map();
        for (const group of data.groups) for (const item of group.items) groupsOf.set(item.flow_id, group);

        function jobCard(flow, { item, group, index } = {}) {
            const last = item?.last_run;
            const card = el("div", { className: "etl-job-card", draggable: String(canManage), "data-flow": flow.id, "data-group": group?.id || "", title: flow.name },
                el("span", { className: "etl-job-grip", "aria-hidden": "true" }, "⠿"),
                index ? el("span", { className: "etl-job-order" }, String(index)) : null,
                el("span", { className: "etl-job-copy" }, el("a", { href: `${base}designer/${flow.id}/`, draggable: "false" }, flow.name),
                    el("small", {}, item?.note || `${flow.revision ? `v${flow.revision}` : "unpublished"}${group ? "" : "Not in a group"}`)),
                last ? statusTag(last.status) : el("span", { className: "etl-status" }, "never run"),
                item && !item.enabled ? el("span", { className: "etl-badge etl-badge-soft" }, "skipped") : null);
            card.addEventListener("dragstart", (event) => {
                if (!canManage) return event.preventDefault();
                event.dataTransfer.setData("text/plain", flow.id);
                event.dataTransfer.effectAllowed = "move";
                card.classList.add("is-dragging");
            });
            card.addEventListener("dragend", () => card.classList.remove("is-dragging"));
            card.addEventListener("click", (event) => { if (event.target.closest("a")) return; });
            return card;
        }

        function dropZone(group, position) {
            const zone = el("div", { className: "etl-drop-zone", "data-group": group?.id || "", "data-position": String(position) }, el("span", {}, "Drop here"));
            zone.addEventListener("dragover", (event) => { if (!canManage) return; event.preventDefault(); event.dataTransfer.dropEffect = "move"; zone.classList.add("is-over"); });
            zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
            zone.addEventListener("drop", async (event) => {
                event.preventDefault(); zone.classList.remove("is-over");
                const flowId = event.dataTransfer.getData("text/plain");
                if (flowId) await moveJob(flowId, group, position);
            });
            return zone;
        }

        function lane(group) {
            const items = group.items;
            const body = el("ol", { className: "etl-group-lane-body", "data-group": group.id });
            items.forEach((item, index) => {
                body.append(jobCard(byId.get(item.flow_id), { item, group, index: index + 1 }));
                if (index < items.length - 1) body.append(el("li", { className: "etl-flow-arrow", "aria-hidden": "true" }, "↓ then"));
            });
            const scheduled = group.enabled && group.next_occurrence_at;
            const header = el("div", { className: "etl-group-lane-head" },
                el("div", { className: "etl-group-lane-title" },
                    el("h2", {}, group.name), group.enabled ? el("span", { className: "etl-badge etl-badge-ok" }, "scheduled") : null,
                    el("small", {}, [group.description,
                        group.enabled ? `${group.description_text}${scheduled ? ` · next ${when(group.next_occurrence_at)}` : ""}` : "No schedule"]
                        .filter(Boolean).join(" · ")),
                    group.warning ? el("small", { className: "etl-job-warning" }, group.warning) : null),
                group.on_failure === "continue" ? el("span", { className: "etl-badge etl-badge-soft" }, "continues after a failure") : el("span", { className: "etl-badge etl-badge-soft" }, "stops on failure"),
                canManage ? el("div", { className: "etl-inline" },
                    button("Run now", async (event) => {
                        const control = event.currentTarget; control.disabled = true;
                        try { const result = await api(`groups/${group.id}/run/`, {}); location.assign(result.url); }
                        catch (error) { say(error.message, true); control.disabled = false; }
                    }, "button button-small"),
                    button("Edit", () => editGroup(group)), button("Delete", () => removeGroup(group), "button button-small button-danger")) : null);
            const lane = el("section", { className: "etl-group-lane etl-panel", "data-group": group.id }, header, body, canManage ? dropZone(group, items.length + 1) : null);
            // Each arrow between two cards becomes a drop zone: dropping there makes the job the (n+1)th item.
            body.querySelectorAll(".etl-flow-arrow").forEach((arrow, index) => arrow.replaceWith(dropZone(group, index + 2)));
            return lane;
        }

        function render() {
            lanes.replaceChildren(...data.groups.map(lane));
            if (!data.groups.length) lanes.append(el("p", { className: "etl-empty" }, "No job groups yet. Create one, then drag jobs into it to build an ordered chain."));
            const unassigned = data.flows.filter((flow) => !groupsOf.has(flow.id));
            pool.replaceChildren(...(unassigned.length ? unassigned.map((flow) => jobCard(flow)) : [el("p", { className: "etl-empty" }, "Every job belongs to a group.")]));
            pool.append(canManage ? el("p", { className: "etl-pool-hint" }, "Drag a job into a group to set where it runs in the chain.") : null);
            // Overall order: lower runs first when jobs wait in the queue.
            const sorted = [...data.flows].sort((a, b) => a.priority - b.priority || a.name.localeCompare(b.name));
            order.replaceChildren(...sorted.map((flow, index) => {
                const row = el("li", { className: "etl-order-row", draggable: String(canManage), "data-flow": flow.id, "data-priority": flow.priority },
                    el("span", { className: "etl-job-grip", "aria-hidden": "true" }, "⠿"), el("span", { className: "etl-job-order" }, String(index + 1)),
                    el("a", { href: `${base}designer/${flow.id}/` }, flow.name), el("small", {}, `priority ${flow.priority}`));
                row.addEventListener("dragstart", (event) => { event.dataTransfer.setData("text/plain", flow.id); row.classList.add("is-dragging"); });
                row.addEventListener("dragend", () => row.classList.remove("is-dragging"));
                row.addEventListener("dragover", (event) => { event.preventDefault(); row.classList.add("is-over"); });
                row.addEventListener("dragleave", () => row.classList.remove("is-over"));
                row.addEventListener("drop", async (event) => {
                    event.preventDefault(); row.classList.remove("is-over");
                    const dragged = event.dataTransfer.getData("text/plain");
                    const ids = sorted.map((f) => f.id).filter((id) => id !== dragged);
                    ids.splice(ids.indexOf(flow.id), 0, dragged);
                    await saveOrder(ids);
                });
                return row;
            }));
            recent?.replaceChildren(...(data.recent.length ? data.recent.map((run) => el("li", {}, el("a", { href: run.url }, run.group), statusTag(run.status), el("small", {}, `${run.trigger} · ${when(run.created_at)}`))) : [el("li", { className: "etl-empty" }, "No group runs yet.")]));
        }

        async function saveOrder(ids) {
            try {
                await api("jobs/priorities/", { jobs: ids.map((id, index) => ({ id, priority: (index + 1) * 10 })) });
                data.flows.forEach((flow) => { flow.priority = (ids.indexOf(flow.id) + 1) * 10; });
                render(); say("Job order saved. Lower numbers run first.");
            } catch (error) { say(error.message, true); render(); }
        }

        async function moveJob(flowId, targetGroup, position) {
            const source = groupsOf.get(flowId);
            try {
                if (source && source.id === targetGroup?.id) {
                    const ids = source.items.map((item) => item.flow_id).filter((id) => id !== flowId);
                    ids.splice(Math.max(0, position - 1), 0, flowId);
                    await api(`groups/${source.id}/edit/`, { name: source.name, description: source.description, on_failure: source.on_failure, priority: source.priority,
                        items: ids.map((id) => ({ flow: id, enabled: true, note: source.items.find((item) => item.flow_id === id)?.note || "", inputs: source.items.find((item) => item.flow_id === id)?.inputs || {} })),
                        updated_at: source.updated_at });
                } else if (!targetGroup) {
                    await api(`groups/${source.id}/edit/`, { name: source.name, description: source.description, on_failure: source.on_failure, priority: source.priority,
                        items: source.items.filter((item) => item.flow_id !== flowId).map((item) => ({ flow: item.flow_id, enabled: item.enabled, note: item.note, inputs: item.inputs })),
                        updated_at: source.updated_at });
                } else {
                    const ids = targetGroup.items.map((item) => item.flow_id).filter((id) => id !== flowId);
                    ids.splice(Math.max(0, position - 1), 0, flowId);
                    if (source) {
                        await api(`groups/${source.id}/edit/`, { name: source.name, description: source.description, on_failure: source.on_failure, priority: source.priority,
                            items: source.items.filter((item) => item.flow_id !== flowId).map((item) => ({ flow: item.flow_id, enabled: item.enabled, note: item.note, inputs: item.inputs })),
                            updated_at: source.updated_at });
                    }
                    await api(`groups/${targetGroup.id}/edit/`, { name: targetGroup.name, description: targetGroup.description, on_failure: targetGroup.on_failure, priority: targetGroup.priority,
                        items: ids.map((id) => ({ flow: id, enabled: true, note: targetGroup.items.find((item) => item.flow_id === id)?.note || "", inputs: targetGroup.items.find((item) => item.flow_id === id)?.inputs || {} })),
                        updated_at: targetGroup.updated_at });
                }
                say("Job moved.");
                await refresh();
            } catch (error) { say(error.message, true); await refresh(); }
        }

        async function refresh() {
            const fresh = await api("groups/");
            data.groups = fresh.groups; data.flows = fresh.flows; data.recent = fresh.recent;
            groupsOf.clear();
            for (const group of data.groups) for (const item of group.items) groupsOf.set(item.flow_id, group);
            byId.clear(); for (const flow of data.flows) byId.set(flow.id, flow);
            render();
        }

        function editGroup(group = null, { scheduleOnly = false } = {}) {
            const dialog = el("dialog", { className: "etl-dialog etl-group-dialog" });
            const name = input({ value: group?.name || "", required: true, maxLength: 160, placeholder: "Month-end reporting" });
            const description = input({ value: group?.description || "", maxLength: 400, placeholder: "What this chain produces" });
            const onFailure = select([["stop", "Stop the group when a job fails"], ["continue", "Continue with the next job"]], group?.on_failure || "stop");
            const priority = input({ type: "number", value: group?.priority ?? 100, min: 1, max: 9999, step: 1 });
            const enabled = el("input", { type: "checkbox", checked: Boolean(group?.enabled) });
            const builder = window.etlSchedule.form(group?.schedule || {}, {});
            const save = el("button", { type: "submit", className: "button button-small" }, group ? "Save group" : "Create group");
            const notice = el("p", { className: "etl-feedback", "data-error": "true", role: "alert", hidden: true });
            const form = el("form", {});
            if (!scheduleOnly) form.append(labeled("Group name", name), labeled("Description", description),
                el("div", { className: "etl-field-pair" }, labeled("If a job fails", onFailure), labeled("Group order", priority, "Groups with a lower number run first.")));
            if (group || scheduleOnly) form.append(el("h3", {}, "Schedule"), el("label", { className: "etl-check" }, enabled, "Enable this group's schedule"), builder.element);
            form.append(notice, save);
            save.addEventListener("click", async (event) => {
                event.preventDefault();
                notice.hidden = true;
                if (!form.reportValidity() || !builder.validate()) return;
                save.disabled = true;
                try {
                    const payload = { name: name.value.trim(), description: description.value.trim(), on_failure: onFailure.value, priority: Number(priority.value),
                        items: group ? group.items.map((item) => ({ flow: item.flow_id, enabled: item.enabled, note: item.note, inputs: item.inputs })) : [],
                        updated_at: group?.updated_at };
                    const saved = group ? await api(`groups/${group.id}/edit/`, payload) : await api("groups/", payload);
                    if (group || saved) {
                        await api(`groups/${saved.id}/schedule/`, { ...builder.read(), enabled: enabled.checked, updated_at: saved.updated_at });
                    }
                    say(group ? "Group saved." : "Group created. Drag jobs into it.");
                    dialog.close(); await refresh();
                } catch (error) { notice.textContent = error.message; notice.hidden = false; save.disabled = false; }
            });
            dialog.append(el("div", { className: "etl-panel-head" }, el("h2", {}, group ? `Edit ${group.name}` : "New job group"),
                el("button", { type: "button", className: "etl-icon-btn", "aria-label": "Close", onclick: () => dialog.close() }, "×")), form);
            document.body.append(dialog);
            dialog.addEventListener("close", () => dialog.remove());
            dialog.showModal();
        }

        async function removeGroup(group) {
            if (!window.confirm(`Delete the group "${group.name}"? Its jobs stay published.`)) return;
            try { await api(`groups/${group.id}/delete/`, {}); say("Group deleted."); await refresh(); }
            catch (error) { say(error.message, true); }
        }

        newGroup?.addEventListener("click", () => editGroup(null));
        render();
        root.append(feedback);
    }

    // ----------------------------------------------------------- group run ----
    function mountGroupRun() {
        let current = JSON.parse(document.getElementById("etlGroupRunData").textContent);
        const list = document.getElementById("etlGroupItems");
        const status = document.getElementById("etlGroupStatus");
        const cancel = document.getElementById("etlGroupCancel");
        // The page carries its own status line above the job list.
        const pageFeedback = document.getElementById("etlGroupFeedback");
        if (pageFeedback) feedback = pageFeedback;
        let signature;
        function render(run) {
            const next = JSON.stringify(run);
            if (signature === next) return;
            signature = next;
            current = run;
            status.replaceChildren(statusTag(run.status, run.status_label));
            list.replaceChildren(...run.items.map((item, index) => {
                const card = el("li", { className: "etl-group-item", "data-status": item.status },
                    el("span", { className: "etl-job-order" }, String(item.order)),
                    el("div", { className: "etl-group-item-copy" },
                        el("a", { href: `${base}designer/${item.flow_id}/` }, item.title),
                        item.status === "pending" ? el("small", {}, index ? "waits for the jobs before it" : "queued, waiting for the worker") : el("small", {},
                            item.started_at ? `${when(item.started_at)} → ${when(item.finished_at)}` : item.status === "skipped" ? "not run" : "not started",
    item.run?.attempt > 1 ? ` · try ${item.run.attempt}` : ""),
                        item.error ? el("p", { className: "etl-feedback", "data-error": "true" }, item.error) : null),
                    item.run ? el("a", { href: item.run.url }, "Open run") : null,
                    statusTag(item.status));
                if (item.status === "running") card.classList.add("is-running");
                return card;
            }));
            const resumeRow = document.getElementById("etlGroupResume");
            resumeRow.replaceChildren();
            if (run.can_resume && canManage) {
                const from = select(run.items.filter((item) => item.status !== "succeeded").map((item) => [item.order, `${item.order}. ${item.title}`]), run.resume_from);
                const resume = el("button", { type: "button", className: "button button-small" }, "Resume from this job");
                resume.addEventListener("click", async () => {
                    resume.disabled = true;
                    try { const result = await api(`group-runs/${run.id}/resume/`, { from_order: Number(from.value) }); location.assign(result.url); }
                    catch (error) { say(error.message, true); resume.disabled = false; }
                });
                resumeRow.append(el("div", { className: "etl-inline" }, el("span", {}, "Continue the chain from"), from, resume),
                    el("small", {}, "The finished jobs are not run again. Fix the cause first."));
            }
            if (cancel) cancel.hidden = !canManage || !run.active;
        }
        async function poll() {
            try { render(await api(`group-runs/${current.id}/`)); } catch (error) { say(`${error.message} Reconnecting…`, true); }
            if (ACTIVE.has(current.status)) window.setTimeout(poll, 3000);
        }
        cancel?.addEventListener("click", async () => {
            cancel.disabled = true;
            try { render(await api(`group-runs/${current.id}/cancel/`, {})); say("Group cancelled. The running job was asked to stop."); }
            catch (error) { say(error.message, true); } finally { cancel.disabled = false; }
        });
        render(current);
        if (ACTIVE.has(current.status)) window.setTimeout(poll, 1500);
    }
})();
