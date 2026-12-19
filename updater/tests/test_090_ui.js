// 0.9.0: Download & install (buttons, one confirmation, statuses), Prepare & install for Malcolm, the theme
// in the user menu, the name Malcolm Update Management and the tab order.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'../web/index.html'),'utf8');
const slice=(from,to)=>{const a=script.indexOf(from),b=script.indexOf(to,a);assert.ok(a>=0&&b>a,from);return script.slice(a,b);};

// ---- Name and tab order --------------------------------------------------------------------------
assert.match(html,/<title>Malcolm Update Management<\/title>/);
assert.match(html,/<div class="brand">.*<div>Malcolm Update Management<small>updater [0-9.]+<\/small>/);
assert.match('updater 0.9.0'.match(/updater (\S+)/)[1],/^0\.9\.0$/);  // app.js reads the version from the header
const tabs=[...html.match(/<nav class="tabs"[^]*?<\/nav>/)[0].matchAll(/href="#(\w+)"/g)].map(m=>m[1]);
assert.deepEqual(tabs,['malcolm','hedgehogs','storage','settings','activity']);
assert.match(script,/const VIEWS=\["malcolm","hedgehogs","storage","settings","activity"\];/);
console.log('PASS name Malcolm Update Management and tab order with Activity last');

// ---- Theme in the user menu ----------------------------------------------------------------------
assert.doesNotMatch(html,/id="theme"/);  // the old place is gone
assert.match(html,/id="access" aria-haspopup="menu" aria-expanded="false" aria-controls="user-menu"/);
assert.doesNotMatch(html,/role="menuitemradio" data-theme/);  // data-theme would restyle the item itself
let focused=null;
const element=(props={})=>({hidden:false,attrs:{},dataset:{},...props,
  setAttribute(k,v){this.attrs[k]=String(v);},getAttribute(k){return this.attrs[k]??null;},focus(){focused=this;}});
const items=['light','dark-blue','dark-green'].map(v=>element({dataset:{value:v}}));
const menu=element({hidden:true,querySelectorAll:()=>items,listeners:{},addEventListener(t,f){this.listeners[t]=f;}});
const button=element();
const documentListeners={},storage={};
const ctx=vm.createContext({
  id:name=>({access:button,'user-menu':menu})[name],
  localStorage:{getItem:k=>storage[k]??null,setItem:(k,v)=>{storage[k]=v;}},
  document:{documentElement:{dataset:{}},addEventListener:(t,f)=>{documentListeners[t]=f;},get activeElement(){return focused;}},
});
vm.runInContext(slice('// User menu:','id("compression-toggle")'),ctx);
const key=k=>{let prevented=false;menu.listeners.keydown({key:k,preventDefault(){prevented=true;}});return prevented;};
assert.equal(ctx.document.documentElement.dataset.theme,'light');
button.onclick();
assert.equal(menu.hidden,false);assert.equal(button.attrs['aria-expanded'],'true');assert.equal(focused,items[0]);
assert.ok(key('ArrowDown'));assert.equal(focused,items[1]);
key('ArrowUp');key('ArrowUp');assert.equal(focused,items[2]);  // wraps around
key('Home');assert.equal(focused,items[0]);
key('Escape');assert.equal(menu.hidden,true);assert.equal(button.attrs['aria-expanded'],'false');assert.equal(focused,button);
button.onclick();items[2].onclick();
assert.equal(ctx.document.documentElement.dataset.theme,'dark-green');
assert.equal(storage['malcolm-updater-theme'],'dark-green');
assert.equal(items[2].attrs['aria-checked'],'true');assert.equal(items[0].attrs['aria-checked'],'false');
assert.equal(menu.hidden,true);assert.equal(focused,button);
button.onclick();assert.equal(focused,items[2]);  // opens on the chosen theme
documentListeners.click({target:{closest:()=>null}});
assert.equal(menu.hidden,true);
button.onclick();documentListeners.click({target:{closest:()=>({})}});
assert.equal(menu.hidden,false);  // a click inside the menu keeps it open
console.log('PASS theme menu: opens on the name, keyboard, Esc and outside click close, choice is stored');

// ---- Hedgehogs: buttons and statuses -------------------------------------------------------------
const el=(tag,props,...children)=>{const kids=children.filter(c=>c!=null);return {tag,style:{},...props,children:kids,firstChild:kids[0]};};
const text=n=>n==null?'':typeof n==='string'?n:[n.textContent||'',...(n.children||[]).map(text)].join('');
const hh=vm.createContext({id:()=>({value:'m1'}),el,releasesById:{m1:'26.09.0'},requirementsById:{},DRIFT:60,offline:()=>false,
  gib:String,decide:(kind,names)=>hh.decided.push([kind,names]),decided:[]});
