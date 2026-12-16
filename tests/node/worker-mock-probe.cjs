const vm=require('node:vm'),fs=require('node:fs'),crypto=require('node:crypto'),a=require('node:assert/strict');
const src=fs.readFileSync('src/lv24_seo/crawl/render_worker.mjs','utf8');
const frame=x=>{const b=Buffer.from(JSON.stringify(x)),h=Buffer.alloc(4);h.writeUInt32BE(b.length);return Buffer.concat([h,b])};
async function run(mode){
let launches=[],closed=0,contexts=0,out=[],route,events={},root='https://fixture.invalid/',body='<html>fixture</html>';
let input=frame({version:1,kind:mode==='badAck'?'wrong':'start'}),offset=0;
const context=vm.createContext({Buffer,process:{argv:['node','worker',root]}});
const page={on:(n,f)=>events[n]=f,mainFrame:()=>page,url:()=>root,content:async()=>body,goto:async()=>{if(mode==='refuse')events.crash()}};
const browser={version:()=>mode==='badBrowser'?'wrong':'159.0.8154.6',close:async()=>closed++,newContext:async opt=>{contexts++;a.equal(opt.serviceWorkers,'block');a.equal(opt.acceptDownloads,false);return{routeWebSocket:async()=>{},newPage:async()=>page,on:()=>{},route:async(_,f)=>route=f,close:async()=>{}}}};
const req=n=>{if(n==='playwright/package.json')return{version:mode==='badPackage'?'wrong':'1.65.1'};a.equal(n,'playwright');return{chromium:{launch:async o=>{launches.push(JSON.parse(JSON.stringify(o)));if(mode==='launchFail')throw Error('synthetic launch failure');return browser}}}};
const mods={'node:module':{createRequire:p=>{a.equal(p,'/runtime/package.json');return req}},'node:fs':{readSync:(fd,b,o,n)=>{a.equal(fd,0);let k=Math.min(n,input.length-offset);input.copy(b,o,offset,offset+k);offset+=k;return k},writeSync:(fd,b,o,n)=>{a.equal(fd,1);out.push(Buffer.from(b.subarray(o,o+n)));return n},readlinkSync:p=>p.endsWith('/net')?'net:[2]':'pid:[3]'},'node:crypto':{createHash:crypto.createHash}};
let m=new vm.SourceTextModule(src,{context});await m.link(n=>{a.ok(Object.hasOwn(mods,n));let v=mods[n];return new vm.SyntheticModule(Object.keys(v),function(){for(let k of Object.keys(v))this.setExport(k,v[k])},{context})});
let err;try{await m.evaluate({timeout:1000})}catch(e){err=e}
a.equal(!!err,mode!=='ok');a.equal(launches.length,mode==='badPackage'?0:1);
if(launches.length)a.deepEqual(launches[0],{headless:true,chromiumSandbox:true,timeout:8000,args:['--disable-gpu','--disable-gpu-compositing']});
a.equal(closed,['badPackage','launchFail'].includes(mode)?0:1);
a.equal(contexts,['ok','refuse'].includes(mode)?1:0);
let bytes=Buffer.concat(out),frames=[];while(bytes.length){let n=bytes.readUInt32BE();frames.push(bytes.subarray(4,4+n));bytes=bytes.subarray(4+n)}
a.equal(frames.length,mode==='ok'?3:['badAck','refuse'].includes(mode)?1:0);
if(mode==='ok'){let r=JSON.parse(frames[1]);a.equal(r.kind,'result');a.equal(r.sha256,crypto.createHash('sha256').update(body).digest('hex'));a.equal(frames[2].toString(),body)}
console.log('PASS '+mode);
}
(async()=>{for(const m of ['ok','badPackage','launchFail','badBrowser','badAck','refuse'])await run(m);console.log('WORKER_MOCK_PASS 6/6 source_sha256='+crypto.createHash('sha256').update(src).digest('hex'))})().catch(e=>{console.error(e);process.exitCode=1});