#!/usr/bin/env python3
"""Offline graph UI renderer: vanilla JS canvas force layout, no CDN.

Entities = circles, observations = rounded rectangles, work items = diamonds.
Edge color by type. Before/after sweep toggle, per-kind filters, click to
inspect. Edges are assertions with provenance, not ground truth.
"""
import json

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Knowledge Graph PoC — before/after mining sweep</title>
<style>
 body{font-family:-apple-system,Helvetica,Arial,sans-serif;margin:0;display:flex;height:100vh}
 #main{flex:1;display:flex;flex-direction:column}
 #bar{padding:8px 12px;background:#1c2430;color:#e8edf3;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
 #bar b{font-size:15px} label{font-size:13px;cursor:pointer}
 button{background:#2e7dd1;color:#fff;border:0;border-radius:4px;padding:5px 12px;cursor:pointer;font-size:13px}
 button.off{background:#46536a}
 #cv{flex:1;background:#f7f8fa;cursor:grab}
 #side{width:340px;border-left:1px solid #ccc;padding:12px;overflow:auto;font-size:13px;background:#fff}
 #side h3{margin:4px 0} .kv{color:#555} .edge{margin:2px 0}
 #legend{font-size:12px;color:#333;line-height:1.7}
 .sw{display:inline-block;width:22px;height:3px;vertical-align:middle;margin-right:6px}
 .caveat{color:#8a5a00;background:#fff6e0;border:1px solid #e6c87a;padding:8px;border-radius:4px}
</style></head><body>
<div id="main">
 <div id="bar"><b>Knowledge Graph PoC</b>
  <button id="btnBefore">Before sweep</button>
  <button id="btnAfter" class="off">After sweep (mined)</button>
  <label><input type="checkbox" id="fEntity" checked> entities</label>
  <label><input type="checkbox" id="fObs" checked> observations</label>
  <label><input type="checkbox" id="fWork" checked> work items</label>
  <label><input type="checkbox" id="fLabels"> labels</label>
  <span style="font-size:12px;opacity:.8">drag nodes · scroll zoom · drag background pan · click inspect</span>
 </div>
 <canvas id="cv"></canvas>
</div>
<div id="side">
 <div class="caveat">Edges are <b>assertions with provenance</b> (agent, structured sync,
 or sweep judge), not ground truth. A wrong merge is a deletable edge.</div>
 <h3>Legend</h3><div id="legend"></div>
 <h3>Inspect</h3><div id="inspect">Click a node.</div>
</div>
<script>
const DATA = __DATA__;
// 6 core edge types (code branches on these) get distinct colors;
// free-form descriptive types (owned_by, part_of, related, ...) share
// the muted default.
const EDGE_COLORS = {about:"#b9c2cc",justifies:"#2e7dd1",duplicates:"#e67e22",
 contradicts:"#d13b2e",depends_on:"#16a085",affects:"#8e44ad"};
const DESCRIPTIVE_COLOR = "#9db8d2";
const edgeColor = t => EDGE_COLORS[t] || DESCRIPTIVE_COLOR;
const KIND_COLORS = {entity:"#2e7dd1",observation:"#f0a13c",work_item:"#27ae60"};
let mode = "before", view = {x:0,y:0,s:1}, nodes = [], edges = [], byId = {};
let drag = null, pan = null, selected = null;

function build(snap){
  nodes = []; edges = []; byId = {};
  const add = (id,kind,label,detail) => {
    const n = {id,kind,label,detail,
      x:(Math.random()-0.5)*900, y:(Math.random()-0.5)*700, vx:0, vy:0};
    nodes.push(n); byId[kind+":"+id] = n; return n; };
  snap.entities.forEach(e=>add(e.id,"entity",e.name,e));
  snap.observations.forEach(o=>add(o.id,"observation",o.id.replace("obs:",""),o));
  snap.work_items.forEach(w=>add(w.id,"work_item",w.title,w));
  snap.edges.forEach(e=>{
    const a=byId[e.src_kind+":"+e.src_id], b=byId[e.dst_kind+":"+e.dst_id];
    if(a&&b) edges.push({a,b,type:e.type,by:e.asserted_by,conf:e.confidence});
  });
  for(let it=0; it<350; it++) step(0.92);
}
function visible(n){
  if(n.kind==="entity") return fEntity.checked;
  if(n.kind==="observation") return fObs.checked;
  return fWork.checked;
}
function step(damp){
  const vis = nodes.filter(visible);
  for(const n of vis){ n.fx=-n.x*0.004; n.fy=-n.y*0.004; }
  for(let i=0;i<vis.length;i++) for(let j=i+1;j<vis.length;j++){
    const a=vis[i],b=vis[j]; let dx=a.x-b.x, dy=a.y-b.y;
    let d2=dx*dx+dy*dy+40, f=2600/d2;
    a.fx+=dx*f; a.fy+=dy*f; b.fx-=dx*f; b.fy-=dy*f;
  }
  for(const e of edges){
    if(!visible(e.a)||!visible(e.b)) continue;
    const dx=e.b.x-e.a.x, dy=e.b.y-e.a.y;
    const d=Math.sqrt(dx*dx+dy*dy)+0.01, f=(d-130)*0.012;
    e.a.fx+=dx/d*f; e.a.fy+=dy/d*f; e.b.fx-=dx/d*f; e.b.fy-=dy/d*f;
  }
  for(const n of vis){
    if(drag===n) continue;
    n.vx=(n.vx+n.fx)*damp; n.vy=(n.vy+n.fy)*damp;
    n.x+=n.vx; n.y+=n.vy;
  }
}
const cv=document.getElementById("cv"), ctx=cv.getContext("2d");
function resize(){ cv.width=cv.clientWidth*devicePixelRatio; cv.height=cv.clientHeight*devicePixelRatio; }
addEventListener("resize",resize);
function draw(){
  resize(); ctx.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0);
  ctx.clearRect(0,0,cv.clientWidth,cv.clientHeight);
  ctx.translate(cv.clientWidth/2+view.x, cv.clientHeight/2+view.y);
  ctx.scale(view.s,view.s);
  for(const e of edges){
    if(!visible(e.a)||!visible(e.b)) continue;
    ctx.strokeStyle=edgeColor(e.type)||"#999";
    ctx.lineWidth=(e.type==="about"||e.type==="related")?0.7:1.8;
    ctx.setLineDash(e.type==="contradicts"?[5,4]:[]);
    ctx.beginPath(); ctx.moveTo(e.a.x,e.a.y); ctx.lineTo(e.b.x,e.b.y); ctx.stroke();
  }
  ctx.setLineDash([]);
  for(const n of nodes){
    if(!visible(n)) continue;
    const dim = (n.kind==="observation"&&n.detail.status==="duplicate") ||
                (n.kind==="entity"&&n.detail.canonical_id);
    ctx.globalAlpha = dim?0.35:1;
    ctx.fillStyle = KIND_COLORS[n.kind];
    if(n.kind==="work_item"&&n.detail.status==="blocked") ctx.fillStyle="#c9a227";
    if(n.kind==="work_item"&&n.detail.status==="abandoned") ctx.fillStyle="#999";
    if(n.kind==="work_item"&&n.detail.status==="done") ctx.fillStyle="#145a32";
    ctx.strokeStyle = selected===n?"#000":"#fff"; ctx.lineWidth=selected===n?2.5:1.2;
    ctx.beginPath();
    if(n.kind==="entity") ctx.arc(n.x,n.y,11,0,7);
    else if(n.kind==="observation") ctx.roundRect(n.x-10,n.y-8,20,16,4);
    else { ctx.moveTo(n.x,n.y-13); ctx.lineTo(n.x+13,n.y); ctx.lineTo(n.x,n.y+13); ctx.lineTo(n.x-13,n.y); ctx.closePath(); }
    ctx.fill(); ctx.stroke();
    if(fLabels.checked||selected===n){
      ctx.fillStyle="#222"; ctx.font="10px sans-serif"; ctx.textAlign="center";
      ctx.fillText(n.label.slice(0,34), n.x, n.y-16);
    }
    ctx.globalAlpha=1;
  }
}
function loop(){ step(0.85); draw(); requestAnimationFrame(loop); }
function toWorld(ev){
  const r=cv.getBoundingClientRect();
  return {x:(ev.clientX-r.left-cv.clientWidth/2-view.x)/view.s,
          y:(ev.clientY-r.top-cv.clientHeight/2-view.y)/view.s};
}
cv.addEventListener("mousedown",ev=>{
  const p=toWorld(ev);
  drag=nodes.filter(visible).find(n=>Math.hypot(n.x-p.x,n.y-p.y)<15)||null;
  if(drag){ selected=drag; inspect(drag); }
  else pan={x:ev.clientX-view.x,y:ev.clientY-view.y};
});
addEventListener("mousemove",ev=>{
  if(drag){ const p=toWorld(ev); drag.x=p.x; drag.y=p.y; drag.vx=drag.vy=0; }
  else if(pan){ view.x=ev.clientX-pan.x; view.y=ev.clientY-pan.y; }
});
addEventListener("mouseup",()=>{drag=null;pan=null;});
cv.addEventListener("wheel",ev=>{
  ev.preventDefault();
  view.s=Math.max(0.25,Math.min(3,view.s*(ev.deltaY<0?1.1:0.9)));
},{passive:false});
function inspect(n){
  const d=n.detail; let h=`<h3>${n.kind}: ${n.label}</h3>`;
  h+=`<div class="kv">id: ${n.id}</div>`;
  if(n.kind==="observation")
    h+=`<p>${d.text}</p><div class="kv">author ${d.author} · ${d.created_at} · status ${d.status}`+
       (d.canonical_id?` · duplicate of ${d.canonical_id}`:"")+`</div>`;
  if(n.kind==="entity")
    h+=`<p>${d.description||""}</p><div class="kv">kind ${d.kind} · source ${d.source}`+
       (d.canonical_id?` · duplicate of ${d.canonical_id}`:"")+`</div>`;
  if(n.kind==="work_item")
    h+=`<div class="kv">type ${d.type} · status <b>${d.status}</b> · created by ${d.created_by}`+
       (d.claimer?` · claimed by ${d.claimer}`:"")+`</div>`+
       (d.preconditions&&d.preconditions!=="[]"?`<p class="kv">preconditions: ${d.preconditions}</p>`:"");
  h+="<h3>Edges</h3>";
  for(const e of edges){
    if(e.a===n) h+=`<div class="edge" style="color:${edgeColor(e.type)}">—${e.type}→ ${e.b.label} <span class="kv">(${e.by}${e.conf!=null?", conf "+e.conf:""})</span></div>`;
    if(e.b===n) h+=`<div class="edge" style="color:${edgeColor(e.type)}">←${e.type}— ${e.a.label} <span class="kv">(${e.by}${e.conf!=null?", conf "+e.conf:""})</span></div>`;
  }
  document.getElementById("inspect").innerHTML=h;
}
function setMode(m){
  mode=m;
  btnBefore.classList.toggle("off",m!=="before");
  btnAfter.classList.toggle("off",m!=="after");
  build(DATA[m]); selected=null;
  document.getElementById("inspect").textContent="Click a node.";
}
btnBefore.onclick=()=>setMode("before");
btnAfter.onclick=()=>setMode("after");
document.getElementById("legend").innerHTML =
  Object.entries(EDGE_COLORS).map(([t,c])=>`<span class="sw" style="background:${c}"></span>${t} (core)`).join("<br>")+
  `<br><span class="sw" style="background:${DESCRIPTIVE_COLOR}"></span>descriptive (free-form type)`+
  `<br><br>● entity &nbsp; ▭ observation &nbsp; ◆ work item<br>`+
  `dimmed = duplicates loser<br>gold ◆ = blocked · grey ◆ = abandoned · dark green ◆ = done`;
setMode("before"); loop();
</script></body></html>
"""


def render_graph_html(before: dict, after: dict) -> str:
    data = json.dumps({"before": before, "after": after})
    return TEMPLATE.replace("__DATA__", data)
