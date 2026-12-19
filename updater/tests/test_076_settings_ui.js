// 0.7.6: after a reload on #settings the form stayed empty (only the firewall part was loaded), and
// saving that empty form removed the NTP servers. The startup path must fill the whole form, and Save
// must refuse until it has.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');

assert.match(script,/if\(session\)loadSettings\(view\(\)!=="settings"\)/);
assert.match(script,/await refresh\(\);loadSettings\(view\(\)!=="settings"\)/);
assert.doesNotMatch(script,/loadSettings\(true\)\.catch\(\(\)=>\{\}\)/);
console.log('PASS startup and login load the full Settings form on #settings');

const elements={};
const node=()=>({value:'',checked:false,hidden:false,textContent:'',className:'',replaceChildren(){},onsubmit:null,onchange:null});
const calls=[];
const stored={settings:{timezone:'Europe/Amsterdam',share_pct:50,link_mode:'port',link_kbit:1000000,max_transfers:32,shaping:false,
  ntp_servers:['192.0.2.123'],ntp_replace:false,serve_time:true,enrollment_networks:[],window_minutes:30},
  time:{timezone:'Europe/Amsterdam',synchronized:true,peers:[],ntpsec:'active'},
  firewall:{active:true,iface:'ens18',address:'192.0.2.5',rules:[],blocked:{}},errors:[]};
const ctx=vm.createContext({
  id:name=>(elements[name]??=node()),el:()=>({}),rate:v=>String(v),messages:[],
  message(target,text){ctx.messages.push(String(text));},
  renderWindow:()=>{},
  call:async(args,item)=>{calls.push([args[0],item]);return args[0]==='settings'?stored:{};},
});
const start=script.indexOf('// ---- Settings'),end=script.indexOf('// ---- Storage');
vm.runInContext('let settingsData=null, settingsLoaded=false;'+script.slice(start,end),ctx);
const submit=()=>ctx.id('settings-form').onsubmit({preventDefault(){}});

(async()=>{
  await submit();
  assert.ok(!calls.some(([op])=>op==='settings-save'),'an unloaded form must not be saved');
  console.log('PASS Save refuses before the form is loaded');
  await ctx.loadSettings();
  assert.equal(ctx.id('set-ntp').value,'192.0.2.123');assert.equal(ctx.id('set-tz').value,'Europe/Amsterdam');
  await submit();
  const saved=calls.find(([op])=>op==='settings-save')[1];
  assert.equal(JSON.stringify(saved.ntp_servers),'["192.0.2.123"]');assert.equal(saved.serve_time,true);
  console.log('PASS loaded form saves the stored NTP servers');
})().catch(e=>{console.error(e);process.exit(1);});
