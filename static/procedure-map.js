(() => {
    "use strict";
    const el = id => document.getElementById(id);
    const root = el("procedureMap");
    if (!root) return;
    const canvas = el("mapCanvas"), ctx = canvas.getContext("2d");
    const inspector = el("mapInspector"), status = el("mapStatus"), cancel = el("mapCancel");
    const term = el("mapSearch"), kind = el("mapKind"), progress = el("mapProgress");
    const tools = el("mapPages"), list = el("mapList");
    let worker, busy = false, controls, frame, scene, mode, focus, selected, drag, timer;
    let offset = 0, direction = "incoming", linkOffset = 0, queued = false, outstanding = false;
    let camera, autoFit, owner = "", redraw = false, origin;
    let explainer, explainMode = false, scanStatus = "", combined = false;
    const send = (type, data = {}) => worker?.postMessage({type, ...data});
    const number = n => n.toLocaleString();
    const nameOf = item => item.count != null ? item.name : item.owner + "." + item.name;
    const itemText = (tag, text) => {
        const item = document.createElement(tag);
        item.textContent = text;
        return item;
    };
    const button = (label, fn, className = "tool-button") => {
        const item = itemText("button", label);
        item.className = className;
        item.type = "button";
        item.addEventListener("click", fn);
        return item;
    };
    for (const value of ["", "SCHEMA", "TABLE", "VIEW", "MATERIALIZED VIEW", "SYNONYM", "PROCEDURE", "FUNCTION",
        "PACKAGE", "PACKAGE BODY", "STATEMENT", "TRIGGER", "TYPE", "TYPE BODY", "SEQUENCE", "INITIALIZATION", "RELATION"]) {
        kind.add(new Option(value ? value[0] + value.slice(1).toLowerCase() : "All object types", value));
    }

    function requestFrame() {
        if (queued || !worker || !scene || explainMode) return;
        queued = true;
        requestAnimationFrame(() => {
            queued = false;
            if (!scene || !worker || !camera || explainMode) return;
            if (outstanding) { redraw = true; return; }
            redraw = false;
            outstanding = true;
            send("frame", {...camera, selected, width:canvas.clientWidth, height:canvas.clientHeight});
        });
    }
    function fit(center) {
        if (!scene) return;
        const w = canvas.clientWidth, h = canvas.clientHeight;
        const scale = center ? Math.min(1, w/270) : Math.min(1.1, w/scene.width, h/scene.height) * .94;
        if (!scale) return;
        camera = {left:(center?.x ?? scene.width/2) - w/scale/2,
            top:(center?.y ?? scene.height/2) - h/scale/2, scale};
        autoFit = !center;
        requestFrame();
    }
    function zoom(factor, x = canvas.clientWidth/2, y = canvas.clientHeight/2) {
        if (!camera) return;
        const next = Math.min(3, Math.max(Math.min(.025, canvas.clientWidth/scene.width, canvas.clientHeight/scene.height)*.5, camera.scale * factor));
        camera.left += x/camera.scale - x/next;
        camera.top += y/camera.scale - y/next;
        camera.scale = next;
        autoFit = false;
        requestFrame();
    }

    function draw(data) {
        frame = data;
        const {width, height, left, top, scale:s} = data.camera;
        const ratio = Math.min(2, window.devicePixelRatio || 1);
        if (canvas.width !== Math.round(width*ratio)) canvas.width = Math.round(width*ratio);
        if (canvas.height !== Math.round(height*ratio)) canvas.height = Math.round(height*ratio);
        ctx.setTransform(ratio,0,0,ratio,0,0);
        ctx.clearRect(0,0,width,height);
        const style = getComputedStyle(root);
        const dark = document.documentElement.dataset.theme === "dark";
        const ink = style.getPropertyValue("--ink"), muted = style.getPropertyValue("--muted");
        const surface = style.getPropertyValue("--surface"), accent = dark ? "#8fbaff" : "#3464b4";
        const teal = dark ? "#70d8be" : "#197665", amber = dark ? "#f3b963" : "#995809";
        const color = label => label === "Writes" ? amber : label === "Reads" ? accent
            : ["Synonym target","View input","Materialized view input"].includes(label) ? teal : muted;
        const x = v => (v-left)*s, y = v => (v-top)*s;
        // Paint selected paths last. The worker sends only visible endpoints.
        for (const active of [false,true]) {
            for (const edge of data.edges) {
                if (edge.active !== active) continue;
                const {a,b,label} = edge;
                if (a.x === b.x && a.y === b.y) continue;
                const vertical = a.x === b.x;
                const sign = Math.sign(vertical ? b.y-a.y : b.x-a.x);
                const dx = vertical ? 0 : sign*112*s, dy = vertical ? sign*36*s : 0;
                const sx = x(a.x)+dx, sy = y(a.y)+dy, tx = x(b.x)-dx, ty = y(b.y)-dy;
                ctx.strokeStyle = ctx.fillStyle = color(label);
                ctx.lineWidth = active ? 2.2 : 1.15;
                ctx.globalAlpha = active || mode === "path" ? 1 : selected != null && !scene.dataOnly ? .22 : data.edges.length > 400 ? .16 : .72;
                ctx.beginPath();
                ctx.moveTo(sx,sy);
                const bend = Math.min(80*s,Math.abs(tx-sx)/2) * sign;
                ctx.bezierCurveTo(sx+bend,sy,tx-bend,ty,tx,ty);
                ctx.stroke();
                if (s > .24) {
                    const d = sign * Math.min(9,8*s);
                    ctx.beginPath();
                    ctx.moveTo(tx,ty);
                    if (vertical) { ctx.lineTo(tx+d*.55,ty-d); ctx.lineTo(tx-d*.55,ty-d); }
                    else { ctx.lineTo(tx-d,ty+d*.55); ctx.lineTo(tx-d,ty-d*.55); }
                    ctx.fill();
                }
                if (s >= .52 && mode === "path" && label) {
                    ctx.textAlign = "center";
                    ctx.textBaseline = "bottom";
                    ctx.font = `600 ${Math.max(9,11*s)}px system-ui`;
                    const caption = {"View input":"View","Materialized view input":"Refresh",
                        "Oracle dependency":"Uses","Synonym target":"Alias"}[label] || label;
                    if (vertical) {
                        ctx.textAlign = "left";
                        ctx.textBaseline = "middle";
                        ctx.fillText(label,sx+10,(sy+ty)/2,122*s);
                    } else ctx.fillText(caption,(sx+tx)/2,sy-5,58*s);
                }
            }
        }
        ctx.textBaseline = "middle";
        ctx.textAlign = "center";
        for (const node of data.nodes) {
            if (node.size) {
                ctx.globalAlpha = .36;
                ctx.fillStyle = accent;
                ctx.fillRect(x(node.x), y(node.y), Math.max(1,node.w*s-1), Math.max(1,node.h*s-1));
                continue;
            }
            const cx = x(node.x), cy = y(node.y);
            const active = node.id === selected;
            const tone = node.external ? muted : node.kind === "STATEMENT" ? amber :
                ["SCHEMA","VIEW","SYNONYM","MATERIALIZED VIEW"].includes(node.kind) ? teal : accent;
            ctx.globalAlpha = 1;
            ctx.beginPath();
            ctx.roundRect(cx-112*s,cy-36*s,224*s,72*s,8*s);
            ctx.fillStyle = s < .22 ? tone : surface;
            ctx.fill();
            ctx.fillStyle = tone;
            ctx.globalAlpha = active ? .21 : .055;
            ctx.fill();
            ctx.globalAlpha = 1;
            ctx.strokeStyle = active ? ink : tone;
            ctx.lineWidth = active ? 2.5 : 1;
            ctx.stroke();
            if (s < .38) continue;
            const label = (value, size, delta, color) => {
                ctx.font = `${size === 14 ? 650 : 500} ${size*s}px system-ui`;
                ctx.fillStyle = color;
                let text = value;
                if (text.length > 30) text = text.slice(0,28) + "…";
                ctx.fillText(text,cx,cy+delta*s,204*s);
            };
            label(node.dynamicLabel || (node.external ? "EXTERNAL · " + node.kind : node.kind), 10, -19, tone);
            label(node.name,14,0,ink);
            label(node.count != null ? `${number(node.count)} nodes · ${number(node.internal)} internal links` : node.owner,11,20,muted);
        }
        ctx.globalAlpha = 1;
        el("mapHint").textContent = data.clustered ? "Grouped at this zoom. Click a group or zoom in to see individual objects."
            : data.dense ? "Dense area. Select a node or use the inspector to browse all links."
            : "Drag to pan · Scroll to zoom · Select a node to explore its inputs and outputs";
    }

    function toggleExplanation(active) {
        explainMode = active;
        el("mapExplanation").hidden = !active;
        el("mapGraph").hidden = el("mapZoom").hidden = active;
        el("mapExplain").setAttribute("aria-pressed", String(active));
        el("mapSchemas").setAttribute("aria-pressed", String(!active && mode === "schemas"));
        el("mapTypes").setAttribute("aria-pressed", String(!active && mode === "types"));
        el("mapObjects").setAttribute("aria-pressed", String(!active && mode === "objects"));
    }
    function explain(id) {
        toggleExplanation(true);
        if (Number.isInteger(id) && id >= 0) explainer.open({id});
    }
    function layout(next, id, reset = true, start) {
        mode = next;
        focus = id;
        origin = start;
        toggleExplanation(false);
        for (const button of inspector.querySelectorAll("[data-trace]")) {
            button.setAttribute("aria-pressed",String(button.dataset.trace === mode && selected === focus));
        }
        const pathRows = Math.max(3, Math.ceil(canvas.clientHeight/100));
        send("layout", {mode, focus, reset, origin, pathRows});
    }
    function inspect(id, side = "incoming", start = 0) {
        selected = id;
        direction = side;
        linkOffset = start;
        send("inspect", {id, direction, offset:linkOffset});
        requestFrame();
    }
    function locate(item) {
        if (explainMode && item.count == null && item.kind !== "SEQUENCE") return explain(item.id);
        layout(item.kind === "SCHEMA" ? "schemas" : item.kind === "OBJECT TYPE" ? "types" : "near", item.id);
        inspect(item.id);
    }
    function paginate(container, data, change) {
        const {total, offset, pageSize} = data;
        container.replaceChildren();
        if (total <= pageSize) return;
        const back = button("‹", () => change(offset-pageSize));
        const next = button("›", () => change(offset+pageSize));
        back.disabled = !offset;
        back.setAttribute("aria-label", "Previous results");
        next.disabled = offset+pageSize >= total;
        next.setAttribute("aria-label", "Next results");
        container.append(back, itemText("span", `${1+offset}–${Math.min(total,offset+pageSize)} of ${number(total)}`), next);
    }
    function showOrigins(data) {
        const panel = el("mapOrigins");
        if (!panel) return;
        panel.replaceChildren();
        panel.hidden = !data || data.focus !== focus || !["up","path"].includes(mode);
        if (panel.hidden) return;
        if (mode === "path") {
            const steps = itemText("ol","");
            steps.start = data.offset + 1;
            panel.append(button("Show all upstream paths", () => {
                inspect(data.focus);
                layout("up",data.focus);
            },"procedure-link"), steps);
            for (const item of data.items) {
                const entry = document.createElement("li");
                const row = button(nameOf(item), () => {
                    fit(item.center);
                    inspect(item.id);
                },"procedure-relation");
                row.setAttribute("aria-pressed",String(item.id === selected));
                row.append(itemText("small",item.dynamicLabel || item.kind));
                entry.append(row);
                if (item.label) entry.append(itemText("small","↓ " + item.label));
                steps.append(entry);
            }
            const pages = document.createElement("div");
            pages.className = "map-pages";
            paginate(pages,data,offset=>send("steps",{focus,offset}));
            panel.append(pages);
            return;
        }
        const heading = itemText("strong","Earliest known sources (" + number(data.total) + ")");
        panel.append(heading);
        if (data.cycle) panel.append(itemText("p","The trace includes a loop. Repeated inputs are shown once."));
        if (data.total && data.items.some(item=>item.distance)) {
            panel.append(itemText("p","Choose a source to see one shortest path to this object."));
        }
        for (const source of data.items) {
            if (source.distance === 0) {
                panel.append(itemText("p",source.reason + " in the loaded map."));
                continue;
            }
            const row = button(nameOf(source), () => {
                inspect(data.focus);
                layout("path",data.focus,true,source.id);
            }, "procedure-relation");
            row.setAttribute("aria-pressed",String(source.id === origin));
            row.append(itemText("small",`${source.reason} · ${number(source.distance)} ${source.distance === 1 ? "link" : "links"}`));
            panel.append(row);
        }
        const pages = document.createElement("div");
        pages.className = "map-pages";
        paginate(pages,data,offset=>send("origins",{focus,offset}));
        panel.append(pages);
    }
    function details(data) {
        if (data.node.id !== selected || data.direction !== direction || data.offset !== linkOffset) return;
        const item = data.node;
        inspector.replaceChildren(itemText("p",item.kind),itemText("h3",nameOf(item)));
        if (item.dynamicLabel) {
            inspector.append(window.QueryCanvasLineage.dynamicEvidence({dynamic_sql:data.dynamic_sql}));
        }
        const actions = document.createElement("div");
        actions.className = "map-trace";
        if (item.count != null) {
            inspector.append(itemText("p", `${number(item.count)} nodes · ${number(item.internal)} internal links`));
            actions.append(button("Browse objects", () => {
                owner = item.owner || "";
                term.value = "";
                kind.value = owner ? "" : item.name;
                search(0);
                term.focus();
            }));
        } else {
            for (const [view, label] of [["near","Direct"],["up","Upstream"],["down","Downstream"]]) {
                const action = button(label, () => layout(view, item.id));
                action.dataset.trace = view;
                action.setAttribute("aria-pressed",String(view === mode && item.id === focus));
                actions.append(action);
            }
            if (item.kind !== "SEQUENCE") actions.append(button("Explain lineage", () => explain(item.id)));
        }
        const tabs = document.createElement("div");
        tabs.className = "procedure-result-tabs";
        for (const [side,caption] of [["incoming","Inputs"],["outgoing","Outputs"]]) {
            const tab = button(`${caption} (${number(data[side])})`, () => inspect(item.id,side),"");
            tab.setAttribute("aria-pressed",String(direction === side));
            tabs.append(tab);
        }
        const origins = document.createElement("section");
        origins.id = "mapOrigins";
        inspector.append(actions,origins,itemText("p","Direct connections"),tabs);
        showOrigins(mode === "path" ? scene?.steps : scene?.origins);
        if (!data.total) inspector.append(itemText("p","No links in this direction."));
        for (const next of data.items) {
            const row = button(nameOf(next), () => locate(next), "procedure-relation");
            row.append(itemText("small",next.label + " · " + (next.dynamicLabel || next.kind)));
            inspector.append(row);
        }
        const pages = document.createElement("div");
        pages.className = "map-pages";
        paginate(pages,data,start => inspect(item.id,direction,start));
        inspector.append(pages);
    }
    function search(start) {
        offset = start;
        send("search", {term:term.value, kind:kind.value, owner, offset});
    }
    function matches(data) {
        const count = el("mapMatches");
        count.textContent = number(data.total) + (data.total === 1 ? " match " : " matches ");
        if (owner) count.append(button(owner + " ×", () => { owner = ""; search(0); }, "procedure-link"));
        list.replaceChildren();
        for (const item of data.items) {
            const showOwner = combined && item.kind !== "SCHEMA";
            const type = item.dynamicLabel || item.kind;
            const row = button(showOwner ? item.name : nameOf(item), () => locate(item), "");
            row.title = nameOf(item);
            row.setAttribute("aria-label", row.title + " · " + type);
            row.dataset.mapId = String(item.id);
            if (item.id === selected) row.setAttribute("aria-current","true");
            row.append(itemText("small", showOwner ? type + " · " + item.owner : type));
            const li = document.createElement("li");
            li.append(row);
            list.append(li);
        }
        paginate(tools,data,start => { list.parentElement.scrollTop = 0; search(start); });
    }
    function finish(text, error = false) {
        busy = false;
        progress.hidden = cancel.hidden = true;
        status.textContent = text;
        status.dataset.error = String(error);
        if (explainer) {
            explainer.scope(error ? "Answers cover only the loaded objects. Check scan notes for gaps." : scanStatus);
            if (explainMode) explainer.refresh();
        }
        controls();
    }
    function receive({data}) {
        if (data.type === "container") {
            progress.max = data.total;
            progress.value = data.index-1;
            status.textContent = `Checking ${data.name} · Container ${data.index} of ${data.total}`;
        } else if (data.type === "schema") {
            progress.max = data.total;
            progress.value = data.index-1;
            status.textContent = `${data.cached ? "Loading saved map" : "Scanning"} · ${data.owner} · ${data.index} of ${data.total}`;
        } else if (data.type === "progress" || data.type === "done" || data.type === "error") {
            el("mapSummary").textContent = `${number(data.objects)} nodes · ${number(data.links)} links`;
            if (data.warningCount) {
                const notices = el("mapNotices");
                notices.hidden = false;
                notices.querySelector("summary").textContent = `${data.warningCount} scan notes` + (data.warningCount > 50 ? " · first 50 shown" : "");
                notices.querySelector("ul").replaceChildren(...data.warnings.map(text => itemText("li",text)));
            }
            scanStatus = ["Based on visible definitions and SQL reconstructed from source. Execution history is excluded.",
                data.warningCount ? "Review the scan notes for gaps." : ""].filter(Boolean).join(" ");
            if (data.type === "error") finish(data.message,true);
            if (data.type === "done") {
                const parts = [];
                if (data.partial) parts.push(data.loaded_containers === 0 ? "No containers available" : "Partial map");
                if (data.containers) parts.push(`${data.loaded_containers} of ${data.containers} ${data.containers === 1 ? "container" : "containers"}`);
                if (data.total || !data.containers) {
                    parts.push(data.total === 1 && data.completed === 1 ? "1 schema loaded" :
                        `${data.completed} of ${data.total} schemas loaded`);
                    if (data.cached) parts.push(`${data.cached} from cache`);
                }
                if (data.skipped?.length) parts.push("Skipped " + data.skipped.slice(0,3)
                    .map(name => data.closed?.includes(name) ? name + " (closed)" : name).join(", ") +
                    (data.skipped.length > 3 ? ` +${data.skipped.length-3} more` : ""));
                if (data.containers && data.groups === 1 && mode === "schemas" && autoFit && selected == null) mode = "types";
                finish(parts.join(" · "), data.partial);
            }
            if (!busy && mode === "types" && autoFit && data.objects < 25 && selected == null) mode = "objects";
            if (!explainMode && (!busy || mode === "schemas" || data.objects < 10000 || !scene)) layout(mode,focus,autoFit,origin);
            if (!busy || data.objects < 10000 || !list.childElementCount) search(offset);
            if (selected != null && !busy) inspect(selected,direction,linkOffset);
        } else if (data.type === "layout") {
            if (explainMode || data.mode !== mode || data.focus !== focus || data.origin !== origin) return;
            scene = data;
            const heading = el("mapFocus");
            const caption = {up:data.dataOnly ? "Upstream data" : "Upstream references",
                down:data.dataOnly ? "Downstream data" : "Downstream references",
                near:"Direct links",path:"Source path"}[mode];
            heading.hidden = !caption;
            if (caption) heading.textContent = `${caption} · ${nameOf(data.subject)} · ${number(data.count)} ${data.count === 1 ? "node" : "nodes"}`;
            if (data.dataOnly) heading.append(itemText("small","Data flow excludes foreign keys and unrelated references."));
            showOrigins(scene.steps || scene.origins);
            if (data.reset || !camera) fit(caption && data.count > 40 && mode !== "path" ? data.center : null);
            else requestFrame();
        } else if (data.type === "origins") {
            if (mode === "up" && scene?.origins && data.focus === focus) {
                scene.origins = data;
                showOrigins(data);
            }
        } else if (data.type === "steps") {
            if (mode === "path" && scene?.steps && data.focus === focus && data.origin === origin) {
                scene.steps = data;
                showOrigins(data);
            }
        } else if (data.type === "frame") {
            outstanding = false;
            draw(data);
            if (redraw) requestFrame();
        } else if (data.type === "inspect") details(data);
        else if (data.type === "search") matches(data);
    }
    function close() {
        if (!worker) return;
        explainer?.destroy();
        explainer = null;
        toggleExplanation(false);
        worker.terminate();
        worker = null;
        clearTimeout(timer);
        busy = outstanding = redraw = false;
        frame = scene = camera = drag = null;
        root.hidden = el("mapExplorer").hidden = true;
        delete el("procedureWorkbench").dataset.map;
        controls();
    }
    function open(payload, csrf, onChange, openStatement, startExplaining = false) {
        const resume = explainMode || startExplaining;
        close();
        controls = onChange;
        worker = new Worker(root.dataset.worker);
        worker.onmessage = receive;
        worker.onerror = () => finish("The map worker stopped. Try loading the map again.",true);
        scanStatus = "Scan in progress. Answers update when the scan finishes.";
        explainer = window.QueryCanvasLineage.create(worker, {
            map:true, scope:scanStatus, sql:openStatement,
            graphLink:() => true,
            graph(ref, question, first) {
                const trace = {writers:"up", origins:"up", impact:"down", path:"path"}[question] || "near";
                layout(trace, ref.id, true, first);
                inspect(ref.id);
            },
            select(ref) {
                if (!explainMode) return;
                selected = ref.id;
                for (const entry of list.querySelectorAll("[data-map-id]")) {
                    entry.setAttribute("aria-current", String(entry.dataset.mapId === String(selected)));
                }
            },
            async inspect(identity, signal) {
                if (payload.containers?.length) {
                    const split = identity.owner.indexOf(".");
                    const container = identity.owner.slice(0,split);
                    if (split < 1 || !payload.containers.includes(container)) throw new Error("Unknown Oracle container.");
                    identity = {...identity, container, owner:identity.owner.slice(split+1)};
                }
                const response = await fetch(el("procedureWorkbench").dataset.evidenceUrl, {
                    method:"POST", credentials:"same-origin", signal,
                    headers:{"Content-Type":"application/json", "X-CSRFToken":csrf},
                    body:JSON.stringify({...identity, oracle_profile:payload.oracle_profile})
                });
                if (response.redirected) throw new Error("Sign in again to inspect Oracle source.");
                const data = await response.json().catch(() => null);
                if (!response.ok || !data?.text) throw new Error(data?.error || "The Oracle statement was unavailable.");
                return data;
            }
        });
        el("mapExplanation").replaceChildren(explainer.panel);
        el("procedureWorkbench").dataset.map = "true";
        root.hidden = el("mapExplorer").hidden = false;
        el("mapFocus").hidden = el("mapNotices").hidden = true;
        el("mapSummary").textContent = el("mapHint").textContent = el("mapMatches").textContent = "";
        kind.value = term.value = owner = "";
        combined = !!payload.containers?.length;
        term.placeholder = combined ? "Find container.schema.object" : "Find schema.object";
        offset = 0;
        mode = payload.schemas.length === 1 ? "types" : "schemas";
        autoFit = busy = true;
        selected = focus = null;
        list.replaceChildren();
        tools.replaceChildren();
        canvas.width = canvas.clientWidth;
        inspector.replaceChildren(itemText("h3","Database map"),
            itemText("p","Find an object on the left. Choose Upstream to see its earliest known sources, then select a source to follow the path."),
            itemText("p","Direct shows all connections, including foreign keys. Downstream shows what uses the data."));
        status.textContent = "Opening database map…";
        status.dataset.error = "false";
        progress.hidden = cancel.hidden = cancel.disabled = false;
        progress.max = payload.containers?.length || payload.schemas.length;
        progress.removeAttribute("value");
        controls();
        send("load", {url:new URL(root.dataset.url,location.href).href,csrf,payload});
        if (resume) explain();
        else layout(mode,null);
    }
    cancel.onclick = () => { cancel.disabled = true; send("stop"); };
    term.oninput = () => { clearTimeout(timer); timer = setTimeout(() => search(0),100); };
    kind.onchange = () => { if (kind.value === "SCHEMA") owner = ""; search(0); };
    el("mapFit").onclick = () => fit();
    el("mapPlus").onclick = () => zoom(1.5);
    el("mapMinus").onclick = () => zoom(1/1.5);
    function overview(layer) {
        const wasExplaining = explainMode;
        layout(layer);
        if (wasExplaining && selected != null) inspect(selected);
    }
    el("mapSchemas").onclick = () => overview("schemas");
    el("mapTypes").onclick = () => overview("types");
    el("mapObjects").onclick = () => overview("objects");
    el("mapExplain").onclick = () => explain(selected);
    canvas.addEventListener("wheel", event => {
        event.preventDefault();
        zoom(Math.exp(-Math.sign(event.deltaY)*.22),event.offsetX,event.offsetY);
    },{passive:false});
    canvas.onpointerdown = e => {
        if (!camera || e.button) return;
        canvas.setPointerCapture(e.pointerId);
        drag = {x:e.offsetX,y:e.offsetY,...camera};
    };
    canvas.onpointermove = e => {
        if (!drag) return;
        const dx = e.offsetX-drag.x, dy = e.offsetY-drag.y;
        if (!drag.moved && Math.hypot(dx,dy)<4) return;
        drag.moved = true;
        autoFit = false;
        camera.left = drag.left - dx/camera.scale;
        camera.top = drag.top - dy/camera.scale;
        requestFrame();
    };
    canvas.onpointercancel = () => { drag = null; };
    canvas.onpointerup = e => {
        const click = drag && !drag.moved;
        drag = null;
        if (!click || !frame) return;
        const x = frame.camera.left + e.offsetX/frame.camera.scale;
        const y = frame.camera.top + e.offsetY/frame.camera.scale;
        if (frame.clustered) return zoom(3,e.offsetX,e.offsetY);
        const node = frame.nodes.find(n => Math.abs(n.x-x)<=112 && Math.abs(n.y-y)<=36);
        if (node) inspect(node.id);
    };
    new ResizeObserver(() => { if (worker && scene) autoFit ? fit() : requestFrame(); }).observe(canvas);
    new MutationObserver(requestFrame).observe(document.documentElement,{attributes:true,attributeFilter:["data-theme"]});
    window.QueryCanvasProcedureMap = {open,close,get busy() {return busy;}};
})();
