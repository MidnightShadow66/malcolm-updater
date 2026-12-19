"use strict";
// Malcolm Update Management UI. Talks only to the same-origin backend (POST api, JSON args + input).
// Values from the server are always inserted as text (textContent), never as markup.
const id = name => document.getElementById(name);
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key === "data") Object.assign(node.dataset, value);
    else if (key in node && key !== "list") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter(c => c !== null && c !== undefined && c !== false));
  return node;
}
const gib = n => Number.isFinite(n) ? (n / 1073741824).toFixed(1) + " GiB" : "—";
const rate = (value, unit) => !value ? "no rate limit" : unit === "%" ? value + "% of link" : value >= 1000 ? value / 1000 + " Mbit/s" : value + " kbit/s";
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const UPDATER_VERSION = (document.querySelector(".brand small")?.textContent.match(/updater (\S+)/) || [])[1] || "";

// User menu: the theme choice behind the user name, top right. Keyboard: Enter or Space opens,
// arrows move, Esc closes and returns to the name; a click elsewhere closes it too.
const userButton=id("access"), userMenu=id("user-menu"), themeItems=[...userMenu.querySelectorAll("[data-value]")];
const themes=themeItems.map(item=>item.dataset.value);
function applyTheme(value){
  const theme=themes.includes(value)?value:"light";
  document.documentElement.dataset.theme=theme;
  themeItems.forEach(item=>item.setAttribute("aria-checked",String(item.dataset.value===theme)));
  try{localStorage.setItem("malcolm-updater-theme",theme);}catch(e){}
}
try{applyTheme(localStorage.getItem("malcolm-updater-theme"));}catch(e){applyTheme("light");}
function showUserMenu(open){
  userMenu.hidden=!open;userButton.setAttribute("aria-expanded",String(open));
  if(open)(themeItems.find(item=>item.getAttribute("aria-checked")==="true")||themeItems[0]).focus();
}
userButton.onclick=()=>showUserMenu(userMenu.hidden);
userMenu.addEventListener("keydown",e=>{
  const at=themeItems.indexOf(document.activeElement), n=themeItems.length;
  const move={ArrowDown:at+1,ArrowUp:at-1+n,Home:0,End:n-1}[e.key];
  if(move!==undefined){themeItems[move%n].focus();e.preventDefault();}
  else if(e.key==="Escape"){showUserMenu(false);userButton.focus();e.preventDefault();}
  else if(e.key==="Tab")showUserMenu(false);
});
themeItems.forEach(item=>item.onclick=()=>{applyTheme(item.dataset.value);showUserMenu(false);userButton.focus();});
document.addEventListener("click",e=>{if(!userMenu.hidden&&!e.target.closest(".user"))showUserMenu(false);});
id("compression-toggle").onclick=()=>{
  const panel=id("compression-panel"), show=panel.hidden;
  panel.hidden=!show;id("compression-toggle").setAttribute("aria-expanded",String(show));
  id("compression-toggle").textContent=show?"Hide Settings":"Show Settings";
  if(show&&session)loadCompression();
};
const jobs = [...document.querySelectorAll("[data-job]")];
let releaseStates=[], releaseBusy=true, releaseAdmin=false, connected=false, lastContact=null;
let jobActive=false,pollTimer=null,reviewBusy=false;
let activeQuestion=null, localConfirm=null, requestPending=false;
let hostVersion="", settingsData=null, settingsLoaded=false;  // the Settings form is saved only once it holds the stored values
const modal=id("decision-dialog"), fields=id("decision-fields");
function closeDecision(){if(modal.open)modal.close();activeQuestion=null;fields.replaceChildren();id("decision-error").textContent="";}
function showQuestion(q){
  if(localConfirm){localConfirm(false);localConfirm=null;closeDecision();}
  if(!q){if(activeQuestion)closeDecision();return;}
  if(activeQuestion?.id===q.id)return;
  activeQuestion=q; fields.replaceChildren(); id("decision-error").textContent="";
  id("decision-title").textContent=q.title;id("decision-message").textContent=q.message;
  id("decision-continue").textContent=q.kind==="confirm"?"Approve & Continue":"Continue";
  id("decision-abort").textContent="Abort";
  if(q.kind==="selection")q.choices.forEach((v,i)=>{const label=document.createElement("label"),input=document.createElement("input");input.type="checkbox";input.value=String(i+1);label.append(input,document.createTextNode(" "+v));fields.append(label);});
  if(["endpoint","key_path"].includes(q.kind)){const input=document.createElement("input");input.type="text";input.required=true;input.value=q.default||"";input.maxLength=1024;input.autocomplete="off";input.setAttribute("aria-label",q.title);fields.append(input);}
  if(!modal.open)modal.showModal();
}
// A local confirmation in the same dialog; optional extra fields (inputs, a required checkbox) are appended.
function confirmAction(message,title="Confirm action",label="Approve & Continue",extra=[]){
  if(modal.open || !connected || !session)return Promise.resolve(false);
  return new Promise(resolve=>{
    localConfirm=resolve;id("decision-title").textContent=title;id("decision-message").textContent=message;id("decision-error").textContent="";
    fields.replaceChildren(...extra);id("decision-abort").textContent="Cancel";id("decision-continue").textContent=label;
    const required=fields.querySelector("input[data-required]");
    id("decision-continue").disabled=!!required;
    if(required)required.onchange=()=>{id("decision-continue").disabled=!required.checked;};
    modal.showModal();
  });
}
function updateModalControls(){const required=localConfirm&&fields.querySelector("input[data-required]");id("decision-continue").disabled=requestPending||!connected||(!!required&&!required.checked);id("decision-abort").disabled=requestPending||(!connected&&!!activeQuestion);}
async function submitDecision(action){
  if(localConfirm){const resolve=localConfirm;localConfirm=null;modal.close();resolve(action==="continue");return;}
  if(!activeQuestion||requestPending||!connected)return;
  const q=activeQuestion;let value=null;
  if(q.kind==="selection")value=[...fields.querySelectorAll("input:checked")].map(x=>Number(x.value));
  if(["endpoint","key_path"].includes(q.kind))value=fields.querySelector("input").value;
  requestPending=true;updateModalControls();
  try{await bridge(["decision"],JSON.stringify({id:q.id,action,value}));closeDecision();await refresh();}
  catch(e){id("decision-error").textContent=String(e);}
  finally{requestPending=false;updateModalControls();}
}
id("decision-form").onsubmit=e=>{e.preventDefault();submitDecision("continue");};
id("decision-abort").onclick=()=>submitDecision("abort");
modal.addEventListener("cancel",e=>{e.preventDefault();if(localConfirm)submitDecision("abort");});
const checkbox=(text,required)=>el("label",{class:"ck"},el("input",{type:"checkbox",data:required?{required:"1"}:{}}),text);

// A station line: stage = index of the current station, colour = c-blue/c-amber/c-green/c-red.
function metro(stage,colour,live,wide){
  const line=el("div",{class:"metro "+colour+(wide?" wide":"")});
  for(let i=0;i<5;i++){
    let cls="st";
    if(i<stage||(i===stage&&i===4))cls+=" done";
    else if(i===stage)cls+=" cur"+(live?" live":"")+(i>0?" half":"");
    line.append(el("div",{class:cls},el("span")));
  }
  return line;
}

function readiness(){
 const v=id("release").value;
 const r=releaseStates.find(x=>x.version===v && x.profile==="malcolm");
 document.querySelector('[data-job="5"]').disabled=!connected || releaseBusy || !releaseAdmin || !r?.ready;
 document.querySelector('[data-job="9"]').disabled=!connected || releaseBusy || !releaseAdmin || !r?.configuration;
 document.querySelector('[data-job="11"]').disabled=!connected || releaseBusy || !releaseAdmin || !r?.configuration;
 document.querySelector('[data-job="12"]').disabled=!connected || releaseBusy || !releaseAdmin || !r;
 document.querySelector('[data-job="10"]').disabled=!connected || releaseBusy || !releaseAdmin || !r?.retry;
 document.querySelector('[data-job="13"]').disabled=!connected || releaseBusy || !releaseAdmin || !v;  // needs a chosen release
 id("runtime-report").hidden=!r?.runtime?.phase&&!r?.runtime_check?.phase&&!r?.recovery_check?.phase;
 if(!id("runtime-report").hidden)id("runtime-report").textContent=JSON.stringify({installation:r.runtime,latestRuntimeCheck:r.runtime_check,recoveryCheck:r.recovery_check},null,2);
 reviewControls();
 document.querySelector('[data-job="9"]').textContent=r?.recovery?"Verify Configuration & Runtime":"Verify Installation";
 id("ready-info").textContent=r?.recovery?"Legacy upgrade: configuration and runtime can be checked. Historical migration and original installation acceptance remain unchanged.":r?.ready?"READY TO INSTALL: "+v:"Select and prepare a fully verified release before installation.";
 // Malcolm's own line: selected → prepared → checks passed → installed → verified.
 const installed=!!v&&hostVersion.split(", ").includes(v);
 const stage=!v?0:installed?(r?.verified?4:3):r?.ready?2:r?1:0;
 id("m-target").textContent=v||"—";
 id("m-line").replaceWith(Object.assign(metro(stage,stage>=3?"c-green":"c-blue",jobActive,true),{id:"m-line"}));
}
id("release").addEventListener("change",readiness);
let session=sessionStorage.getItem("malcolm-updater-session") || "";
const bridge=async(args,input)=>{
  const response=await fetch("api",{method:"POST",headers:{"Content-Type":"application/json","X-Updater":"1","X-Updater-Session":session},body:JSON.stringify({args,input}),...(["status","targets","audit-review","sensors","settings"].includes(args[0])?{signal:AbortSignal.timeout(25000)}:{})});
  const text=await response.text();
  if(!response.ok) {const err=Error(text||`HTTP ${response.status}`);err.status=response.status;throw err;}
  return text;
};
const call=async(args,input)=>JSON.parse(await bridge(args,input===undefined?undefined:JSON.stringify(input))||"null");
function reviewControls(){
  const selected=releaseStates.find(row=>row.version===id("release").value&&row.profile==="malcolm");
  for(const name of ["view-plan","view-audit","download-audit"]){
    id(name).disabled=!connected||!releaseAdmin||!selected?.review||reviewBusy;
  }
}
function clearReview(){
  const dialog=id("review-dialog");
  if(dialog.open)dialog.close();
  id("review-output").textContent="";id("review-scope").textContent="";
}
async function reviewReport(kind,download=false){
  if(reviewBusy||!connected||!releaseAdmin||!session)return;
  const requestedSession=session, selected=id("release").value;
  reviewBusy=true;reviewControls();
  try{
    const report=JSON.parse(await bridge(["audit-review"],JSON.stringify({release:selected,kind})));
    // Do not display or download a response received after sign-out.
    if(requestedSession!==session||!releaseAdmin)return;
    if(download){
      const blob=new Blob([JSON.stringify(report,null,2)+"\n"],{type:"application/json"});
      const url=URL.createObjectURL(blob),link=document.createElement("a");
      link.href=url;link.download="malcolm-"+selected+"-configuration-audit.json";
      document.body.append(link);link.click();link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(url),1000);
    }else{
      id("review-title").textContent=(kind==="plan"?"Migration Plan":"Configuration Audit")+" · "+selected;
      id("review-scope").textContent=report.scope;
      id("review-output").textContent=report.files.filter(file=>file.name.endsWith(".txt")).map(file=>"=== "+file.name+" ===\n"+file.text).join("\n");
      if(!id("review-dialog").open)id("review-dialog").showModal();
    }
  }catch(error){if(requestedSession===session)failure(error);}
  finally{reviewBusy=false;reviewControls();}
}
id("view-plan").onclick=()=>reviewReport("plan");
id("view-audit").onclick=()=>reviewReport("audit");
id("download-audit").onclick=()=>reviewReport("audit",true);
id("review-close").onclick=clearReview;

