const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const ctx=vm.createContext({connected:true,jobActive:false,requestPending:false,activeQuestion:null,pollTimer:null,poll:()=>{},window:{setTimeout:(_,ms)=>ms,clearTimeout:()=>{}}});
vm.runInContext(script.slice(script.indexOf('function pollingDelay()'),script.indexOf('async function poll()')),ctx);
assert.equal(ctx.pollingDelay(),30000);console.log('PASS idle polling 30s');
ctx.jobActive=true;assert.equal(ctx.pollingDelay(),5000);console.log('PASS active polling 5s');
ctx.jobActive=false;ctx.connected=false;assert.equal(ctx.pollingDelay(),5000);console.log('PASS reconnect polling 5s');
ctx.connected=true;ctx.activeQuestion={id:'q'};assert.equal(ctx.pollingDelay(),5000);console.log('PASS pending question polling 5s');
ctx.activeQuestion=null;ctx.schedulePoll();assert.equal(ctx.pollTimer,30000);ctx.jobActive=true;ctx.schedulePoll();assert.equal(ctx.pollTimer,5000);console.log('PASS reschedule on activity');
