// Keep the full graph and its search index in the worker. Only viewport-sized
// geometry and individual pages of results cross into the document.
"use strict";

const COL = 286, ROW = 100, PAGE = 40;
const relations = new Set(["TABLE", "VIEW", "MATERIALIZED VIEW", "SYNONYM", "RELATION"]);
const views = new Set(["VIEW","MATERIALIZED VIEW"]);
const dataLinks = new Set(["Reads","Writes","View input","Materialized view input","Synonym target"]);
const isDataNode = node => relations.has(node.kind) || node.kind === "STATEMENT";

class LineageMap {
    constructor(owners) {
        this.owners = new Set(owners);
        this.nodes = [];
        this.groups = [];
        this.types = new Map();
        this.byOwner = new Map();
        this.byKey = new Map();
        this.edgeCount = 0;
        this.revision = 0;
        for (const owner of owners) this.group(owner);
    }

    group(owner) {
        let group = this.byOwner.get(owner);
        if (!group) {
            group = { id: -this.groups.length - 1, owner, name: owner, kind: "SCHEMA",
                members: [], incoming: new Map(), outgoing: new Map(), internal: 0 };
            this.groups.push(group);
            this.byOwner.set(owner, group);
        }
        return group;
    }

    object(owner, name, kind, identity = name) {
        // A relational reference can arrive before the owning schema's catalog.
        // Indexes, triggers etc. can share a table name but have separate identities.
        const key = owner + "\0" + identity + "\0" + (relations.has(kind) ? "RELATION" : kind);
        let item = this.byKey.get(key);
        if (!item) {
            const group = this.group(owner);
            item = { id: this.nodes.length, owner, name, kind, group, incoming: [], outgoing: [],
                search: (owner + "." + name).toLowerCase() };
            this.nodes.push(item);
            group.members.push(item);
            this.byKey.set(key, item);
        } else if (item.kind === "RELATION" || kind === "MATERIALIZED VIEW") item.kind = kind;
        return item;
    }

    connect(source, target, label) {
        const key = target.id + ":" + label;
        if (!source.seen) source.seen = new Set();
        if (source.seen.has(key)) return;
        source.seen.add(key);
        const edge = { source, target, label };
        source.outgoing.push(edge);
        target.incoming.push(edge);
        this.edgeCount++;
        this.connectGroups(source.group,target.group);
    }

    add({objects = [], edges = [], statements = [], definitions = []}) {
        this.typesDirty = true;
        this.revision++;
        for (const [owner, name, kind] of objects) this.object(owner, name, kind);
        for (const [a, an, ak, b, bn, bk, label] of edges) {
            const source = this.object(a, an, ak);
            const target = this.object(b, bn, bk);
            // Older snapshots stored destructive DDL as a population edge.
            const ddl = ak === "STATEMENT" && label === "Writes" && / · (TRUNCATE|DROP|ALTER)\b.*\(line \d+\)/.test(an);
            this.connect(source, target, ddl ? "Modifies" : label);
        }
        for (const [owner,name,evidence] of statements) {
            const node = this.object(owner,name,"STATEMENT");
            node.evidence = evidence;
            if (evidence.dynamic) node.search = (owner + "." + name).toLowerCase() + " dynamic sql";
        }
        for (const [owner,name,kind,hash] of definitions) this.object(owner,name,kind).definitionHash = hash;
    }

    // A write may be scanned before its destination's alias definition, or
    // replayed from a separate snapshot. Resolve these after merging owners.
    finishAliases() {
        const edges = [];
        for (const statement of this.nodes) {
            if (statement.kind !== "STATEMENT") continue;
            const {owner,name,kind} = statement;
            const seen = new Set();
            for (const write of statement.outgoing) {
                if (write.target.kind !== "SYNONYM" || seen.has(write.target) ||
                    !["Writes","Deletes","Modifies"].includes(write.label)) continue;
                let node = write.target;
                // A synonym has one target. Stop at a terminal object or
                // already-expanded suffix, including cycles spanning owners.
                while (node?.kind === "SYNONYM" && !seen.has(node)) {
                    seen.add(node);
                    const target = node.incoming.find(e => e.label === "Synonym target")?.source;
                    if (!target) break;
                    if (!statement.seen.has(target.id + ":" + write.label)) {
                        edges.push([owner,name,kind,target.owner,target.name,target.kind,write.label]);
                    }
                    node = target;
                }
            }
        }
        if (edges.length) this.add({edges});
    }