// Only copy log text already available to this browser. Never fetch extra history.
function updateLog(output) {
  const log=id("log"), text=output || "";
  if(log.textContent===text)return;
  const previousTop=log.scrollTop;
  const follow=log.scrollHeight-log.clientHeight-previousTop<=24;
  log.textContent=text;
  log.scrollTop=follow?log.scrollHeight:previousTop;
  id("copy-log").disabled=!text;
  if(!text)id("copy-log-status").textContent="";
}
async function copyLog() {
  const log=id("log"), text=log.textContent, feedback=id("copy-log-status");
  if(!text)return;
  try {
    if(!navigator.clipboard?.writeText)throw Error("Clipboard API unavailable");
    await navigator.clipboard.writeText(text);
    feedback.textContent="Copied";
    return;
  } catch(e) { /* Older browsers or restricted clipboard access. */ }
  // The text may have been cleared by sign-out while clipboard access was pending.
  if(log.textContent!==text){feedback.textContent="Log changed; copy again.";return;}
  const field=document.createElement("textarea");
  field.value=text;field.setAttribute("readonly","");
  field.className="clipboard-buffer";
  document.body.append(field);
  let copied=false;
  try {field.select();copied=document.execCommand("copy");} catch(e) { /* Manual fallback below. */ }
  finally {field.remove();}
  if(copied){id("copy-log").focus({preventScroll:true});feedback.textContent="Copied";return;}
  const selection=window.getSelection();
  if(selection){const range=document.createRange();range.selectNodeContents(log);selection.removeAllRanges();selection.addRange(range);}
  feedback.textContent="Clipboard unavailable. Press Ctrl+C (Cmd+C on macOS) to copy the selected log.";
}
id("copy-log").addEventListener("click",copyLog);
async function refresh() {
  const requestedSession=session;
  const result = JSON.parse(await bridge(["status"]));
  const wasActive=jobActive,wasConnected=connected;
  jobActive=!!result.active;
  connected=true;lastContact=new Date();
  id("connection").textContent="Connected · last contact "+lastContact.toLocaleString();id("connection").parentElement.classList.remove("lost");
  if(pollTimer!==null&&(wasActive!==jobActive||!wasConnected))schedulePoll();
  updateModalControls();
  if (requestedSession===session && !result.admin && session) { session=""; sessionStorage.removeItem("malcolm-updater-session"); }
  if(requestedSession===session) id("access").textContent=result.admin ? "updater-admin" : "Sign in required";
  showSignedIn(!!result.admin);
  if(!result.admin){updateLog("");closeDecision();clearReview();releaseAdmin=false;releaseBusy=true;reviewControls();compressionLoaded=false;return;}
  if(result.clock)setClock(result.clock);
  hostVersion=result.rows[0]?.[1]||"";
  id("m-current").textContent=hostVersion||"Unknown";
  id("m-health").textContent=result.active?"Job running":"Idle";
  id("m-health").className="tag "+(result.active?"a":"g");
  if(!localConfirm || result.question)showQuestion(result.admin?result.question:null);
  id("state").textContent = result.active ? "Action running on Malcolm · details under Activity" : result.result || "";
  id("transfer").hidden=!result.transfer;
  if (result.transfer) {
    const [phase,percent,done,total]=result.transfer;
    id("transfer-label").textContent=phase+" · "+percent+"% · "+done+" / "+total+" MB";
    id("transfer-percent").value=Number(percent);
  }
  updateLog(requestedSession===session && result.admin ? result.output : "");
  showTcpLp(result.tcp_lp||null);
  jobs.forEach(b => b.disabled = requestPending || result.active || !result.admin);
  releaseStates=result.release_states||[]; releaseBusy=result.active || requestPending; releaseAdmin=result.admin;
  id("release-states").replaceChildren(...releaseStates.map(r=>{
    const tr=document.createElement("tr");
    for(const value of [r.version,r.profile,r.state+(r.error?" · "+r.error:""),r.total!=null?`${r.done}/${r.total}`:"—",gib(r.archive_bytes),compressionMetrics(r),r.elapsed!=null?Math.floor(r.elapsed/60)+" min "+Math.floor(r.elapsed%60)+" s":"—",gib(r.free),r.verified?"Verified":"—"]){tr.insertCell().textContent=value;}
    return tr;
  }));
  readiness();
  compressionControls();
  if(!id("compression-panel").hidden&&!compressionLoaded&&!compressionLoading)loadCompression();
  if(view()==="hedgehogs")loadSensors().catch(e=>message("hh-msg",e));
  if(view()==="activity")loadDecisions().catch(()=>{});
  else if(view()!=="hedgehogs")loadJoining().catch(()=>{});  // keeps the join-request badge current
  showClock();
}
// ---- Server clock in the header: Malcolm's time and zone, not the browser's ----------------------------
let serverClock=null;
function setClock(clock){serverClock=Object.assign({},clock,{skew:clock.epoch*1000-Date.now()});showClock();}
function showClock(){
  const link=id("clock");link.hidden=!serverClock||!releaseAdmin;if(link.hidden)return;
  const now=new Date(Date.now()+serverClock.skew), o=serverClock.offset||"+0000";
  let text;
  try{text=new Intl.DateTimeFormat("en-GB",{timeZone:serverClock.zone,hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(now);}
  catch(e){  // zone unknown to this browser: apply the offset the server reported
    const shifted=new Date(now.getTime()+(o[0]==="-"?-1:1)*(Number(o.slice(1,3))*60+Number(o.slice(3,5)))*60000);
    text=String(shifted.getUTCHours()).padStart(2,"0")+":"+String(shifted.getUTCMinutes()).padStart(2,"0");
  }
  link.textContent=text+" "+serverClock.abbrev;
  link.title="All times in "+serverClock.zone+" (UTC"+o.slice(0,3)+":"+o.slice(3)+"), the Malcolm server time zone. Change it in Settings › Time.";
}
window.setInterval(showClock,15000);
async function loadDecisions(){id("mlog").textContent=(await call(["management-log"])).join("\n")||"No decisions recorded yet.";}
function failure(e) { id("state").textContent = String(e); }
function disconnected(e){
  connected=false;releaseBusy=true;
  if(pollTimer!==null)schedulePoll();
  id("connection").textContent="Connection lost – reconnecting"+(lastContact?" · last contact "+lastContact.toLocaleString():"");
  id("connection").parentElement.classList.add("lost");
  jobs.forEach(b=>b.disabled=true);
  updateModalControls();compressionControls();reviewControls();
}
async function act(args, input) {
  if(requestPending||!connected)return;
  requestPending=true;jobs.forEach(b=>b.disabled=true);
  try { await bridge(args,input); await refresh(); } catch(e) { if(e instanceof TypeError || e.name==="TimeoutError" || e.status>=500)disconnected(e);else failure(e); } finally {requestPending=false;updateModalControls(); if(connected)refresh().catch(disconnected);}
}
id("source").onchange=() => { id("folderlabel").hidden=id("source").value!=="offline"; };
id("refresh-releases").onclick=async () => {
  const field=id("relstatus");
  const button=id("refresh-releases"); button.disabled=true;
  field.textContent="Loading release catalogue…";
  try {
    const source=id("source").value==="offline" ? id("folder").value.trim() : "";
    if(id("source").value==="offline" && !source) throw Error("Enter the local release root directory.");
    const catalog=JSON.parse(await bridge(["releases"],JSON.stringify({source})));
    const versions=catalog.versions;
    const previous=id("release").value;
    id("release").replaceChildren(...versions.map(v=>typeof v==="string"?new Option(v,v):new Option(v.version+" · Malcolm: "+v.malcolm+" · Hedgehog: "+v.hedgehog,v.version)));
    if(versions.some(v=>(typeof v==="string"?v:v.version)===previous)) id("release").value=previous;
    const fetched=catalog.fetched?" · "+new Date(catalog.fetched*1000).toLocaleString():"";
    field.textContent=versions.length+" releases"+(catalog.stale?" · STALE CACHE":catalog.cached?" · Cache":"")+fetched+(catalog.message?" · "+catalog.message:""); readiness();
  } catch(e) { field.textContent=String(e); } finally { button.disabled=false; }
};
jobs.forEach(b => b.onclick=async () => {
  const job=b.dataset.job;
  const options={timeout:Number(id("startup-timeout").value),release:id("release").value,source:id("source").value==="offline" ? id("folder").value.trim() : ""};
  if (["5","6","8","13"].includes(job) && id("source").value==="offline" && !options.source) {
    id("state").textContent="Enter the offline release directory."; return;
  }
  if (["5","6","8","13"].includes(job) && options.source) {
    if (!options.release) { id("state").textContent="Refresh local releases and select a version."; return; }
    options.source=options.source.replace(/\/$/,"")+"/"+options.release;
  }
  if (job==="5" && !releaseStates.some(r=>r.version===options.release && r.profile==="malcolm" && r.ready)) return;
  if (job==="5" && !await confirmAction("Malcolm stops, migrates its configuration and restarts. Transfers to Hedgehogs continue meanwhile.","Install Malcolm "+options.release,"Install",[checkbox("A verified VM backup or snapshot of Malcolm exists.",true)])) return;
  // Prepare & install: one confirmation; the installation follows only on READY TO INSTALL.
  if (job==="13" && !await confirmAction("Malcolm prepares "+options.release+" and runs the configuration audit. Only when the release is READY TO INSTALL does it install at once: Malcolm stops, migrates its configuration and restarts. Transfers to Hedgehogs continue meanwhile.","Prepare and install Malcolm "+options.release,"Prepare & install",[checkbox("A verified VM backup or snapshot of Malcolm exists.",true)])) return;
  if(job==="10" && !await confirmAction("Retry only the start and verification phases of the selected release?","Retry Start & Verify","Retry Start"))return;
  act(["start",job],["5","6","8","9","10","11","12","13"].includes(job) ? JSON.stringify(options) : undefined);
});
function pollingDelay(){return !connected||jobActive||requestPending||activeQuestion?5000:30000;}
function schedulePoll(){if(pollTimer!==null)window.clearTimeout(pollTimer);pollTimer=window.setTimeout(poll,pollingDelay());}
async function poll() { pollTimer=null;try { await refresh(); } catch(e) { disconnected(e); } finally { schedulePoll(); } }

// ---- Navigation -------------------------------------------------------------------------------------
const VIEWS=["malcolm","hedgehogs","storage","settings","activity"];
function view(){const v=location.hash.slice(1);return VIEWS.includes(v)?v:"malcolm";}
function showSignedIn(admin){
  id("tabs").hidden=!admin;id("end-admin").hidden=!admin;
  for(const section of document.querySelectorAll(".view"))section.classList.toggle("on",admin?section.id==="v-"+view():section.id==="v-login");
  for(const link of document.querySelectorAll("#tabs a")){if(link.hash==="#"+view())link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");}
  if(!admin)setBulk();
}
window.addEventListener("hashchange",()=>{
  showSignedIn(releaseAdmin);
  if(!releaseAdmin)return;
  const v=view();
  if(v==="hedgehogs")loadSensors().catch(e=>message("hh-msg",e));
  if(v==="storage")storageRows().catch(e=>id("storage-msg").textContent=String(e));
  if(v==="settings"){loadSettings().catch(e=>message("settings-msg",e));loadProfiles().catch(e=>message("settings-msg",e,true));loadJoining().catch(()=>{});}
  if(v==="activity")loadDecisions().catch(e=>{id("mlog").textContent=String(e);});
  setBulk();
});
function message(target,text,error){const node=id(target);node.textContent=String(text);node.classList.toggle("err",error??text instanceof Error);}

// ---- Hedgehogs: table, selection, paging ------------------------------------------------------------
let sensors=[], releasesById={}, requirementsById={}, groupNames=[], filter="all", page=1, perPage=20, profilesData={}, tcpLp=null;
// One 16 px outline icon per link type (paths in a 16x16 box, drawn in the text colour). A profile carries
// the link type (Settings → Transfer profiles); its Hedgehogs show the icon. Same order as LINK_TYPES.
const LINK_ICONS={
  "LAN":["M2 4h12v6H2z","M5 10v2.5M11 10v2.5"],
  "Fibre":["M2 6h8M2 10h8","M12.5 8m-1.5 0a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0 -3 0"],
  "DSL/Cable":["M3 2.5h10v8H3z","M6 10.5v3h4v-3M6 6h4"],
  "4G/5G":["M3 13v-2M6.5 13V8M10 13V5M13.5 13V2"],
  "Satellite":["M3 13a7 7 0 0 1 7-7M3 9a3 3 0 0 1 3-3","M3 13m-1 0a1 1 0 1 0 2 0a1 1 0 1 0 -2 0"],
  "Radio link":["M8 7v7M5.5 14h5","M5 3.5a4 4 0 0 0 0 6M11 3.5a4 4 0 0 1 0 6"],
};
function linkIcon(kind){
  const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
  svg.setAttribute("viewBox","0 0 16 16");svg.setAttribute("width","16");svg.setAttribute("height","16");svg.setAttribute("aria-hidden","true");
  for(const d of LINK_ICONS[kind]||[]){const p=document.createElementNS(ns,"path");p.setAttribute("d",d);svg.append(p);}
  return svg;
}
const LINK_TYPES=Object.keys(LINK_ICONS);
const iconLabel=(link,text)=>el("span",{class:"lk"},...(link?[linkIcon(link)]:[]),text);
const profileLabel=s=>iconLabel(s.link,s.profile==="custom"?"Custom":s.profile);
const selected=new Set();
const DRIFT=60;  // seconds of clock difference before a Hedgehog is flagged
const offline=s=>s.last_seen!=null&&s.last_seen>900;
// The release chosen under "Target release"; a Hedgehog can download it when it runs another version.
const targetVersion=()=>releasesById[id("hh-target").value]||"";
const eligible={
  // Joined, or installed and running another version than the target.
  // A Hedgehog that never reported is still finishing joining on its side (0.7.15).
  download:s=>!s.stack_down&&s.last_seen!=null&&(s.stage===0||(s.stage===4&&s.sub==="installed"&&targetVersion()!==""&&s.version!==targetVersion())),
  // While a Download & install approval runs, the installation follows by itself.
  install:s=>!s.stack_down&&((s.stage===2&&!s.auto)||s.sub==="failed"),
  revoke:s=>s.stage===1||(s.stage===2&&s.auto)||(s.stage===3&&s.sub==="waiting"),
};
// Free space for the next step, measured against the installer's own estimate for the target release.
// Returns {need, has} when the Hedgehog reported too little, else null (enough, or not reported).
function lowDisk(s){
  const need=requirementsById[id("hh-target").value];if(!need)return null;
  if(eligible.download(s)&&s.disk.state_free!=null&&s.disk.state_free<need.download)return {need:need.download,has:s.disk.state_free};
  if(eligible.install(s)&&s.disk.docker_free!=null&&s.disk.docker_free<need.install)return {need:need.install,has:s.disk.docker_free};
  return null;
}
const drift=s=>s.clock_offset!=null&&Math.abs(s.clock_offset)>DRIFT;
const FILTERS=[
  ["all","All","c-blue",()=>true],
  ["disk","Low disk","c-red",s=>!!lowDisk(s)],
  ["clock","Clock drift","c-red",drift],
  // A failed installation counts as failed only, not also as waiting for approval.
  ["approve","Needs approval","c-blue",s=>!offline(s)&&(eligible.download(s)||s.stage===2)],
  ["progress","In progress","c-amber",s=>s.stage===1||s.stage===3],
  ["installed","Installed","c-green",s=>s.sub==="installed"],
  ["attention","Failed or offline","c-red",s=>s.sub==="failed"||s.sub==="error"||offline(s)],
];
async function loadSensors(){
  const [data]=await Promise.all([call(["sensors"]),loadJoining()]);
  sensors=data.sensors;releasesById=data.releases;requirementsById=data.requirements||{};groupNames=data.groups||[];profileOptions();
  const target=id("hh-target"), previous=target.value;
  const options=Object.entries(releasesById).sort((a,b)=>b[1].localeCompare(a[1],undefined,{numeric:true}));
  // Show only the version; the manifest ID only tells apart two preparations of the same version.
  const count=version=>options.filter(([,v])=>v===version).length;
  target.replaceChildren(...options.map(([mid,version])=>Object.assign(new Option(count(version)>1?version+" · "+mid.slice(0,12):version,mid),{title:"Manifest "+mid})));
  if(options.some(([mid])=>mid===previous))target.value=previous;
  for(const name of [...selected])if(!sensors.some(s=>s.name===name))selected.delete(name);
  target.onchange=renderSensors;
  groupOptions();
  renderSensors();
  if(!Object.keys(profilesData).length)profilesData=await call(["profiles"]);
}
function groupOptions(){
  const select=id("hh-group"), keep=select.value;
  select.replaceChildren(new Option("All groups",""),...groupNames.map(g=>new Option(g,"g:"+g)),new Option("No group","-"));
  select.value=[...select.options].some(o=>o.value===keep)?keep:"";
}
function profileOptions(){
  const select=id("hh-profile"), keep=select.value;
  const names=[...new Set(sensors.map(s=>s.profile))].sort((a,b)=>a==="custom"?1:b==="custom"?-1:a.localeCompare(b));
  select.replaceChildren(new Option("All profiles",""),...names.map(n=>new Option(n==="custom"?"Custom":n,n)));
  select.value=[...select.options].some(o=>o.value===keep)?keep:"";
}
function matching(){
  const q=id("hh-search").value.trim().toLowerCase(), test=FILTERS.find(f=>f[0]===filter)[3], group=id("hh-group").value, prof=id("hh-profile").value;
  return sensors.filter(s=>test(s)&&(!group||(group==="-"?!s.groups.length:s.groups.includes(group.slice(2))))
    &&(!prof||s.profile===prof)&&(!q||(s.name+" "+s.address+" "+s.observed).toLowerCase().includes(q)));
}
function caption(s){
  const pct=el("span",{class:"bar"},el("i"));
  pct.firstChild.style.width=s.pct+"%";
  const text={
    "0":s.sub==="expired"?["Approval expired"," · approve again"]:s.last_seen==null?["Joined"," · waiting for the Hedgehog to finish joining"]:s.stack_down?["Joined"," · waiting for the Hedgehog stack"]:["Joined"," · ready for download"],
    "1":s.sub==="paused"?["Paused"," · outside its download window"]:s.sub==="downloading"?["Downloading",""]:[s.auto?"Download & install approved":"Download approved"," · waiting for the Hedgehog"],
    "2":["SHA-256 confirmed"," · ready to install"],
    "3":s.sub==="installing"?["Installing"," · waiting for the result"]:["Installation approved"," · starts in its install window"],
    "4":s.sub==="failed"?["Failed"," · "+(s.reason||"see the Hedgehog journal")]:["Installed",""],
  }[s.stage];
  if(s.stage===4&&s.sub==="installed")text[1]=" "+s.version;
  // Download & install: say that the installation follows, and why it waits when it is held.
  if(s.auto&&s.stage===1&&s.sub!=="waiting")text[1]+=" · install follows";
  if(s.auto&&s.stage===2)text.splice(0,2,"SHA-256 confirmed",s.held?" · install held: "+s.held.reason:" · installs in its install window");
  if(s.stack_down&&(s.stage===2||s.sub==="failed"))text[1]=" · waiting for the Hedgehog stack";  // installing needs a running stack
  return el("div",{class:"cap"},el("b",{textContent:text[0]}),text[1],s.stage===1?pct:null,s.stage===1?s.pct.toFixed(0)+"%":null);
}
function nextButton(s){
  const low=lowDisk(s);
  if(low)return el("span",{class:"tag r",textContent:"Low disk",title:"Needs "+gib(low.need)+", has "+gib(low.has)});
  if(eligible.download(s))return el("span",{class:"row"},el("button",{class:"pri sm",textContent:"Approve download",onclick:()=>decide("download",[s.name])}),
    el("button",{class:"pri sm",textContent:"Download & install",onclick:()=>decide("both",[s.name])}));
  if(eligible.install(s))return el("button",{class:"ok sm",textContent:s.sub==="failed"?"Retry installation":"Approve installation",onclick:()=>decide("install",[s.name])});
  if(eligible.revoke(s))return el("button",{class:"ghost sm",textContent:"Revoke",onclick:()=>decide("revoke",[s.name])});
  return null;
}
const offsetText=s=>(s.clock_offset>0?"+":"")+Math.round(s.clock_offset)+" s";
function renderSensors(){
  id("hh-chips").replaceChildren(...FILTERS.map(([key,label,colour,test])=>el("button",{class:"chip "+colour,ariaPressed:String(key===filter),onclick:()=>{filter=key;page=1;renderSensors();}},el("i"),label+" ",el("b",{textContent:String(sensors.filter(test).length)}))));
  const list=matching(), pages=Math.max(1,Math.ceil(list.length/perPage));
  page=Math.min(page,pages);
  const slice=list.slice((page-1)*perPage,page*perPage);
  id("hh-rows").replaceChildren(...slice.map(s=>{
    const colour=s.sub==="failed"||s.sub==="error"||offline(s)?"c-red":["c-blue","c-blue","c-amber","c-amber","c-green"][s.stage];
    const box=el("input",{type:"checkbox",checked:selected.has(s.name),ariaLabel:"Select "+s.name,onchange:e=>{e.target.checked?selected.add(s.name):selected.delete(s.name);renderSensors();}});
    const low=lowDisk(s), free=eligible.download(s)&&!eligible.install(s)?s.disk.state_free:s.disk.docker_free;
    return el("tr",{class:selected.has(s.name)?"sel":""},
      el("td",{},box),
      el("td",{},el("div",{class:"nm"},el("button",{textContent:s.name,onclick:()=>openDrawer(s.name)})),
        el("div",{class:"meta",textContent:(s.address||"no address")+(s.last_seen!=null?" · seen "+ago(s.last_seen):" · not reported yet")+(s.stack_down?" · stack not running":"")}),
        drift(s)?el("div",{class:"drift",textContent:"Clock "+offsetText(s)+" off"}):null,
        s.groups.length?el("div",{},...s.groups.map(g=>el("span",{class:"tag grp",textContent:g}))):null),
      el("td",{},profileLabel(s)),
      el("td",{class:"vv",textContent:s.sub==="installed"?s.version:s.version+(s.target!=="—"?" → "+s.target:"")}),
      el("td",{class:"vv"},low?el("span",{class:"low",textContent:gib(low.has)}):(free!=null?gib(free):"—"),low?el("div",{class:"meta",textContent:"needs "+gib(low.need)}):null),
      el("td",{},metro(s.stage,colour,s.sub==="downloading"||s.sub==="installing"),caption(s)),
      el("td",{},nextButton(s)));
  }));
  if(!slice.length)id("hh-rows").append(el("tr",{},el("td",{colSpan:7,class:"meta",textContent:sensors.length?"No Hedgehogs match.":"No Hedgehogs have joined yet. Use + Add Hedgehog."})));
  const pageNames=slice.map(s=>s.name), all=pageNames.length>0&&pageNames.every(n=>selected.has(n));
  id("hh-check-page").checked=all;id("hh-check-page").indeterminate=!all&&pageNames.some(n=>selected.has(n));
  const everything=list.length>0&&list.every(s=>selected.has(s.name));
  id("hh-all").hidden=!(all&&list.length>slice.length);
  id("hh-all").replaceChildren(everything?"All "+list.length+" matching Hedgehogs are selected. ":"All "+slice.length+" on this page are selected. ",
    el("button",{textContent:everything?"Clear selection":"Select all "+list.length+" matching",onclick:()=>{everything?selected.clear():list.forEach(s=>selected.add(s.name));renderSensors();}}));
  id("hh-range").textContent=list.length?((page-1)*perPage+1)+"–"+Math.min(page*perPage,list.length)+" of "+list.length:"0 of 0";
  const numbers=[];for(let p=1;p<=pages;p++){if(p===1||p===pages||Math.abs(p-page)<=1)numbers.push(p);else if(numbers.at(-1)!=="…")numbers.push("…");}
  id("hh-pages").replaceChildren(el("button",{class:"sm",textContent:"‹",ariaLabel:"Previous page",disabled:page===1,onclick:()=>{page--;renderSensors();}}),
    ...numbers.map(p=>p==="…"?el("span",{class:"meta",textContent:"…"}):el("button",{class:"sm",textContent:String(p),ariaCurrent:p===page?"page":null,onclick:()=>{page=p;renderSensors();}})),
    el("button",{class:"sm",textContent:"›",ariaLabel:"Next page",disabled:page===pages,onclick:()=>{page++;renderSensors();}}));
  setBulk();
}
const ago=seconds=>seconds<90?seconds+" s ago":seconds<5400?Math.round(seconds/60)+" min ago":Math.round(seconds/3600)+" h ago";
id("hh-check-page").onchange=e=>{const list=matching().slice((page-1)*perPage,page*perPage);list.forEach(s=>e.target.checked?selected.add(s.name):selected.delete(s.name));renderSensors();};
id("hh-per").onchange=e=>{perPage=Number(e.target.value);page=1;renderSensors();};
id("hh-search").oninput=()=>{page=1;renderSensors();};
id("hh-group").onchange=()=>{page=1;renderSensors();};
id("hh-profile").onchange=()=>{page=1;renderSensors();};
function setBulk(){
  const chosen=sensors.filter(s=>selected.has(s.name)), on=chosen.length>0&&view()==="hedgehogs"&&releaseAdmin;
  id("bulk").classList.toggle("on",on);
  id("bulk-count").textContent=chosen.length+" selected";
  const ready=kind=>chosen.filter(s=>eligible[kind==="both"?"download":kind](s)&&(kind==="revoke"||!lowDisk(s)));
  const button=(kind,label,cls)=>{const n=ready(kind).length;return el("button",{class:n?cls:"",disabled:!n,onclick:()=>decide(kind,ready(kind).map(s=>s.name))},label+" ",el("small",{textContent:n+(n<chosen.length?" of "+chosen.length:"")}));};
  const low=chosen.filter(lowDisk).length;
  id("bulk-buttons").replaceChildren(button("download","Approve download","pri"),button("both","Download & install","pri"),button("install","Approve installation","pri"),button("revoke","Revoke",""),
    el("button",{onclick:()=>openAssign(chosen.map(s=>s.name))},"Groups ",el("small",{textContent:String(chosen.length)})),
    el("button",{onclick:()=>chooseProfile(chosen.map(s=>s.name))},"Profile ",el("small",{textContent:String(chosen.length)})),
    el("button",{onclick:()=>openEditor({kind:"sensors",names:chosen.map(s=>s.name)},chosen[0].policy)},"Windows and limits ",el("small",{textContent:String(chosen.length)})),
    ...(low?[el("small",{textContent:low+" skipped: low disk"})]:[]));
}
id("bulk-clear").onclick=()=>{selected.clear();renderSensors();};

// Decisions on one or more Hedgehogs. The backend checks each one (disk space, state) and reports skips.
async function decide(kind,names){
  const mid=id("hh-target").value, version=releasesById[mid];
  if(!names.length)return;
  if(kind!=="revoke"&&!mid){message("hh-msg","No Hedgehog release has been prepared yet (Malcolm → Prepare Hedgehog Release).",true);return;}
  const who=names.length===1?names[0]:names.length+" Hedgehogs";
  let hours=null;
  if(kind==="download"||kind==="both")hours=el("input",{type:"number",min:"1",max:"8760",value:"168"});
  if(kind==="download"){
    if(!await confirmAction("Each Hedgehog downloads within its own windows and limits.","Approve download of "+version+" for "+who,"Approve download",[el("label",{class:"f"},"Approval valid for (hours)",hours)]))return;
  }else if(kind==="both"){
    // One confirmation for both steps: the installation follows after SHA-256 confirmation.
    if(!await confirmAction("Each Hedgehog downloads within its own windows and limits and, once SHA-256 is confirmed, stops and restarts in its install window. You approve the download and the installation.","Approve download and installation of "+version+" for "+who,"Approve download & install",[el("label",{class:"f"},"Approval valid for both steps (hours)",hours),checkbox("A verified VM backup or snapshot exists for "+(names.length>1?"these Hedgehogs.":"this Hedgehog."),true)]))return;
  }else if(kind==="install"){
    if(!await confirmAction("Each Hedgehog stops and restarts in its install window.","Approve installation of "+version+" for "+who,"Approve installation",[checkbox("A verified VM backup or snapshot exists for "+(names.length>1?"these Hedgehogs.":"this Hedgehog."),true)]))return;
  }else if(!await confirmAction("Downloaded data stays verified; a pending installation will not start.","Revoke approval for "+who,"Revoke"))return;
  const command={download:"release-grant",both:"release-grant-install",install:"release-install",revoke:"sensor-revoke"}[kind];
  try{
    const result=await call([command],{sensors:names,manifest:mid,hours:hours?Number(hours.value):undefined});
    const skipped=result.skipped||[];
    message("hh-msg",(result.done||[]).length+" done"+(skipped.length?" · skipped: "+skipped.map(x=>x.sensor+" ("+x.reason+")").join("; "):""),skipped.length>0);
    selected.clear();
  }catch(e){message("hh-msg",e,true);}
  await loadSensors();
}

// ---- Hedgehog details drawer --------------------------------------------------------------------------
function closeDrawer(){id("drawer").classList.remove("on");id("shade").hidden=true;}
id("shade").onclick=closeDrawer;
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeDrawer();});
function summary(policy){
  const rows=policy.windows.map(w=>el("tr",{},el("td",{},el("span",{class:"tag "+(w.type==="download"?"b":"g"),textContent:w.type==="download"?"Download":"Install"})),
    el("td",{textContent:daysLabel(w.days)}),el("td",{class:"n",textContent:w.start+"–"+w.end}),
    el("td",{class:"meta",textContent:w.type==="download"?rate(w.rate,w.unit)+(w.mb?" · max "+w.mb+" MB":""):""})));
  return [el("table",{class:"list"},...rows),el("p",{class:"meta",textContent:"Caps: "+(policy.mb_day?policy.mb_day+" MB/day":"no daily cap")+" · "+(policy.mb_month?policy.mb_month+" MB/month from day "+policy.billing_day:"no monthly cap")+" · capacity "+(policy.capacity_kbit?rate(policy.capacity_kbit,"kbit"):"measured")})];
}
function daysLabel(days){const k=[...days].sort().join("");return k==="0123456"?"Daily":k==="01234"?"Mon–Fri":k==="56"?"Sat–Sun":[...days].sort().map(d=>DAYS[d]).join(", ");}
function openDrawer(name){
  const s=sensors.find(x=>x.name===name);if(!s)return;
  const address=el("input",{value:s.address||s.observed||""});
  const used=(unit,cap)=>{const u=s.usage[unit];if(!cap)return null;const pct=Math.min(100,100*(u?.bytes||0)/(cap*1e6));const bar=el("div",{class:"meter"},el("i"));bar.firstChild.style.width=pct+"%";return el("div",{},el("div",{class:"row spread meta"},unit==="day"?"Today":"This month",((u?.bytes||0)/1e6).toFixed(0)+" of "+cap+" MB"),bar);};
  const low=lowDisk(s);
  id("drawer").replaceChildren(
    el("div",{class:"row spread"},el("h2",{textContent:s.name}),el("button",{class:"ghost",textContent:"Close",onclick:closeDrawer})),
    el("p",{class:"meta"},"Allowed from "+(s.address||"— (no rule yet)")+(s.observed&&s.observed!==s.address?" · last seen from "+s.observed:"")+" · clock ",
      s.clock_offset==null?"not reported yet":drift(s)?el("b",{class:"drift",textContent:offsetText(s)+" off"}):"in sync"),
    metro(s.stage,s.sub==="failed"?"c-red":"c-blue",false,true),caption(s),
    // Spread, not a null child: replaceChildren would print a null as the text "null".
    ...(s.stack_down?[el("p",{class:"meta",textContent:"Hedgehog stack not running · download and installation wait until it reports its version"})]:[]),
    el("div",{class:"row spread gap"},el("h2",{textContent:"Windows and limits"}),el("div",{class:"row"},el("button",{class:"sm",textContent:"Profile",onclick:()=>chooseProfile([s.name])}),el("button",{class:"sm",textContent:"Edit",onclick:()=>openEditor({kind:"sensors",names:[s.name]},s.policy)}))),
    el("p",{class:"meta"},s.profile==="custom"?"Custom for this Hedgehog":iconLabel(s.link,"Follows profile "+s.profile)),
    // used() is null without a cap; replaceChildren would print a null as the text "null".
    ...summary(s.policy),...[used("day",s.policy.mb_day),used("month",s.policy.mb_month)].filter(Boolean),
    el("p",{class:"meta",textContent:"Measured link capacity: "+(s.capacity?rate(s.capacity,"kbit"):"not measured yet")}),
    el("div",{class:"row spread gap"},el("h2",{textContent:"Groups"}),el("button",{class:"sm",textContent:"Edit",onclick:()=>openAssign([s.name])})),
    el("p",{class:"meta",textContent:s.groups.join(", ")||"Not in a group"}),
    el("h2",{class:"gap",textContent:"Storage"}),
    el("dl",{class:"kv"},el("dt",{textContent:"Docker images"}),el("dd",{textContent:gib(s.disk.docker_free)+" free"}),el("dt",{textContent:"Downloads"}),el("dd",{textContent:gib(s.disk.state_free)+" free"})),
    ...(low?[el("p",{class:"low",textContent:"The next step needs "+gib(low.need)+" free, the Hedgehog has "+gib(low.has)+"."})]:[]),
    el("details",{class:"gap"},el("summary",{textContent:"Network and removal"}),
      el("label",{class:"f"},"Allowed source address",address),
      el("div",{class:"row"},
        el("button",{class:"sm",textContent:"Update address",onclick:async()=>{try{await call(["sensor-address"],{sensor:s.name,address:address.value.trim()});closeDrawer();await loadSensors();}catch(e){message("hh-msg",e,true);}}}),
        el("button",{class:"sm danger",textContent:"Remove Hedgehog",onclick:async()=>{if(!await confirmAction("Its certificate is revoked and its firewall rule removed.","Remove "+s.name,"Remove"))return;try{await call(["sensor-remove"],{sensor:s.name});closeDrawer();await loadSensors();}catch(e){message("hh-msg",e,true);}}}))));
  id("drawer").classList.add("on");id("shade").hidden=false;
}
async function chooseProfile(names){
  profilesData=await call(["profiles"]);
  const select=el("select",{},...Object.keys(profilesData).map(n=>new Option(n,n)));
  if(!await confirmAction("The Hedgehogs follow this profile until you customise them.","Profile for "+(names.length===1?names[0]:names.length+" Hedgehogs"),"Apply",[el("label",{class:"f"},"Profile",select)]))return;
  try{await call(["policy-assign"],{sensors:names,policy:{profile:select.value}});closeDrawer();}catch(e){message("hh-msg",e,true);}
  await loadSensors();
}

// ---- Groups -------------------------------------------------------------------------------------------
async function groupCall(command,item){
  groupNames=(await call([command],item)).groups;
  groupOptions();
}
function renderGroups(){
  id("groups-list").replaceChildren(...groupNames.map(name=>{
    const input=el("input",{value:name,maxLength:40,ariaLabel:"Group name",onchange:async()=>{
      const value=input.value.trim();if(value===name)return;
      try{await groupCall("group-rename",{old:name,new:value});id("groups-error").textContent="";}catch(e){input.value=name;id("groups-error").textContent=String(e);}
      await loadSensors();renderGroups();}});
    const count=sensors.filter(s=>s.groups.includes(name)).length;
    return el("div",{class:"row"},input,el("span",{class:"meta",textContent:count+" Hedgehog"+(count===1?"":"s")}),
      el("button",{type:"button",class:"ghost sm danger",textContent:"Delete",onclick:async()=>{
        id("groups-dialog").close();
        const ok=await confirmAction((count?"Removes the group from "+count+" Hedgehog"+(count===1?"":"s")+". ":"")+"The Hedgehogs themselves, their approvals and their windows and limits stay as they are.","Delete group "+name,"Delete group");
        if(ok){try{await groupCall("group-delete",{name});}catch(e){message("hh-msg",e,true);}await loadSensors();}
        openGroups();}}));
  }));
  if(!groupNames.length)id("groups-list").append(el("p",{class:"meta",textContent:"No groups yet."}));
}
function openGroups(){id("groups-error").textContent="";renderGroups();id("groups-dialog").showModal();}
id("groups-manage").onclick=openGroups;
id("groups-close").onclick=()=>id("groups-dialog").close();
id("group-create").onclick=async()=>{
  const name=id("group-new").value.trim();
  if(!name){id("groups-error").textContent="Enter a name first";return;}
  try{await groupCall("group-create",{name});id("group-new").value="";id("groups-error").textContent="";renderGroups();}catch(e){id("groups-error").textContent=String(e);}
};
id("group-new").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();id("group-create").click();}};
// Assign groups to one or more Hedgehogs. A partly set group shows a dash and is left alone unless changed.
let assigning=null;
function openAssign(names){
  const chosen=sensors.filter(s=>names.includes(s.name));if(!chosen.length)return;
  assigning={names,boxes:[]};
  id("assign-title").textContent="Groups for "+(chosen.length===1?chosen[0].name:chosen.length+" Hedgehogs");
  id("assign-error").textContent="";
  id("assign-list").replaceChildren(...groupNames.map(name=>{
    const n=chosen.filter(s=>s.groups.includes(name)).length;
    const box=el("input",{type:"checkbox",checked:n===chosen.length});
    box.indeterminate=n>0&&n<chosen.length;
    assigning.boxes.push([name,box]);
    return el("label",{class:"ck"},box,name+(box.indeterminate?" ("+n+" of "+chosen.length+" now)":""));
  }));
  if(!groupNames.length)id("assign-list").append(el("p",{class:"meta",textContent:"No groups yet. Create one with the Groups button above the list."}));
  id("assign-dialog").showModal();
}
id("assign-cancel").onclick=()=>id("assign-dialog").close();
id("assign-form").onsubmit=async e=>{
  e.preventDefault();
  const add=assigning.boxes.filter(([,b])=>!b.indeterminate&&b.checked).map(([n])=>n);
  const remove=assigning.boxes.filter(([,b])=>!b.indeterminate&&!b.checked).map(([n])=>n);
  try{await groupCall("group-assign",{sensors:assigning.names,add,remove});id("assign-dialog").close();closeDrawer();await loadSensors();}
  catch(err){id("assign-error").textContent=String(err);}
};

