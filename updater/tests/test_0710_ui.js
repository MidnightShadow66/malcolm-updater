// 0.7.10: list filters. A failed installation counts as failed only; low disk uses the installer's estimate
// for the target release; a clock more than 60 s off is flagged.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const ctx=vm.createContext({id:()=>({value:'m2'})});
vm.runInContext('var releasesById={m2:"26.09.0"},requirementsById={m2:{download:7*2**30,install:Math.round(28.2*2**30)}};'
  +script.slice(script.indexOf('const DRIFT='),script.indexOf('async function loadSensors()')),ctx);
const {FILTERS,lowDisk}=vm.runInContext('({FILTERS,lowDisk})',ctx);
const test=key=>FILTERS.find(f=>f[0]===key)[3];
const GiB=2**30, base={sub:'',version:'26.08.0',last_seen:10,clock_offset:0,disk:{docker_free:40*GiB,state_free:40*GiB}};
const failed={...base,stage:4,sub:'failed'};
assert.equal(test('approve')(failed),false);
assert.equal(test('attention')(failed),true);
console.log('PASS a failed installation is counted under Failed only');
const observed={...base,stage:2,disk:{docker_free:Math.round(26.9*GiB),state_free:40*GiB}};
assert.equal(JSON.stringify(lowDisk(observed)),JSON.stringify({need:Math.round(28.2*GiB),has:Math.round(26.9*GiB)}));
assert.equal(test('disk')(observed),true);
assert.equal(lowDisk({...observed,disk:{docker_free:30*GiB,state_free:40*GiB}}),null);
assert.equal(lowDisk({...base,stage:0,disk:{state_free:3*GiB}}).need,7*GiB);
assert.equal(lowDisk({...base,stage:0,disk:{}}),null);  // not reported: no warning
console.log('PASS low disk uses the installer estimate (test environment: needs 28.2 GiB, has 26.9 GiB)');
assert.equal(test('clock')({...base,clock_offset:74}),true);
assert.equal(test('clock')({...base,clock_offset:-112}),true);
assert.equal(test('clock')({...base,clock_offset:3}),false);
assert.equal(test('attention')({...base,stage:4,sub:'installed',last_seen:1200}),true);  // offline
console.log('PASS clock drift and offline filters');
assert.match(script,/count\(version\)>1\?version\+" · "\+mid\.slice\(0,12\):version/);
console.log('PASS target release shows the manifest ID only for a version prepared twice');
