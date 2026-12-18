(() => {
    "use strict";

    function attach(editor) {
        const frame = document.createElement("div");
        frame.className = "numbered-sql-editor";
        const gutter = document.createElement("div");
        gutter.className = "sql-line-gutter";
        gutter.setAttribute("aria-hidden", "true");
        const numbers = document.createElement("div");
        numbers.className = "sql-line-numbers";
        const activeLine = document.createElement("div");
        activeLine.className = "sql-active-line";
        activeLine.setAttribute("aria-hidden", "true");
        activeLine.hidden = true;
        gutter.append(numbers);
        editor.before(frame);
        frame.append(gutter, editor, activeLine);

        let total = 1;
        let lineHeight = 1;
        let topPadding = 0;
        let firstRendered = -1;
        let lastRendered = -1;
        let frameRequest = 0;
        let caretOffset = 0;
        let caretLine = 0;

        function highlight(top) {
            activeLine.hidden = document.activeElement !== editor || editor.disabled || editor.readOnly;
            if (activeLine.hidden) return;
            const offset = editor.selectionDirection === "backward" ? editor.selectionStart : editor.selectionEnd;
            const value = editor.value;
            const start = Math.min(caretOffset, offset);
            const end = Math.max(caretOffset, offset);
            const step = offset < caretOffset ? -1 : 1;
            if (start < end) {
                for (let newline = value.indexOf("\n", start); newline !== -1 && newline < end;
                    newline = value.indexOf("\n", newline + 1)) {
                    caretLine += step;
                }
            }
            caretOffset = offset;
            const y = topPadding + caretLine * lineHeight - top;
            const visibleTop = Math.max(y, 0);
            const visibleBottom = Math.min(y + lineHeight, editor.clientHeight);
            if (visibleBottom <= visibleTop) {
                activeLine.hidden = true;
                return;
            }
            activeLine.dataset.line = caretLine + 1;
            activeLine.style.top = `${visibleTop}px`;
            activeLine.style.height = `${visibleBottom - visibleTop}px`;
        }

        function render() {
            frameRequest = 0;
            if (!editor.clientHeight) return;
            const top = editor.scrollTop;
            const first = Math.min(total - 1, Math.max(0, Math.floor((top - topPadding) / lineHeight)));
            const last = Math.min(total, first + Math.ceil(editor.clientHeight / lineHeight) + 2);
            if (first !== firstRendered || last !== lastRendered) {
                numbers.textContent = Array.from({ length: last - first }, (_, offset) => first + offset + 1).join("\n");
                firstRendered = first;
                lastRendered = last;
            }
            numbers.style.transform = `translateY(${topPadding + first * lineHeight - top}px)`;
            highlight(top);
        }

        function scheduleRender() {
            if (!frameRequest) frameRequest = requestAnimationFrame(render);
        }

        function measure() {
            const style = getComputedStyle(editor);
            lineHeight = parseFloat(style.lineHeight);
            topPadding = parseFloat(style.paddingTop) + parseFloat(style.borderTopWidth);
            gutter.style.fontFamily = style.fontFamily;
            gutter.style.fontSize = style.fontSize;
            gutter.style.lineHeight = style.lineHeight;
            scheduleRender();
        }

        function recount() {
            const value = editor.value;
            total = 1;
            caretOffset = 0;
            caretLine = 0;
            for (let newline = value.indexOf("\n"); newline !== -1; newline = value.indexOf("\n", newline + 1)) total++;
            gutter.style.setProperty("--gutter-digits", `${Math.max(2, String(total).length)}ch`);
            scheduleRender();
        }

        const lifetime = new AbortController();
        const options = { signal: lifetime.signal };
        const observer = window.ResizeObserver ? new ResizeObserver(measure) : null;
        editor.addEventListener("input", recount, options);
        editor.addEventListener("scroll", scheduleRender, { ...options, passive: true });
        for (const event of ["focus", "blur", "click", "keyup", "select", "selectionchange"]) {
            editor.addEventListener(event, scheduleRender, options);
        }
        editor.form?.addEventListener("reset", () => requestAnimationFrame(recount), options);
        window.addEventListener("pageshow", recount, options);
        if (observer) observer.observe(editor);
        else {
            window.addEventListener("resize", measure, options);
            editor.closest("details")?.addEventListener("toggle", measure, options);
        }
        measure();
        recount();
        return () => {
            lifetime.abort();
            observer?.disconnect();
            cancelAnimationFrame(frameRequest);
        };
    }

    window.QueryCanvasLineNumbers = { attach };
    for (const editor of document.querySelectorAll("textarea[data-line-numbers]")) {
        attach(editor);
    }
})();