    // Oracle may list the base table and omit the synonym in the SQL. Keep
    // the dictionary evidence in Direct, but avoid a shortcut in a data path.
    dataLink(edge) {
        if (dataLinks.has(edge.label)) return true;
        const {source,target} = edge;
        if (edge.label !== "Oracle dependency" || !views.has(target.kind) ||
                !relations.has(source.kind) || target === source) return false;
        if (target.checked !== this.revision) {
            const covered = new Set();
            for (const input of target.incoming) {
                if (input.label === "View input" || input.label === "Materialized view input") covered.add(input.source);
            }
            for (const node of covered) {
                if (node.kind !== "SYNONYM") continue;
                for (const link of node.incoming) if (link.label === "Synonym target") covered.add(link.source);
            }
            target.covered = covered;
            target.checked = this.revision;
        }
        return !target.covered.has(source);
    }

    // Build a shortest path to the selected object for every reachable
    // input. No recursive traversal or enumeration of all possible paths.
    sources(start) {
        if (this.sourceIndex?.focus === start.id && this.sourceIndex.revision === this.revision) return this.sourceIndex;
        const columns = [[start]], origins = [], next = new Map([[start, null]]);
        const inputs = new Map();
        for (let i = 0; i < columns.length; ++i) {
            const level = [];
            for (const node of columns[i]) {
                let count = 0;
                for (const edge of node.incoming) {
                    if (!this.dataLink(edge)) continue;
                    count++;
                    if (next.has(edge.source)) continue;
                    next.set(edge.source,edge);
                    level.push(edge.source);
                }
                inputs.set(node,count);
                if (!count) origins.push({node, distance:i});
            }
            if (level.length) columns.push(level);
        }
        // Remove resolved inputs in topological order. Any remaining subgraph
        // contains feedback, including self-updates. Diamond paths are valid.
        const queue = origins.map(entry=>entry.node);
        for (let i=0; i<queue.length; ++i) {
            for (const edge of queue[i].outgoing) {
                if (!inputs.has(edge.target) || !this.dataLink(edge)) continue;
                const remaining = inputs.get(edge.target)-1;
                inputs.set(edge.target,remaining);
                if (!remaining) queue.push(edge.target);
            }
        }
        this.sourceIndex = {focus:start.id,revision:this.revision,columns:columns.reverse(),next,origins,
            cycle:queue.length < next.size};
        return this.sourceIndex;
    }

    origins(offset = 0) {
        const {origins,cycle,focus} = this.sourceIndex;
        const pageSize = 8;
        const items = origins.slice(offset,offset+pageSize).map(({node,distance})=>{
            const item = this.info(node);
            const reason = node.name.includes("@") ? "Database link" :
                item.external && node.owner !== "PUBLIC" ? "Outside loaded schemas" :
                node.kind === "TABLE" ? "No earlier writer found" :
                node.kind === "SYNONYM" ? "Target unavailable" :
                node.evidence?.dynamic_sql?.resolution === "partial" ? "SQL depends on runtime input" :
                node.kind === "STATEMENT" ? "No table input found" :
                views.has(node.kind) ? "No view inputs found" : "Object unresolved";
            return {...item,reason,distance};
        });
        return {focus,items,cycle,offset,pageSize,total:origins.length};
    }

    pathSteps(offset = 0) {
        const {path,positions,focus} = this.scene;
        const pageSize = 10;
        const items = path.slice(offset,offset+pageSize).map(node => ({
            ...this.info(node), center:positions.get(node.id), label:this.sourceIndex.next.get(node)?.label
        }));
        return {focus,origin:path[0].id,items,offset,pageSize,total:path.length};
    }

    connectGroups(source, target) {
        if (source === target) {
            source.internal++;
            return;
        }
        let edge = source.outgoing.get(target.id);
        if (!edge) {
            edge = {source, target, count:0};
            source.outgoing.set(target.id,edge);
            target.incoming.set(source.id,edge);
        }
        edge.count++;
    }

    // A reference may acquire a concrete type as another owner loads.
    // Derive this small overview only when requested, from the latest types.
    typeGroups() {
        if (this.typesDirty) {
            this.types.clear();
            for (const {kind} of this.nodes) {
                if (!this.types.has(kind)) this.types.set(kind, {
                    id:kind, name:kind, kind:"OBJECT TYPE", incoming:new Map(), outgoing:new Map(),
                    count:0, internal:0
                });
                this.types.get(kind).count++;
            }
            for (const node of this.nodes) {
                const group = this.types.get(node.kind);
                for (const edge of node.outgoing) this.connectGroups(group,this.types.get(edge.target.kind));
            }
            this.typesDirty = false;
        }
        return [...this.types.values()];
    }