// ---- Windows and limits editor (sensors or a profile) --------------------------------------------------
let editing=null;
const BUILTIN=["Always","4G/5G","Satellite"];  // reset instead of delete; the backend restores the default
const minutes=(t,end)=>end&&t==="24:00"?1440:/^([01]\d|2[0-3]):[0-5]\d$/.test(t)?Number(t.slice(0,2))*60+Number(t.slice(3)):null;
function cover(w){
  const out=[],a=minutes(w.start),b=minutes(w.end,true);if(a===null||b===null||a===b)return out;
  const add=(d,f,t)=>{for(let h=0;h<24;h++)if(h*60<t&&(h+1)*60>f)out.push(d*24+h);};
  w.days.forEach(d=>{if(a<b)add(d,a,b);else{add(d,a,1440);add((d+1)%7,0,b);}});return out;
}
function openEditor(target,policy){
  editing={target,policy:JSON.parse(JSON.stringify(policy))};
  id("ed-title").textContent="Windows and limits · "+(target.kind==="profile"?target.name+" profile":target.names.length===1?target.names[0]:target.names.length+" Hedgehogs");
  id("ed-zone").textContent="Times in "+(settingsData?.settings?.timezone||"Malcolm's time zone")+". Outside every download window nothing is transferred.";
  id("ed-from-row").hidden=target.kind==="profile";
  // The link type (icon) belongs to a profile; a Hedgehog with its own windows and limits has none.
  id("ed-link-label").hidden=target.kind!=="profile";
  id("ed-link").replaceChildren(new Option("None",""),...LINK_TYPES.map(t=>new Option(t,t)));
  id("ed-from").replaceChildren(new Option("Keep current",""),...Object.keys(profilesData).map(n=>new Option(n,n)));
  id("ed-billing").replaceChildren(...Array.from({length:28},(_,i)=>new Option(String(i+1),String(i+1))));
  id("ed-scope").textContent=target.kind==="profile"?"Applies to every Hedgehog following this profile":target.names.length>1?"Replaces the windows and limits of "+target.names.length+" Hedgehogs":"Customises this Hedgehog; it stops following its profile";
  id("ed-error").textContent="";renderEditor();id("editor").showModal();
}
function renderEditor(){
  const p=editing.policy, cells=new Array(168).fill(0);
  p.windows.forEach(w=>cover(w).forEach(i=>cells[i]|=w.type==="download"?1:2));
  const week=[el("span")];for(let h=0;h<24;h++)week.push(el("span",{class:"h",textContent:h%3?"":String(h).padStart(2,"0")}));
  for(let d=0;d<7;d++){week.push(el("span",{class:"d",textContent:DAYS[d]}));for(let h=0;h<24;h++){const v=cells[d*24+h];week.push(el("span",{class:"c"+(v===1?" dl":v===2?" in":v===3?" both":""),title:DAYS[d]+" "+String(h).padStart(2,"0")+":00"}));}}
  id("ed-week").replaceChildren(...week);
  id("ed-total").textContent=cells.filter(v=>v&1).length+" of 168 hours open for download · blue download, green install";
  id("ed-windows").replaceChildren(...p.windows.map((w,i)=>{
    const input=(key,props)=>el("input",{value:String(w[key]),ariaLabel:key,onchange:e=>{w[key]=props.number?Number(e.target.value||0):e.target.value.trim();renderEditor();},...props});
    const type=el("select",{ariaLabel:"Type",onchange:e=>{w.type=e.target.value;renderEditor();}},new Option("Download","download"),new Option("Install","install"));type.value=w.type;
    const unit=el("select",{ariaLabel:"Rate unit",disabled:w.type==="install",onchange:e=>{w.unit=e.target.value;renderEditor();}},new Option("kbit/s","kbit"),new Option("%","%"));unit.value=w.unit;
    return el("div",{class:"wrow"},type,
      el("div",{class:"days"},...DAYS.map((n,d)=>el("button",{type:"button",textContent:n.slice(0,2),ariaPressed:String(w.days.includes(d)),onclick:()=>{w.days=w.days.includes(d)?w.days.filter(x=>x!==d):[...w.days,d].sort();renderEditor();}}))),
      el("div",{class:"tm"},input("start",{}),"–",input("end",{})),
      el("div",{class:"tm"},input("rate",{type:"number",min:"0",number:true,disabled:w.type==="install"}),unit),
      input("mb",{type:"number",min:"0",number:true,disabled:w.type==="install"}),
      el("div",{class:"row"},el("button",{type:"button",class:"ghost sm",textContent:"Copy",onclick:()=>{p.windows.splice(i+1,0,JSON.parse(JSON.stringify(w)));renderEditor();}}),el("button",{type:"button",class:"ghost sm danger",textContent:"Delete",onclick:()=>{p.windows.splice(i,1);renderEditor();}})));
  }));
  const warn=[];const seen={},overlap={};
  p.windows.forEach((w,i)=>{
    if(minutes(w.start)===null||minutes(w.end,true)===null)warn.push("Window "+(i+1)+": use HH:MM between 00:00 and 24:00.");
    else if(w.start===w.end)warn.push("Window "+(i+1)+": start and end are equal.");
    if(!w.days.length)warn.push("Window "+(i+1)+": choose at least one day.");
    cover(w).forEach(c=>{const k=w.type+c;if(seen[k]!==undefined&&seen[k]!==i){const name=w.type+" windows "+(seen[k]+1)+" and "+(i+1);(overlap[name]=overlap[name]||new Set()).add(DAYS[Math.floor(c/24)]);}seen[k]=i;});
  });
  Object.entries(overlap).forEach(([k,v])=>warn.push(k[0].toUpperCase()+k.slice(1)+" overlap on "+[...v].join(", ")+"; the lower limit applies."));
  if(!p.windows.some(w=>w.type==="install"))warn.push("No install window: approved installations will wait.");
  if(!p.windows.some(w=>w.type==="download"))warn.push("No download window: nothing will be downloaded.");
  id("ed-warn").replaceChildren(...warn.map(t=>el("p",{class:"warn",textContent:t})));
  id("ed-link").value=p.link||"";id("ed-capacity").value=p.capacity_kbit;id("ed-day").value=p.mb_day;id("ed-month").value=p.mb_month;id("ed-billing").value=String(p.billing_day);
  id("ed-yield").checked=p.yield_traffic;id("ed-dscp").checked=p.dscp;id("ed-keep").checked=p.keep_previous;id("ed-drop").checked=p.drop_archive;
}
document.querySelectorAll("[data-add]").forEach(b=>b.onclick=()=>{editing.policy.windows.push(b.dataset.add==="download"?{type:"download",days:[0,1,2,3,4],start:"20:00",end:"06:00",rate:30,unit:"%",mb:0}:{type:"install",days:[6],start:"02:00",end:"04:00",rate:0,unit:"kbit",mb:0});renderEditor();});
id("ed-from").onchange=e=>{if(e.target.value){editing.policy=JSON.parse(JSON.stringify(profilesData[e.target.value]));renderEditor();}};
for(const [field,key,kind] of [["ed-capacity","capacity_kbit","n"],["ed-day","mb_day","n"],["ed-month","mb_month","n"],["ed-billing","billing_day","n"],["ed-yield","yield_traffic","b"],["ed-dscp","dscp","b"],["ed-keep","keep_previous","b"],["ed-drop","drop_archive","b"]])
  id(field).onchange=e=>{editing.policy[key]=kind==="b"?e.target.checked:Number(e.target.value||0);};
