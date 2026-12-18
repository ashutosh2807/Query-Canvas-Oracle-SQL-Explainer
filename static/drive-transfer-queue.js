(() => {
    "use strict";

    const settled = new Set(["completed", "cancelled"]);
    const backoff = [1000, 2500, 5000];
    function transferId() {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        bytes[6] = (bytes[6] & 15) | 64;
        bytes[8] = (bytes[8] & 63) | 128;
        const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
        return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
    }

    window.createDriveTransferQueue = function ({ render, notify, getStep, cancelStep }) {
        const jobs = new Map();
        let active = null;
        let sequence = 0;
        let wake = 0;

        function update() {
            render([...jobs.values()].map((job) => ({
                id: job.id,
                title: job.title,
                state: job.state,
                detail: job.detail,
                percentage: job.percentage,
                canCancel: !settled.has(job.state) && !job.cancelRequested,
                canRetry: job.state === "failed",
            })));
        }

        function finish(job, state, message) {
            job.state = state;
            job.detail = message;
            job.runStep = job.acceptStep = job.completeMessage = job.cancelMessage = job.describe = null;
            update();
            notify(message);
        }

        function accept(job, result) {
            job.acceptStep(result, job.index);
            job.index++;
            job.token = null;
            job.stepStarted = false;
            job.failures = 0;
            job.retryAt = 0;
            job.percentage = job.index / job.stepCount * 100;
        }

        function recover(job, error) {
            const online = navigator.onLine;
            const network = error.name === "NetworkError" || error.name === "TimeoutError" ||
                error.code === "drive_busy" || [502, 504].includes(error.status);
            if (!online || (network && job.failures < backoff.length)) {
                job.state = job.cancelRequested ? "cancelling" : "waiting";
                job.detail = online ? "Connection interrupted. Reconnecting…" : "Waiting for a connection…";
                job.retryAt = online ? Date.now() + backoff[job.failures++] : 0;
                return;
            }
            job.state = "failed";
            job.detail = job.cancelRequested
                ? `Could not confirm cancellation. ${error.message}`
                : `${job.describe?.(job.index) || ""}${error.message}`.trim();
            if (job.index) notify(job.detail, true);
        }

        async function run(job) {
            active = job;
            job.lastRun = ++sequence;
            job.controller = new AbortController();
            const { signal } = job.controller;
            const cancelling = job.cancelRequested;
            job.state = cancelling ? "cancelling" : "running";
            job.detail = cancelling ? "Stopping transfer…" : "Preparing transfer…";
            update();
            try {
                if (cancelling) {
                    const status = await cancelStep(job.token, signal);
                    if (status.state === "completed") accept(job, status.result);
                    if (job.index === job.stepCount) finish(job, "completed", job.completeMessage());
                    else finish(job, "cancelled", job.cancelMessage(job.index));
                    return;
                }
                job.token ||= transferId();
                const report = (detail, percentage) => {
                    if (job.cancelRequested || signal.aborted) return;
                    job.detail = detail;
                    job.percentage = Number.isFinite(percentage)
                        ? (job.index + percentage / 100) / job.stepCount * 100 : null;
                    update();
                };
                const previous = job.stepStarted ? await getStep(job.token, signal) : null;
                if (signal.aborted) throw signal.reason;
                if (previous?.state === "cancelled") {
                    finish(job, "cancelled", job.cancelMessage(job.index));
                    return;
                }
                job.stepStarted = true;
                const result = previous?.state === "completed" ? previous.result
                    : await job.runStep(job.index, { token: job.token, signal, report });
                if (job.cancelRequested) return;
                accept(job, result);
                if (job.index === job.stepCount) finish(job, "completed", job.completeMessage());
                else job.state = "queued";
            } catch (error) {
                if (!cancelling && job.cancelRequested) return;
                if (error.code === "transfer_cancelled") finish(job, "cancelled", job.cancelMessage(job.index));
                else recover(job, error);
            } finally {
                active = null;
                job.controller = null;
                update();
                pump();
            }
        }

        function pump() {
            if (active) return;
            clearTimeout(wake);
            const pending = [...jobs.values()].filter((job) => ["queued", "waiting", "cancelling"].includes(job.state));
            if (!navigator.onLine) {
                for (const job of pending) {
                    if (!job.cancelRequested) job.state = "waiting";
                    job.detail = "Waiting for a connection…";
                }
                update();
                return;
            }
            const now = Date.now();
            const ready = pending.filter((job) => job.retryAt <= now).sort((a, b) => a.lastRun - b.lastRun);
            const next = ready.find((job) => job.cancelRequested) || ready[0];
            if (next) run(next);
            else if (pending.length) wake = setTimeout(pump, Math.min(...pending.map((job) => job.retryAt)) - now);
        }

        window.addEventListener("offline", () => {
            active?.controller.abort(new DOMException("The network connection was lost.", "NetworkError"));
            pump();
        });
        window.addEventListener("online", () => {
            for (const job of jobs.values()) if (job.state === "waiting" || job.state === "cancelling") job.retryAt = 0;
            pump();
        });
        window.addEventListener("beforeunload", (event) => {
            if ([...jobs.values()].some((job) => !settled.has(job.state))) {
                event.preventDefault();
                event.returnValue = true;
            }
        });

        return {
            enqueue(task) {
                const id = transferId();
                jobs.set(id, {
                    ...task, id, index: 0, token: null, failures: 0, retryAt: 0, lastRun: 0, state: "queued",
                    detail: "Queued", percentage: 0, cancelRequested: false,
                });
                update();
                pump();
            },
            retry(id) {
                const job = jobs.get(id);
                if (job?.state !== "failed") return;
                job.state = job.cancelRequested ? "cancelling" : "queued";
                job.retryAt = 0;
                job.failures = 0;
                pump();
            },
            cancel(id) {
                const job = jobs.get(id);
                if (!job || settled.has(job.state) || job.cancelRequested) return;
                if (!job.token) {
                    finish(job, "cancelled", job.cancelMessage(job.index));
                    return;
                }
                job.cancelRequested = true;
                job.state = "cancelling";
                job.detail = "Stopping transfer…";
                job.retryAt = 0;
                job.failures = 0;
                job.controller?.abort();
                update();
                pump();
            },
            clear() {
                for (const [id, job] of jobs) if (settled.has(job.state)) jobs.delete(id);
                update();
            },
        };
    };
})();
