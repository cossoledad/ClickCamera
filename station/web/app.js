"use strict";
const $ = id => document.getElementById(id);
const buttons = [...$("tabs").children];
let state, shot, values, tab="photo", split=50, x=0, y=0, busy=false, generation=0, timer;
let flipped=localStorage.getItem("rotate")==="yes", right=false, source;
const path = (m, file="image.jpg") => "/api/shot/"+m.id+"/"+file;
function time(m,full=false) {
  return full ? m.local : m.local.slice(-8);
}
function toast(text) {
  clearTimeout(timer);
  $("toast").textContent=text;
  $("toast").hidden=false;
  timer=setTimeout(()=>$("toast").hidden=true,4000);
}
async function api(url,body=null) {
  const opts=body===null?{}:{method:"POST",body,headers:{"X-ClickCamera":"1"}};
  const ctrl=new AbortController(), end=setTimeout(()=>ctrl.abort(),25000);
  try {
    const res=await fetch(url,{...opts,signal:ctrl.signal,cache:"no-store"});
    if(res.status===401) {
      stopMonitor();
      $("app").hidden=true; $("pair").hidden=false;
      $("dialog").close(); document.body.classList.remove("zoom");
    }
    if(!res.ok) throw Object.assign(new Error(),{status:res.status});
    return url.endsWith(".bin")?await res.arrayBuffer():await res.json();
  } finally { clearTimeout(end); }
}
$("login").onsubmit=async e=>{
  e.preventDefault();
  $("loginError").textContent="";
  try {
    await api("/api/login",$("pin").value); $("pin").value="";
    if(location.hash==="#debug"){location.replace("/debug");return}
    await refresh(true);
  } catch(err) {
    $("loginError").textContent=err.status===429?"尝试过多，请稍后再试":err.status===403?"访问码不正确":"无法连接，请检查网络";
  }
};
function info(list,rows) {
  list.replaceChildren();
  for(const [k,v] of rows) {
    const dt=document.createElement("dt"),dd=document.createElement("dd");
    dt.textContent=k; dd.textContent=v; list.append(dt,dd);
  }
}
function modal(title) {
  $("dialogTitle").textContent=title;
  $("dialogContent").replaceChildren();
  $("dialog").showModal();
  return $("dialogContent");
}
function action(box,text,label,fn) {
  const p=document.createElement("p"),b=document.createElement("button");
  p.textContent=text; b.textContent=label;
  b.onclick=async()=>{
    $("dialog").close();
    try {await fn()} catch {toast("操作失败，请稍后重试")}
  };
  if(text)box.append(p);
  box.append(b);
}
$("closeBtn").onclick=()=>$("dialog").close();
$("settingsBtn").onclick=()=>{
  const box=modal("设置"),dl=document.createElement("dl");box.append(dl);
  info(dl,[["设备",state.name],["拍照",$("spec").selectedOptions[0].text],["实时采集",$("liveFormat").selectedOptions[0].text],
    ["推理",state.model==="off"?"仅拍照":state.model],["历史上限",state.limit+" 张"]]);
  const rotate=document.createElement("button");
  rotate.className="rotate";
  rotate.textContent=flipped?"恢复原始方向":"画面旋转 180°";
  rotate.onclick=()=>{
    flipped=!flipped;localStorage.setItem("rotate",flipped?"yes":"no");
    orientLive();
    if(shot){draw();update();historyList()}
    $("dialog").close();
  };
  const debug=document.createElement("a");
  debug.href="/debug";debug.textContent="DEBUG · 双目标定";
  box.append(rotate,debug);
  action(box,"","断开连接",
    async()=>{await api("/api/logout",""); location.reload()});
};
$("clear").onclick=()=>action(modal("清空最近拍摄"),"将删除设备内存中的全部照片和深度数据，所有已连接的设备都会受影响。","确认清空",async()=>{
  await api("/api/clear",""); reset(); await refresh();
});
$("download").onclick=()=>{
  if(!shot)return;
  const box=modal("保存到本机");
  for(const [file,label,name] of [["image.jpg",shot.stereo?"双目原图 · JPG":"相机原图 · JPG","photo.jpg"],
      ["depth.png",shot.kind==="metric"?"光轴深度 · 16 位毫米 PNG":"相对深度 · 16 位 PNG",shot.kind==="metric"?"Z-mm.png":"relative.png"]]) {
    if(file==="depth.png"&&shot.kind==="photo")continue;
    const a=document.createElement("a");
    a.textContent=label;a.href=path(shot,file);a.download="ClickCamera-"+shot.time+"-"+name;box.append(a);
  }
};
function controls(){
  $("shoot").disabled=busy||!state?.ready||!state?.online||state?.busy;
  $("spec").disabled=busy||state?.formats.length===1;
  $("shoot").classList.toggle("busy",busy);
  $("shoot").querySelector("span").textContent=busy?"拍摄中…":"拍摄照片";
  $("download").disabled=$("expandBtn").disabled=!shot;
  buttons.forEach((b,i)=>{b.disabled=!shot||(i>0&&!values)});
}
function formatLabel(){
  const f=state.formats.find(f=>f.key===$("spec").value);
  $("mode").textContent="MJPEG";
  const [width,height]=f.key.split("x").map(Number);
  const aspect=shot?shot.width/shot.height:width/height/(f.stereo?2:1);
  $("empty").style.aspectRatio=aspect;
  $("app").classList.toggle("wide",aspect>1.35);
}
function populateFormats(s){
  for(const select of [$("spec"),$("liveFormat")]){
    const signature=s.formats.map(f=>f.key).join();
    if(select.dataset.formats!==signature){
      select.replaceChildren();
      select.dataset.formats=signature;
      for(const f of s.formats){
        const label=(f.stereo?"双目":"单目")+" "+f.key.replace("x"," × ")+(f.key==="3840x1080"&&f.stereo?" · 推荐":"");
        select.add(new Option(label,f.key));
      }
      select.value=s.defaultFormat;
    }
  }
  if(!$("liveFormat").disabled)$("liveFormat").value=s.liveFormat;
  $("liveFormat").hidden=s.formats.length===1;
  formatLabel();
}
$("spec").onchange=formatLabel;
function reset(){
  generation++; shot=values=source=null;right=false;
  $("recent").replaceChildren();$("recent").dataset.ids="";
  $("picture").width=$("heat").width=1;
  $("empty").hidden=false; $("frame").hidden=true;
  $("details").hidden=true;
  document.querySelector(".caption").hidden=true;
  $("date").textContent=$("hint").textContent="";
  $("metricTitle").textContent="点位测距";
  $("value").children[0].textContent="—";$("value").children[1].textContent="";
  $("pixel").textContent=""; $("axes").hidden=true;
  $("note").textContent="";
  if(document.body.classList.contains("zoom"))$("expandBtn").click();
  change("photo");controls();
}
function historyList(){
  $("count").textContent=state.shots.length?state.shots.length+" / "+state.limit:"";
  $("clear").hidden=!state.shots.length;
  const list=$("recent");
  if(list.dataset.ids!==state.shots.map(m=>m.id).join()){
    list.dataset.ids=state.shots.map(m=>m.id).join();
    list.replaceChildren();
    for(const m of state.shots){
      const b=document.createElement("button"),img=new Image();
      img.alt="";img.loading="lazy";img.src=path(m,"preview.jpg");
      b.dataset.id=m.id;b.title=time(m,true);b.append(img,time(m));b.onclick=()=>show(m);list.append(b);
    }
  }
  for(const b of list.children){
    b.classList.toggle("chosen",b.dataset.id===shot?.id);
    b.firstChild.classList.toggle("flipped",flipped);
  }
}
async function refresh(initial=false){
  try {
    const s=await api("/api/state");
    state=s;
    if(localStorage.getItem("rotate")===null)flipped=!!s.rotate180;
    $("pair").hidden=true; $("app").hidden=false;
    $("name").textContent=s.name;populateFormats(s);
    $("status").textContent=!s.ready?"启动中":!s.online?"离线":s.busy?"忙碌":"在线";
    $("status").classList.toggle("live",s.ready&&s.online);
    if(!busy&&!$("still").hidden&&(initial||!shot||!s.shots.some(m=>m.id===shot.id))){
      if(s.shots.length)await show(s.shots[0]);else reset();
    }
    historyList();controls();formatLabel();
  }catch(e){
    if(e.status!==401){
      $("status").textContent="连接中断";$("status").classList.remove("live");
      if(!state){$("pair").hidden=false;$("loginError").textContent="设备连接失败，正在重试"}
      $("shoot").disabled=true;
    }
  }
}
$("shoot").onclick=async()=>{
  if(busy)return;
  busy=true;controls();
  try{
    const m=await api("/api/capture",JSON.stringify({format:$("spec").value}));
    state.shots=[m,...state.shots].slice(0,state.limit);
    await show(m);$("recent").scrollTop=0;
  } catch(e) {
    toast(e.status===409?"相机忙，请稍后再拍":e.status===503?"拍摄失败，请检查相机连接或占用情况":"设备连接异常，请重试");
  }finally{busy=false;controls();refresh()}
};
const stops=[[255,152,67],[250,221,119],[106,215,180],[40,156,180],[51,93,160],[34,32,75]];
const lut=new Uint32Array(256);
for(let i=0;i<256;i++){
  const j=Math.min(4,Math.floor(i/51)),f=i/51-j;
  lut[i]=stops[j].reduce((v,a,k)=>v|(Math.round(a*(1-f)+stops[j+1][k]*f)<<(k*8)),0xff000000);
}
function colorize(m){
  const canvas=$("heat");canvas.width=m.width;canvas.height=m.height;
  const ctx=canvas.getContext("2d"), img=ctx.createImageData(m.width,m.height);
  const dest=new Uint32Array(img.data.buffer),scale=255/(m.high-m.low);
  for(let i=0;i<values.length;i++)dest[flipped?values.length-1-i:i]=lut[Math.max(0,Math.min(255,Math.round((values[i]-m.low)*scale)))];
  ctx.putImageData(img,0,0);
}
function draw(){
  const pic=$("picture"),w=shot.width,h=shot.height;pic.width=w;pic.height=h;
  const ctx=pic.getContext("2d");
  if(flipped)ctx.setTransform(-1,0,0,-1,w,h);
  ctx.drawImage(source,right?-w:0,0);
  if(values)colorize(shot);
}
$("eye").onclick=()=>{
  right=!right;
  draw();change("photo");
};
async function show(m){
  const ticket=++generation;
  try{
    const img=new Image();img.src=path(m);
    const [,raw]=await Promise.all([img.decode(),m.kind==="photo"?null:api(path(m,"depth.bin"))]);
    if(ticket!==generation)return;
    if(raw&&raw.byteLength!==m.width*m.height*2)throw Error();
    source=img;right=false;
    shot=m;values=raw?new Uint16Array(raw):null;
    draw();
    $("empty").hidden=true;$("frame").hidden=false;$("details").hidden=false;
    $("date").textContent=time(m,true);
    document.querySelector(".caption").hidden=false;
    $("near").textContent=m.kind==="metric"?"近 "+(m.low/1000).toFixed(2)+" m":"近";
    $("far").textContent=m.kind==="metric"?(m.high/1000).toFixed(2)+" m 远":"远";
    const rows=[["拍摄时间",time(m,true)],["原图尺寸",[m.width*(m.stereo?2:1),m.height].join(" × ")],
      ["采集 / 解码",m.capture+" / "+m.decode+" ms"],["深度计算",m.compute?m.compute+" ms":"—"],["处理总计",m.total+" ms"],["模型推理",m.engine==="off"?"关闭":m.engine]];
    if(m.kind==="metric")rows.push(["双目支持点",m.points.toLocaleString()]);
    info($("stats"),rows);
    x=Math.floor(m.width/2);y=Math.floor(m.height/2);split=50;
    controls();change(values?tab:"photo");historyList();formatLabel();fit();
  }catch(err){
    if(ticket===generation)toast("照片加载失败，请重新拍摄或检查连接");
  }
}
function change(mode){
  tab=mode;
  if(right&&mode!=="photo"){right=false;draw()}
  $("eye").hidden=!shot?.stereo||mode!=="photo";
  $("eye").textContent=right?"切换左图":"切换右图";
  if(shot){
    $("metricTitle").textContent=right?"右镜头":shot.kind==="relative"?"相对远近":values?"距左镜头":"仅照片";
    $("axes").hidden=right||shot.kind!=="metric";
    $("note").textContent=right?"左图可测距":shot.kind==="metric"?"":values?"仅表示图内相对远近":"无深度数据";
  }
  buttons.forEach(b=>{b.classList.toggle("selected",b.dataset.tab===mode);b.setAttribute("aria-pressed",b.dataset.tab===mode)});
  $("heat").hidden=$("legend").hidden=mode==="photo";
  $("split").hidden=mode!=="compare";
  update();
}
buttons.forEach(b=>b.onclick=()=>change(b.dataset.tab));
function update(){
  $("heat").style.clipPath=tab==="compare"?"inset(0 0 0 "+split+"%)":"none";
  $("split").style.left=split+"%";
  $("marker").hidden=$("reading").hidden=right||!values;
  if(!shot)return;
  const [number,unit]=$("value").children;
  if(!values||right){number.textContent="—";unit.textContent=$("pixel").textContent="";return}
  const w=shot.width,h=shot.height,px=(flipped?w-x-.5:x+.5)/w*100,py=(flipped?h-y-.5:y+.5)/h*100;
  const v=values[y*w+x];
  $("pixel").textContent="("+x+", "+y+")";
  if(shot.kind==="metric"){
    const [f,cx,cy]=shot.intrinsics,z=v/1000,xyz=[(x-cx)*z/f,(y-cy)*z/f,z];
    [...$("axes").querySelectorAll("b")].forEach((el,i)=>el.textContent=(Math.round(xyz[i]*100)/100).toFixed(2));
    number.textContent=Math.hypot(...xyz).toFixed(2);unit.textContent="m";
  }else{number.textContent=Math.round(100*v/65535);unit.textContent="%"}
  $("reading").textContent=number.textContent+" "+unit.textContent;
  Object.assign($("marker").style,{left:px+"%",top:py+"%"});
  Object.assign($("reading").style,{left:"clamp(44px,"+px+"%,100% - 44px)",top:py+"%",transform:"translate(-50%,"+(py<20?"20px":"-51px")+")"});
}
const frame=$("frame");
let moving=false;
function move(e){
  const box=frame.getBoundingClientRect(),sx=(e.clientX-box.left)/box.width,sy=(e.clientY-box.top)/box.height;
  const u=flipped?1-sx:sx,v=flipped?1-sy:sy;
  if(moving)split=Math.min(98,Math.max(2,100*sx));
  else{x=Math.min(shot.width-1,Math.max(0,Math.floor(u*shot.width)));y=Math.min(shot.height-1,Math.max(0,Math.floor(v*shot.height)))}
  update();
}
frame.onpointerdown=e=>{
  if(!values||right||!e.isPrimary)return;
  moving=$("split").contains(e.target);
  frame.setPointerCapture(e.pointerId); move(e);
};
frame.onpointermove=e=>{if(frame.hasPointerCapture(e.pointerId))move(e)};
$("picture").onkeydown=e=>{
  if(!values||right||!e.key.startsWith("Arrow"))return;
  e.preventDefault();
  const dir=flipped?-1:1;
  x=Math.min(shot.width-1,Math.max(0,x+dir*((e.key==="ArrowRight")-(e.key==="ArrowLeft"))));
  y=Math.min(shot.height-1,Math.max(0,y+dir*((e.key==="ArrowDown")-(e.key==="ArrowUp")))); update();
};
function fit(){if(shot)frame.style.setProperty("--fit",$("viewport").clientHeight*shot.width/shot.height+"px")}
new ResizeObserver(fit).observe($("viewport"));
$("expandBtn").onclick=()=>{
  const zoom=document.body.classList.toggle("zoom");
  $("zoomIcon").setAttribute("href",zoom?"#close":"#expand");
  $("expandBtn").setAttribute("aria-label",zoom?"退出放大":"放大查看");fit();
};
document.onkeydown=e=>{if(e.key==="Escape"&&document.body.classList.contains("zoom")&&!$("dialog").open)$("expandBtn").click()};
refresh(true);
setInterval(()=>{if(!document.hidden&&!busy&&$("pair").hidden)refresh()},5000);
document.onvisibilitychange=()=>{if(!document.hidden&&!busy)refresh()};