id("ed-link").onchange=e=>{editing.policy.link=e.target.value;};
id("ed-cancel").onclick=()=>id("editor").close();
id("editor-form").onsubmit=async e=>{
  e.preventDefault();
  const {target,policy}=editing;
  try{
    if(target.kind==="profile")profilesData=await call(["profile-save"],{name:target.name,policy});
    else{const own={...policy};delete own.link;await call(["policy-assign"],{sensors:target.names,policy:own});}
    id("editor").close();closeDrawer();
    if(target.kind==="profile")renderProfiles();else await loadSensors();
  }catch(err){id("ed-error").textContent=String(err);}
};
// TCP-LP warning (0.7.16), from the status: Malcolm's checks and the cards of the profiles concerned. Informational.
function showTcpLp(warning){
  const changed=JSON.stringify(warning)!==JSON.stringify(tcpLp);
  tcpLp=warning;
  id("m-tcp-lp").hidden=!warning;id("m-tcp-lp").textContent=warning?.text||"";
  if(changed&&Object.keys(profilesData).length)renderProfiles();
}
function renderProfiles(){
  id("profile-cards").replaceChildren(...Object.entries(profilesData).map(([name,policy])=>el("div",{class:"panel"},
    el("div",{class:"row spread"},el("h2",{},iconLabel(policy.link,name)),el("div",{class:"row"},
      el("button",{class:"sm",textContent:"Edit",onclick:()=>openEditor({kind:"profile",name},policy)}),
      el("button",{class:"sm ghost danger",textContent:BUILTIN.includes(name)?"Reset":"Delete",onclick:async()=>{try{profilesData=await call(["profile-delete"],{name});renderProfiles();}catch(e){message("settings-msg",e,true);}}}))),
    el("p",{class:"meta",textContent:(name==="Always"?"Default for new Hedgehogs · ":BUILTIN.includes(name)?"Built-in · ":"")+sensors.filter(s=>s.profile===name).length+" Hedgehogs follow this profile"}),
    ...(tcpLp?.profiles.includes(name)?[el("p",{class:"warn",textContent:tcpLp.text})]:[]),...summary(policy))));
}
async function loadProfiles(){
  if(!sensors.length)sensors=(await call(["sensors"])).sensors;  // only for the "follow this profile" counts
  profilesData=await call(["profiles"]);renderProfiles();
}
id("profile-new").onclick=async()=>{
  const name=el("input",{placeholder:"e.g. Remote site"});
  if(!await confirmAction("Start from the Always profile and adjust its windows and limits.","New profile","Create",[el("label",{class:"f"},"Name",name)]))return;
  openEditor({kind:"profile",name:name.value.trim()},profilesData.Always);
};

