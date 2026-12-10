"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "..", "browser_extension",
  "phase15_native", "application_content.js"), "utf8");
const start = source.indexOf("function rawVisibleResumePopups()");
const end = source.indexOf("\nfunction popupModalAmbiguityCode(", start);
assert.ok(start >= 0 && end > start);
const actual = source.slice(start, end);
class FakeInput {}
function fixture({listboxes=1, radio=true, unrelated=false, independent=0, legacy=false}={}) {
  const options = Array.from({length:16}, (_, index) => {
    const input = Object.assign(new FakeInput(), {type:"radio",checked:index===4});
    const icon = {getAttribute:key=>key==="data-qa"?"radio":null};
    const container = {children:radio?[input]:[],querySelectorAll:s=>s==='[data-qa="radio"]'?[icon]:[]};
    const title = {textContent:"Synthetic title " + index};
    const cell = {tagName:"DIV",textContent:title.textContent,querySelectorAll:s=>
      s==='[data-qa="radio-container"]'?[container]:s==='[data-qa="resume-title"]'?[title]:[]};
    let node=cell;
    for(let n=0;n<3;n++) node={tagName:"DIV",children:[node]};
    const outer={tagName:"LABEL",visible:true,control:input,children:[node],getAttribute:k=>k==="role"?"option":null,
      querySelectorAll:s=>s==='div[data-qa="cell"]'?[cell]:[],click(){}};
    return {outer,cell,input,title};
  });
  const list={tagName:"DIV",children:options.map(x=>x.outer),getAttribute:k=>k==="data-qa"?"magritte-select-option-list":null,role:"listbox"};
  const relevant='label[data-qa="cell"], textarea[data-qa="vacancy-response-popup-form-letter-input"], [data-qa="vacancy-response-submit-popup"], [data-qa="vacancy-response-submit"], [data-qa="vacancy-response-submit-button"], button[type="submit"], input[type="submit"], [data-qa="resume-detail"]';
  const main={visible:true,textContent:"",contains:n=>n===main,querySelectorAll:s=>{
    if(s==='label[data-qa="cell"]') return legacy?[{visible:true}]:[];
    if(s==='div[data-qa="magritte-select-option-list"][role="listbox"]') return Array.from({length:listboxes},()=>list);
    if(s===relevant) return []; return [];
  }};
  const other={visible:true,textContent:"Резюме для отклика",contains:n=>n===other,querySelectorAll:s=>
    s==='label[data-qa="cell"]'?[]:s==='div[data-qa="magritte-select-option-list"][role="listbox"]'?[list]:[]};
  const dialogs=[main,...Array.from({length:independent},()=>other)];
  if(unrelated) dialogs.push({visible:true,textContent:"Unrelated",contains(){return false;},querySelectorAll:()=>[]});
  const api=vm.runInNewContext(actual+"\n({boundedResumeCards,rawVisibleResumePopups,visibleResumePopup})",{
    document:{querySelectorAll:s=>{assert.equal(s,'[role="dialog"], [aria-modal="true"]');return dialogs;}},
    HTMLInputElement:FakeInput,visible:n=>n.visible!==false});
  return {api,options,list,main,dialogs};
}
const f=fixture();
const records=f.api.boundedResumeCards(f.main);
assert.equal(records.length,16);
assert.ok(records.every((r,i)=>r.outer===f.options[i].outer && r.cell===f.options[i].cell));
assert.equal(f.api.rawVisibleResumePopups()[0],f.main);
assert.equal(f.api.visibleResumePopup().length,1);
const missingRadio=fixture({radio:false});
assert.equal(missingRadio.api.boundedResumeCards(missingRadio.main).length,0);
const multiple=fixture({listboxes:2}); assert.equal(multiple.api.boundedResumeCards(multiple.main).length,0);
const old=fixture({legacy:true}); assert.equal(old.api.boundedResumeCards(old.main).length,0); // conflicting shapes rejected
const unrelated=fixture({unrelated:true}); assert.equal(unrelated.api.visibleResumePopup().length,1);
const separate=fixture({independent:1}); assert.equal(separate.api.visibleResumePopup().length,2);
// UR-MODAL-1: a chooser OUTSIDE the nested dialog must block elision.
// Query results reflect both legacy and expanded containment selectors;
// the old selector sees only the cover and incorrectly elides the outer.
const outerCase=fixture(), innerCase=fixture();
const listSelector='div[data-qa="magritte-select-option-list"][role="listbox"]';
const cover={};
outerCase.main.textContent="Резюме для отклика";
outerCase.main.contains=node=>[outerCase.main,innerCase.main,outerCase.list,innerCase.list,cover].includes(node);
innerCase.main.contains=node=>[innerCase.main,innerCase.list,cover].includes(node);
outerCase.main.querySelectorAll=selector=>{
  if(selector==='label[data-qa="cell"]') return [];
  if(selector===listSelector) return [outerCase.list,innerCase.list];
  if(selector.startsWith('label[data-qa="cell"], '))
    return selector.includes(listSelector)?[cover,outerCase.list,innerCase.list]:[cover];
  return [];
};
innerCase.main.querySelectorAll=selector=>{
  if(selector==='label[data-qa="cell"]') return [];
  if(selector===listSelector) return [innerCase.list];
  if(selector.startsWith('label[data-qa="cell"], '))
    return selector.includes(listSelector)?[cover,innerCase.list]:[cover];
  return [];
};
outerCase.dialogs.push(innerCase.main);
assert.equal(outerCase.api.rawVisibleResumePopups().length,2);
assert.equal(outerCase.api.boundedResumeCards(outerCase.main).length,0);
assert.equal(outerCase.api.visibleResumePopup().length,2,"outside chooser must remain ambiguous");
console.log("PASS: production popup helpers recognize 16 outer LABEL options, reject malformed lists and keep dialogs separate");