    get(id) {
        if (typeof id === "string") return this.types.get(id);
        return id < 0 ? this.groups[-id - 1] : this.nodes[id];
    }

    info(item) {
        const { id, owner, name, kind } = item;
        const info = item.evidence?.dynamic_sql;
        const dynamicLabel = item.evidence?.dynamic && [
            "Dynamic SQL", item.evidence.kind, info?.resolution === "partial" && "Partial",
            info?.variants > 1 && `${info.variant}/${info.variants}`
        ].filter(Boolean).join(" · ");
        return { id, owner, name, kind, external: !!owner && !this.owners.has(owner) &&
                !(this.combined && owner.endsWith(".PUBLIC")),
            ...(dynamicLabel && {dynamicLabel}),
            ...(item.detailId && {detailId:item.detailId}), ...(item.definitionHash && {definitionHash:item.definitionHash}),
            count: item.members?.length ?? item.count, internal: item.internal };
    }

    search({term = "", kind = "", owner = "", offset = 0}) {
        const terms = term.toLowerCase().trim().split(/\s+/);
        const items = [];
        let total = 0;
        const source = kind === "SCHEMA" ? this.groups : owner ? this.byOwner.get(owner)?.members || [] : this.nodes;
        for (const node of source) {
            if (kind && node.kind !== kind) continue;
            const key = node.search || node.name.toLowerCase();
            if (!terms.every(word => key.includes(word))) continue;
            if (total++ >= offset && items.length < PAGE) items.push(this.info(node));
        }
        return {items, total, offset, pageSize: PAGE};
    }

    inspect(id, direction = "incoming", offset = 0) {
        const node = this.get(id);
        const links = node[direction];
        const items = [];
        const pageSize = 20;
        let index = 0;
        for (const edge of links.values()) {
            if (index++ < offset) continue;
            const related = direction === "incoming" ? edge.source : edge.target;
            items.push({...this.info(related), label: edge.label || edge.count + " links"});
            if (items.length === pageSize) break;
        }
        const incoming = node.incoming.size ?? node.incoming.length;
        const outgoing = node.outgoing.size ?? node.outgoing.length;
        // Assignment lines and expressions belong in the inspector. Keep them
        // out of frame, search and trace messages during large map navigation.
        return {node: this.info(node), items, direction, offset, pageSize, incoming, outgoing,
            ...(node.evidence?.dynamic && {dynamic_sql:node.evidence.dynamic_sql}),
            total: direction === "incoming" ? incoming : outgoing};
    }

    trace(mode, focus, origin) {
        const up = mode === "up";
        const start = this.get(focus);
        const seen = new Set([start]);
        if (mode === "path") {
            const {next} = this.sources(start);
            const path = [];
            for (let node = this.get(origin); node; node = next.get(node)?.target) path.push([node]);
            return path;
        }
        if (up && isDataNode(start)) return this.sources(start).columns;
        if (mode === "near") {
            const neighbors = (links,key) => {
                const items = [];
                for (const link of links) {
                    const item = link[key];
                    if (seen.has(item)) continue;
                    seen.add(item);
                    items.push(item);
                }
                return items;
            };
            return [neighbors(start.incoming,"source"), [start], neighbors(start.outgoing,"target")]
                .filter(column => column.length);
        }
        const columns = [[start]];
        for (let i = 0; i < columns.length; ++i) {
            const next = [];
            for (const node of columns[i]) {
                const edges = up ? node.incoming : node.outgoing;
                for (const edge of edges) {
                    if (isDataNode(start) && !this.dataLink(edge)) continue;
                    // Routine membership is navigation, not evidence that every
                    // query in a package contributes to a particular write.
                    if (edge.label === "Contains" && (up || relations.has(start.kind))) continue;
                    const other = up ? edge.source : edge.target;
                    if (seen.has(other)) continue;
                    seen.add(other);
                    next.push(other);
                }
            }
            if (next.length) columns.push(next);
        }
        return up ? columns.reverse() : columns;
    }