// ---- Joining: requests above the list, join window, Add Hedgehog dialog -------------------------------
let previewed=null, trustText="", joinWindow={open:false,seconds:0,networks:[]}, windowLoaded=0;
async function loadTrustProfile(){
  const profile=await call(["trust-profile"]);
  trustText=JSON.stringify(profile,null,2)+"\n";
  id("trust-profile").textContent=trustText;
}
id("trust-copy").onclick=async()=>{try{await navigator.clipboard.writeText(trustText);id("trust-msg").textContent="Copied";}catch(e){id("trust-msg").textContent="Copy blocked by the browser; use Download.";}};
id("trust-download").onclick=()=>{
  const url=URL.createObjectURL(new Blob([trustText],{type:"application/json"})),link=el("a",{href:url,download:"malcolm-profile.json"});
  document.body.append(link);link.click();link.remove();window.setTimeout(()=>URL.revokeObjectURL(url),1000);
};
// Minutes left, counted down locally between reloads so every place shows the same live value.
const windowLeft=()=>Math.max(0,joinWindow.seconds-Math.floor((Date.now()-windowLoaded)/1000));
function renderWindow(){
  const left=windowLeft(), open=joinWindow.open&&left>0, minutesLeft=Math.ceil(left/60);
  const pending=id("pending-rows").dataset.count|0;
  id("pending-badge").hidden=!pending;id("pending-badge").textContent=String(pending);
  id("join-box").hidden=!pending&&!open;
  id("join-summary").replaceChildren(pending?el("b",{textContent:pending+" new Hedgehog"+(pending>1?"s want":" wants")+" to join"}):"No new Hedgehogs waiting to join",
    open?" · join window open, "+minutesLeft+" min left":"");
  id("window-tag").textContent=open?"Join window open · "+minutesLeft+" min left":"Join window closed";
  id("window-tag").className="tag "+(open?"a":"");
  id("window-toggle").textContent=open?"Close window":"Open join window";
  id("add-window").textContent=open?"Close join window":"Open join window for "+(settingsData?.settings?.window_minutes||30)+" min";
  const row=(k,v)=>[el("dt",{textContent:k}),el("dd",{textContent:v})];
  id("add-window-kv").replaceChildren(...row("Allowed networks",joinWindow.networks.join(", ")||"none set"),...row("Window",open?"open · "+minutesLeft+" min left":"closed · "+(settingsData?.settings?.window_minutes||30)+" min when opened"));
  id("fw-window")?.replaceChildren(open?joinWindow.networks.join(", ")+" · "+minutesLeft+" min":"closed");
  if(joinWindow.open&&!left)loadJoining().catch(()=>{});  // closed by itself: show the server's view
}
async function loadJoining(){
  const data=await call(["enrollment"]);
  joinWindow=data.window;windowLoaded=Date.now();
  id("pending-rows").dataset.count=String(data.pending.length);
  id("pending-rows").replaceChildren(...data.pending.map(p=>{
    const allow=el("input",{value:p.observed,ariaLabel:"Allow from"});
    return el("tr",{},el("td",{},el("b",{textContent:p.sensor}),el("div",{class:"meta",textContent:ago(Math.round(Date.now()/1000-p.at))})),
      el("td",{},allow,p.claimed&&p.claimed!==p.observed?el("div",{class:"meta",textContent:"Hedgehog says "+p.claimed+" (NAT?)"}):null),
      el("td",{},el("b",{class:"vv",textContent:p.verification})),
      el("td",{class:"n"},el("button",{class:"ok sm",textContent:"Approve",onclick:async()=>{
        if(!await confirmAction("Approve only if malcolm-updater-sensor code on the Hedgehog shows "+p.verification+".","Approve "+p.sensor,"Approve and allow address",[checkbox("The code on the Hedgehog matches "+p.verification+".",true)]))return;
        try{await call(["pending-approve"],{id:p.id,allow_from:allow.value.trim()});message("hh-msg",p.sensor+" joined");}catch(e){message("hh-msg",e,true);}await loadSensors();}}),
        " ",el("button",{class:"ghost sm",textContent:"Reject",onclick:async()=>{await call(["pending-reject"],{id:p.id});await loadSensors();}})));
  }));
  if(!data.pending.length)id("pending-rows").append(el("tr",{},el("td",{colSpan:4,class:"meta",textContent:"No new Hedgehogs waiting to join. Requests appear here while the join window is open."})));
  renderWindow();
}
async function toggleWindow(){
  try{await call([joinWindow.open&&windowLeft()>0?"window-close":"window-open"],{});message("hh-msg","");}catch(e){message("hh-msg",e,true);}  // a success clears an earlier error
  await loadJoining();
}
id("window-toggle").onclick=toggleWindow;
id("add-window").onclick=async()=>{await toggleWindow();if(joinWindow.open)id("add-dialog").close();};
window.setInterval(()=>{if(releaseAdmin)renderWindow();},15000);
id("hh-add").onclick=async()=>{
  id("add-command").textContent="su -\nbash malcolm-updater-"+UPDATER_VERSION+"-install.run --join /tmp/malcolm-profile.json";
  message("enroll-msg","");id("add-dialog").showModal();
  try{if(!settingsData)await loadSettings(true);renderWindow();await loadTrustProfile();}catch(e){id("trust-msg").textContent=String(e);}
};
id("add-close").onclick=()=>id("add-dialog").close();
id("enroll-preview").onclick=async()=>{
  try{
    previewed=await call(["sensor-preview"],{code:id("enroll-code").value.trim()});
    const row=(k,v)=>[el("dt",{textContent:k}),el("dd",{textContent:v})];
    id("enroll-kv").replaceChildren(...row("Hedgehog",previewed.sensor),...row("Address in code",previewed.sensor_address||"— (0.6 Hedgehog)"),...row("Verification",previewed.verification),...row("Expires",new Date(previewed.expires*1000).toLocaleString()));
    id("enroll-allow").value=previewed.sensor_address;id("enroll-details").hidden=false;noteAllow();message("enroll-msg","");
  }catch(e){id("enroll-details").hidden=true;message("enroll-msg",e,true);}
};
function noteAllow(){const v=id("enroll-allow").value.trim();id("enroll-note").textContent=!previewed?"":v===previewed.sensor_address?"Same as in the code. Change it when the Hedgehog reaches Malcolm through NAT.":"Differs from the code: the firewall opens for "+(v||"…")+" instead.";}
id("enroll-allow").oninput=noteAllow;
id("enroll-submit").onclick=async()=>{
  try{const r=await call(["sensor-enroll"],{code:id("enroll-code").value.trim(),allow_from:id("enroll-allow").value.trim()});
    message("enroll-msg",r.sensor+" joined; allowed from "+r.address+". The Hedgehog picks up its certificate at its next check-in.");
    id("enroll-code").value="";id("enroll-details").hidden=true;previewed=null;await loadSensors();}catch(e){message("enroll-msg",e,true);}
};

