(() => {
    const key = "querycanvas.theme.v2";
    const root = document.documentElement;
    const button = document.getElementById("themeToggle");
    const switcher = document.getElementById("themeSwitcher");
    const navigationMenus = [...document.querySelectorAll(".upcoming-nav, .workspace-account")];
    const choices = [...document.querySelectorAll("[data-theme-choice]")];
    const themeColors = { forest: "#edf1ed", navy: "#edf1f7", dusty: "#f1edf4", dark: "#10151e" };

    function apply(theme) {
        const selected = ["forest", "navy", "dusty", "dark"].includes(theme) ? theme : "forest";
        root.dataset.theme = selected;
        const themeColor = document.querySelector('meta[name="theme-color"]');
        if (themeColor) themeColor.content = themeColors[selected];
        choices.forEach((choice) => {
            const active = choice.dataset.themeChoice === selected;
            choice.classList.toggle("selected", active);
            choice.setAttribute("aria-pressed", active ? "true" : "false");
        });
        if (button) {
            button.textContent = `◐ ${selected === "dark" ? "Midnight" : selected === "dusty" ? "Dusty Purple" : selected[0].toUpperCase() + selected.slice(1)}`;
            button.setAttribute("aria-label", `Current theme: ${selected}. Choose a color theme`);
        }
    }

    let savedTheme = "forest";
    try {
        savedTheme = localStorage.getItem(key) || localStorage.getItem("querycanvas.theme.v1") || "forest";
        if (savedTheme === "light") savedTheme = "forest";
    } catch (_) { /* storage can be disabled */ }
    apply(savedTheme);

    let closeTimer = null;
    let suppressFocusOpen = false;
    function setOpen(open) {
        if (closeTimer) {
            clearTimeout(closeTimer);
            closeTimer = null;
        }
        switcher?.classList.toggle("is-open", open);
        button?.setAttribute("aria-expanded", open ? "true" : "false");
    }
    function scheduleClose() {
        if (closeTimer) clearTimeout(closeTimer);
        closeTimer = setTimeout(() => setOpen(false), 220);
    }
    function closeAndReturnFocus() {
        suppressFocusOpen = true;
        button?.focus({ preventScroll: true });
        setOpen(false);
        setTimeout(() => { suppressFocusOpen = false; }, 0);
    }
    button?.addEventListener("click", () => setOpen(true));
    switcher?.addEventListener("pointerenter", (event) => {
        if (event.pointerType !== "touch") setOpen(true);
    });
    switcher?.addEventListener("pointerleave", (event) => {
        if (event.pointerType !== "touch") scheduleClose();
    });
    switcher?.addEventListener("focusin", () => {
        if (!suppressFocusOpen) setOpen(true);
    });
    switcher?.addEventListener("focusout", (event) => {
        if (!switcher.contains(event.relatedTarget)) scheduleClose();
    });
    choices.forEach((choice) => choice.addEventListener("click", () => {
        const theme = choice.dataset.themeChoice;
        apply(theme);
        if (switcher?.contains(choice)) closeAndReturnFocus();
        try { localStorage.setItem(key, theme); } catch (_) { /* theme still works for this page */ }
    }));
    document.addEventListener("pointerdown", (event) => {
        if (switcher && !switcher.contains(event.target)) setOpen(false);
        for (const menu of navigationMenus) if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener("focusin", (event) => {
        for (const menu of navigationMenus) if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        const openMenu = navigationMenus.find((menu) => menu.open);
        if (openMenu) {
            event.preventDefault();
            openMenu.open = false;
            openMenu.querySelector("summary").focus({ preventScroll: true });
        } else if (switcher?.classList.contains("is-open")) {
            event.preventDefault();
            closeAndReturnFocus();
        }
    });
})();
