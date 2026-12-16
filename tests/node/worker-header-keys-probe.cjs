const vm = require('node:vm');
const fs = require('node:fs');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const src = fs.readFileSync(process.argv[2] ?? 'src/lv24_seo/crawl/render_worker.mjs', 'utf8');
const root = 'https://fixture.invalid/';
const body = '<html>fixture</html>';
const csp = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-src 'none'; worker-src 'none'; connect-src 'none'; object-src 'none'";
const good = {'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Security-Policy':csp};
function frameRaw(x) {const b=Buffer.from(x);const h=Buffer.alloc(4);h.writeUInt32BE(b.length);return Buffer.concat([h,b]);}
async function run(headers, responsePatch = {}, chunk = Infinity, kind = 'document', wire = x => x, encode = frameRaw) {
  const response={version:1,id:1,reason:'approved',response:{headers,body_base64:Buffer.from(body).toString('base64')},...responsePatch};
  const input=Buffer.concat([frameRaw(JSON.stringify({version:1,kind:'start'})),encode(wire(JSON.stringify(response)))]);
  let offset=0, route, fulfilled=0, aborted=0, closed=0, contextClosed=0;
  const out=[];
  const ctx=vm.createContext({Buffer,process:{argv:['node','worker',root]}});
  const page={on(){},mainFrame(){return page},url(){return root},content:async()=>body,
    goto:async()=>route({request:()=>({method:()=> 'GET',url:()=>kind==='document'?root:root+'asset',resourceType:()=>kind,frame:()=>page,isNavigationRequest:()=>kind==='document'}),fulfill:async({status,body:bytes})=>{assert.equal(status,200);assert.deepEqual(bytes,Buffer.from(response.response.body_base64,'base64'));fulfilled++},abort:async()=>{aborted++}})};
  const browser={version:()=> '159.0.8154.6',close:async()=>{closed++},newContext:async()=>({routeWebSocket:async()=>{},newPage:async()=>page,on(){},route:async(_,f)=>{route=f},close:async()=>{contextClosed++}})};
  const modules={'node:module':{createRequire:()=>n=>n==='playwright/package.json'?{version:'1.65.1'}:{chromium:{launch:async()=>browser}}},'node:fs':{readSync:(fd,b,o,n)=>{const k=Math.min(n,input.length-offset,chunk);input.copy(b,o,offset,offset+k);offset+=k;return k},writeSync:(fd,b,o,n)=>{const k=Math.min(n,chunk);out.push(Buffer.from(b.subarray(o,o+k)));return k},readlinkSync:p=>p.endsWith('/net')?'net:[2]':'pid:[3]'},'node:crypto':{createHash:crypto.createHash}};
  const m=new vm.SourceTextModule(src,{context:ctx});
  await m.link(n=>{assert.ok(Object.hasOwn(modules,n));const v=modules[n];return new vm.SyntheticModule(Object.keys(v),function(){for(const k of Object.keys(v))this.setExport(k,v[k])},{context:ctx});});
  let rejected=false;try{await m.evaluate({timeout:1000})}catch{rejected=true}
  assert.equal(closed,1);assert.equal(contextClosed,1);
  let bytes=Buffer.concat(out),frames=[];while(bytes.length){const n=bytes.readUInt32BE();frames.push(bytes.subarray(4,4+n));bytes=bytes.subarray(4+n)}
  const result=frames.length===4 && JSON.parse(frames[2]).kind==='result';
  return {fulfilled,aborted,rejected,result};
}
(async()=>{
  const cases=[['canonical',good,true],['reordered',Object.fromEntries(Object.entries(good).reverse()),true],['missing CSP',Object.fromEntries(Object.entries(good).filter(([k])=>k!=='Content-Security-Policy')),false],['unexpected header',{...good,'Extra':'x'},false],['joined cache+CSP',{'Cache-Control,Content-Security-Policy':'x','Content-Type':'text/html','X-Content-Type-Options':'nosniff'},false],['joined content+X',{'Cache-Control':'no-store','Content-Security-Policy':"default-src 'none'",'Content-Type,X-Content-Type-Options':'x'},false],['all joined',{'Cache-Control,Content-Security-Policy,Content-Type,X-Content-Type-Options':'x'},false],['non-string',{...good,'Cache-Control':1},false]];
  const payload = n => ({response:{headers:good,body_base64:Buffer.alloc(n,65).toString('base64')}});
  cases.push(['fragmented IO',good,true,{},3],['max resource bytes',good,true,payload(500000)],['resource over limit',good,false,payload(500001)],['empty resource',good,false,payload(0)],['noncanonical base64',good,false,{response:{headers:good,body_base64:'QQ'}}]);
  cases.push(
    ['wrong document MIME',{...good,'Content-Type':'application/javascript; charset=utf-8'},false],
    ['missing UTF-8 charset',{...good,'Content-Type':'text/html'},false],
    ['wrong cache policy',{...good,'Cache-Control':'public'},false],
    ['wrong nosniff policy',{...good,'X-Content-Type-Options':''},false],
    ['empty CSP',{...good,'Content-Security-Policy':''},false],
    ['changed CSP',{...good,'Content-Security-Policy':"default-src 'self'"},false],
    ['script MIME application',{...good,'Content-Type':'application/javascript; charset=utf-8'},true,{},Infinity,'script'],
    ['script MIME text',{...good,'Content-Type':'text/javascript; charset=utf-8'},true,{},Infinity,'script'],
    ['stylesheet MIME',{...good,'Content-Type':'text/css; charset=utf-8'},true,{},Infinity,'stylesheet'],
    ['script MIME in stylesheet',{...good,'Content-Type':'text/javascript; charset=utf-8'},false,{},Infinity,'stylesheet'],
    ['unexpected resource kind',good,false,{},Infinity,'image']
  );
  cases.push(
    ['duplicate version',good,false,{},Infinity,'document',x=>x.replace('"version":1','"version":0,"version":1')],
    ['duplicate response id',good,false,{},Infinity,'document',x=>x.replace('"id":1','"id":2,"id":1')],
    ['duplicate header',good,false,{},Infinity,'document',x=>x.replace('"Cache-Control":"no-store"','"Cache-Control":"public","Cache-Control":"no-store"')],
    ['duplicate body',good,false,{},Infinity,'document',x=>x.replace('"body_base64":','"body_base64":"QQ==","body_base64":')],
    ['noncanonical version number',good,false,{},Infinity,'document',x=>x.replace('"version":1','"version":1.0')],
    ['noncanonical whitespace',good,false,{},Infinity,'document',x=>' '+x]
  );
  cases.push(
    ['wrong response id',good,false,{id:2}],
    ['wrong response version',good,false,{version:2}],
    ['nonstring reason',good,false,{reason:1}],
    ['unexpected top-level key',good,false,{extra:1}],
    ['nonapproved reason with body',good,false,{reason:'blocked'}],
    ['explicit refusal',good,false,{reason:'blocked',response:null}],
    ['missing response key',good,false,{response:undefined}],
    ['invalid UTF8',good,false,{},Infinity,'document',x=>Buffer.concat([Buffer.from(x.split('approved')[0]),Buffer.from([255]),Buffer.from(x.split('approved')[1])])],
    ['empty JSON frame',good,false,{},Infinity,'document',x=>''],
    ['truncated JSON',good,false,{},Infinity,'document',x=>x.slice(0,-1)],
    ['oversized frame',good,false,{},Infinity,'document',x=>x+' '.repeat(675000)],
    ['nonobject JSON',good,false,{},Infinity,'document',x=>'[]'],
    ['partial frame header',good,false,{},Infinity,'document',x=>x,x=>frameRaw(x).subarray(0,2)],
    ['partial frame payload',good,false,{},Infinity,'document',x=>x,x=>frameRaw(x).subarray(0,-1)]
  );
  let failures=0;for(const [name,headers,expected,patch,chunk,kind,wire,encode] of cases){let observed;try{observed=await run(headers,patch,chunk,kind,wire,encode)}catch(error){console.log(JSON.stringify({name,expected,pass:false,error:String(error)}));failures++;continue}const ok=expected?observed.fulfilled===1&&observed.aborted===0&&!observed.rejected&&observed.result:observed.fulfilled===0&&observed.aborted===1&&observed.rejected&&!observed.result;console.log(JSON.stringify({name,expected,observed,pass:ok}));if(!ok)failures++;}console.log(`${cases.length-failures}/${cases.length} PASS`);process.exitCode=failures?1:0;
})().catch(e=>{console.error(e);process.exitCode=1});
