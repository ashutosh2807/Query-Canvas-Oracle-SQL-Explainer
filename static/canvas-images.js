(() => {
    "use strict";
    const byId = id => document.getElementById(id);
    const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
    const maxFile = 20 * 1024 * 1024;
    const maxSource = 640 * 1024;
    const extensions = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
    const unsupported = "Choose a valid PNG, JPEG, WebP or GIF image up to 20 MiB.";
    const adjustments = {
        imageZoom: 100, imageX: 50, imageY: 50,
        imageBrightness: 100, imageContrast: 100, imageSaturation: 100,
    };

    // Only accept the static formats our encoder produces. Never resolve file
    // paths, arbitrary URLs, SVG or other active content from a diagram.
    function dimensions(src) {
        if (typeof src !== "string" || src.length > maxSource) return null;
        const prefix = /^data:image\/(png|webp);base64,/.exec(src);
        if (!prefix) return null;
        let bytes;
        try { bytes = atob(src.slice(prefix[0].length, prefix[0].length + 48)); }
        catch { return null; }
        const data = Uint8Array.from(bytes, c => c.charCodeAt(0));
        if (data.length < 30) return null;
        const view = new DataView(data.buffer);
        let w, h;
        if (prefix[1] === "png" && bytes.startsWith("\x89PNG\r\n\x1a\n") && bytes.slice(12, 16) === "IHDR") {
            w = view.getUint32(16);
            h = view.getUint32(20);
        } else if (prefix[1] === "webp" && bytes.startsWith("RIFF") && bytes.slice(8, 12) === "WEBP") {
            const chunk = bytes.slice(12, 16);
            if (chunk === "VP8 ") {
                w = view.getUint16(26, true) & 16383;
                h = view.getUint16(28, true) & 16383;
            } else if (chunk === "VP8L") {
                const bits = view.getUint32(21, true);
                w = (bits & 16383) + 1;
                h = ((bits >>> 14) & 16383) + 1;
            } else if (chunk === "VP8X" && !(data[20] & 2)) {
                w = (view.getUint32(24, true) & 0xffffff) + 1;
                h = data[27] + data[28] * 256 + data[29] * 65536 + 1;
            }
        }
        return w > 0 && h > 0 && w <= 1600 && h <= 1600 ? { w, h } : null;
    }

    function normalized(node = {}) {
        const settings = {
            imageFit: ["cover", "stretch"].includes(node.imageFit) ? node.imageFit : "contain",
            imageRotation: [90, 180, 270].includes(node.imageRotation) ? node.imageRotation : 0,
            imageFlipX: node.imageFlipX === true,
            imageFlipY: node.imageFlipY === true
        };
        for (const [key, value] of Object.entries(adjustments)) {
            settings[key] = Number.isFinite(node[key])
                ? clamp(node[key], key === "imageZoom" ? 100 : 0, Number(byId(key).max)) : value;
        }
        if (dimensions(node.imageSrc) && /^data:image\/(?:webp|png);base64,[a-zA-Z0-9+/]+={0,2}$/.test(node.imageSrc)) {
            settings.imageSrc = node.imageSrc;
        }
        return settings;
    }

    function encode(canvas, type) {
        return new Promise((resolve, reject) => {
            canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("The image could not be prepared.")), type, 0.9);
        });
    }

    async function prepare(file) {
        if (!file?.size || file.size > maxFile) throw new Error(unsupported);
        const head = String.fromCharCode(...new Uint8Array(await file.slice(0, 12).arrayBuffer()));
        if (!(head.startsWith("\x89PNG\r\n\x1a\n") || head.startsWith("\xff\xd8\xff")
            || (head.startsWith("RIFF") && head.endsWith("WEBP")) || /^GIF8[79]a/.test(head))) {
            throw new Error(unsupported);
        }
        // Decode one frame and re-encode locally, stripping metadata. Small
        // graphics keep lossless PNG, photos are bounded for drafts and undo.
        const bitmap = await createImageBitmap(file).catch(() => { throw new Error(unsupported); });
        try {
            const canvas = document.createElement("canvas");
            const ctx = canvas.getContext("2d");
            let length = Math.min(1600, Math.max(bitmap.width, bitmap.height));
            while (length > 0) {
                const scale = length / Math.max(bitmap.width, bitmap.height);
                canvas.width = Math.max(1, Math.round(bitmap.width * scale));
                canvas.height = Math.max(1, Math.round(bitmap.height * scale));
                ctx.imageSmoothingQuality = "high";
                ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
                let blob = await encode(canvas, "image/png");
                if (blob.size > 128 * 1024) blob = await encode(canvas, "image/webp");
                if (blob.size * 4 / 3 + 30 <= maxSource) {
                    const imageSrc = await new Promise((resolve, reject) => {
                        const reader = new FileReader();
                        reader.onload = () => resolve(reader.result);
                        reader.onerror = () => reject(reader.error);
                        reader.readAsDataURL(blob);
                    });
                    if (!dimensions(imageSrc)) break;
                    const ratio = canvas.width / canvas.height;
                    return {
                        imageSrc, label: file.name.replace(/\.[^.]+$/, "").trim().slice(0, 80) || "Image",
                        width: clamp(Math.round(200 * ratio), 100, 280),
                        height: clamp(Math.round(280 / ratio), 48, 200)
                    };
                }
                length = Math.floor(length * 0.75);
            }
            throw new Error("The image could not be prepared. Try a smaller image.");
        } finally { bitmap.close(); }
    }

    // The same focal point, rotation and crop apply in the editor, on the
    // canvas and in the SVG used for all three downloadable formats.
    function geometry(node, width, height) {
        const size = dimensions(node.imageSrc);
        const sideways = node.imageRotation % 180 !== 0;
        const w = sideways ? size.h : size.w, h = sideways ? size.w : size.h;
        const fit = node.imageFit === "cover" ? Math.max : Math.min;
        const factor = fit(width / w, height / h);
        const scaledW = (node.imageFit === "stretch" ? width : w * factor) * node.imageZoom / 100;
        const scaledH = (node.imageFit === "stretch" ? height : h * factor) * node.imageZoom / 100;
        const dx = width - scaledW, dy = height - scaledH;
        return {
            w: sideways ? scaledH : scaledW, h: sideways ? scaledW : scaledH,
            x: dx * node.imageX / 100 + scaledW / 2, y: dy * node.imageY / 100 + scaledH / 2,
            dx, dy,
            flip: (node.imageFlipX ? -1 : 1) + "," + (node.imageFlipY ? -1 : 1),
            filter: "brightness(" + node.imageBrightness + "%) contrast(" + node.imageContrast + "%) saturate(" + node.imageSaturation + "%)"
        };
    }

    function paint(frame) {
        const node = frame.imageNode;
        const img = frame.firstChild;
        if (!node.imageSrc || !img?.style || !frame.clientWidth || !frame.clientHeight) return;
        const g = geometry(node, frame.clientWidth, frame.clientHeight);
        Object.assign(img.style, {
            width: g.w + "px", height: g.h + "px", left: g.x + "px", top: g.y + "px",
            transform: "translate(-50%, -50%) scale(" + g.flip + ") rotate(" + node.imageRotation + "deg)",
            filter: g.filter,
        });
    }

    const resizer = new ResizeObserver(entries => {
        for (const entry of entries) paint(entry.target);
    });

    function frameFor(node) {
        const frame = document.createElement("span");
        frame.className = "canvas-image-frame";
        frame.imageNode = node;
        if (node.imageSrc) {
            const img = new Image();
            img.draggable = false;
            img.alt = node.label || "Image";
            img.onerror = () => {
                resizer.unobserve(frame);
                frame.textContent = "Image unavailable";
            };
            img.src = node.imageSrc;
            frame.append(img);
            resizer.observe(frame);
        } else {
            frame.textContent = "Image unavailable";
        }
        return frame;
    }

    function exportImage(element, node, x, y, radius, zoom, xml, index) {
        const frame = element.querySelector(".canvas-image-frame");
        if (!frame || !node.imageSrc || !frame.clientWidth || !frame.clientHeight) return "";
        const box = element.getBoundingClientRect();
        const art = frame.getBoundingClientRect();
        const left = x + (art.left - box.left) / zoom, top = y + (art.top - box.top) / zoom;
        const w = frame.clientWidth, h = frame.clientHeight;
        const g = geometry(node, w, h);
        const clipId = "photo-clip-" + index;
        return '<defs><clipPath id="' + clipId + '"><rect width="' + w + '" height="' + h + '" rx="' + radius + '"/></clipPath></defs>'
            + '<g transform="translate(' + left + ' ' + top + ')"><g clip-path="url(#' + clipId + ')">'
            + '<image href="' + xml(node.imageSrc) + '" preserveAspectRatio="none" width="' + g.w + '" height="' + g.h
            + '" x="' + (-g.w / 2) + '" y="' + (-g.h / 2) + '" style="filter:' + g.filter
            + '" transform="translate(' + g.x + ' ' + g.y + ') scale(' + g.flip + ') rotate(' + node.imageRotation + ')"/></g></g>';
    }

    const controls = byId("canvasImageControls");
    const preview = byId("imagePreview");
    const sliders = [...controls.querySelectorAll("input[type=range]")];
    const dialog = byId("nodeDialog");
    const input = byId("canvasImageFile");
    const save = byId("confirmNodeButton");
    let draft = null;
    let drag = null;

    function updatePreview() {
        if (!draft) return;
        const w = byId("newNodeWidth").valueAsNumber || 240;
        const h = byId("newNodeHeight").valueAsNumber || 160;
        const scale = Math.min((preview.parentElement.clientWidth - 12) / w, 158 / h);
        preview.style.width = Math.max(1, w * scale) + "px";
        preview.style.height = Math.max(1, h * scale) + "px";
        byId("imageFit").value = draft.imageFit;
        for (const id of ["imageFlipX", "imageFlipY"]) byId(id).setAttribute("aria-pressed", draft[id]);
        for (const slider of sliders) {
            slider.value = draft[slider.id];
            slider.nextElementSibling.value = slider.value + "%";
        }
        paint(preview.firstChild);
    }

    function edit(node) {
        draft = node?.shape === "image" ? normalized(node) : null;
        input.multiple = !draft;
        controls.hidden = !draft;
        dialog.classList.toggle("is-image-editor", !!draft);
        byId("imageEditStatus").hidden = true;
        preview.replaceChildren();
        save.disabled = false;
        drag = null;
        if (draft) {
            preview.append(frameFor(draft));
            requestAnimationFrame(updatePreview);
        }
    }

    new ResizeObserver(updatePreview).observe(preview.parentElement);
    dialog.addEventListener("close", () => edit(null));
    byId("imageFit").onchange = event => {
        draft.imageFit = event.target.value;
        updatePreview();
    };
    byId("imageRotate").onclick = () => {
        draft.imageRotation = (draft.imageRotation + 90) % 360;
        updatePreview();
    };
    for (const id of ["imageFlipX", "imageFlipY"]) byId(id).onclick = () => {
        draft[id] = !draft[id];
        updatePreview();
    };
    byId("imageReset").onclick = () => {
        Object.assign(draft, normalized());
        updatePreview();
    };
    for (const slider of sliders) slider.oninput = () => {
        draft[slider.id] = slider.valueAsNumber;
        updatePreview();
    };
    for (const field of ["newNodeWidth", "newNodeHeight"]) byId(field).addEventListener("input", updatePreview);
    preview.onpointerdown = event => {
        if (!draft?.imageSrc || event.button !== 0) return;
        const { dx, dy } = geometry(draft, preview.clientWidth, preview.clientHeight);
        drag = { x: event.clientX, y: event.clientY, dx, dy, startX: draft.imageX, startY: draft.imageY };
        preview.setPointerCapture(event.pointerId);
    };
    preview.onpointermove = event => {
        if (!drag || !preview.hasPointerCapture(event.pointerId)) return;
        if (Math.abs(drag.dx) >= 1) draft.imageX = clamp(Math.round(drag.startX + 100 * (event.clientX - drag.x) / drag.dx), 0, 100);
        if (Math.abs(drag.dy) >= 1) draft.imageY = clamp(Math.round(drag.startY + 100 * (event.clientY - drag.y) / drag.dy), 0, 100);
        updatePreview();
    };
    preview.onlostpointercapture = () => { drag = null; };

    function setup({ canEdit, board, add }) {
        input.multiple = true;
        const pending = new WeakMap();
        async function insert(files, point, drop) {
            if (!files.length || !canEdit()) return;
            const destination = board();
            const previous = draft;
            const status = byId(previous ? "imageEditStatus" : "canvasImageError");
            const button = previous ? save : byId("addCanvasImage");
            const token = {};
            pending.set(button, token);
            button.disabled = true;
            status.hidden = false;
            status.dataset.busy = "true";
            const current = () => pending.get(button) === token && previous === draft && canEdit() && board() === destination;
            let filename = "";
            try {
                // Prepare one at a time and only commit when the whole selection is ready.
                const items = [];
                let embedded = 0;
                for (const file of files) {
                    filename = file.name;
                    status.textContent = "Preparing image " + (items.length + 1) + " of " + files.length + "…";
                    const result = await prepare(file);
                    if (!current()) return;
                    embedded += result.imageSrc.length;
                    if (embedded > 8 * 1024 * 1024) throw new Error("The selection exceeds 8 MiB after compression. Choose fewer images.");
                    items.push({ ...normalized(), ...result });
                }
                filename = "";
                if (previous) {
                    draft.imageSrc = items[0].imageSrc;
                    preview.replaceChildren(frameFor(draft));
                    updatePreview();
                } else add(items, point, drop);
            } catch (error) {
                if (current()) {
                    delete status.dataset.busy;
                    status.textContent = (filename ? filename + " — " : "") + (error.message || unsupported);
                }
            } finally {
                if (pending.get(button) === token) {
                    button.disabled = false;
                    if (status.dataset.busy) status.hidden = true;
                    pending.delete(button);
                }
            }
        }
        input.onchange = () => {
            const files = [...input.files];
            input.value = "";
            insert(files);
        };
        byId("addCanvasImage").onclick = byId("replaceCanvasImage").onclick = () => input.click();
        function pickFromDrive() {
            window.QueryCanvasDrive.show({
                mode: "pick", extensions,
                async onOpen(entry) {
                    const api = new URL(byId("driveDocumentDialog").dataset.api, location.href);
                    const url = new URL(encodeURIComponent(entry.id) + "/preview/file/", api);
                    const response = await fetch(url, { credentials: "same-origin" });
                    if (!response.ok || !response.headers.get("Content-Type")?.startsWith("image/")) {
                        throw new Error("Drive could not open this image. Check its size and your download permission.");
                    }
                    const blob = await response.blob();
                    await insert([new File([blob], entry.name, { type: blob.type })]);
                }
            });
        }
        if (byId("addDriveImage")) byId("addDriveImage").onclick = byId("replaceDriveImage").onclick = pickFromDrive;
        return insert;
    }

    window.QueryCanvasImages = { normalized, frameFor, exportImage, edit, values: () => draft, setup };
})();
