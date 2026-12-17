// node --test courses/processor_recovery.test.mjs (Node 22+, no private fixtures).
// Exercise the shipped scripts with real WebCrypto, a controlled network and virtual time.
import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import {readFileSync} from "node:fs";
import {setTimeout as sleep} from "node:timers/promises";

const load = file => readFileSync(new URL("./static/courses/" + file, import.meta.url), "utf8");
const recovery = load("processor-recovery.js"), unit = load("processor-unit.js");

function device() {
  return Object.create({
    setItem(k, v) { this[k] = v; }, getItem(k) { return this[k] ?? null; }, removeItem(k) { delete this[k]; },
  });
}

function element(extra = {}) {
  const listeners = {};
  return {
    children: [], classList: {toggle() {}}, hidden: false,
    addEventListener(k, cb) { listeners[k] = cb; },
    fire(k) { return listeners[k]?.({preventDefault(){}}); },
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; },
    setAttribute(k, v) { this[k] = v; },
    append(...children) { this.children.push(...children); }, remove() {},
    ...extra,
  };
}

async function until(condition) {
  for (let i = 0; i < 250; i++) {
    if (await condition()) return;
    await sleep(3);
  }
  assert.fail("Timed out waiting for test state");
}

const secret = "opaque-scope-one";
const sample = "Student own answer · проба";
const response = (data, status=200) => ({ok: status === 200, status, json: async () => data});
const success = request => response({version: request.version + 1, submitted: request.action === "submit", redirect: "/"});
const offline = () => { throw new Error("offline"); };

async function boot({storage = device(), session = {}, network = success, timeout, receipt, now = 10000000} = {}) {
  const timeouts = new Map(), requests = [];
  let next = 0;
  const timer = (cb, delay, interval = false) => {
    timeouts.set(++next, {time: now + delay, cb, interval: interval ? delay : 0});
    return next;
  };
  const advance = async (ms) => {
    const end = now + ms;
    while (true) {
      const [id, t] = [...timeouts].sort((a,b) => a[1].time - b[1].time)[0] || [];
      if (!t || t.time > end) break;
      now = t.time;
      if (t.interval) t.time += t.interval;
      else timeouts.delete(id);
      t.cb();
      await sleep(0);
    }
    now = end;
    await sleep(0);
  };

  const state = {attempt:1,version:0,url:"/work/",responses:{},scratch:{},hints:[],storage_key:secret,...session};
  const input = element({type:"text",name:"g:p",value:""});
  const field = element({dataset:{part:input.name},querySelector:() => input});
  const controls = {".pf-fields":element({disabled:true}),".pf-actions":element({hidden:true}),
    "[data-recovery]":element({hidden:true}),"[data-save-state]":element(), "[data-attempt]":element(),
    "[data-appeal]":element(), "[data-wire=submit]":element(), "[data-wire=save]":element(),
    "[data-wire=retry]":element()};
  const form = element({dataset:{pfWork:"g"},querySelector:k=>controls[k],
    querySelectorAll:k=>({".pf-part":[field],".pf-part [name]":[input],"[data-part]":[field]}[k]||[])});
  const warning = element({hidden:true});
  const clock = timeout && element({dataset:{serverNow:now/1000,deadline:now/1000 + timeout},parentElement:element()});
  const confirm = element({close(){},querySelector:() => element()});
  const page = element({querySelector:k=>({"[name=csrfmiddlewaretoken]":{value:"csrf"},
    "[data-confirm]":confirm,"[data-review]":element({querySelector:()=>element()}),
    "[data-backup-warning]":warning,"[data-deadline]":clock}[k]),
    querySelectorAll:k=>k==="[data-pf-work]"?[form]:[]});
  const doc = element({querySelector:()=>page,createElement:()=>element(),getElementById:id=>{
    if (id==="processor-sessions") return {textContent:JSON.stringify({g:state})};
    if (receipt && id==="processor-received") return {textContent:JSON.stringify(receipt)};
  }});
  const events = element();
  const env = vm.createContext({
    crypto,TextEncoder,TextDecoder,Uint8Array,btoa,atob,AbortController,AbortSignal,Blob,URL,document:doc,
    localStorage:storage,addEventListener:events.addEventListener, Date:{now:()=>now},confirm:()=>true,
    setTimeout:timer,clearTimeout:id=>timeouts.delete(id),setInterval:(cb,ms)=>timer(cb,ms,true),
    clearInterval:id=>timeouts.delete(id),history:{replaceState(){}},
    location:{href:"https://test.invalid/",origin:"https://test.invalid",pathname:"/",search:"",reload(){}},
    fetch:async (url,opts) => {
      const data=opts.body ? JSON.parse(opts.body) : {url};
      requests.push(data);
      return network(data);
    }
  });
  vm.runInContext(recovery,env);
  if (receipt) return;
  vm.runInContext(unit,env);
  await until(()=>!controls[".pf-actions"].hidden);
  return {
    requests, storage, controls, input, field, clock, warning, advance,
    text:()=>controls["[data-save-state]"].textContent,
    type(value){ input.value=value; form.fire("input"); },
    setNetwork(fn){ network=fn; },
    submit(){ form.fire("submit"); },
    online(){ events.fire("online"); },
    async copies(){ return (await vm.runInContext("ProcessorRecovery.open("+JSON.stringify(state.storage_key)+")",env)).copies; },
  };
}