// ---- Settings -------------------------------------------------------------------------------------------
async function loadSettings(firewallOnly){
  settingsData=await call(["settings"]);
  const {settings:s,time:t,firewall:f,errors=[]}=settingsData;
  id("settings-errors").hidden=!errors.length;id("settings-errors").replaceChildren(...errors.map(e=>el("div",{textContent:e})));
  const kv=(target,pairs)=>id(target).replaceChildren(...pairs.flatMap(([k,v])=>[el("dt",{textContent:k}),typeof v==="string"?el("dd",{textContent:v}):el("dd",{},v)]));
  const blocked=Object.entries(f.blocked||{}), tagged=f.rules.filter(r=>r.comment.startsWith("malcolm-updater:"));
  id("fw-tag").textContent=f.active?"UFW · managed":"UFW inactive";id("fw-tag").className="tag "+(f.active?"g":"r");
  kv("fw-kv",[["UFW",f.active?"active":"INACTIVE: nothing is filtered"],["Listening on",f.iface+" · "+f.address+":8448"],
    ["Joined Hedgehogs",(n=>n+(n===1?" address":" addresses"))(tagged.filter(r=>r.comment.includes(":sensor:")).length)],["Join window",el("span",{id:"fw-window",textContent:"…"})],
    ["Blocked, 24 h",blocked.length?blocked.reduce((n,[,b])=>n+b.count,0)+" from "+blocked.length+" addresses":"none"]]);
  renderWindow();
  id("fw-rules").replaceChildren(el("tr",{},el("th",{textContent:"Source"}),el("th",{textContent:"Port"}),el("th",{textContent:"Rule"})),
    ...f.rules.map(r=>el("tr",{},el("td",{textContent:r.src}),el("td",{textContent:r.port+"/"+r.proto}),el("td",{class:"meta",textContent:r.comment||"manual rule"}))),
    ...blocked.map(([src,b])=>el("tr",{},el("td",{class:"low",textContent:src}),el("td",{textContent:"blocked"}),el("td",{class:"meta",textContent:b.count+"× · last "+b.last}))));
  if(firewallOnly)return;
  id("time-tag").textContent=t.synchronized?"Synchronised":"NOT synchronised";id("time-tag").className="tag "+(t.synchronized?"g":"r");
  id("set-tz").value=t.timezone||s.timezone;id("set-ntp").value=s.ntp_servers.join(", ");id("set-ntp-replace").checked=s.ntp_replace;id("set-serve").checked=s.serve_time;
  id("time-peers").hidden=!t.peers.length;id("time-peers").textContent="ntpsec "+t.ntpsec+"\n"+t.peers.join("\n");
  kv("uplink-kv",[["Interface",f.iface+" · "+f.address],["Capacity",s.link_kbit?rate(s.link_kbit,"kbit")+" ("+(s.link_mode==="port"?"port speed":"set manually")+")":"unknown: enter it manually"],["Updates may use",s.link_kbit?rate(Math.floor(s.link_kbit*s.share_pct/100),"kbit"):"—"]]);
  id("set-share").value=s.share_pct;id("set-linkmode").value=s.link_mode;id("set-linkkbit").value=s.link_kbit||"";id("set-linkkbit-label").hidden=s.link_mode!=="manual";
  id("set-slots").value=s.max_transfers;id("set-shaping").checked=s.shaping;
  id("set-networks").value=s.enrollment_networks.join(", ");id("set-window").value=String(s.window_minutes);
  settingsLoaded=true;
}
id("set-linkmode").onchange=()=>{id("set-linkkbit-label").hidden=id("set-linkmode").value!=="manual";};
id("settings-form").onsubmit=async e=>{
  e.preventDefault();
  // An unfilled form would save empty NTP servers and remove them from ntp.conf.
  if(!settingsLoaded){message("settings-msg","Settings are not loaded yet; try again in a moment",true);loadSettings().catch(err=>message("settings-msg",err,true));return;}
  const list=v=>v.split(",").map(x=>x.trim()).filter(Boolean);
  const item={timezone:id("set-tz").value.trim(),ntp_servers:list(id("set-ntp").value),ntp_replace:id("set-ntp-replace").checked,serve_time:id("set-serve").checked,
    share_pct:Number(id("set-share").value),link_mode:id("set-linkmode").value,max_transfers:Number(id("set-slots").value),shaping:id("set-shaping").checked,
    enrollment_networks:list(id("set-networks").value),window_minutes:Number(id("set-window").value)};
  if(item.link_mode==="manual")item.link_kbit=Number(id("set-linkkbit").value);
  message("settings-msg","Saving…",false);
  try{await call(["settings-save"],item);await loadSettings();message("settings-msg","Saved",false);}catch(err){message("settings-msg",err,true);}
};

