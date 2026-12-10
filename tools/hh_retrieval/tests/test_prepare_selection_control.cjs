"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const source = fs.readFileSync(path.join(__dirname,"../browser_extension/phase15_native/application_state_bridge.js"),"utf8");
const start = source.indexOf("    function appStatePrepareSelectionControl(");
const end = source.indexOf("\n    async function appStateResponse(",start);
assert.ok(start >= 0 && end > start);
class Element {
  constructor(tagName,role="") { Object.assign(this,{tagName,role,shown:true,isConnected:true}); }
  getAttribute(key) { return key === "role" ? this.role : null; }
  contains(node) { return node === this.control; }
}
class HTMLInputElement extends Element {
  constructor(type) { super("INPUT"); this.type=type; }
}
class HTMLButtonElement extends Element {
  constructor() { super("BUTTON","option"); this.type="submit"; }
}
let lists=[];
const check=vm.runInNewContext(source.slice(start,end)+"\nappStatePrepareSelectionControl",{
  document:{querySelectorAll:()=>lists},Element,HTMLInputElement,HTMLButtonElement,
  appStateVisible:node=>node.shown===true,
});
const inside=(...nodes)=>{ lists=[{shown:true,contains:node=>nodes.includes(node)}]; };
const radio=new HTMLInputElement("radio"); inside(radio); assert.equal(check(radio),true);
const submit=new HTMLButtonElement(); inside(submit); assert.equal(check(submit),false);
const inputSubmit=new HTMLInputElement("submit"); inside(inputSubmit); assert.equal(check(inputSubmit),false);
const anchor=new Element("A","option"); inside(anchor); assert.equal(check(anchor),false);
const label=new Element("LABEL","option");
label.control=submit; inside(label); assert.equal(check(label),false,"associated submit must never activate");
label.control=inputSubmit; inside(label,inputSubmit); assert.equal(check(label),false);
label.control=radio; inside(label); assert.equal(check(label),false,"associated radio outside listbox refused");
inside(label,radio); assert.equal(check(label),true,"in-card radio association accepted");
radio.disabled=true; assert.equal(check(label),false); radio.disabled=false;
label.control=null; assert.equal(check(label),false);
const outside=new Element("DIV","option"); inside(radio); assert.equal(check(outside),false);
radio.shown=false; assert.equal(check(radio),false);
console.log("PASS: actual native select guard confines label activation to in-listbox radio; submit associations refused");