test("connection lost at submit, reconnect retries the same submit, never a draft", async () => {
  const page = await boot({network:offline});
  page.type(sample);
  page.submit();
  await until(()=>page.text().startsWith("Submission not confirmed"));
  assert.equal(page.controls[".pf-fields"].disabled,true);
  page.setNetwork(success);
  page.online();
  await until(()=>page.text()==="Submitted");
  assert.deepEqual(page.requests.map(r=>r.action), ["submit","submit"]);
  assert.deepEqual(page.requests[0],page.requests[1]);
  assert.equal(page.requests[0].responses["g:p"],sample);
  assert.equal(Object.keys(page.storage).length,0);
});

test("unacknowledged submission survives reload, isolated by server identity", async () => {
  const old = await boot({network:offline});
  old.type(sample);
  old.submit();
  await until(()=>old.text().startsWith("Submission not confirmed"));
  await until(async()=> (await old.copies())[0]?.copy.pending?.action==="submit");
  const raw = JSON.stringify(old.storage);
  for (const text of [sample,secret,"csrf","submit","g:p"]) assert(!raw.includes(text));
  const other = await boot({storage:old.storage,session:{storage_key:"another-user-or-form"}});
  assert.equal(other.input.value,"");
  assert.equal(other.requests.length,0);
  const page = await boot({storage:old.storage});
  await until(()=>page.text()==="Submitted");
  assert.deepEqual(page.requests,old.requests);
  assert.equal(Object.keys(old.storage).length,0);
});

test("a receipt on reload clears a lost submit response without a second request", async () => {
  const old=await boot({network:offline});
  old.type(sample);
  old.submit();
  await until(async()=> (await old.copies())[0]?.copy.pending?.action==="submit");
  const page=await boot({storage:old.storage,session:{
    submitted:true,locked:true,last_operation:old.requests[0].operation_id,responses:{"g:p":sample},
  }});
  assert.equal(page.text(),"Submitted");
  assert.equal(page.requests.length,0);
  assert.equal(Object.keys(old.storage).length,0);
});

test("a lost retry acknowledgement cannot copy prior answers into the next attempt",async()=>{
  const first=await boot({network:offline,session:{
    submitted:true,locked:true,retry:true,responses:{"g:p":sample},
  }});
  first.controls["[data-wire=retry]"].fire("click");
  await until(async()=> (await first.copies())[0]?.copy.pending?.action==="retry");
  const next=await boot({storage:first.storage,session:{attempt:2,last_operation:first.requests[0].operation_id}});
  assert.equal(next.input.value,"");
  assert.equal(next.requests.length,0);
  assert.equal(Object.keys(next.storage).length,0);
});

test("an altered ciphertext is not applied or sent",async()=>{
  const old=await boot({network:offline});
  old.type(sample);
  await until(()=>Object.keys(old.storage).length===1);
  const [key]=Object.keys(old.storage);
  const [expiry,iv,text]=old.storage[key].split(".");
  old.storage[key]=[expiry,iv,(text[0]==="A"?"B":"A")+text.slice(1)].join(".");
  const page=await boot({storage:old.storage});
  assert.equal(page.input.value,"");
  assert.equal(page.requests.length,0);
});

test("lost save acknowledgement then edit and submit uses latest answer and right version", async () => {
  const page = await boot({network:offline});
  page.type("old"); await page.advance(700);
  assert.equal(page.requests[0].version,0);
  page.type(sample);
  page.setNetwork(success);
  page.submit();
  await until(()=>page.text()==="Submitted");
  assert.deepEqual(page.requests.map(r=>r.action),["save","save","submit"]);
  assert.deepEqual(page.requests[0],page.requests[1]);
  assert.equal(page.requests[2].version,1);
  assert.equal(page.requests[2].responses["g:p"],sample);
});

