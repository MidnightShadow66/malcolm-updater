// 0.7.16: the TCP-LP warning from the status shows in Malcolm's checks and on the cards of the profiles
// concerned, and disappears again once TCP-LP is available. It blocks nothing.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');

const elements={};
const node=()=>({hidden:false,textContent:'',children:[],replaceChildren(...c){this.children=c;}});
const el=(tag,props,...children)=>({tag,...props,children});
const text=n=>[n.textContent||'',...(n.children||[]).map(text)].join(' ');
const ctx=vm.createContext({
  id:name=>(elements[name]??=node()),el,iconLabel:(link,name)=>name,summary:()=>[],openEditor(){},call:async()=>({}),message(){},
  BUILTIN:['Always','4G/5G','Satellite'],sensors:[{profile:'Always'},{profile:'4G/5G'}],
  profilesData:{Always:{yield_traffic:true},'4G/5G':{yield_traffic:true},Satellite:{yield_traffic:true}},tcpLp:null,
});
const start=script.indexOf('// TCP-LP warning (0.7.16)'),end=script.indexOf('async function loadProfiles');
assert.ok(start>0&&end>start);
vm.runInContext(script.slice(start,end),ctx);
assert.match(script,/showTcpLp\(result\.tcp_lp\|\|null\);/);
const warning={text:'TCP-LP is not available on this Malcolm; "yield to other traffic" has no effect. Reinstall the updater or load tcp_lp.',profiles:['4G/5G','Always']};
const cards=()=>Object.fromEntries(elements['profile-cards'].children.map(c=>[c.children[0].children[0].children[0],text(c).includes('TCP-LP is not available')]));

ctx.showTcpLp(warning);
assert.equal(elements['m-tcp-lp'].hidden,false);
assert.equal(elements['m-tcp-lp'].textContent,warning.text);
assert.deepEqual(cards(),{Always:true,'4G/5G':true,Satellite:false});
console.log('PASS warning on Malcolm\'s checks and on the cards of profiles in use');

ctx.showTcpLp(null);
assert.equal(elements['m-tcp-lp'].hidden,true);
assert.deepEqual(cards(),{Always:false,'4G/5G':false,Satellite:false});
console.log('PASS warning disappears when TCP-LP is available');
