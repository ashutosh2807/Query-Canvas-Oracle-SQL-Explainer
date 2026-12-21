const { test } = require("node:test");
const assert = require("node:assert/strict");
const { LineageMap } = require("../static/procedure-map-worker.js");
const { queryLineage } = require("../static/procedure-explain-engine.js");

test("a partial generated writer is searchable and carries its missing inputs into the explainer", () => {
    const map = new LineageMap(["REPORTS"]);
    const writer = ["REPORTS", "LOAD · INSERT (line 7)", "STATEMENT"];
    const info = {resolution:"partial", unresolved:["P_OWNER"], lines:[4, 5]};
    map.add({
        edges:[[...writer, "REPORTS", "TOTAL", "TABLE", "Writes"]],
        statements:[["REPORTS", writer[1], {kind:"INSERT", line:7, dynamic:true, dynamic_sql:info}]],
    });
    const [match] = map.search({term:"dynamic sql"}).items;
    assert.equal(match.dynamicLabel, "Dynamic SQL · INSERT · Partial");
    const id = map.search({term:"reports.total"}).items[0].id;
    const [answer] = queryLineage(map, {id, question:"writers"}).items;
    assert.deepEqual(answer.evidence.dynamic_sql, info);
    assert.match(answer.explanation, /No table input could be confirmed/);
});

test("a high-degree writer sends paged evidence and does not disturb the visible canvas", () => {
    const map = new LineageMap(["REPORTS"]);
    const writer = ["REPORTS","LOAD · INSERT (line 1)","STATEMENT"];
    const total = 10000;
    map.add({edges:[...Array.from({length:total},(_,i)=>["REPORTS","T"+i,"TABLE",...writer,"Reads"]),
        [...writer,"REPORTS","TOTAL","TABLE","Writes"],
        ["REPORTS","CLEAR · DELETE (line 2)","STATEMENT","REPORTS","TOTAL","TABLE","Deletes"],
        ["REPORTS","FK_ONLY","TABLE","REPORTS","TOTAL","TABLE","Foreign key"]]});
    const id = map.search({term:"reports.total"}).items[0].id;
    const first = map.search({term:"reports.t0"}).items[0].id;
    const scene = map.layout("up",first);
    const results = queryLineage(map,{id,question:"writers"});
    const [write,change] = results.items;
    assert.equal(results.total,2);
    assert.equal(change.otherChange,true);
    assert.equal(write.inputs.total,total);
    assert.equal(write.inputs.items.length,12);
    assert.ok(JSON.stringify(results).length < 5000);
    const last = queryLineage(map,{id:write.node.id,links:"inputs",offset:9996});
    assert.equal(last.items.length,4);
    assert.equal(last.items.at(-1).name,"T9999");
    const sources = queryLineage(map,{id,question:"origins",offset:9992});
    assert.equal(sources.total,total);
    assert.equal(sources.items.length,8);
    assert.deepEqual(sources.items.at(-1).path.map(n => n.name),["T9999",writer[1],"TOTAL"]);
    assert.equal(map.origins().focus,first);
    assert.equal(map.scene.focus,first);
    assert.equal(scene.count,1);
    map.add({edges:[["EXT","NEW","TABLE",...writer,"Reads"]]});
    assert.equal(queryLineage(map,{id,question:"origins"}).total,total+1);
});

test("deep branching traces preserve the correct ends, page results and stop at cycles", () => {
    const map = new LineageMap(["A"]);
    const count = 5000;
    for (let base = 0; base < count; base += 100) {
        const edges = [];
        for (let i=base; i<base+100; i++) {
            const step = ["A","P · UPDATE (line " + (i+1) + ")","STATEMENT"];
            edges.push(["A","T"+i,"TABLE",...step,"Reads"], [...step,"A","T"+(i+1),"TABLE","Writes"],
                ["A","T"+(i+1),"TABLE",...step,"Existing rows"],
                ["A","P","PROCEDURE",...step,"Contains"]);
        }
        map.add({edges});
    }
    map.add({edges:[["A","T5000","TABLE","A","P · UPDATE (line 2)","STATEMENT","Reads"]]});
    const id = map.search({term:"a.t5000",kind:"TABLE"}).items[0].id;
    const roots = queryLineage(map,{id,question:"origins"});
    assert.equal(roots.total,1);
    assert.equal(roots.cycle,true);
    assert.equal(roots.items[0].distance,2*count);
    const root = roots.items[0].node;
    const used = queryLineage(map,{id:root.id,question:"impact",offset:count-8});
    assert.equal(used.total,count+1);
    assert.equal(used.cycle,true);
    const last = used.items.at(-1);
    assert.equal(last.node.id,id);
    assert.equal(last.path.length,12);
    assert.equal(last.omitted,2*count+1-12);
    assert.deepEqual(last.path,roots.items[0].path);
});

