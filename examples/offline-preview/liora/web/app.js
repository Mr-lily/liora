"use strict";
const by = id => document.getElementById(id);
let token = "";
let timer;
function note(message) { by("message").textContent=message; clearTimeout(timer); timer=setTimeout(()=>{ by("message").textContent=""; },5000); }
function ctx() { return {room:Number(by("room").value),shared:by("shared").checked}; }
async function reply(response) { const data=await response.json(); if(!response.ok) throw new Error(data.error || "本次操作没有完成。"); return data; }
async function post(path,obj) { return reply(await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Liora-Session":token},body:JSON.stringify(obj)})); }
function row(parent,text) { const li=document.createElement("li"); li.textContent=text; parent.appendChild(li); }
async function refresh() { const state=await post("/api/state",ctx()); by("scope").textContent="本场可用："+state.scripts.length+" 条话术，"+state.faq_count+" 条已核实问答。"; by("scripts").replaceChildren(); state.scripts.forEach(text=>row(by("scripts"),text)); }
function click(id,fun) { const btn=by(id); btn.addEventListener("click",async()=>{ btn.disabled=true; try{await fun();}catch(e){note(e.message);}finally{btn.disabled=false;} }); }
async function add(shared) { await post("/api/script",{...ctx(),shared,body:by("script").value}); await refresh(); note(shared?"已加入通用库；需勾选通用资料才会使用。":"已加入当前房间。"); }
async function start() {
 token=(await reply(await fetch("/api/bootstrap"))).token; await refresh();
 for(const id of ["room","shared"]) by(id).addEventListener("change",()=>{by("reply").textContent=""; by("speech").textContent=""; refresh().catch(e=>note(e.message));});
 click("savescript",()=>add(false)); click("saveshared",()=>add(true));
 click("previewscript",async()=>{const p=await post("/api/rehearse",{body:by("script").value}); by("speech").textContent=p.sentences.map((s,i)=>(i+1)+". "+s).join("\n");});
 click("savefaq",async()=>{await post("/api/faq",{room:ctx().room,shared:false,question:by("q").value,answer:by("a").value,reviewed:by("review").checked}); by("review").checked=false;await refresh();note("已核实问答已加入；不进循环播报。");});
 click("ask",async()=>{const a=await post("/api/ask",{...ctx(),question:by("q").value}); by("reply").textContent=(a.answered?"答：":"未确认：")+a.answer;});
 click("previewword",async()=>{const file=by("file").files[0];if(!file || file.size>2*1024*1024)throw new Error("请选择不超过 2 MiB 的 .docx。");
 by("items").replaceChildren();by("docmeta").textContent="解析中…";
 try { const data=await reply(await fetch("/api/preview",{method:"POST",headers:{"Content-Type":"application/octet-stream","X-Liora-Session":token,"X-Liora-Template":by("template").value},body:file}));
 by("docmeta").textContent="共 "+data.items_total+" 条，来自 "+data.sources_total+" 处文本块；最多显示前 100 条。";
 const usage={script:"话术",faq:"问答",internal:"幕后",pending_review:"待核"}; const state={pending:"待核",blocked:"不用于播报",committable:"候选，未发布"};
 data.items.forEach(i=>row(by("items"), [usage[i.usage]||i.usage,state[i.status]||i.status,i.text||"（空）","出处："+(i.sources.join("、")||"待核")].join(" · ")));
 } catch(err) {by("docmeta").textContent="未导入任何条目。";throw err;} });
}
start().catch(e=>note("请检查本机服务："+e.message));
