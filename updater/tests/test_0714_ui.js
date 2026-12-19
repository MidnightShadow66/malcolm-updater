// 0.7.14: a Hedgehog whose stack is not running waits; no download or installation button.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const ctx=vm.createContext({id:()=>({value:'m2'})});
vm.runInContext('var releasesById={m2:"26.09.0"},requirementsById={};'
  +script.slice(script.indexOf('const DRIFT='),script.indexOf('async function loadSensors()')),ctx);
const eligible=vm.runInContext('eligible',ctx);
const joined={stage:0,sub:'',version:'Unknown',disk:{},last_seen:10};
assert.equal(eligible.download(joined),true);
assert.equal(eligible.download({...joined,stack_down:true}),false);
assert.equal(eligible.install({stage:2,sub:'',stack_down:true}),false);
assert.equal(eligible.install({stage:2,sub:''}),true);
assert.match(script,/waiting for the Hedgehog stack/);
console.log('PASS a stopped Hedgehog stack blocks download and installation in the list');
assert.equal(eligible.download({...joined,last_seen:null}),false);
assert.match(script,/waiting for the Hedgehog to finish joining/);
console.log('PASS a Hedgehog that never reported is still finishing joining: no download button (0.7.15)');
