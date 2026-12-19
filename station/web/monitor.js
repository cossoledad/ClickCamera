"use strict";
// Keep only one local viewer. A generation invalidates pending signalling,
// stats calls and fallback responses when the tab is hidden or closed.
let viewing=false, session, epoch=0, retry;
const video=$("feed"), fallback=$("fallback");
const surface=fallback.getContext("2d",{alpha:false});
function screenSize(w,h){
  if(!w||!h)return;
  $("screen").style.aspectRatio=w+" / "+h;
  $("liveBox").style.setProperty("--ratio",w/h);
}
function sourceSize(){
  const f=state.formats.find(f=>f.key===$("liveFormat").value);
  const [w,h]=f.key.split("x").map(Number);
  screenSize(w/(f.stereo&&$("quality").value!=="raw"?2:1),h);
}
video.onresize=()=>screenSize(video.videoWidth,video.videoHeight);
function orientLive(){
  for(const el of [video,fallback])el.classList.toggle("flipped",flipped);
}
function liveLabel(text,playing=false){
  $("liveStatus").textContent=text;
  $("air").classList.toggle("on",playing);
  $("waiting").hidden=playing;
  $("waiting").textContent=text;
}
function release(id){
  if(id)fetch("/api/live/stop",{method:"POST",headers:{"X-ClickCamera":"1"},
    body:JSON.stringify({id}),keepalive:true}).catch(()=>{});
}
function disconnect(){
  ++epoch;
  clearTimeout(retry);
  if(session){
    clearTimeout(session.check);
    session.controller.abort();
    session.pc?.close();
    release(session.id);
    session=null;
  }
  video.srcObject=null;
  fallback.width=fallback.height=1;
  $("fps").textContent="";
}
function stopMonitor(){
  viewing=false;
  disconnect();
  document.body.classList.remove("liveZoom");
  $("liveZoom").querySelector("use").setAttribute("href","#expand");
  $("liveZoom").setAttribute("aria-label","放大实时画面");
  $("liveTab").setAttribute("aria-pressed","false");
  $("stillTab").setAttribute("aria-pressed","true");
  $("monitor").hidden=true;
  $("still").hidden=false;
  fit();
}
function canWatch(){return viewing&&!document.hidden&&!$("app").hidden}
function active(s){return canWatch()&&s.ticket===epoch}
function liveZoom(){
  const on=document.body.classList.toggle("liveZoom");
  $("liveZoom").querySelector("use").setAttribute("href",on?"#close":"#expand");
  $("liveZoom").setAttribute("aria-label",on?"退出放大":"放大实时画面");
}
async function post(s,op,request={}){
  const controller=new AbortController();
  const end=setTimeout(()=>controller.abort(),op==="offer"?7000:5000);
  const abort=()=>controller.abort();
  s.controller.signal.addEventListener("abort",abort,{once:true});
  try{
    const r=await fetch("/api/live/"+op,{method:"POST",headers:{"X-ClickCamera":"1"},
      signal:controller.signal,body:JSON.stringify(request)});
    if(r.status===401)loginRequired();
    if(!r.ok)throw Error("Live request failed");
    return op==="frame"?await r.blob():await r.json();
  }finally{
    clearTimeout(end);
    s.controller.signal.removeEventListener("abort",abort);
  }
}
async function fallbackLoop(s){
  let start=performance.now(),count=0,errors=0;
  try{
    while(active(s)){
      const tick=performance.now();
      const blob=await post(s,"frame",{raw:s.raw});
      if(!active(s))return;
      // Decode off screen. Keep the previous complete frame visible until
      // this one can be drawn, including while the source changes dimensions.
      let image,url;
      try{
        if(window.createImageBitmap)image=await createImageBitmap(blob);
        else{
          image=new Image();
          image.src=url=URL.createObjectURL(blob);
          await image.decode();
        }
        if(!active(s))return;
        const {width,height}=image;
        if(fallback.width!==width||fallback.height!==height){
          fallback.width=width;fallback.height=height;
          screenSize(width,height);
        }
        surface.drawImage(image,0,0);
        errors=0;
      }catch(err){
        if(++errors<3)continue;
        throw err;
      }finally{
        image?.close?.();
        if(url)URL.revokeObjectURL(url);
      }
      if(!$("waiting").hidden)liveLabel(s.raw?"实时 · 原图":"实时 · 兼容",true);
      count++;
      const t=performance.now();
      if(t-start>1500){
        $("fps").textContent=fallback.width+" × "+fallback.height+" · "+Math.round(count*1000/(t-start))+" FPS";
        start=t;count=0;
      }
      // A slow connection never has a backlog of old JPEGs.
      await new Promise(resolve=>setTimeout(resolve,Math.max(0,(s.raw?33:125)-(t-tick))));
    }
  }catch{
    if(!active(s))return;
    disconnect();liveLabel("正在重连");
    retry=setTimeout(()=>connect(true),1800);
  }
}
async function stats(s){
  if(!active(s))return;
  try{
    const reports=await s.pc.getStats();
    if(!active(s))return;
    const report=[...reports.values()].find(t=>t.type==="inbound-rtp"&&t.kind==="video");
    const prev=s.prev;
    if(report&&prev){
      const got=report.packetsReceived-prev.packetsReceived;
      const lost=report.packetsLost-prev.packetsLost;
      const frames=report.framesDecoded-prev.framesDecoded;
      const fps=Math.round(frames*1000/Math.max(1,report.timestamp-prev.timestamp));
      if(frames>0){
        s.lastFrame=performance.now();
        $("fps").textContent=video.videoWidth+" × "+video.videoHeight+" · "+fps+" FPS";
        // Hysteresis avoids oscillating between resolutions on a bursty link.
        if(lost>Math.max(2,got*.04)||report.jitter>.085||fps<6)s.weakUntil=performance.now()+14000;
      }
    }
    if(report)s.prev=report;
    if(performance.now()-s.lastFrame>6000)throw Error("Stream stalled");
    const low=$("quality").value==="low"||performance.now()<s.weakUntil;
    await post(s,"ping",{id:s.id,low});
    if(!active(s))return;
    if(video.videoWidth)liveLabel(low?"实时 · 流畅":"实时",true);
    s.check=setTimeout(()=>stats(s),2000);
  }catch{if(active(s))connect(true)}
}
async function connect(compat=false){
  disconnect();
  if(!canWatch())return;
  const s=session={ticket:epoch,controller:new AbortController(),weakUntil:0};
  orientLive();
  liveLabel("连接中");
  s.raw=$("quality").value==="raw";
  sourceSize();
  const rtc=!s.raw&&!compat&&state.rtc&&window.RTCPeerConnection;
  video.hidden=!rtc;fallback.hidden=!!rtc;
  $("quality").querySelector('[value="low"]').disabled=!state.rtc||!window.RTCPeerConnection;
  if(!rtc)return fallbackLoop(s);
  try{
    const pc=s.pc=new RTCPeerConnection({iceServers:[],bundlePolicy:"max-bundle"});
    pc.addTransceiver("video",{direction:"recvonly"});
    pc.ontrack=event=>{
      if(!active(s))return;
      video.srcObject=new MediaStream([event.track]);
      video.play().catch(()=>{if(active(s))connect(true)});
    };
    pc.onconnectionstatechange=()=>{
      if(active(s)&&["failed","closed"].includes(pc.connectionState))connect(true);
    };
    video.onplaying=()=>{if(active(s))liveLabel("实时",true)};
    const offer=await pc.createOffer();
    await pc.setLocalDescription(offer);
    if(!active(s))return;
    const answer=await post(s,"offer",{sdp:offer.sdp});
    if(!active(s)){release(answer.id);return}
    s.id=answer.id;
    await pc.setRemoteDescription({type:"answer",sdp:answer.sdp});
    if(!active(s))return;
    s.lastFrame=performance.now();
    stats(s);
  }catch{if(active(s))connect(true)}
}
$("liveTab").onclick=()=>{
  if(viewing)return;
  viewing=true;
  $("liveTab").setAttribute("aria-pressed","true");
  $("stillTab").setAttribute("aria-pressed","false");
  $("still").hidden=true;
  $("monitor").hidden=false;
  connect();
};
$("stillTab").onclick=$("endLive").onclick=()=>{
  if(viewing){stopMonitor();refresh()}
};
$("liveZoom").onclick=liveZoom;
$("liveFormat").onchange=async()=>{
  const picker=$("liveFormat");
  picker.disabled=true;
  try{
    const updated=await api("/api/live/format",JSON.stringify({format:picker.value}));
    state.liveFormat=updated.liveFormat;
    if(viewing&&!session?.raw)sourceSize();
  }catch{
    picker.value=state.liveFormat;
    toast("分辨率切换失败");
  }finally{
    picker.disabled=false;
  }
};
$("quality").onchange=()=>{
  if(!session?.pc||$("quality").value==="raw"){connect();return}
  if(session?.id)post(session,"ping",{id:session.id,low:$("quality").value==="low"}).catch(()=>{});
};
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"&&document.body.classList.contains("liveZoom")&&!$("dialog").open)liveZoom();
});
document.addEventListener("visibilitychange",()=>{
  if(!viewing)return;
  if(document.hidden){disconnect();liveLabel("已暂停")}else connect();
});
window.addEventListener("pagehide",disconnect);
window.addEventListener("pageshow",()=>{if(canWatch()&&!session)connect()});
window.addEventListener("online",()=>{if(canWatch())connect()});