    layout(mode, focus, origin, pathRows = 1) {
        let columns = [];
        if (mode === "schemas" || mode === "objects" || mode === "types") {
            // Append-only order keeps the object ids stable while pages arrive.
            const source = mode === "objects" ? this.nodes : mode === "types" ? this.typeGroups() : this.groups;
            const rows = Math.max(1, Math.ceil(Math.sqrt(source.length * 1.45)));
            for (let i = 0; i < source.length; i += rows) columns.push(source.slice(i, i + rows));
        } else {
            columns = this.trace(mode, focus, origin);
        }
        const path = mode === "path" ? columns.flat() : null;
        // Fold long chains into alternating columns, keeping adjacent
        // nodes connected. The ordered inspector still uses the SQL path.
        if (pathRows > 1 && columns.length > 3 && ["path","up","down"].includes(mode)
                && columns.every(column => column.length === 1)) {
            const chain = path || columns.flat();
            columns = [];
            const rows = Math.ceil(chain.length / Math.ceil(chain.length / pathRows));
            for (let i=0; i<chain.length; i+=rows) {
                const column = chain.slice(i,i+rows);
                columns.push(columns.length % 2 ? column.reverse() : column);
            }
        }
        let count = 0, height = 0;
        for (const list of columns) height = Math.max(height,list.length);
        const positions = new Map();
        const offsets = [];
        for (let col = 0; col < columns.length; col++) {
            const list = columns[col];
            count += list.length;
            const offset = height < 30 ? (height-list.length)/2 : 0;
            offsets.push(offset);
            list.forEach((node, row) => positions.set(node.id, {x:(col + .5)*COL, y:(offset+row + .5)*ROW}));
        }
        const dataOnly = ["up","down","path"].includes(mode) && isDataNode(this.get(focus));
        this.scene = {columns, positions, mode, focus, offsets, dataOnly, path};
        return {count, width:Math.max(1, columns.length)*COL, height:Math.max(1,height)*ROW,
            origins:dataOnly && mode === "up" ? this.origins() : null, dataOnly,
            steps:mode === "path" ? this.pathSteps() : null,
            center:positions.get(focus), subject:positions.has(focus) ? this.info(this.get(focus)) : null, mode};
    }

    frame({left, top, scale, width, height, selected}) {
        const {columns, positions, offsets} = this.scene;
        const nodes = [], edges = [];
        const from = Math.max(0, Math.floor(left / COL));
        const to = Math.min(columns.length, Math.ceil((left + width/scale) / COL));
        const first = Math.max(0, Math.floor(top / ROW));
        const last = Math.ceil((top + height/scale) / ROW);
        let rows = 0;
        for (let col = from; col < to; col++) rows = Math.max(rows, Math.min(columns[col].length + Math.ceil(offsets[col]), last) - first);
        // At distance, coalesce adjacent cells instead of sending every object
        // to the main thread. Zooming in restores the original nodes and links.
        let dx = 1, dy = 1;
        while (rows && Math.ceil((to-from)/dx) * Math.ceil(rows/dy) > 1200) {
            if ((to-from)/dx > rows/dy) dx *= 2;
            else dy *= 2;
        }
        if (dx > 1 || dy > 1) {
            for (let x = from; x < to; x += dx) {
                for (let y = first; y < first + rows; y += dy) {
                    let size = 0, id;
                    for (let i = x; i < Math.min(to,x+dx); ++i) {
                        const start = Math.max(0,y-Math.floor(offsets[i]));
                        const end = Math.min(columns[i].length,y+dy-Math.floor(offsets[i]));
                        if (start >= end) continue;
                        size += end-start;
                        id ??= columns[i][start].id;
                    }
                    if (size) nodes.push({id, x:x*COL, y:y*ROW, w:Math.min(dx,to-x)*COL, h:Math.min(dy,rows+first-y)*ROW, size});
                }
            }
            return {nodes, edges, clustered:true};
        }
        for (let col = from; col < to; col++) {
            const begin = Math.max(0, first - Math.ceil(offsets[col]));
            const end = Math.min(last - Math.floor(offsets[col]), columns[col].length);
            for (let row = begin; row < end; row++) {
                const item = columns[col][row];
                nodes.push({...this.info(item), ...positions.get(item.id)});
            }
        }
        const drawn = new Set();
        // Prioritize links of the inspected object when the view is dense.
        const visible = nodes.map(node => node.id);
        if (positions.has(selected)) visible.unshift(selected);
        let examined = 0;
        for (const id of visible) {
            const item = this.get(id);
            for (const links of [item.incoming, item.outgoing]) {
                for (const edge of links.values()) {
                    if (++examined > 16000 || edges.length >= 3500) return {nodes, edges, dense:true};
                    if (drawn.has(edge)) continue;
                    drawn.add(edge);
                    if (this.scene.dataOnly && !this.dataLink(edge)) continue;
                    if (this.scene.mode === "path" && this.sourceIndex.next.get(edge.source) !== edge) continue;
                    const a = positions.get(edge.source.id), b = positions.get(edge.target.id);
                    if (!a || !b) continue;
                    edges.push({a, b, label:edge.label || String(edge.count),
                        active:selected === edge.source.id || selected === edge.target.id});
                }
            }
        }
        return {nodes, edges};
    }
}