// ---- Storage --------------------------------------------------------------------------------------------
async function storageRows(){
  const data=JSON.parse(await bridge(["storage"]));
  id("storage-info").textContent=data.locations.map(x=>`${x.label}: ${gib(x.free)} free / ${gib(x.total)} (${x.path})`).join("\n")+"\nRetention target: "+data.retain_updates+" updates (manual)"+(data.warning?"\n"+data.warning:"");
  const table=id("storage-rows");table.replaceChildren();
  for(const r of data.releases){
    const row=table.insertRow();row.insertCell().textContent=r.version+" · "+r.profile+(r.source?" · "+r.source:"");
    row.insertCell().textContent=r.bytes==null ? "—" : gib(r.bytes);row.insertCell().textContent=r.protected||"Not protected";
    const b=document.createElement("button");b.className="sm";b.textContent=r.kind==="images"?"Remove Images":r.kind==="catalog"?"Remove Catalogue Release":"Remove Archive";b.disabled=!!r.protected || !session;
    row.insertCell().append(b);b.onclick=async()=>{
      if(!await confirmAction(b.textContent+" for "+r.version+"? Backups and reports will be retained."))return;
      try{const result=JSON.parse(await bridge(["release-delete"],JSON.stringify({version:r.version,profile:r.profile,kind:r.kind,manifest:r.manifest})));id("storage-msg").textContent="Freed: "+gib(result.freed_bytes);await storageRows();}catch(e){id("storage-msg").textContent=String(e);}
    };
  }
}
id("storage-refresh").onclick=()=>storageRows().catch(e=>id("storage-msg").textContent=String(e));

