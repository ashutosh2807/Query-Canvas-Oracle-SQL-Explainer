(() => {
    "use strict";

    const databaseName = "querycanvas-graph-history";
    const maxVersions = 20;
    const maxBytes = 24 * 1024 * 1024;
    let opening;

    function database() {
        if (!opening) {
            opening = new Promise((resolve, reject) => {
                const request = indexedDB.open(databaseName, 1);
                request.onupgradeneeded = () => {
                    request.result.createObjectStore("streams");
                    request.result.createObjectStore("snapshots");
                };
                request.onsuccess = () => {
                    const connection = request.result;
                    connection.onversionchange = () => {
                        connection.close();
                        opening = null;
                    };
                    connection.onclose = () => { opening = null; };
                    resolve(connection);
                };
                request.onerror = () => reject(request.error);
            }).catch((error) => {
                opening = null;
                throw error;
            });
        }
        return opening;
    }

    async function transact(mode, work) {
        const connection = await database();
        return new Promise((resolve, reject) => {
            const transaction = connection.transaction(["streams", "snapshots"], mode);
            let result = null;
            transaction.oncomplete = () => resolve(result);
            transaction.onabort = () => reject(transaction.error || new Error("Diagram history storage was interrupted."));
            work(transaction.objectStore("streams"), transaction.objectStore("snapshots"), (value) => { result = value; });
        });
    }

    function summary({ id, number, author, created_at }) {
        return { id, number, author, created_at };
    }

    async function record({ boardKey, view, snapshot, previous, author }) {
        if (typeof snapshot !== "string" || !snapshot.length) throw new TypeError("A diagram snapshot is required.");
        // Conservatively budget the encoded snapshot as two bytes per UTF-16 code unit.
        if (snapshot.length * 2 > maxBytes) {
            throw new DOMException("This diagram exceeds the browser history size limit.", "QuotaExceededError");
        }
        const key = [boardKey, view];
        const timestamp = new Date().toISOString();
        return transact("readwrite", (streams, snapshots, result) => {
            const stream = streams.get(key);
            stream.onsuccess = () => {
                const versions = stream.result || [];
                function append(text, editor) {
                    const number = (versions.at(-1)?.number || 0) + 1;
                    const row = { id: number, number, author: editor || null, created_at: timestamp, bytes: text.length * 2 };
                    versions.push(row);
                    snapshots.put(text, [...key, row.id]);
                    return row;
                }
                function write() {
                    const version = append(snapshot, author);
                    let bytes = versions.reduce((total, row) => total + row.bytes, 0);
                    while (versions.length > maxVersions || bytes > maxBytes) {
                        const oldest = versions.shift();
                        snapshots.delete([...key, oldest.id]);
                        bytes -= oldest.bytes;
                    }
                    streams.put(versions, key);
                    result(summary(version));
                }

                if (versions.length) {
                    const latest = snapshots.get([...key, versions.at(-1).id]);
                    latest.onsuccess = () => {
                        if (latest.result !== snapshot) write();
                    };
                } else {
                    if (typeof previous === "string" && previous && previous !== snapshot && previous.length * 2 <= maxBytes) {
                        append(previous, null);
                    }
                    write();
                }
            };
        });
    }

    function list(boardKey, view) {
        return transact("readonly", (streams, _snapshots, result) => {
            const request = streams.get([boardKey, view]);
            request.onsuccess = () => result((request.result || []).slice().reverse().map(summary));
        });
    }

    function get(boardKey, view, id) {
        const key = [boardKey, view];
        return transact("readonly", (streams, snapshots, result) => {
            const stream = streams.get(key);
            stream.onsuccess = () => {
                const version = stream.result?.find((row) => row.id === Number(id));
                if (!version) return;
                const request = snapshots.get([...key, version.id]);
                request.onsuccess = () => {
                    if (request.result !== undefined) result({ ...summary(version), snapshot: request.result });
                };
            };
        });
    }

    window.QueryCanvasGraphHistory = { record, list, get, maxVersions };
})();
