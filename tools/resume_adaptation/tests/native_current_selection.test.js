"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.resolve(__dirname, "../../hh_retrieval/browser_extension/phase15_native/application_state_bridge.js"), "utf8");
function extract(name) {
  const start = source.indexOf(`    function ${name}(`);
  assert.notEqual(start, -1, `${name} exists`);
  let i = source.indexOf("{", start), depth = 0, quote = "", escaped = false;
  for (; i < source.length; i++) {
    const c = source[i];
    if (quote) { if (escaped) escaped = false; else if (c === "\\") escaped = true; else if (c === quote) quote = ""; continue; }
    if (["\"", "'", "`"].includes(c)) { quote = c; continue; }
    if (c === "{") depth++;
    if (c === "}" && --depth === 0) return source.slice(start, i + 1).replace(/^    /gm, "");
  }
  throw new Error(`unterminated ${name}`);
}
class Node { constructor(){ this.isConnected = true; } }
class Element extends Node { constructor(){ super(); this.attrs={}; } getAttribute(k){return this.attrs[k] || null;} querySelectorAll(){return [];} contains(n){return n===this;} getClientRects(){return [1];} }
class HTMLInputElement extends Element {}
class HTMLLabelElement extends Element {}
class Event {}
const document={querySelectorAll(){return [];}};
const window={location:{href:"https://hh.ru/applicant/vacancy_response?vacancyId=123456"},getComputedStyle(){return {display:"block",visibility:"visible",opacity:"1"};}};
const context=vm.createContext({Node,Element,HTMLInputElement,HTMLLabelElement,Event,document,window,URL,WeakSet,Set,Array,Object,String,Number});
const funcs=["appStateEntryForValue","appStateScanValue","appStateReactProps","appStateVisible","appStateLegacySelectedIds","appStateSelectedIds"];
vm.runInContext(funcs.map(extract).join("\n")+"\nglobalThis.api={appStateSelectedIds,appStateLegacySelectedIds};",context);
const entries=[{rawId:"synthetic-A",numericId:"1"},{rawId:"synthetic-B",numericId:"2"}];
const stale=new Element(); stale.__reactProps$old={selectedResumeId:"synthetic-A"}; document.querySelectorAll=()=>[stale];
assert.equal(Array.from(context.api.appStateLegacySelectedIds(entries).ids).join(","),"synthetic-A");
assert.equal(Array.from(context.api.appStateSelectedIds(entries).ids).join(","),"synthetic-A");
window.location.href="https://hh.ru/vacancy/123456";
let state;
function picker() {
  const cards=entries.map((entry,index)=>{
    const input=new HTMLInputElement();
    Object.assign(input,{type:"radio",value:entry.numericId,checked:index===1});
    input.__reactProps$fixture={value:entry.numericId,checked:input.checked};
    const label=new HTMLLabelElement(); label.attrs.role="option"; label.control=input;
    label.contains=node=>node===input || node===label;
    label.querySelectorAll=()=>[input];
    return label;
  });
  const list=new Element(); list.children=cards;
  list.querySelectorAll=()=>cards;
  const dialog=new Element(); dialog.contains=node=>node===list;
  state={lists:[list],dialogs:[dialog],titles:[],details:[],cards};
  document.querySelectorAll=selector=>{
    if(selector==='div[data-qa="magritte-select-option-list"][role="listbox"]') return state.lists;
    if(selector==='[role="dialog"], [aria-modal="true"]') return state.dialogs;
    if(selector==='[data-qa="resume-title"]') return state.titles;
    if(selector==='[data-qa="resume-detail"]') return state.details;
    if(selector==='*') return [stale];
    throw new Error("Unexpected external DOM selector: "+selector);
  };
}
function selected(expected) {
  const result=context.api.appStateSelectedIds(entries);
  assert.equal(result.unknown,false);
  assert.deepEqual(Array.from(result.ids),[expected]);
}
function rejected() { assert.equal(context.api.appStateSelectedIds(entries).unknown,true); }
picker(); selected("synthetic-B");
assert.deepEqual(Array.from(context.api.appStateLegacySelectedIds(entries).ids),["synthetic-A"],"old global source must reproduce the wrong ID");
picker(); state.cards[1].control.__reactProps$fixture.checked=false; rejected();
picker(); state.cards[1].control.__reactProps$fixture.value="1"; rejected();
picker(); state.cards[1].control.value="unknown"; rejected();
picker(); delete state.cards[1].control.__reactProps$fixture.checked; rejected();
picker(); state.cards[0].control.checked=true; state.cards[0].control.__reactProps$fixture.checked=true; rejected();
picker(); state.cards[1].control.checked=false; state.cards[1].control.__reactProps$fixture.checked=false; rejected();
picker(); state.lists.push(state.lists[0]); rejected();
picker(); state.cards[1].control.disabled=true; rejected();
function summary(props,ancestor=null) {
  picker(); state.lists=[]; state.dialogs=[];
  const title=new Element(); title.__reactFiber$fixture={memoizedProps:props,return:ancestor};
  state.titles=[title]; state.details=[new Element()];
}
summary({resume:{hash:"synthetic-B"}}); selected("synthetic-B");
summary({resume:{hash:"synthetic-A"}}); selected("synthetic-A");
summary({resume:{hash:"unknown"}},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
summary({resume:{hash:"synthetic-A"},children:{props:{resume:{hash:"synthetic-B"}}}}); rejected();
summary({resume:{hash:"synthetic-B"}}); state.titles.push(new Element()); rejected();
summary(Object.fromEntries(Array.from({length:101},(_,i)=>["key"+i,{}]))); rejected();
let tooDeep={resume:{hash:"synthetic-B"}};
for(let i=0;i<10;i++) tooDeep={child:tooDeep};
summary(tooDeep); rejected();
summary({resume:{hash:"synthetic-B"},selectedResumeId:"synthetic-A"}); rejected();
summary({selectedResumeId:"synthetic-A"},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
summary({selectedResumeId:"synthetic-B"},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); selected("synthetic-B");
picker(); state.lists=[]; state.dialogs=[]; rejected();
for (const marker of ["react.element", "react.transitional.element"]) {
  const owner = {selectedResumeId:"synthetic-A"};
  let nested = owner;
  for (let i=0;i<12;i++) { nested.return={}; nested=nested.return; }
  nested.cycle=owner;
  const element = {$$typeof:Symbol.for(marker),_owner:owner,props:{children:"Summary"}};
  summary({children:element},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null});
  selected("synthetic-B");
  element.props.selectedResumeId="synthetic-A";
  summary({children:element},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
}
summary({_owner:{selectedResumeId:"synthetic-A"}},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
summary({children:{$$typeof:"react.element",_owner:{selectedResumeId:"synthetic-A"}}},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
for (const marker of ["react.element", "react.transitional.element"]) {
  let children="Summary";
  for (let i=0;i<4;i++) children={$$typeof:Symbol.for(marker),props:{children}};
  summary({children},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); selected("synthetic-B");
  children.props.selectedResumeId="synthetic-A";
  summary({children},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
  let tooDeep="Summary";
  for (let i=0;i<8;i++) tooDeep={$$typeof:Symbol.for(marker),props:{children:tooDeep}};
  summary({children:tooDeep},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
  let unmarked={};
  for (let i=0;i<8;i++) unmarked={props:unmarked};
  summary(unmarked,{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
}
const resumeBody={history:{entries:[{employer:{locations:[{details:{text:"Verified separately"}}]}}]}};
summary({resume:{hash:"synthetic-B",body:resumeBody}}); selected("synthetic-B");
summary({resume:{hash:"synthetic-B",body:resumeBody,selectedResumeId:"synthetic-A"}}); rejected();
summary({resume:{hash:"unknown",body:resumeBody}},{memoizedProps:{resume:{hash:"synthetic-B"}},return:null}); rejected();
console.log("native current-selection regression PASS: scoped identity DTO separated from full-visible body; JSX, depth and semantic conflicts guarded");
