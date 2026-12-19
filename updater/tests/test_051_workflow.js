"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
const script = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8");
const nodes = {};
for (const name of ["view-plan", "view-audit", "download-audit", "review-close", "review-title", "review-scope", "review-output", "review-dialog", "release"]) {
  nodes[name] = {disabled: true, textContent: "", value: "", open: false, close() {this.open = false;}, showModal() {this.open = true;}};
}
nodes.release.value = "26.10.0";
let downloads = [], revocations = [], requests = [], failure = "";
const report = {scope: "Value-free reports", files: [
  {name: "migration-plan.txt", text: "MIGRATED: config/arkime-secret.env:ARKIME_WISE_CONFIG_PIN_CODE"},
  {name: "migration-plan.json", text: "{}"}
]};
const context = vm.createContext({
  id: name => nodes[name], connected: true, releaseAdmin: true, session: "active", reviewBusy: false,
  releaseStates: [{version: "26.10.0", profile: "malcolm", review: true}],
  bridge: async (args, input) => {requests.push([args, JSON.parse(input)]); assert.equal(nodes["view-plan"].disabled, true); return JSON.stringify(report);},
  failure: error => {failure = String(error);}, Blob,
  URL: {createObjectURL: () => "blob:review", revokeObjectURL: value => revocations.push(value)},
  document: {body: {append() {}}, createElement: () => ({href: "", download: "", click() {downloads.push(this.download);}, remove() {}})},
  window: {setTimeout: callback => callback()}
});
vm.runInContext(script.slice(script.indexOf("function reviewControls()"), script.indexOf("// Only copy log text")), context);
(async () => {
  context.reviewControls();
  assert.equal(nodes["view-plan"].disabled, false);
  context.releaseAdmin = false; context.reviewControls();
  assert.equal(nodes["view-plan"].disabled, true);
  context.releaseAdmin = true;
  console.log("PASS review controls require authenticated access to an available plan");

  await context.reviewReport("plan");
  assert.equal(nodes["review-dialog"].open, true);
  assert.match(nodes["review-output"].textContent, /MIGRATED/);
  assert.doesNotMatch(nodes["review-output"].textContent, /migration-plan.json/);
  assert.equal(requests[0][1].release, "26.10.0");
  console.log("PASS plan shown as text and requested only for the selected release");

  await context.reviewReport("audit", true);
  assert.deepEqual(downloads, ["malcolm-26.10.0-configuration-audit.json"]);
  assert.deepEqual(revocations, ["blob:review"]);
  console.log("PASS audit download uses bounded returned content and releases object URL");

  context.clearReview();
  assert.equal(nodes["review-dialog"].open, false);
  assert.equal(nodes["review-output"].textContent, "");
  console.log("PASS closing or signing out clears displayed review content");

  let resolve;
  context.bridge = () => new Promise(done => {resolve = done;});
  const pending = context.reviewReport("audit", true);
  context.session = ""; context.releaseAdmin = false;
  resolve(JSON.stringify(report));
  await pending;
  assert.equal(downloads.length, 1);
  assert.equal(nodes["review-dialog"].open, false);
  console.log("PASS review response arriving after sign-out is discarded");

  context.session = "active"; context.releaseAdmin = true;
  context.bridge = async () => {throw Error("Plan binding changed");};
  await context.reviewReport("plan");
  assert.match(failure, /Plan binding changed/);
  assert.equal(context.reviewBusy, false);
  console.log("PASS review errors are visible and do not leave controls locked");

  const html = fs.readFileSync(path.join(__dirname, "../web/index.html"), "utf8");
  assert.match(html, /data-job="11" disabled>Verify Configuration/);
  assert.match(html, /data-job="12" disabled>Verify Runtime/);
  assert.match(html, /data-job="9" disabled>Verify Installation/);
  assert.match(html, /id="review-output" tabindex="0"/);
  console.log("PASS separate verification actions and accessible bounded review markup");
})().catch(error => {console.error(error); process.exitCode = 1;});