// ---- Compression ----------------------------------------------------------------------------------------
let compressionLoaded=false, compressionSaving=false, compressionLoading=false;
function compressionMetrics(r){
  if(r.rate==null)return "—";
  const m=r.compression||{}, c=m.compression||{};
  const speed=n=>Number.isFinite(n)?(n/1048576).toFixed(1)+" MiB/s":"—";
  const ratio=Number.isFinite(m.compression_ratio)?(100*m.compression_ratio).toFixed(1)+"% output/input (so far)":"—";
  const cpu=Number.isFinite(m.compression_cpu_percent)?m.compression_cpu_percent.toFixed(0)+"% avg CPU (100% = one core)":"—";
  return `${speed(m.input_rate)} / ${speed(r.rate)} · ${ratio} · ${cpu}`+(c.threads?` · XZ ${c.level}, up to ${c.threads} workers, ${c.memory_mib} MiB`:"");
}
function compressionControls(){
  const enabled=connected&&releaseAdmin&&!releaseBusy&&!compressionSaving&&compressionLoaded;
  const custom=id("compression-profile").value==="custom";
  id("compression-profile").disabled=!enabled;
  for(const key of ["compression-level","compression-threads","compression-memory"])id(key).disabled=!enabled||!custom;
  id("compression-save").disabled=!enabled;
}
function showCompression(data){
  const s=data.settings,e=data.effective;
  id("compression-profile").value=s.profile;
  id("compression-level").value=s.level;
  id("compression-threads").value=s.threads;
  id("compression-memory").value=s.memory_mib;
  id("compression-info").textContent=`Effective at current resources: XZ level ${e.level}, up to ${e.threads}/${e.available_cpus} workers, ${e.memory_mib} MiB memory limit (${e.available_memory_mib} MiB available). Recalculated at job start.`;
  compressionLoaded=true;compressionControls();
}
async function loadCompression(){
  if(compressionLoading||compressionSaving)return;
  compressionLoading=true;
  try{showCompression(JSON.parse(await bridge(["compression-settings"])));}catch(e){id("compression-info").textContent=String(e);}finally{compressionLoading=false;}
}
id("compression-profile").onchange=()=>{const p=id("compression-profile").value;if(p!=="custom"){id("compression-level").value={fast:3,balanced:6,maximum:9}[p];id("compression-threads").value=0;id("compression-memory").value=0;}compressionControls();};
id("compression-refresh").onclick=loadCompression;
id("compression-form").onsubmit=async e=>{
  e.preventDefault();if(!connected||!releaseAdmin||releaseBusy||compressionSaving)return;
  const s={profile:id("compression-profile").value,level:Number(id("compression-level").value),threads:Number(id("compression-threads").value),memory_mib:Number(id("compression-memory").value)};
  compressionSaving=true;compressionControls();
  try{showCompression(JSON.parse(await bridge(["compression-save"],JSON.stringify(s))));}catch(e){id("compression-info").textContent=String(e);}finally{compressionSaving=false;compressionControls();}
};

// ---- Sign-in --------------------------------------------------------------------------------------------
id("login-form").onsubmit=async e=>{
  e.preventDefault();
  try {session=await bridge(["login"],{user:id("login-user").value,password:id("login-pass").value});
    sessionStorage.setItem("malcolm-updater-session",session);await refresh();loadSettings(view()!=="settings").catch(e=>message("settings-msg",e,true));}
  catch(err){id("access").textContent=String(err);}
  finally{id("login-pass").value="";}
};
id("end-admin").onclick=async()=>{try{await bridge(["logout"]);session="";sessionStorage.removeItem("malcolm-updater-session");updateLog("");closeDecision();clearReview();closeDrawer();selected.clear();await refresh();}catch(e){id("access").textContent=String(e);}};
poll();
if(session)loadSettings(view()!=="settings").catch(e=>message("settings-msg",e,true));
