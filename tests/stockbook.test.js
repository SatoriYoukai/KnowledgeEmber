"use strict";
// Run from a clean checkout with node --test tests/stockbook.test.js. No browser or package installation.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createHash } = require("node:crypto");
const html = fs.readFileSync(path.join(__dirname,"../examples/stockbook/index.html"),"utf8").replace(/\r\n/g,"\n");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const column = '<meta name="ke-stock-column" content="">';
const scriptHash = source => createHash("sha256").update(source,"utf8").digest("base64");
const allText = node => node.textContent;

// Pure arithmetic and file-format tests run the exact inline code without initialising the view.
const logic = {};
vm.runInNewContext(script.replace("try { launch(); }",
  "globalThis.api={sample,calculate,encode,decode,number,columnName,checkCode}; try {}"),logic);
const { sample,calculate,encode,decode,number,columnName,checkCode }=logic.api;

function openPage(source=html) {
  const nodes = new Map(),events = new Map(),jobs=[],downloads=[],revoked=[],dialogs=[];
  let accept=true,prints=0,focus="";
  const pageScript = source.match(/<script>([\s\S]*?)<\/script>/)[1];
  assert.ok(source.includes("script-src 'sha256-"+scriptHash(pageScript)+"'"));
  class Element {
    constructor(tag) {
      this.tagName=tag.toUpperCase(); this.events={}; this.children=[];this.attrs={};this.files=[];
      this.value="";this.hidden=false;this.disabled=false;this._text="";
    }
    set id(value) {this._id=value; nodes.set(value,this);}
    get id() {return this._id;}
    get textContent() {return this._text+this.children.map(allText).join("");}
    set textContent(value) {this._text=String(value); for(const n of [...this.children])n.remove();}
    appendChild(node) {node.parent=this;this.children.push(node);return node;}
    remove() {
      if(this.parent)this.parent.children=this.parent.children.filter(child=>child!==this);
      for (const n of [...this.children]) n.remove();
      if(this.id) nodes.delete(this.id);
    }
    setAttribute(k,v) {this.attrs[k]=v;}
    removeAttribute(k) {delete this.attrs[k];}
    addEventListener(k,fn) {this.events[k]=fn;}
    focus(){focus=this.id;}
    dispatch(k){this.events[k]?.({target:this});}
    click(){
      if (this.disabled) return;
      if (this.tagName==="A") downloads.at(-1).name=this.download;
      this.dispatch("click");
    }
  }
  for(const [full,tag,id] of source.matchAll(/<(\w+)\b[^<>]*?\sid="([^"]+)"[^<>]*>/g)) {
    assert.ok(!nodes.has(id),"duplicate static id "+id);
    const element=new Element(tag);
    element.id=id;
    element.hidden=/\shidden\b/.test(full);
  }
  const get=id=>nodes.get(id);
  const document={
    body:new Element("body"),getElementById:get,createElement:tag=>new Element(tag),
    querySelector(selector) {
      assert.equal(selector,'meta[name="ke-stock-column"]');
      return {content:source.match(/<meta name="ke-stock-column" content="([^"]*)">/)[1]};
    }
  };
  class FileReader {
    readAsText(file,encoding) {
      assert.equal(encoding,"UTF-8");this.readyState=1;
      jobs.push(()=>{if(this.readyState!==1)return;this.readyState=2;this.result=file.text;file.fail?this.onerror():this.onload();});
    }
    abort() {this.readyState=2;}
  }
  const window={
    addEventListener:(key,fn)=>events.set(key,fn),setTimeout:fn=>fn(),print:()=>prints++,
    confirm:message=>{dialogs.push(message);return accept;}
  };
  const URL={
    createObjectURL(blob){downloads.push({blob});return "blob:local-"+downloads.length;},
    revokeObjectURL(url){revoked.push(url);}
  };
  vm.runInNewContext(pageScript,{document,window,URL,Blob,FileReader},{timeout:1500});
  const fill=(id,value)=>{
    const n=get(id);assert.ok(n,"field "+id);n.value=String(value);
    n.dispatch(n.tagName==="SELECT"?"change":"input");
  };
  const click=id=>get(id).click();
  function upload(text,options={}) {
    get("file").files=[{text,size:Buffer.byteLength(text),...options}];
    get("file").dispatch("change");
    if (!options.delay) while (jobs.length) jobs.shift()();
  }
  return {
    get,fill,click,upload,events,jobs,downloads,revoked,dialogs,
    text:id=>get(id).textContent,confirm:value=>{accept=value;},focused:()=>focus,prints:()=>prints,
    json:()=>downloads.at(-1).blob.text()
  };
}

