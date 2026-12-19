"use strict";
const $ = id => document.getElementById(id);
const base="/api/calibration", selected=new Set();
const labels={both:"双目检出",one:"仅单侧",none:"未检出",similar:"疑似重复",pending:"检测中",unknown:"待核对"};
const phases={waiting:"倒计时",recording:"采集中",finishing:"生成预览",done:"已完成",failed:"已中断",interrupted:"服务中断",stopped:"已停止"};
let sid="", run=null, active=null, timer, version=0, busy=false, current=0;
const grid=$("grid"), dialog=$("detail"), fields=document.querySelector("fieldset");
const progress=document.querySelector("progress");
async function api(path, body){
  const r=await fetch(base+path,body?{method:"POST",headers:{"X-ClickCamera":"1","Content-Type":"application/json"},body:JSON.stringify(body)}:{});
  if(r.status===401){location.replace("/#debug");throw Error("需要登录")}
  const data=await r.json();
  if(!r.ok) throw Error(data.error||"请求失败，请刷新后重试");
  return data;
}
function duration(){
  const seconds=+$("interval").value*+$("count").value;
  $("start").textContent="开始采集 · 约 "+Number(seconds.toFixed(1))+" 秒";
}
fields.oninput=duration;
function image(el, url){
  if(el.dataset.url===url) return;
  el.dataset.url=url;
  el.replaceChildren();
  for(const eye of ["左","右"]){
    const span=document.createElement("span"), im=new Image();
    if(el.tagName==="BUTTON") im.loading="lazy";
    im.alt=eye+"目"; im.src=url;
    span.append(im); el.append(span);
  }
}
function file(f,small=false){return base+"/"+run.id+"/"+f.id+(small?"-small":"")+".jpg"}
function selection(){
  for(const input of grid.querySelectorAll("input")) input.checked=selected.has(input.value);
  $("remove").textContent="删除 ("+selected.size+")";
  $("remove").disabled=busy||!selected.size;
  $("clearSel").disabled=!selected.size;
}
function toggle(id){
  if(selected.has(id)) selected.delete(id); else selected.add(id);
  selection();
}
function show(index){
  current=index;
  const f=run.frames[index];
  $("caption").textContent="#"+f.id+" · "+labels[f.status];
  $("prev").disabled=index===0; $("next").disabled=index===run.frames.length-1;
  $("mark").textContent=selected.has(f.id)?"取消选中":"选中";
  $("raw").href=file(f); image($("full"),file(f));
  if(!dialog.open) dialog.showModal();
}
$("close").onclick=()=>dialog.close();
$("prev").onclick=()=>show(current-1);
$("next").onclick=()=>show(current+1);
$("mark").onclick=()=>{toggle(run.frames[current].id);show(current)};
dialog.onkeydown=e=>{
  if(e.key==="ArrowLeft") $("prev").click();
  if(e.key==="ArrowRight") $("next").click();
};
function renderReview(){
  const list=run.frames, count=t=>list.filter(f=>f.status===t).length;
  $("stats").textContent=list.length+" 张 · 双目检出 "+(count("both")+count("similar"))+"（含疑似重复 "+count("similar")+"） · 仅单侧 "+count("one")+" · 未检出 "+count("none");
  $("similar").disabled=!count("similar"); $("missing").disabled=!count("none");
  $("export").href=base+"/"+run.id+"/export.zip";
  const nodes=list.map((f,i)=>{
    const card=document.createElement("article");
    const view=document.createElement("button");
    view.className="pairview";view.title="查看 #"+f.id;
    image(view,file(f,f.preview)); view.onclick=()=>show(i);
    const label=document.createElement("label"), input=document.createElement("input"), status=document.createElement("b");
    input.type="checkbox";input.value=f.id;input.onchange=()=>toggle(f.id);
    status.textContent=labels[f.status];if(f.status==="both") status.className="good";
    label.append(input,"#"+f.id,status);card.append(view,label);return card;
  });
  grid.replaceChildren(...nodes); selection();
}
function render(data){
  const rotate=localStorage.getItem("rotate");
  document.body.classList.toggle("invert",rotate===null?data.rotate180:rotate==="yes");
  const previous=run;
  run=data.run; active=data.active;
  if(run?.id!==previous?.id){selected.clear();grid.replaceChildren();dialog.close()}
  sid=run?.id||"";
  $("space").textContent="可用 "+(data.free/1024).toFixed(1)+" GiB";
  fields.disabled=$("start").disabled=!!active||!data.stereo;
  duration();
  if(!data.stereo) $("start").textContent="请先切换至双目模式";
  $("start").hidden=!!active;
  $("stop").hidden=!active;
  $("stop").disabled=run?.phase==="finishing";
  const sel=$("sessions");
  sel.hidden=!data.sessions.length;sel.disabled=!!active;
  const options=data.sessions.map(s=>new Option(s.date+" · "+s.count+" 张",s.id));
  if(sel.dataset.key!==JSON.stringify(data.sessions)){
    sel.replaceChildren(...options);sel.dataset.key=JSON.stringify(data.sessions);
  }
  sel.value=sid;
  const list=run?.frames||[];
  $("phase").textContent=run?(run.phase==="waiting"?"倒计时 "+run.remaining+" 秒":phases[run.phase]+" · "+list.length+" / "+run.count):"等待采集";
  progress.hidden=!active;progress.max=run?.count||1;progress.value=list.length;
  const latest=active&&list.slice().reverse().find(f=>f.preview);
  $("live").hidden=!latest;
  $("feedback").textContent=latest?"最近一张 · "+labels[latest.status]:"";
  if(latest) image($("live"),file(latest,true));
  $("review").hidden=!!active||!list.length;
  $("hint").textContent=active?"采集在设备上进行，关闭页面后仍会继续。":run?
    (run.error||"")+" 批次 "+sid+" · "+run.interval/1000+" 秒 / 张 · "+(run.distance?"独立验证 "+run.distance+" mm":"标定组")+" · 保存在设备上":
    "原图保存在设备上，关闭页面后采集会继续。";
  if(!active && list.length && (grid.dataset.key!==sid+":"+list.length||!grid.childElementCount)){
    grid.dataset.key=sid+":"+list.length;
    const kept=new Set(list.map(f=>f.id));
    for(const id of selected) if(!kept.has(id)) selected.delete(id);
    dialog.close();renderReview();
  }
}
async function refresh(){
  clearTimeout(timer);
  const v=++version;
  try{
    let data=await api(sid?"/"+sid:"");
    if(data.active&&data.active!==data.run?.id)data=await api("");
    if(v===version){
      render(data);
      if($("error").dataset.network){$("error").textContent="";delete $("error").dataset.network}
    }
  }catch(e){if(v===version){$("error").textContent=e.message;$("error").dataset.network="1"}}
  finally{if(v===version) timer=setTimeout(refresh,active?500:7000)}
}
async function action(path,payload){
  if(busy)return;
  busy=true;version++;clearTimeout(timer);
  $("error").textContent="";delete $("error").dataset.network;
  $("start").disabled=$("stop").disabled=$("remove").disabled=$("sessions").disabled=true;
  try{
    const result=await api("/"+path,payload);
    if(result.id)sid=result.id;
    if(path==="delete"&&payload.frames.length===run.frames.length)sid="";
    selected.clear();
  }catch(e){$("error").textContent=e.message}
  finally{busy=false;await refresh();selection()}
}
$("settings").onsubmit=e=>{
  e.preventDefault();
  action("start",{interval:Math.round(1000*$("interval").value),count:+$("count").value,
    delay:+$("delay").value,distance:$("distance").value?+$("distance").value:null});
};
$("stop").onclick=()=>action("stop",{id:active});
$("sessions").onchange=e=>{sid=e.target.value;refresh()};
for(const [key,type] of [["similar","similar"],["missing","none"],["all",null]]){
  $(key).onclick=()=>{
    for(const f of run.frames) if(!type||f.status===type) selected.add(f.id);
    selection();
  };
}
$("clearSel").onclick=()=>{selected.clear();selection()};
$("remove").onclick=()=>{
  if(confirm("永久删除选中的 "+selected.size+" 张双目原图及预览？删除后无法恢复。"))
    action("delete",{id:run.id,frames:[...selected]});
};
refresh();
