(() => {
    "use strict";

    const statuses = {
        queued: "Queued",
        running: "In progress",
        waiting: "Waiting to retry",
        failed: "Needs attention",
        cancelling: "Cancelling",
        completed: "Completed",
        cancelled: "Cancelled",
    };
    const finished = new Set(["completed", "cancelled"]);

    function element(tag, className, text = "") {
        const node = document.createElement(tag);
        node.className = className;
        node.textContent = text;
        return node;
    }

    window.createDriveTransferPanel = function ({ onCancel, onRetry, onClear }) {
        const byId = (id) => document.getElementById(id);
        const toggle = byId("driveTransfersToggle");
        const panel = byId("driveTransfersPanel");
        const close = byId("driveTransfersClose");
        const count = byId("driveTransferCount");
        const jobsList = byId("driveTransferJobs");
        const empty = byId("driveTransfersEmpty");
        const footer = byId("driveTransfersFooter");
        const keepOpen = byId("driveTransfersKeepOpen");
        const clear = byId("driveTransfersClear");
        const live = byId("driveTransfersAnnouncement");
        const rows = new Map();

        function show() {
            panel.hidden = false;
            toggle.setAttribute("aria-expanded", "true");
        }

        function hide() {
            if (panel.contains(document.activeElement)) toggle.focus({ preventScroll: true });
            panel.hidden = true;
            toggle.setAttribute("aria-expanded", "false");
        }

        function addRow(id) {
            const row = element("li", "drive-transfer-job");
            row.dataset.jobId = id;
            row.tabIndex = -1;
            const heading = element("div", "drive-transfer-job-head");
            const title = element("strong", "drive-transfer-job-title");
            const state = element("span", "drive-transfer-job-state");
            heading.append(title, state);
            const detail = element("p", "drive-transfer-job-detail");
            const progressLine = element("div", "drive-transfer-meter");
            const progress = document.createElement("progress");
            progress.max = 100;
            const percentage = element("span", "drive-transfer-percentage");
            percentage.setAttribute("aria-hidden", "true");
            progressLine.append(progress, percentage);
            const controls = element("div", "drive-transfer-controls");
            const retry = element("button", "button button-outline button-small", "Retry");
            retry.type = "button";
            retry.addEventListener("click", () => onRetry(id));
            const cancel = element("button", "button button-outline button-small", "Cancel");
            cancel.type = "button";
            cancel.addEventListener("click", () => onCancel(id));
            controls.append(retry, cancel);
            row.append(heading, detail, progressLine, controls);
            jobsList.append(row);
            const record = { row, title, state, detail, progressLine, progress, percentage, controls, retry, cancel };
            rows.set(id, record);
            return record;
        }

        function render(jobs) {
            const ids = new Set(jobs.map(({ id }) => id));
            let announcement = "";
            for (const [id, { row }] of rows) {
                if (ids.has(id)) continue;
                if (row.contains(document.activeElement)) close.focus({ preventScroll: true });
                row.remove();
                rows.delete(id);
            }
            for (const job of jobs) {
                const item = rows.get(job.id) || addRow(job.id);
                const stateText = statuses[job.state] || statuses.queued;
                if (item.row.dataset.state !== job.state) announcement = `${job.title} · ${stateText}`;
                item.row.dataset.state = job.state;
                item.title.textContent = job.title;
                item.state.textContent = stateText;
                item.detail.textContent = job.detail || "";
                item.detail.hidden = !job.detail;
                item.progress.setAttribute("aria-label", `${job.title} progress`);
                const hasProgress = Number.isFinite(job.percentage);
                const showProgress = hasProgress || job.state === "running";
                item.progressLine.hidden = !showProgress;
                if (hasProgress) {
                    const value = Math.min(100, Math.max(0, job.percentage));
                    item.progress.value = value;
                    item.percentage.textContent = `${Math.floor(value)}%`;
                } else {
                    item.progress.removeAttribute("value");
                    item.percentage.textContent = "";
                }
                if ((!job.canRetry && document.activeElement === item.retry) ||
                    (!job.canCancel && document.activeElement === item.cancel)) item.row.focus({ preventScroll: true });
                item.retry.hidden = !job.canRetry;
                item.cancel.hidden = !job.canCancel;
                item.controls.hidden = !job.canRetry && !job.canCancel;
            }
            if (announcement) live.textContent = announcement;
            const active = jobs.filter(({ state }) => !finished.has(state)).length;
            count.textContent = String(active);
            count.hidden = !active;
            empty.hidden = jobs.length > 0;
            const hasFinished = jobs.some(({ state }) => finished.has(state));
            const mustStayOpen = jobs.some(({ state }) => !finished.has(state));
            if (!hasFinished && document.activeElement === clear) close.focus({ preventScroll: true });
            clear.hidden = !hasFinished;
            keepOpen.hidden = !mustStayOpen;
            footer.hidden = !hasFinished && !mustStayOpen;
        }

        toggle.disabled = false;
        toggle.addEventListener("click", () => {
            if (panel.hidden) {
                show();
                close.focus({ preventScroll: true });
            } else hide();
        });
        close.addEventListener("click", hide);
        clear.addEventListener("click", onClear);
        panel.addEventListener("keydown", (event) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            hide();
        });
        return { render, show };
    };
})();
