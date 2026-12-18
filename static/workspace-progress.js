(() => {
    "use strict";

    function spinner(label) {
        const status = document.createElement("span");
        status.className = "workspace-busy";
        status.setAttribute("role", "status");
        const ring = document.createElement("span");
        ring.className = "workspace-spinner";
        ring.setAttribute("aria-hidden", "true");
        status.append(ring, document.createTextNode(label));
        return status;
    }

    function meter(label) {
        const element = document.createElement("div");
        element.className = "workspace-meter";
        const details = document.createElement("div");
        const percentage = document.createElement("span");
        percentage.setAttribute("aria-hidden", "true");
        details.append(document.createTextNode(label), percentage);
        const bar = document.createElement("progress");
        bar.setAttribute("aria-label", label);
        bar.max = 100;
        element.append(details, bar);
        return {
            element,
            update(value) {
                const next = Math.max(0, Math.min(100, Math.floor(value)));
                bar.value = next;
                percentage.textContent = `${next}%`;
            },
        };
    }

    window.DriveProgress = { spinner, meter };
    const submissions = new Map();

    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement) || event.defaultPrevented || form.method.toLowerCase() !== "post") return;
        const destination = new URL(form.action, location.href);
        if (destination.origin !== location.origin || !destination.pathname.endsWith("/analyze-sql")) return;
        if (submissions.has(form)) {
            event.preventDefault();
            return;
        }
        const submit = event.submitter || form.querySelector("[type=submit]");
        if (!submit) return;
        const profile = form.elements.namedItem("oracle_metadata_profile");
        const busy = spinner(profile?.value && !profile.disabled ? "Looking up Oracle metadata…" : "Building query map…");
        busy.classList.add("workspace-query-progress");
        submit.before(busy);
        form.setAttribute("aria-busy", "true");
        submit.setAttribute("aria-disabled", "true");
        submissions.set(form, { busy, submit });
    });

    window.addEventListener("pageshow", (event) => {
        if (!event.persisted) return;
        for (const [form, { busy, submit }] of submissions) {
            busy.remove();
            form.removeAttribute("aria-busy");
            submit.removeAttribute("aria-disabled");
        }
        submissions.clear();
    });
})();