test("connects owners across pages, tracks statement-specific data flow and preserves distinct object types", () => {
    const map = new LineageMap(["A", "B"]);
    map.add({objects: [["A","T","TABLE"], ["A","T","INDEX"], ["B","T","TABLE"]], edges: [
        ["B","V","RELATION", "A","S","SYNONYM","Synonym target"],
        ["A","LOAD","PROCEDURE", "A","step1","STATEMENT","Contains"],
        ["A","S","SYNONYM","A","step1","STATEMENT","Reads"],
        ["A","step1","STATEMENT","A","T","RELATION","Writes"],
        ["A","UNRELATED","TABLE","A","LOAD","PROCEDURE","Oracle dependency"],
    ]});
    const edges = [["B","T","TABLE","B","V","VIEW","Oracle dependency"]];
    map.add({objects: [["B","V","VIEW"]],edges});
    map.add({edges});
    assert.equal(map.nodes.length, 8);
    assert.equal(map.edgeCount, 6);
    const target = map.search({term:"a.t",kind:"TABLE"}).items[0];
    const upstream = map.layout("up", target.id);
    assert.equal(upstream.count, 5);
    assert.equal(map.layout("down", map.search({term:"b.t"}).items[0].id).count,5);
    assert.equal(map.layout("schemas").count,2);
    assert.equal(map.layout("objects").count,8);
});

test("the map preserves large disconnected sets, long chains and cycles while returning small viewport frames", () => {
    const map = new LineageMap(["BIG"]);
    const edges = Array.from({length: 30000}, (_,i) => ["BIG","V"+i,"VIEW","BIG","V"+(i+1),"VIEW","Oracle dependency"]);
    edges.push(["BIG","V1","VIEW","BIG","V0","VIEW","Oracle dependency"]);
    map.add({objects:[["BIG","SINGLE","TABLE"]],edges});
    const scene = map.layout("objects");
    assert.equal(scene.count, 30002);
    assert.equal(map.search({term:"V"}).items.length, 40);
    assert.equal(map.search({term:"V", offset: 30000}).items.length, 1);
    assert.equal(map.layout("up",map.search({term:"V30000"}).items[0].id).count,30001);
    for (const scale of [0.00001, .08, 1, 3]) {
        const frame = map.frame({left:0,top:0,scale,width:1400,height:850});
        assert.ok(frame.nodes.length < 1600);
        assert.ok(frame.edges.length <= 3500);
    }
});

test("the type overview updates across pages and drills into real neighbors without unrelated objects", () => {
    const map = new LineageMap(["A", "B"]);
    map.add({objects:[["A","UNRELATED","TABLE"]],edges:[
        ["A","SRC","RELATION","B","LOAD","STATEMENT","Reads"],
        ["B","LOAD","STATEMENT","B","DEST","TABLE","Writes"]
    ]});
    assert.equal(map.layout("types").count, 3);
    map.add({objects:[["A","SRC","TABLE"]]});
    const layout = map.layout("types");
    assert.equal(layout.count, 2);
    const frame = map.frame({left:0,top:0,scale:1,width:layout.width,height:layout.height});
    const tableGroup = frame.nodes.find(s=>s.name==="TABLE");
    assert.equal(tableGroup.count,3);
    assert.equal(map.inspect(tableGroup.id).outgoing, 1);
    assert.equal(frame.edges.length,2);
    const load = map.search({term:"B.LOAD"}).items[0];
    assert.equal(map.layout("near",load.id).count, 3);
    assert.equal(map.layout("objects").count, 4);
});

