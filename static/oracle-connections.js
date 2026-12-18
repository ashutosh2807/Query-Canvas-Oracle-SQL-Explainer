(() => {
    const panel = document.querySelector("[data-oracle-status-url]");
    if (!panel) return;
    const rows = Array.from(panel.querySelectorAll("[data-profile-name]"));
    if (!rows.length) return;
    const labels = {
        unknown: "Not checked", checking: "Checking", live: "Live", offline: "Offline", stale: "Status expired",
    };

    async function refresh() {
        try {
            if (document.hidden) return;
            const response = await fetch(panel.dataset.oracleStatusUrl, { credentials: "same-origin", cache: "no-store" });
            if (!response.ok || response.redirected) return;
            const data = await response.json();
            const format = new Intl.DateTimeFormat(undefined, {
                year: "numeric", month: "short", day: "numeric",
                hour: "2-digit", minute: "2-digit", timeZone: data.timezone,
            });
            for (const row of rows) {
                const update = data.connections[row.dataset.profileName];
                if (!update || !Object.hasOwn(labels, update.status)) continue;
                const status = row.querySelector("[data-state]");
                const checked = row.querySelector("[data-oracle-checked]");
                const pending = row.querySelector("[data-oracle-checking]");
                const error = row.querySelector("[data-oracle-error]");
                if (status.dataset.state !== update.status) {
                    status.dataset.state = update.status;
                    status.textContent = labels[update.status];
                }
                if (checked.getAttribute("datetime") !== update.checked_at) {
                    checked.hidden = !update.checked_at;
                    if (update.checked_at) {
                        checked.dateTime = update.checked_at;
                        checked.textContent = format.format(new Date(update.checked_at));
                    } else {
                        checked.removeAttribute("datetime");
                    }
                }
                pending.hidden = !update.checking || update.status === "checking";
                if (error.textContent !== update.error) error.textContent = update.error;
                error.hidden = !update.error;
            }
        } catch {
            // Poll again after the next interval when the web connection returns.
        } finally {
            window.setTimeout(refresh, 4000);
        }
    }
    window.setTimeout(refresh, 1500);
})();
