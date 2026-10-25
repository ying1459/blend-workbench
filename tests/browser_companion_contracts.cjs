/* Local extension contracts with an in-memory Chrome/runtime mailbox. No browser or site access. */
const {test}=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
function fixture(){
  let listener,closed;const session={},local={},calls=[],messages=[],control={},responses={};
  const area=data=>({get:async key=>key===null?{...data}:{[key]:data[key]},set:async value=>Object.assign(data,value),remove:async keys=>{for(const k of [].concat(keys))delete data[k];}});
  const chrome={storage:{session:area(session),local:area(local)},runtime:{id:'a'.repeat(32),getURL:p=>'chrome-extension://'+'a'.repeat(32)+'/'+p,onMessage:{addListener:fn=>listener=fn}},
    scripting:{executeScript:async()=>{}},tabs:{sendMessage:async(id,m)=>{messages.push(m);return {ok:true};},onRemoved:{addListener:fn=>closed=fn}}};
  const state={status:'RUNNING'};
  const fetch=async(url,o)=>{calls.push({path:new URL(url).pathname,data:JSON.parse(o.body)});const ok=!o.headers.Authorization.includes('invalid');return {ok,json:async()=>{if(control.beforeReply)await control.beforeReply(url);return ok?(responses[new URL(url).pathname]||(url.endsWith('/state')?state:{ok:true,version:2})):{error:'invalid pair'};}};};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../blend_workbench/browser_companion/background.js'),'utf8'),{chrome,fetch,URL,URLSearchParams,AbortSignal,TextEncoder,crypto:require('node:crypto').webcrypto});
  const popup={url:chrome.runtime.getURL('popup.html')};
  const send=(m,sender=popup)=>new Promise(resolve=>listener({...(sender.tab?{binding_id:'fixture-tab'}:{}),...m},sender,resolve));
  session.pair={base:'http://127.0.0.1:12345',token:'valid-token'};
  const binding={tab:'fixture-tab',service:'RUNNINGHUB',url:'https://www.runninghub.ai/workflow/original',kind:'IMAGE',auto:false};
  binding.page_key=require('node:crypto').createHash('sha256').update(binding.url).digest('hex');
  session['tab:7']=binding;
  const page={tab:{id:7},url:binding.url,frameId:0};
  return {session,calls,messages,state,binding,page,send,closed,control,responses};
}
test('invalid pairing preserves working connection',async()=>{const f=fixture();const before=f.session.pair;const r=await f.send({op:'pair',value:'http://127.0.0.1:23456/#token=invalid'+'x'.repeat(40)});assert.ok(r.error);assert.equal(f.session.pair,before);});
test('new verified pairing discards stale bindings, not site data',async()=>{const f=fixture();f.session['job:fixture-tab']={id:'old'};const r=await f.send({op:'pair',value:'http://127.0.0.1:23456/#token='+'b'.repeat(40)});assert.ok(!r.error);assert.ok(!f.session['tab:7']);assert.ok(!f.session['job:fixture-tab']);assert.equal(f.messages[0].op,'disconnect');});
test('same-origin navigation blocks claiming and submitting',async()=>{const f=fixture(),page='https://www.runninghub.ai/workflow/different';for(const message of [{op:'request',path:'/poll'},{op:'request',path:'/event',data:{status:'SUBMITTING'}}]){const r=await f.send({...message,page},f.page);assert.ok(r.error);}assert.equal(f.calls.length,0);const r=await f.send({op:'request',path:'/state',page,data:{id:'job',lease:'lease'}},f.page);assert.equal(r.page_changed,true);});
test('explicit result transfer remains possible on result page',async()=>{const f=fixture();const r=await f.send({op:'request',path:'/asset/abort',page:'https://www.runninghub.ai/result/1',data:{id:'job',lease:'lease'}},f.page);assert.ok(!r.error);assert.equal(f.calls[0].path,'/asset/abort');});
test('rebinding same live job retains claim; different page rejected',async()=>{const f=fixture();f.session['job:fixture-tab']={id:'job',lease:'lease'};let r=await f.send({op:'bind',tabId:7,url:f.binding.url,service:'RUNNINGHUB',kind:'IMAGE'});assert.ok(!r.error);assert.equal(f.session['tab:7'].tab,'fixture-tab');r=await f.send({op:'bind',tabId:7,url:'https://www.runninghub.ai/workflow/other',service:'RUNNINGHUB',kind:'IMAGE'});assert.ok(r.error);assert.equal(f.session['tab:7'].tab,'fixture-tab');});
test('unbind informs Blender before removing local association',async()=>{const f=fixture();await f.send({op:'unbind',tabId:7});assert.equal(f.calls[0].path,'/disconnect');assert.equal(f.calls[0].data.tab,'fixture-tab');assert.ok(!f.session['tab:7']);});
test('query and hash navigation are different page identities',async()=>{for(const tail of ['?workflow=other','#/other']){const f=fixture();const r=await f.send({op:'request',path:'/poll',page:f.binding.url+tail},f.page);assert.ok(r.error);assert.equal(f.calls.length,0);}});
test('old content binding cannot claim after rebind',async()=>{const f=fixture();const r=await f.send({op:'request',path:'/poll',binding_id:'old-binding'},f.page);assert.ok(r.error);assert.equal(f.calls.length,0);});
test('late reply after pairing change never enters new session',async()=>{const f=fixture();f.responses['/poll']={job:{id:'old-job',references:[]}};f.control.beforeReply=()=>{f.session.pair={base:'http://127.0.0.1:9876',token:'new-token'};};const r=await f.send({op:'request',path:'/poll'},f.page);assert.ok(r.error);assert.ok(!f.session['job:fixture-tab']);});
test('late reply after unbind is not delivered to content',async()=>{const f=fixture();f.control.beforeReply=()=>{delete f.session['tab:7'];};const r=await f.send({op:'request',path:'/state',data:{id:'job',lease:'lease'}},f.page);assert.ok(r.error);});
