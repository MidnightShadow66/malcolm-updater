// 0.7.7: an installed sensor could never get a new download approval, and the details drawer printed
// "nullnull" when no daily or monthly cap was set.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const target={value:'m2'};
const ctx=vm.createContext({id:()=>target});
vm.runInContext('var releasesById={m1:"26.08.0",m2:"26.09.0"};'+script.slice(script.indexOf('const targetVersion='),script.indexOf('async function loadSensors()')),ctx);
const {eligible}=vm.runInContext('({eligible})',ctx);
const installed=v=>({stage:4,sub:'installed',version:v,last_seen:10});  // 0.7.15: only a Hedgehog that reported
assert.equal(eligible.download({stage:0,sub:'',version:'26.08.0',last_seen:10}),true);
assert.equal(eligible.download(installed('26.08.0')),true);
console.log('PASS installed sensor on an older version can get the newer release');
assert.equal(eligible.download(installed('26.09.0')),false);
assert.equal(eligible.download({stage:4,sub:'failed',version:'26.08.0'}),false);
assert.equal(eligible.install({stage:4,sub:'failed'}),true);
target.value='';assert.equal(eligible.download(installed('26.08.0')),false);
console.log('PASS no download for the installed version, a failed installation, or without a target');
assert.match(script,/\[used\("day",s\.policy\.mb_day\),used\("month",s\.policy\.mb_month\)\]\.filter\(Boolean\)/);
console.log('PASS drawer leaves out absent cap meters');