test("reload reconciles the acknowledged save without resending it or losing later edits", async () => {
  const old=await boot({network:offline});
  old.type("old"); await old.advance(700); old.type(sample);
  await until(async()=> (await old.copies())[0]?.copy.responses["g:p"]===sample);
  const page=await boot({storage:old.storage,session:{version:1,last_operation:old.requests[0].operation_id,
    responses:{"g:p":"old"}}});
  await until(()=>page.text()==="Saved");
  assert.equal(page.input.value,sample);
  assert.equal(page.requests.length,1);
  assert.equal(page.requests[0].version,1);
  assert.equal(page.requests[0].responses["g:p"],sample);
});

test("conflicting tab preserves both copies and does not overwrite newer server work", async () => {
  const first=await boot({network:()=>response({error:"Conflict"},409)});
  first.type(sample);
  await first.advance(700);
  assert.equal(first.text(),"Conflict");
  assert.equal(first.controls["[data-recovery]"].hidden,false);
  await until(()=>Object.keys(first.storage).length>0);
  await sleep(20);
  const current=await boot({storage:first.storage,session:{version:1,responses:{"g:p":"other tab"}}});
  assert.equal(current.requests.length,0);
  assert.equal(current.input.value,"other tab");
  assert.equal(current.controls["[data-recovery]"].hidden,false);
  const details=current.controls["[data-recovery]"].children[0];
  assert(details.children[2].value.includes(sample));
  details.children.find(item=>item.textContent==="Restore this draft").fire("click");
  await until(()=>current.requests.length===1 && current.text()==="Saved");
  assert.equal(current.input.value,sample);
  assert.equal(current.requests[0].action,"save");
  assert.equal(current.requests[0].version,1);
  assert.equal(current.requests[0].responses["g:p"],sample);
  assert.equal(Object.keys(first.storage).length,0);
});

test("a validation error stays visible until an edit and does not cause background writes",async()=>{
  const page=await boot({network:()=>response({error:"Check your answers"},400)});
  page.type(sample);
  page.submit();
  await until(()=>page.text()==="Check your answers");
  await page.advance(10000);
  assert.equal(page.requests.length,1);
  assert.equal(page.controls[".pf-fields"].disabled,false);
  page.setNetwork(success);
  page.type("new answer");
  await page.advance(700);
  assert.equal(page.requests.length,2);
  assert.equal(page.text(),"Saved");
});

test("storage quota and conflicting tabs leave a copyable answer before reload",async()=>{
  const storage=device();
  Object.defineProperty(storage,"setItem",{value(){throw Error("Quota exceeded");}});
  const page=await boot({storage,network:()=>response({error:"Conflict"},409)});
  page.type(sample);
  await page.advance(700);
  const panel=page.controls["[data-recovery]"];
  await until(()=>panel.children.length===2);
  assert.equal(page.warning.hidden,false);
  assert(panel.children[1].children[2].value.includes(sample));
  assert.equal(panel.children[1].open,true);
});

test("draft expires and assessment receipt wipes only confirmed form", async () => {
  const page=await boot({network:offline});
  page.type(sample);
  await until(()=>Object.keys(page.storage).length===1);
  const b=await boot({storage:page.storage,session:{storage_key:"another-form"}});
  b.type(sample);
  await until(()=>Object.keys(page.storage).length===2);
  await boot({storage:page.storage,receipt:[secret]});
  await until(()=>Object.keys(page.storage).length===1);
  assert.equal((await b.copies()).length,1);
  await boot({storage:page.storage,now:10000000+86400001});
  assert.equal(Object.keys(page.storage).length,0);
});

test("unavailable device storage warns but does not prevent submission",async()=>{
  const page=await boot({storage:null});
  assert.equal(page.warning.hidden,false);
  page.type(sample);
  page.submit();
  await until(()=>page.text()==="Submitted");
});

test("continuous typing for last 30 seconds cannot starve saves",async()=>{
  const page=await boot({timeout:30});
  for(let index=1;index<=100;index++){
    page.type(String(index));
    await page.advance(300);
  }
  assert(page.requests.length>=12);
  assert.equal(page.requests.at(-1).responses["g:p"],"100");
  assert.equal(page.controls[".pf-fields"].disabled,true);
  assert.equal(page.clock.textContent,"Time ended.");
});

test("AI result unlocks review without a page reload or leaking raw data",async()=>{
  const page=await boot({session:{locked:true,submitted:true,result:{pending:true,checking:true},status_url:"/status/"},
    network:()=>response({result:{pending:false,checking:false,score:0,points:1,
      parts:{"g:p":{score:0,feedback:"<img onerror=void> Explain this step."}}},retry:true,appeal_url:"/review/"})});
  assert.match(page.text(),/Checking/);
  await page.advance(4100);
  assert.equal(page.text(),"0/1 marks");
  assert.equal(page.field.children[0].children[1]," <img onerror=void> Explain this step.");
  assert.equal(page.controls["[data-appeal]"].hidden,false);
  await page.advance(8000);
  assert.equal(page.requests.length,1);
});