if (typeof module !== "undefined") module.exports = {LineageMap};
else {
    let graph, controller;
    const send = (type, data) => postMessage({type, ...data});
    const stats = () => ({objects:graph.nodes.length, links:graph.edgeCount, groups:graph.groups.length});

    async function load({url, csrf, payload}) {
        controller = new AbortController();
        graph = new LineageMap(payload.schemas || []);
        graph.combined = !!payload.containers?.length;
        const response = await fetch(url, {method:"POST", credentials:"same-origin", signal:controller.signal,
            headers:{"Content-Type":"application/json", "X-CSRFToken":csrf}, body:JSON.stringify(payload)});
        if (response.redirected) throw new Error("Sign in again to load the map.");
        if (!response.ok) throw new Error((await response.json().catch(() => null))?.error || "Could not open the database map.");
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "", last = 0, lastSchema = -Infinity, warningCount = 0;
        let lastYield = performance.now();
        const warnings = [];
        function warn(message) {
            ++warningCount;
            if (warnings.length < 50) warnings.push(message);
        }
        while (true) {
            const {value, done} = await reader.read();
            buffer += decoder.decode(value, {stream:!done});
            const lines = buffer.split("\n");
            buffer = done ? "" : lines.pop();
            for (const line of lines) {
                if (!line.trim()) continue;
                const item = JSON.parse(line);
                if (item.type === "error") throw new Error(item.message);
                if (item.type === "container") send("container", item);
                if (item.type === "schema" && payload.containers?.length) {
                    graph.owners.add(item.owner);
                    graph.group(item.owner);
                }
                if (item.type === "schema" && performance.now() - lastSchema > 80) {
                    send("schema", item);
                    lastSchema = performance.now();
                }
                if (item.type === "warning") warn(item.message);
                if (item.type === "batch") {
                    graph.add(item);
                    for (const message of item.warnings || []) warn(message);
                }
                if (item.type === "done") {
                    graph.finishAliases();
                    send("done", {...item,...stats(),warnings,warningCount});
                    return;
                }
                const now = performance.now();
                if (now-last > 250) {
                    send("progress", {...stats(),warnings,warningCount});
                    last = now;
                }
                // Cached pages can arrive back-to-back. Let search, pan
                // and cancellation run independently of progress updates.
                if (now-lastYield > 32) {
                    await new Promise(resolve => setTimeout(resolve, 0));
                    controller.signal.throwIfAborted();
                    lastYield = performance.now();
                }
            }
            if (done) throw new Error("Connection interrupted. Load the map again to reuse completed schemas.");
        }
    }
    self.onmessage = ({data}) => {
        if (data.type.startsWith("explain-")) {
            try {
                if (!self.explainRequest) importScripts("procedure-explain-engine.js?v=4", "procedure-explain-index.js?v=5");
                if (data.type === "explain-init") {
                    const analysis = data.analysis;
                    graph = new LineageMap(analysis.schemas?.length ? analysis.schemas : [analysis.home_schema]);
                    self.indexProcedureDetails(graph, analysis);
                    return;
                }
                send("explanation", {request:data.request, result:self.explainRequest(graph, data)});
            } catch (error) {
                send("explanation", {request:data.request, error:"Could not explain this selection. Reload the analysis and try again."});
                console.error(error);
            }
            return;
        }
        switch (data.type) {
        case "load": load(data).catch(error => send("error", {message:controller?.signal.aborted ? "Scan cancelled. Completed schemas are still available." : error.message,...stats()})); break;
        case "stop": controller?.abort(); break;
        case "layout": send("layout", {...graph.layout(data.mode, data.focus, data.origin, data.pathRows),
            reset:data.reset, focus:data.focus, origin:data.origin}); break;
        case "origins":
            if (graph.sourceIndex?.focus === data.focus) send("origins",graph.origins(data.offset));
            break;
        case "steps":
            if (graph.scene?.mode === "path" && graph.scene.focus === data.focus) send("steps",graph.pathSteps(data.offset));
            break;
        case "frame": send("frame", {...graph.frame(data), camera:data}); break;
        case "search": send("search", graph.search(data)); break;
        case "inspect":
            if (graph.get(data.id)) send("inspect", graph.inspect(data.id, data.direction, data.offset));
            break;
        }
    };
}