test("portable HTML binds one script by hash and offers a usable no-script paper workflow",()=>{
  assert.equal(html.split(column).length,2);
  assert.equal((html.match(/<script\b/g)||[]).length,1);
  assert.ok(html.includes("script-src 'sha256-"+scriptHash(script)+"'"));
  for(const directive of ["default-src 'none'","connect-src 'none'","form-action 'none'","base-uri 'none'"])
    assert.ok(html.includes(directive));
  assert.doesNotMatch(html.replace(script,""),/\b(?:src|href|action|srcset)\s*=|@import\b|\burl\(|\son\w+=/i);
  assert.doesNotMatch(script,/\b(?:fetch|WebSocket|XMLHttpRequest|localStorage|sessionStorage|indexedDB|cookie|sendBeacon|innerHTML|eval|outerHTML|insertAdjacentHTML|history)\b/);
  assert.ok(html.includes('name="viewport"'));
  assert.match(html,/@media\(max-width:550px\)[\s\S]*?repeat\(2,minmax\(0,1fr\)\)/);
  assert.match(html,/@media\(max-width:340px\)[\s\S]*?minmax\(0,1fr\)/);
  assert.match(html,/overflow-wrap:anywhere/);
  assert.match(html,/@media print[\s\S]*?#workspace[\s\S]*?display:none!important/);
  assert.match(html,/<div id="workspace" hidden>/);
  assert.match(html,/<section id="paper" aria-labelledby="paperTitle">/);
  const fallback=html.split('<section id="paper"')[1].split("</section>")[0];
  assert.match(fallback,/交接单/);
  assert.match(fallback,/实点.*差额/);
  assert.match(fallback,/5 整天/);
  assert.match(fallback,/份数 × 每份/);
  assert.equal((fallback.match(/<td><\/td>/g)||[]).length,36);
  for(const input of html.match(/<input\b[^>]+>/g)) assert.match(input,/autocomplete="off"/);
});

test("exact handoff, integer boundaries, overflow and overdrawn intermediate rows",()=>{
  const book=sample(""), calc=()=>calculate(book,"");
  const a=calc();
  assert.deepEqual([...a.lines.map(t=>t.balance)],[42,34]);
  assert.deepEqual([a.balance,a.usable,a.days,a.rest,a.difference],[34,30,5,0,null]);
  book.actual="0";assert.equal(calc().difference,-34);
  book.actual="39";assert.equal(calc().difference,5);
  book.actual="34";assert.equal(calc().difference,0);
  book.actual="";book.daily="0";assert.equal(calc().days,null);
  book.daily="";assert.equal(calc().days,null);
  book.daily="7";assert.deepEqual([calc().days,calc().rest],[4,2]);
  book.reserve="";assert.equal(calc().usable,null);assert.equal(calc().days,null);
  book.reserve="34";assert.equal(calc().days,0);
  book.reserve="35";assert.throws(calc,/预留超过/);
  book.reserve="0";book.opening="5";book.rows.reverse();assert.throws(calc,/第 1 笔发出超过/);
  book.rows=book.rows.slice(1);book.opening="999999999";assert.throws(calc,/结存超过/);
  book.opening="0";book.rows[0].packs="999999999";book.rows[0].each="999999999";assert.throws(calc,/数量超过/);
  book.rows[0].each="1";assert.equal(calc().balance,999999999);
  book.rows[0].packs="0";assert.throws(calc,/份数/);
  book.rows[0].packs="1";book.rows[0].each="0";assert.throws(calc,/每份/);
  assert.equal(number(" １２３ ","","",0),123);
  for (const value of ["1.0","1.5","1e7","0x10","-1","−1","+1","","1,000","1 000","１．２","0000000001","9007199254740993",1,null]){
    assert.throws(()=>number(value,"","测试",0));
  }
});

test("a hundred rows never round a total and a 101st cannot be imported",()=>{
  const b=sample("");b.opening="0";b.reserve="0";b.daily="3";
  b.rows=Array.from({length:100},(_,i)=>({...sample("").rows[i%2],packs:"999999999",each:"1"}));
  const r=calculate(b,"");
  assert.equal(BigInt(r.received),50n*999999999n);
  assert.equal(r.received,r.issued);
  assert.equal(r.days,0);
  const text=encode(r,"",false).text;
  assert.ok(Buffer.byteLength(text)<131072);
  assert.equal(decode(text,"").book.rows.length,100);
  b.rows.push(b.rows[0]);
  assert.throws(()=>calculate(b,""),/最多/);
});

test("a second person can redo 300 deterministic examples using exact integer arithmetic",()=>{
  let seed=42373;
  const next=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed;};
  for(let i=0;i<300;i++) {
    const b=sample("");const n=next()%850000000, packs=next()%1000+1,each=next()%10000+1;
    const issued=1+next()%(n+packs*each);
    const count=n+packs*each-issued;
    const reserve=next()%(count+1),daily=1+next()%1000000;
    b.opening=String(n);b.rows[0].packs=String(packs);b.rows[0].each=String(each);
    b.rows[1].packs=String(issued);b.reserve=String(reserve);b.daily=String(daily);
    const r=calculate(b,"");
    const exact=BigInt(n)+BigInt(packs)*BigInt(each)-BigInt(issued)-BigInt(reserve);
    assert.equal(BigInt(r.days),exact/BigInt(daily));
    assert.equal(BigInt(r.rest),exact%BigInt(daily));
    assert.equal(r.days*daily+r.rest+reserve,r.balance);
  }
});

test("blank form, custom ledger, print and correction of a superseded stock count",async()=>{
  const page=openPage();
  const {click,fill,get,text}=page;
  assert.equal(get("workspace").hidden,false);assert.equal(get("sheet").hidden,true);
  click("print");assert.equal(page.prints(),1);
  for(const [id,v] of Object.entries({item:"标签",unit:"张",place:"甲",start:"8点",opening:"1",reserve:"0",daily:"2"}))fill(id,v);
  click("addIn");fill("r0-time","9点");fill("r0-packs","2");fill("r0-each","5");
  click("addOut");fill("r1-time","10点");fill("r1-packs","4");
  assert.equal(text("balance"),"7 张");
  assert.equal(text("days"),"3 天");
  fill("actual","7");assert.equal(text("difference"),"0 张");
  fill("daily","3");assert.equal(get("recount").hidden,true);assert.equal(text("days"),"2 天");
  fill("r1-packs","2");assert.equal(get("recount").hidden,false);assert.equal(text("stamp"),"—");
  click("save");assert.equal(page.downloads.length,0);assert.equal(page.focused(),"actual");
  click("recount");assert.equal(text("balance"),"9 张");assert.equal(text("difference"),"-2 张");
  assert.match(text("sheet"),/有差异/);
  click("print");assert.equal(page.prints(),2);
  click("save");assert.equal(JSON.parse(await page.json()).data.training,false);
  fill("r1-packs","-8");click("print");assert.equal(page.prints(),2);
  assert.doesNotMatch(text("sheet"),/结存 9/);
  page.confirm(false);get("journal").children[1].children[0].children[1].click();
  assert.equal(get("journal").children.length,2);
  page.confirm(true);get("journal").children[1].children[0].children[1].click();
  fill("actual","");assert.equal(text("balance"),"11 张");
});

test("two-window handoff, one-line column change, readback and rollback without discarding a column",async()=>{
  const a=openPage(); a.click("demo");
  assert.equal(a.text("balance"),"34 张");
  assert.equal(a.text("usable"),"30 张");
  assert.equal(a.text("days"),"5 天");
  assert.equal(a.text("difference"),"未实点");
  assert.match(a.text("sheet"),/虚构演示/);
  const firstCode=a.text("stamp");
  a.click("save");
  const file=await a.json();
  assert.equal(a.downloads[0].blob.type,"application/json;charset=utf-8");
  assert.match(a.downloads[0].name,/^KE-demo-stockbook-[A-F0-9]{8}-\d+\.json$/);
  assert.doesNotMatch(a.downloads[0].name,/练习纸|甲架/);
  assert.equal(a.revoked.length,1);
  const b=openPage();b.upload(file);
  assert.equal(b.text("stamp"),firstCode);
  assert.equal(b.get("actual").value,"");b.fill("actual","33");
  assert.equal(b.text("difference"),"-1 张");assert.notEqual(b.text("stamp"),firstCode);
  const edited=html.replace(column,'<meta name="ke-stock-column" content="箱号">');
  const c=openPage(edited);
  c.click("test");assert.match(c.text("testResult"),/自检通过.*箱号/);
  c.click("demo");assert.equal(c.get("r0-extra").value,"A1");assert.equal(c.get("r1-extra").value,"A2");
  c.upload(file);assert.equal(c.get("r0-extra").value,"");assert.equal(c.text("balance"),"34 张");
  assert.match(c.text("message"),/新增栏/);assert.notEqual(c.text("stamp"),firstCode);
  c.fill("r0-extra","C9"); c.click("save");
  const extended=await c.json(),d=openPage(edited);d.upload(extended);
  assert.equal(d.get("r0-extra").value,"C9");assert.match(d.text("sheet"),/箱号.*C9/);
  assert.equal(d.text("stamp"),c.text("stamp"));
  const prior=b.text("stamp");b.upload(extended);
  assert.equal(b.text("stamp"),prior);assert.match(b.text("message"),/箱号/);
  b.upload(file);assert.equal(b.text("stamp"),firstCode);
  assert.equal(b.get("r0-extra"),undefined);
});

test("a bad file, a delayed read or a cancelled replacement never overwrites work",async()=>{
  const page=openPage();page.click("demo");page.click("save");
  const file=await page.json();
  const code=page.text("stamp");
  for(const v of ["{","[]","null",file.replace('"32"','"30"'),file.replace('"format":','"format":42,"format":'),
      file.replace('"book":','"other":"ignore","book":'),file.replace('练习纸','<svg onload=bad>'),"a".repeat(131073)]) {
    page.upload(v);
    assert.equal(page.text("stamp"),code);
    assert.equal(page.get("message").className,"error");
  }
  page.upload(file,{fail:true});assert.equal(page.text("stamp"),code);
  page.upload(file,{delay:true});page.fill("actual","27");page.jobs.shift()();
  assert.equal(page.get("actual").value,"27");assert.match(page.text("message"),/取消读入/);
  page.confirm(false);page.click("demo");page.click("clear");page.upload(file);
  assert.equal(page.dialogs.length,3);assert.equal(page.get("actual").value,"27");
  page.confirm(true);page.upload(file,{delay:true});page.click("clear");page.jobs.shift()();
  assert.equal(page.get("actual").value,"");assert.equal(page.get("journal").children.length,0);
  assert.equal(page.get("training").hidden,true);
  assert.doesNotMatch(page.text("sheet"),/练习纸/);
});

test("formula prefixes, invisible controls, excessive text, malformed rows and forged fields are rejected",()=>{
  for(const dangerous of ["=SUM(A1)","  +42","-1","@foo","\t=1","＋1","＝1","＠SUM","－41","\u200b=1","A\n=1","A\t@foo","A\u202eB","<script>","文".repeat(33)]) {
    const b=sample("");b.rows[0].note=dangerous;
    assert.throws(()=>calculate(b,""));
  }
  assert.throws(()=>columnName("数量"));
  assert.throws(()=>columnName("@姓名"));
  const b=sample("");b.rows[0].kind="hack";
  assert.throws(()=>calculate(b,""));
  const forged={format:"KE-stockbook-1",column:"",training:false,book:sample("")};
  forged.book.rows[0].extra="丢列";
  const text=JSON.stringify({data:forged,code:checkCode(JSON.stringify(forged))},null,2);
  assert.throws(()=>decode(text,""),/附加栏/);
  const broken=openPage(html.replace(column,'<meta name="ke-stock-column" content="收发">'));
  assert.equal(broken.get("workspace").hidden,true);assert.match(broken.text("fallback"),/纸笔/);
});

test("close warning, clearing and returning from browser history remove data from the live page",()=>{
  const page=openPage();let warnings=0;
  const evt={preventDefault(){warnings++;}};
  page.events.get("beforeunload")(evt); assert.equal(warnings,0);
  page.click("demo");page.events.get("beforeunload")(evt);assert.equal(warnings,1);
  page.events.get("pagehide")({});page.events.get("pageshow")({persisted:true});
  assert.equal(page.get("item").value,"");assert.equal(page.get("journal").children.length,0);
  assert.equal(page.text("stamp"),"—");
  page.events.get("beforeunload")(evt);assert.equal(warnings,1);
});
