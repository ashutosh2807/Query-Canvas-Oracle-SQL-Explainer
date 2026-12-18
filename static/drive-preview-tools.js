window.createDrivePreviewTools = function ({ dialog, el, makeButton, formatSize }) {
    const button = (name, run) => makeButton(name, "button button-outline button-small", run);

    async function copy(text, output) {
        try {
            await navigator.clipboard.writeText(text);
            output.replaceChildren(el("p", "", "Copied to clipboard."));
        } catch {
            const field = el("textarea", "drive-copy-value");
            field.readOnly = true;
            field.value = text;
            field.setAttribute("aria-label", "Text to copy");
            output.replaceChildren(el("p", "", "Press Ctrl+C or Command+C to copy the selected text."), field);
            field.select();
        }
    }

    function searchInput(label, submit, maxLength = 200) {
        const input = el("input");
        input.type = "search";
        input.placeholder = label;
        input.maxLength = maxLength;
        input.setAttribute("aria-label", label);
        input.addEventListener("keydown", (event) => {
            if (event.key === "Enter") { event.preventDefault(); submit(event); }
        });
        const focus = (event) => {
            if (!input.isConnected || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "f") return;
            event.preventDefault();
            input.focus();
            input.select();
        };
        dialog.addEventListener("keydown", focus);
        dialog.addEventListener("close", () => dialog.removeEventListener("keydown", focus), { once: true });
        return input;
    }

    function numberedText(text) {
        const frame = el("div", "drive-code-preview");
        frame.tabIndex = 0;
        frame.setAttribute("role", "region");
        frame.setAttribute("aria-label", "Text preview");
        const gutter = el("div", "drive-code-gutter");
        gutter.setAttribute("aria-hidden", "true");
        const numbers = el("span");
        const content = el("pre", "", text);
        const count = (text.match(/\r\n?|\n/g)?.length || 0) + 1;
        frame.style.setProperty("--drive-code-lines", count);
        frame.style.setProperty("--drive-code-digits", String(count).length);
        gutter.append(numbers);
        frame.append(gutter, content);

        let first = 0;
        let last = 0;
        function renderNumbers() {
            if (!frame.isConnected) return;
            const style = getComputedStyle(content);
            const lineHeight = Number.parseFloat(style.lineHeight);
            const padding = Number.parseFloat(style.paddingTop);
            const start = Math.max(1, Math.floor((frame.scrollTop - padding) / lineHeight));
            const end = Math.min(count, start + Math.ceil(frame.clientHeight / lineHeight) + 2);
            if (start === first && end === last) return;
            first = start;
            last = end;
            numbers.style.top = `${padding + (start - 1) * lineHeight}px`;
            numbers.textContent = Array.from({ length: end - start + 1 }, (_, index) => start + index).join("\n");
        }
        frame.addEventListener("scroll", renderNumbers, { passive: true });
        const resize = new ResizeObserver(renderNumbers);
        resize.observe(frame);
        dialog.addEventListener("close", () => resize.disconnect(), { once: true });
        return frame;
    }

    function textTools(preview) {
        const parts = [...preview.querySelectorAll("pre, td, th")].map((element) => ({ element, text: element.textContent }));
        if (!parts.length) return;
        const copyParts = [...preview.querySelectorAll("pre, tr")];
        const toolbar = el("div", "drive-preview-tools");
        const output = el("div", "drive-preview-note");
        const status = el("span", "drive-find-status");
        let hits = [];
        let index = -1;
        let active;
        let limited = false;
        function advance() {
            if (!hits.length) return;
            if (active) active.element.textContent = active.text;
            index = (index + 1) % hits.length;
            const { part, start, end } = hits[index];
            active = part;
            const mark = el("mark", "drive-preview-match", part.text.slice(start, end));
            part.element.replaceChildren(part.text.slice(0, start), mark, part.text.slice(end));
            mark.scrollIntoView({ block: "nearest", inline: "nearest" });
            status.textContent = `${index + 1} of ${hits.length} matches${limited ? " (limited to first 1,024)" : ""}`;
        }
        function find() {
            const query = input.value.trim();
            if (active) active.element.textContent = active.text;
            active = null;
            hits = [];
            limited = false;
            if (query) {
                const literal = Array.from(query, (char) => "\\^$.*+?()[]{}|".includes(char) ? "\\" + char : char).join("");
                const pattern = new RegExp(literal, "giu");
                records: for (const part of parts) {
                    for (const match of part.text.matchAll(pattern)) {
                        if (hits.length === 1024) {
                            limited = true;
                            break records;
                        }
                        hits.push({ part, start: match.index, end: match.index + match[0].length });
                    }
                }
            }
            index = -1;
            next.disabled = hits.length < 2;
            status.textContent = query && !hits.length ? "No matches in the preview." : "";
            advance();
        }
        const input = searchInput("Find in preview", find);
        const next = button("Next match", advance);
        next.disabled = true;
        toolbar.append(input, button("Find", find), next, button("Copy text", () => {
            const value = copyParts.map((part) => part.cells
                ? [...part.cells].map((cell) => cell.textContent).join("\t") : part.textContent).join("\n");
            copy(value, output);
        }), status);
        preview.prepend(toolbar, output);
    }

    function zoomTools(canvas) {
        const toolbar = el("div", "drive-zoom-tools");
        const percentage = el("span", "", "Fit");
        const minus = button("−", () => setZoom(Math.max(10, scale() - 25)));
        const plus = button("+", () => setZoom(Math.min(300, scale() + 25)));
        minus.setAttribute("aria-label", "Zoom out");
        plus.setAttribute("aria-label", "Zoom in");
        let level = null;
        let image;
        function scale() {
            if (level !== null) return level;
            if (!image?.naturalWidth) return 100;
            return Math.max(1, Math.round(Math.min(
                1, (canvas.clientWidth - 12) / image.naturalWidth, window.innerHeight * .58 / image.naturalHeight
            ) * 100));
        }
        function setZoom(value) {
            level = value;
            const percent = scale();
            if (image) {
                image.classList.toggle("drive-image-scaled", level !== null);
                image.style.width = level === null ? "" : `${Math.round(image.naturalWidth * percent / 100)}px`;
            }
            percentage.textContent = level === null ? "Fit" : `${percent}%`;
            minus.disabled = !image || percent <= 10;
            plus.disabled = !image || percent >= 300;
        }
        toolbar.append(minus, percentage, plus, button("Fit", () => setZoom(null)), button("100%", () => setZoom(100)));
        setZoom(null);
        return { toolbar, show(picture) { image = picture; canvas.replaceChildren(image); setZoom(level); } };
    }

    function pdfViewport() {
        const stage = el("div", "drive-pdf-stage");
        const viewport = el("div", "drive-pdf-viewport");
        viewport.tabIndex = 0;
        viewport.setAttribute("role", "region");
        viewport.setAttribute("aria-label", "PDF page viewport");
        const sheet = el("div", "drive-pdf-sheet");
        const marks = el("div", "drive-pdf-marks");
        marks.setAttribute("aria-hidden", "true");
        const controls = el("div", "drive-pdf-zoom");
        controls.setAttribute("role", "group");
        controls.setAttribute("aria-label", "PDF zoom controls");
        const value = el("span", "drive-pdf-zoom-value", "Fit");
        value.setAttribute("aria-live", "polite");
        const zoomButton = (text, label, fn) => {
            const control = makeButton(text, "drive-pdf-zoom-button", fn);
            control.setAttribute("aria-label", label);
            control.title = label;
            return control;
        };
        const minus = zoomButton("−", "Zoom out", () => selectZoom(Math.max(10, scale() - 20)));
        const plus = zoomButton("+", "Zoom in", () => selectZoom(Math.min(300, scale() + 20)));
        const fit = zoomButton("Fit", "Fit", () => selectZoom(null));
        const actual = zoomButton("100%", "Actual size", () => selectZoom(100));
        controls.append(minus, value, plus, fit, actual);
        sheet.append(marks);
        viewport.append(sheet);
        stage.append(viewport, controls);

        let image;
        let zoom = null;
        function scale() {
            if (zoom !== null) return zoom;
            if (!image) return 100;
            const padding = getComputedStyle(viewport);
            const width = viewport.clientWidth - parseFloat(padding.paddingLeft) - parseFloat(padding.paddingRight);
            const height = viewport.clientHeight - parseFloat(padding.paddingTop) - parseFloat(padding.paddingBottom);
            return Math.max(1, Math.floor(100 * Math.min(1, width / image.naturalWidth, height / image.naturalHeight)));
        }
        function applyZoom() {
            const percentage = scale();
            if (image) {
                image.classList.toggle("drive-image-scaled", zoom !== null);
                sheet.style.width = `${Math.max(1, Math.floor(image.naturalWidth * percentage / 100))}px`;
            }
            value.textContent = zoom === null ? "Fit" : `${percentage}%`;
            fit.setAttribute("aria-pressed", String(zoom === null));
            actual.setAttribute("aria-pressed", String(zoom === 100));
            minus.disabled = !image || percentage <= 10;
            plus.disabled = !image || percentage >= 300;
            fit.disabled = actual.disabled = !image;
        }
        function selectZoom(next) {
            const view = viewport.getBoundingClientRect();
            const before = sheet.getBoundingClientRect();
            const centerX = view.left + viewport.clientWidth / 2;
            const centerY = view.top + viewport.clientHeight / 2;
            zoom = next;
            applyZoom();
            if (next === null) { viewport.scrollTo(0, 0); return; }
            const after = sheet.getBoundingClientRect();
            if (before.width && before.height) {
                viewport.scrollLeft += after.left + (centerX - before.left) * after.width / before.width - centerX;
                viewport.scrollTop += after.top + (centerY - before.top) * after.height / before.height - centerY;
            }
        }
        const observer = new ResizeObserver(() => { if (stage.isConnected && zoom === null) applyZoom(); });
        observer.observe(viewport);
        dialog.addEventListener("close", () => observer.disconnect(), { once: true });
        applyZoom();
        return {
            stage, viewport,
            show(picture) {
                image = picture;
                sheet.replaceChildren(image, marks);
                applyZoom();
                viewport.scrollTo(0, 0);
            },
            highlight(hits, selected, reveal) {
                const fragment = document.createDocumentFragment();
                let active;
                for (const hit of hits) {
                    for (const rect of hit.rects) {
                        if (!Array.isArray(rect) || rect.length !== 4 || !rect.every(Number.isFinite)) continue;
                        const [x, y, width, height] = rect;
                        if (x < 0 || y < 0 || width <= 0 || height <= 0 || x + width > 1.000001 || y + height > 1.000001) continue;
                        const mark = el("span", "drive-pdf-highlight");
                        if (hit === selected) {
                            mark.classList.add("is-current");
                            active ??= mark;
                        }
                        mark.style.left = `${x * 100}%`;
                        mark.style.top = `${y * 100}%`;
                        mark.style.width = `${width * 100}%`;
                        mark.style.height = `${height * 100}%`;
                        fragment.append(mark);
                    }
                }
                marks.replaceChildren(fragment);
                if (!active || !reveal) return;
                const target = active.getBoundingClientRect();
                const visible = viewport.getBoundingClientRect();
                if (target.top < visible.top + 14 || target.bottom > visible.bottom - 66) {
                    viewport.scrollTop += (target.top + target.bottom) / 2 - (visible.top + viewport.clientHeight / 2);
                }
                if (target.left < visible.left + 14 || target.right > visible.right - 14) {
                    viewport.scrollLeft += (target.left + target.right) / 2 - (visible.left + viewport.clientWidth / 2);
                }
            }
        };
    }

    function pdfTextTools(readText, activePage, showPage, highlight) {
        const toolbar = el("div", "drive-pdf-search");
        const group = el("div", "drive-pdf-search-controls");
        const output = el("div", "drive-pdf-copy-result");
        const status = el("span", "drive-pdf-find-count");
        status.setAttribute("role", "status");
        let count = 0;
        let hits = [];
        let index = 0;
        let truncated = false;
        let pageVersion = 0;
        let submitted = "";
        let revealPage = null;
        function drawHighlights(reveal = false) {
            const page = activePage();
            highlight(hits.filter((hit) => hit.page === page), hits[index], reveal);
        }
        function showHit() {
            const hit = hits[index];
            const noun = hits.some((item) => item.rects.length) ? "matches" : "matching pages";
            status.textContent = `${index + 1} of ${hits.length} ${noun}${truncated ? " (limited search)" : ""}`;
            if (hit.page === activePage()) drawHighlights(true);
            revealPage = hit.page;
            showPage(hit.page);
        }
        function step(direction) {
            if (!hits.length) return;
            index = (index + direction + hits.length) % hits.length;
            showHit();
        }
        function clear() {
            count++;
            hits = [];
            submitted = "";
            revealPage = null;
            previous.disabled = next.disabled = true;
            status.textContent = "";
            drawHighlights();
        }
        async function find() {
            clear();
            const attempt = ++count;
            const query = input.value.trim();
            if (!query) return;
            const indicator = window.DriveProgress?.spinner("Finding matches");
            if (indicator) status.replaceChildren(indicator);
            else status.textContent = "Finding matches…";
            try {
                const result = await readText({ query });
                if (!input.isConnected || attempt !== count) return;
                submitted = query;
                hits = result.matches.flatMap((page) => {
                    const matches = result.highlights?.[page];
                    return Array.isArray(matches) && matches.length
                        ? matches.map((rects) => ({ page, rects: Array.isArray(rects) ? rects : [] }))
                        : [{ page, rects: [] }];
                });
                truncated = result.truncated;
                index = Math.max(0, hits.findIndex((hit) => hit.page >= activePage()));
                previous.disabled = next.disabled = hits.length < 2;
                if (hits.length) showHit();
                else status.textContent = result.truncated ? "No matches in the portion searched."
                    : result.has_text ? "No matches." : "This PDF has no searchable text.";
            } catch (error) {
                if (attempt === count) status.textContent = error.message;
            }
        }
        const input = searchInput("Find in PDF", (event) => {
            if (hits.length && input.value.trim() === submitted) step(event.shiftKey ? -1 : 1);
            else find();
        });
        input.addEventListener("input", clear);
        const previous = button("↑", () => step(-1));
        previous.setAttribute("aria-label", "Previous match");
        previous.title = "Previous match (Shift+Enter)";
        const next = button("↓", () => step(1));
        next.setAttribute("aria-label", "Next match");
        next.title = "Next match (Enter)";
        const copyPage = button("Copy page text", async () => {
            const page = activePage();
            if (!page) return;
            const version = pageVersion;
            copyPage.disabled = true;
            try {
                const result = await readText({ page });
                if (!output.isConnected || version !== pageVersion) return;
                if (result.text.trim()) {
                    const message = el("div");
                    output.replaceChildren(message);
                    await copy(result.text, message);
                    if (result.truncated) message.append(el("p", "", "Showing the available portion of this page."));
                } else {
                    output.textContent = "This page has no selectable text.";
                }
            } catch (error) {
                if (version === pageVersion) output.textContent = error.message;
            } finally {
                if (version === pageVersion) copyPage.disabled = false;
            }
        });
        copyPage.disabled = previous.disabled = next.disabled = true;
        group.append(input, button("Find", find), previous, next);
        toolbar.append(group, status);
        return {
            toolbar, output, copyPage,
            update(loading) {
                copyPage.disabled = loading || !activePage();
                if (loading) {
                    pageVersion++;
                    output.replaceChildren();
                } else {
                    drawHighlights(revealPage === activePage());
                    revealPage = null;
                }
            }
        };
    }

    function browseArchive(preview, initial, name, list) {
        const path = el("div", "drive-archive-path");
        const toolbar = el("div", "drive-preview-tools");
        const pane = el("div", "drive-preview-table");
        const pager = el("div", "drive-preview-tools");
        const status = el("p", "drive-preview-note");
        const input = searchInput("Find in this ZIP folder", () => load(current.path, 1), 160);
        let current = initial;
        let sequence = 0;
        let appliedQuery = "";
        toolbar.append(input, button("Find", () => load(current.path, 1)), button("Clear", () => {
            input.value = "";
            load(current.path, 1);
        }));
        preview.replaceChildren(path, toolbar, status, pane, pager);
        function enter(folder) {
            input.value = "";
            load(folder, 1);
        }
        function render(data) {
            const crumbs = [{ label: name, path: "" }, ...data.breadcrumbs];
            path.replaceChildren(...crumbs.map((crumb, index) => index === crumbs.length - 1
                ? el("strong", "", crumb.label) : button(crumb.label, () => enter(crumb.path))));
            const table = el("table");
            const heads = table.createTHead().insertRow();
            for (const label of ["Name", "Type", "Size"]) {
                const heading = el("th", "", label);
                heading.scope = "col";
                heads.append(heading);
            }
            const body = table.createTBody();
            for (const entry of data.entries) {
                const row = body.insertRow();
                const cell = row.insertCell();
                if (entry.kind === "folder") cell.append(makeButton(entry.name, "drive-quiet-button", () => enter(entry.path)));
                else cell.textContent = entry.name;
                row.insertCell().textContent = entry.kind === "folder" ? "Folder" : "File";
                row.insertCell().textContent = entry.kind === "folder" ? "—" : formatSize(entry.size);
            }
            pane.replaceChildren(table);
            const previousPage = button("Previous entries", () => load(data.path, data.page - 1, appliedQuery));
            const nextPage = button("Next entries", () => load(data.path, data.page + 1, appliedQuery));
            previousPage.disabled = data.page <= 1;
            nextPage.disabled = data.page >= data.pages;
            pager.replaceChildren(previousPage, el("span", "", `Page ${data.page} of ${data.pages}`), nextPage);
            pager.hidden = data.pages <= 1;
            status.textContent = data.total ? `${data.total} ${data.total === 1 ? "item" : "items"}` : "No matching items in this folder.";
        }
        async function load(folder, page, query = input.value.trim()) {
            const attempt = ++sequence;
            const activity = window.DriveProgress?.spinner("Reading archive directory…");
            if (activity) status.replaceChildren(activity);
            else status.textContent = "Reading archive directory…";
            try {
                const data = await list(folder, page, query);
                if (sequence !== attempt || !preview.isConnected) return;
                current = data;
                appliedQuery = query;
                render(data);
            } catch (error) {
                if (sequence === attempt) status.textContent = error.message;
            }
        }
        render(initial);
    }

    return { button, copy, numberedText, textTools, zoomTools, pdfViewport, pdfTextTools, browseArchive };
};
