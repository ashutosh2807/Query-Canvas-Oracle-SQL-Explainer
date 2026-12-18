(() => {
    "use strict";

    function fileProblem(file, limits) {
        const name = file.name.trim().toLowerCase();
        const separator = name.lastIndexOf(".");
        const suffix = separator > 0 ? name.slice(separator) : "";
        if (!limits.extensions.has(suffix)) return "Unsupported file type";
        if (file.size > limits.fileBytes) return "File exceeds the upload size limit";
        if ([".sql", ".json"].includes(suffix) && file.size > limits.textBytes) return "File exceeds the editor size limit";
        if (!file.size && (!limits.textExtensions.has(suffix) || suffix === ".json")) return "Empty file";
        return "";
    }

    function relativePath(path, limits) {
        const parts = path.split("/").map((part) => part.trim().normalize("NFC"));
        if (parts.length > limits.depth || parts.some((part) => !part || part === "." || part === "..")) {
            throw new Error("The selection contains an invalid or deeply nested folder path.");
        }
        return parts;
    }

    function* batches(items, limits) {
        let batch = [];
        let size = 0;
        for (const item of items) {
            if (batch.length === limits.files || size + item.file.size > limits.batchBytes) {
                yield batch;
                batch = [];
                size = 0;
            }
            batch.push(item);
            size += item.file.size;
        }
        if (batch.length) yield batch;
    }

    function plan(files, directory, limits) {
        const folders = new Set();
        const all = files.map((file, index) => ({
            file,
            path: directory.paths[index],
            reason: fileProblem(file, limits),
        }));
        const accepted = [];
        const seen = new Set();
        function addFolders(parts) {
            let path = "";
            for (const part of parts) {
                path = path ? `${path}/${part}` : part;
                folders.add(path);
                if (folders.size > limits.folders) throw new Error(`Choose a folder with at most ${limits.folders} subfolders, including the root.`);
            }
            return path;
        }
        for (const path of directory.folders || []) addFolders(relativePath(path, limits));
        for (const item of all) {
            if (item.reason) continue;
            const parts = relativePath(item.path || "", limits);
            if (parts.length < 2) throw new Error("Choose a folder with relative file paths.");
            const path = parts.join("/");
            const key = path.toLowerCase();
            if (seen.has(key)) throw new Error("This folder contains duplicate file names.");
            seen.add(key);
            accepted.push({ ...item, path, parent: addFolders(parts.slice(0, -1)) });
        }

        const steps = [];
        if (folders.size) {
            const folderPaths = [...folders];
            const manifestBytes = new TextEncoder().encode(JSON.stringify(folderPaths)).length;
            const firstBudget = Math.max(0, limits.batchBytes - manifestBytes);
            const first = batches(accepted, { ...limits, batchBytes: firstBudget }).next().value || [];
            steps.push({ items: first, directory: { paths: first.map(({ path }) => path), folders: folderPaths } });
            const remaining = new Map();
            for (const item of accepted.slice(first.length)) {
                if (!remaining.has(item.parent)) remaining.set(item.parent, []);
                remaining.get(item.parent).push(item);
            }
            for (const [parentPath, items] of remaining) {
                for (const batch of batches(items, limits)) steps.push({ items: batch, parentPath });
            }
        }
        return { all, steps, total: accepted.length, skipped: files.length - accepted.length, folders: folders.size };
    }

    const api = { fileProblem, plan };
    if (typeof module === "object" && module.exports) module.exports = api;
    if (typeof window === "object") window.DriveFolderUpload = api;
})();
