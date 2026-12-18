(() => {
    const { activityUrl, sessionAge } = document.currentScript.dataset;
    const logoutForm = document.querySelector(".nav-logout");
    const token = logoutForm?.elements.csrfmiddlewaretoken?.value;
    if (!activityUrl || !token) return;

    const interval = Math.min(30, Number(sessionAge) / 4) * 1000;
    let nextActivity = 0;
    let pending = false;
    let expired = false;

    async function recordActivity(event) {
        if (!event.isTrusted || document.hidden || expired || pending || Date.now() < nextActivity) return;
        pending = true;
        nextActivity = Date.now() + interval;
        try {
            const response = await fetch(activityUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: { "X-CSRFToken": token },
                keepalive: true,
            });
            expired = response.status === 401 || response.status === 403;
        } finally {
            pending = false;
        }
    }

    for (const event of ["pointerdown", "keydown", "input", "wheel"]) {
        document.addEventListener(event, (activity) => {
            if (logoutForm.contains(activity.target)) return;
            recordActivity(activity).catch(() => {});
        }, { capture: true, passive: true });
    }
})();