vm.runInContext(slice('// The release chosen under "Target release"','async function loadSensors')+slice('function caption(s)','const offsetText'),hh);
const base={name:'hh1',last_seen:5,stack_down:false,disk:{},pct:40,version:'26.06.0',auto:false,held:null};
const s=o=>({...base,...o});
const caption=o=>text(hh.caption(s(o)));
const buttons=n=>n?(n.tag==='button'?[n.textContent]:[...n.children].map(c=>c.textContent)):[];
assert.deepEqual(buttons(hh.nextButton(s({stage:0,sub:''}))),['Approve download','Download & install']);
hh.nextButton(s({stage:0,sub:''})).children[1].onclick();
// An installation that will start by itself can still be revoked; without Download & install there is
// nothing pending, so the stage-2 button stays Approve installation.
assert.deepEqual(buttons(hh.nextButton(s({stage:2,sub:'',auto:true}))),['Revoke']);
assert.deepEqual(buttons(hh.nextButton(s({stage:2,sub:''}))),['Approve installation']);
assert.equal(JSON.stringify(hh.decided),'[["both",["hh1"]]]');
assert.match(caption({stage:1,sub:'waiting',auto:true}),/^Download & install approved · waiting for the Hedgehog/);
assert.match(caption({stage:1,sub:'waiting'}),/^Download approved · waiting for the Hedgehog/);
assert.match(caption({stage:1,sub:'downloading',auto:true}),/^Downloading · install follows40%$/);
assert.match(caption({stage:1,sub:'paused',auto:true}),/^Paused · outside its download window · install follows/);
assert.equal(caption({stage:2,sub:'',auto:true}),'SHA-256 confirmed · installs in its install window');
// The job is signed at stage 3: the station's own caption, not the automatic one of stage 2 (0.9.0 review).
assert.equal(caption({stage:3,sub:'waiting',auto:true}),'Installation approved · starts in its install window');
assert.equal(caption({stage:2,sub:'',auto:true,held:{reason:'needs 18.0 GiB free for Docker images, has 12.0 GiB',need:1,has:1}}),
  'SHA-256 confirmed · install held: needs 18.0 GiB free for Docker images, has 12.0 GiB');
assert.equal(caption({stage:3,sub:'installing',auto:true}),'Installing · waiting for the result');
assert.equal(caption({stage:4,sub:'installed',version:'26.09.0'}),'Installed 26.09.0');
assert.equal(caption({stage:4,sub:'failed',reason:'no space'}),'Failed · no space');
assert.equal(caption({stage:2,sub:''}),'SHA-256 confirmed · ready to install');
// No separate installation approval while the combined one runs; a failure can be retried by hand.
assert.equal(vm.runInContext('eligible',hh).install(s({stage:2,sub:'',auto:true})),false);
assert.equal(vm.runInContext('eligible',hh).install(s({stage:2,sub:''})),true);
assert.equal(vm.runInContext('eligible',hh).install(s({stage:4,sub:'failed',auto:false})),true);
console.log('PASS Download & install next to Approve download; statuses through download, SHA-256 and install');

// ---- One confirmation for both steps, per Hedgehog and in bulk -----------------------------------
const confirms=[],calls=[];
const dc=vm.createContext({id:name=>({'hh-target':{value:'m1'}})[name]||{},releasesById:{m1:'26.09.0'},el,
  checkbox:(label,required)=>({tag:'checkbox',label,required}),
  confirmAction:async(...args)=>{confirms.push(args);return true;},
  call:async(args,item)=>{calls.push([args[0],item]);return {done:item.sensors,skipped:[]};},
  message(){},selected:new Set(),loadSensors:async()=>{}});
vm.runInContext(slice('// Decisions on one or more Hedgehogs','// ---- '),dc);
(async()=>{
  await dc.decide('both',['hh1','hh2']);
  assert.equal(confirms.length,1);
  const [message,title,label,extra]=confirms[0];
  assert.match(message,/approve the download and the installation/);
  assert.equal(title,'Approve download and installation of 26.09.0 for 2 Hedgehogs');
  assert.equal(label,'Approve download & install');
  assert.equal(extra[0].children[1].value,'168');  // one validity for both steps, as Approve download
  assert.equal(extra[1].required,true);  // the backup confirmation of Approve installation
  assert.equal(JSON.stringify(calls),JSON.stringify([['release-grant-install',{sensors:['hh1','hh2'],manifest:'m1',hours:168}]]));
  assert.match(slice('function setBulk','id("bulk-clear")'),/button\("both","Download & install","pri"\)/);
  console.log('PASS one confirmation approves download and installation, also in bulk');

  // ---- Malcolm: Prepare & install ----
  assert.match(html,/<button class="pri" data-job="13" disabled>Prepare &amp; Install Malcolm<\/button>/);
  assert.match(script,/job==="13" && !await confirmAction\("Malcolm prepares "\+options\.release\+" and runs the configuration audit\. Only when the release is READY TO INSTALL/);
  assert.match(script,/\["5","6","8","9","10","11","12","13"\]\.includes\(job\) \? JSON\.stringify\(options\)/);
  assert.match(script,/data-job="13"\]'\)\.disabled=!connected \|\| releaseBusy \|\| !releaseAdmin \|\| !v;/);
  console.log('PASS Prepare & Install Malcolm with one confirmation and the release options');
})().catch(e=>{console.error(e);process.exit(1);});
