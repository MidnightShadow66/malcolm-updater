"use strict";
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.join(__dirname,'..'),script=fs.readFileSync(path.join(root,'web/app.js'),'utf8'),html=fs.readFileSync(path.join(root,'web/index.html'),'utf8'),css=fs.readFileSync(path.join(root,'web/style.css'),'utf8');
// 0.9.0: the theme is chosen in the user menu (test_090_ui.js covers the menu itself).
const item=v=>({dataset:{value:v},attrs:{},setAttribute(k,x){this.attrs[k]=x;},getAttribute(k){return this.attrs[k];}});
const items=['light','dark-blue','dark-green'].map(item);
const nodes={'access':{setAttribute(){}},'user-menu':{querySelectorAll:()=>items,addEventListener(){}},'compression-panel':{hidden:true},'compression-toggle':{setAttribute(k,v){this[k]=v;},textContent:''}};
const store={"malcolm-updater-theme":"dark-blue"};let loads=0;const document={documentElement:{dataset:{}},addEventListener(){}};
const ctx=vm.createContext({document,id:n=>nodes[n],localStorage:{getItem:k=>store[k],setItem:(k,v)=>store[k]=v},session:'active',loadCompression:()=>loads++});
vm.runInContext(script.slice(script.indexOf('// User menu:'),script.indexOf('const jobs =')),ctx);
assert.equal(document.documentElement.dataset.theme,'dark-blue');console.log('PASS persisted theme restored');
nodes.access.focus=()=>{};items[2].onclick();assert.equal(store['malcolm-updater-theme'],'dark-green');assert.equal(document.documentElement.dataset.theme,'dark-green');ctx.applyTheme('invalid');assert.equal(document.documentElement.dataset.theme,'light');assert.equal(items[0].attrs['aria-checked'],'true');console.log('PASS theme change and invalid fallback');
nodes['compression-toggle'].onclick();assert.equal(nodes['compression-panel'].hidden,false);assert.equal(nodes['compression-toggle']['aria-expanded'],'true');assert.equal(loads,1);nodes['compression-toggle'].onclick();assert.equal(nodes['compression-panel'].hidden,true);console.log('PASS compression toggle and lazy refresh');
assert.match(html,/id="compression-panel" hidden/);assert.doesNotMatch(html,/Detection Content|content-tab|content-panel/);assert.match(css,/data-theme="dark-blue"/);assert.match(css,/data-theme="dark-green"/);assert.match(css,/#log\{height:352px\}/);console.log('PASS compact markup, theme styles, no detection content');
