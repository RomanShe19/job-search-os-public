"use strict";
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.resolve(__dirname,'../../hh_retrieval/browser_extension/phase15_native/application_content.js'),'utf8');
function extract(name){
  const matches=[...source.matchAll(new RegExp('^(?:async )?function '+name+'\\(','gm'))];
  assert.ok(matches.length,`missing ${name}`);
  // Browser script hoisting uses the LAST declaration; compile with the JS parser,
  // so quotes in comments and braces inside literals cannot corrupt extraction.
  const start=matches.at(-1).index;
  for(let end=start;end<source.length;end++)if(source[end]==='}'){
    const text=source.slice(start,end+1);
    try{new vm.Script('('+text+')');return text}catch(_error){}
  }
  throw Error('unterminated '+name);
}
class Element{
  constructor(tag='DIV',text=''){this.tagName=tag;this.textContent=text;this.parentElement=null;this.isConnected=true;this.disabled=false;this.type='';this.clicks=0;this.style={display:'block',visibility:'visible',opacity:'1'};}
  getClientRects(){return this.isConnected?[{}]:[];}
  contains(node){for(let x=node;x;x=x.parentElement)if(x===this)return true;return false;}
  click(){if(!this.disabled){this.clicks++;this.onClick?.();}}
  dispatchEvent(event){this.onEvent?.(event);return true;}
}
class HTMLTextAreaElement extends Element{
  constructor(){super('TEXTAREA');this._value='';}
  get value(){return this._value;}
  set value(value){this._value=String(value);}
}
class HTMLInputElement extends Element{}
class HTMLFormElement extends Element{constructor(){super('FORM');this.elements=[];}}
class Event{constructor(type){this.type=type;}}
class InputEvent extends Event{}
function fixture(options={}){
  let now=0;const pending=[],fields=[],dialogs=[],titles=[new Element()],details=[new Element()],buttons=[],submits=[];
  const body=new Element('BODY'),html=new Element('HTML'),owner=new Element(),dialog=new Element();
  const opener=new Element('BUTTON',' Добавить\n сопроводительное ');opener.type='button';opener.parentElement=owner;buttons.push(opener);
  const submit=new Element('BUTTON');submit.type='submit';submit.disabled=true;submit.parentElement=owner;submits.push(submit);
  const sharedForm=options.forgedForm?{elements:[],isConnected:true}:new HTMLFormElement();
  const sharedMode=options.nativeSharedForm||options.forgedForm||options.missingMembership||options.detachedForm;
  if(options.detachedForm)sharedForm.isConnected=false;
  if(sharedMode){submit.form=sharedForm;sharedForm.elements.push(submit);}
  const document={body,documentElement:html,querySelectorAll(selector){
    if(selector.includes('textarea[data-qa'))return fields;
    if(selector==='button[data-qa="vacancy-response-submit-popup"]')return submits;
    if(selector==='[role="dialog"], [aria-modal="true"]')return dialogs;
    if(selector==='[data-qa="resume-title"]')return titles;
    if(selector==='[data-qa="resume-detail"]')return details;
    if(selector==="button[type='button']")return buttons.filter(n=>n.tagName==='BUTTON'&&n.type==='button');
    throw Error('Unexpected synthetic selector '+selector);
  }};
  function mount(){const field=new HTMLTextAreaElement();field.parentElement=options.legacy||options.legacyDelayed||options.modalOpener?dialog:owner;
    if(sharedMode){field.parentElement=new Element();field.parentElement.parentElement=body;field.form=sharedForm;if(!options.missingMembership)sharedForm.elements.push(field);}
    field.onEvent=()=>{submit.disabled=false;if(options.setterDrift)field._value='drift';};fields.push(field);return field;}
  opener.onClick=()=>{if(!options.never)pending.push({at:now+(options.delay??1400),fn:mount});};
  if(options.legacy||options.legacyDelayed){dialogs.push(dialog);submit.parentElement=dialog;buttons.length=0;if(options.legacy)mount();else pending.push({at:400,fn:mount});}
  if(options.modalOpener){dialogs.push(dialog);submit.parentElement=dialog;opener.parentElement=dialog;if(options.modalLabel)opener.textContent=options.modalLabel;if(options.modalQa)opener.getAttribute=k=>k==='data-qa'?options.modalQa:null;dialog.querySelectorAll=sel=>sel==="button[type='button']"?buttons.filter(n=>n.tagName==='BUTTON'&&n.type==='button'&&dialog.contains(n)):[];}
  if(options.modalOpenerOutside){dialogs.push(dialog);submit.parentElement=dialog;opener.parentElement=owner;dialog.querySelectorAll=sel=>sel==="button[type='button']"?buttons.filter(n=>n.tagName==='BUTTON'&&n.type==='button'&&dialog.contains(n)):[];}
  if(options.duplicate)buttons.push(Object.assign(new Element('BUTTON',opener.textContent),{type:'button',parentElement:owner}));
  if(options.wrongType)opener.type='submit';
  if(options.disabled)opener.disabled=true;
  if(options.rootOnly){opener.parentElement=body;submit.parentElement=body;}
  if(options.differentOwner)submit.parentElement=new Element();
  if(options.differentForms){opener.form=new Element('FORM');submit.form=new Element('FORM');}
  if(options.unrelatedDialog)dialogs.push(new Element());
  if(options.extraSubmit)submits.push(new Element('BUTTON'));
  if(options.extraFields){mount();mount();}
  const context=vm.createContext({document,window:{location:{pathname:'/vacancy/123456'},getComputedStyle:n=>n.style},Element,HTMLTextAreaElement,HTMLInputElement,HTMLFormElement,Event,InputEvent,Date:{now:()=>now},
    setTimeout(fn,ms){now+=ms;for(let i=pending.length-1;i>=0;i--)if(pending[i].at<=now){const task=pending.splice(i,1)[0];task.fn();}fn();return 1;},
    TextEncoder,Uint8Array,crypto:require('node:crypto').webcrypto});
  vm.runInContext(['visible','sleep','sha256Ref','exactPopupCoverControls','commonCoverOwner','inlineCoverOpener','exactCoverControls','setNativeTextValue','bindCover','proveCover'].map(extract).join('\n')+'\nglobalThis.api={bindCover,proveCover};',context);
  return{context,fields,opener,submit};
}
const cover='Synthetic exact cover.';
async function refused(f){await assert.rejects(f,/ITEM_BLOCKED|APP_POPUP_COVER/);}
(async()=>{
  let f=fixture();const bound=await f.context.api.bindCover({},cover,true);
  assert.equal(f.opener.clicks,1);assert.equal(f.fields[0].value,cover);assert.equal(bound.state,'BOUND_EXACT');
  assert.equal(bound.sha256,'sha256:'+require('node:crypto').createHash('sha256').update(cover).digest('hex'));
  assert.equal((await f.context.api.proveCover(cover,true)).state,'BOUND_EXACT');
  f=fixture({nativeSharedForm:true});assert.equal((await f.context.api.bindCover({},cover,true)).state,'BOUND_EXACT');assert.equal(f.opener.clicks,1);assert.equal((await f.context.api.proveCover(cover,true)).state,'BOUND_EXACT');
  for(const options of [{forgedForm:true},{missingMembership:true},{detachedForm:true}]){f=fixture(options);await refused(f.context.api.bindCover({},cover,true));assert.equal(f.opener.clicks,1);assert.ok(f.fields.every(field=>field.value===''));}
  for(const options of [{legacy:true},{legacyDelayed:true}]){f=fixture(options);assert.equal((await f.context.api.bindCover({},cover,true)).state,'BOUND_EXACT');assert.equal(f.opener.clicks,0);}
  f=fixture({modalOpener:true,delay:400});assert.equal((await f.context.api.bindCover({},cover,true)).state,'BOUND_EXACT');assert.equal(f.opener.clicks,1);assert.equal((await f.context.api.proveCover(cover,true)).state,'BOUND_EXACT');
  f=fixture({modalOpener:true,modalLabel:'Добавить сопроводительное письмо',delay:200});assert.equal((await f.context.api.bindCover({},cover,true)).state,'BOUND_EXACT');assert.equal(f.opener.clicks,1);
  f=fixture({modalOpener:true,modalLabel:'Письмо',modalQa:'vacancy-response-letter-toggle',delay:200});assert.equal((await f.context.api.bindCover({},cover,true)).state,'BOUND_EXACT');assert.equal(f.opener.clicks,1);
  for(const options of [{duplicate:true},{wrongType:true},{disabled:true},{rootOnly:true},{differentOwner:true},{differentForms:true},{never:true},{unrelatedDialog:true},{modalOpenerOutside:true},{extraSubmit:true},{extraFields:true}]){
    f=fixture(options);await refused(f.context.api.bindCover({},cover,true));assert.equal(f.opener.clicks,options.never?1:0);assert.ok(f.fields.every(field=>field.value===''));
  }
  f=fixture({delay:100});await f.context.api.bindCover({},cover,true);f.fields[0].value='drift';await refused(f.context.api.proveCover(cover,true));
  f=fixture({delay:100,setterDrift:true});await refused(f.context.api.bindCover({},cover,true));
  console.log('PASS actual inline/legacy cover consumer, delayed mount, native setter/hash/reproof; unsafe/ambiguous controls, missing mount and drift refused');
})().catch(error=>{console.error(error);process.exitCode=1;});