test("origin paths follow view definitions, synonyms and materialized views through the correct writer", () => {
    const map = new LineageMap(["A", "B"]);
    map.add({edges:[
        ["B","FEED","TABLE","A","ALIAS","SYNONYM","Synonym target"],
        ["B","FEED","TABLE","A","V","VIEW","Oracle dependency"],
        ["A","ALIAS","SYNONYM","A","V","VIEW","View input"],
        ["A","V","VIEW","A","SNAP","MATERIALIZED VIEW","Materialized view input"],
        ["A","V","VIEW","A","SNAP","MATERIALIZED VIEW","Oracle dependency"],
        ["A","SNAP","MATERIALIZED VIEW","A","LOAD · INSERT (line 8)","STATEMENT","Reads"],
        ["A","LOAD · INSERT (line 8)","STATEMENT","A","TOTAL","TABLE","Writes"],
        ["A","NOT_AN_INPUT","TABLE","A","TOTAL","TABLE","Foreign key"],
        ["A","TOTAL","TABLE","A","TR","TRIGGER","Trigger target"],
        ["B","REF","RELATION","A","TOTAL","TABLE","Oracle dependency"],
        ["A","TOTAL","TABLE","A","LOAD · INSERT (line 8)","STATEMENT","Existing rows"],
        ["A","PURGE","STATEMENT","A","TOTAL","TABLE","Deletes"],
        ["EXT","SRC@LINK","RELATION","A","V","VIEW","Oracle dependency"],
    ]});
    const target = map.search({term:"A.TOTAL"}).items[0].id;
    const upstream = map.layout("up",target);
    assert.equal(upstream.count,7);
    const origins = map.origins();
    assert.equal(origins.total,2);
    const src = origins.items.find(item=>item.name==="FEED");
    assert.equal(src.distance,5);
    assert.match(origins.items.find(item=>item.owner==="EXT").reason,/link/i);
    const path = map.layout("path",target,src.id);
    assert.equal(path.count,6);
    assert.deepEqual(map.scene.columns.flat().map(n=>n.name),["FEED","ALIAS","V","SNAP","LOAD · INSERT (line 8)","TOTAL"]);
    const frame = map.frame({left:0,top:0,width:path.width,height:path.height,scale:1});
    assert.deepEqual(frame.edges.map(e=>e.label),["Synonym target","View input","Materialized view input","Reads","Writes"]);
    const folded = map.layout("path",target,src.id,3);
    assert.equal(map.scene.columns.length,2);
    assert.deepEqual(folded.steps.items.map(item=>item.name),["FEED","ALIAS","V","SNAP","LOAD · INSERT (line 8)","TOTAL"]);
    assert.equal(folded.steps.items[0].center.y,folded.steps.items.at(-1).center.y);
    assert.equal(folded.steps.items[2].center.y,folded.steps.items[3].center.y);
    assert.equal(map.layout("down",src.id).count,6);
    assert.equal(map.layout("near",target).count,6);
});

test("origin tracing handles loops, unknown writers, cross-owner alias writes and long lists of origins", () => {
    const map = new LineageMap(["A", "B"]);
    map.add({edges:[
        ["A","LOAD","STATEMENT","B","DEST_ALIAS","RELATION","Writes"],
        ["A","LOOP_1","VIEW","A","LOOP_2","VIEW","View input"],
        ["A","LOOP_2","VIEW","A","LOOP_1","VIEW","View input"],
        ["A","LOOP_2","VIEW","A","LOAD","STATEMENT","Reads"]
    ]});
    map.add({edges:[["B","DEST","TABLE","B","DEST_ALIAS","SYNONYM","Synonym target"],
        ...Array.from({length:34},(_,i)=>["A","T"+i,"TABLE","A","LOAD","STATEMENT","Reads"])]});
    map.finishAliases();
    const target = map.search({term:"B.DEST",kind:"TABLE"}).items[0].id;
    assert.equal(map.layout("up",target).count,38);
    const sources = map.origins();
    assert.equal(sources.cycle,true);
    assert.equal(sources.total,34);
    assert.equal(map.origins(32).items.length,2);
    assert.ok(sources.items.length < 34);
    map.layout("up",sources.items[0].id);
    assert.equal(map.origins().cycle,false);
    assert.match(map.origins().items[0].reason,/writer/i);
});
