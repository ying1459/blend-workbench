/* Run the actual content-script functions against small DOM/runtime fixtures. No site access. */
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
function fixture(){
  const calls=[],timers=new Map(),state={status:'FILLED',submit_attempted:false,page_changed:false},control={};let listener,n=0,clicks=0;
  class Textarea { constructor(){this._value='';this.tagName='TEXTAREA';} get value(){return this._value;} set value(v){this._value=v;} focus(){} dispatchEvent(){} matches(){return true;} getClientRects(){return [{}];} }
  const input=new Textarea(),button={isConnected:true,disabled:false,getAttribute:()=>null,getClientRects:()=>[{}],click:()=>{clicks++;}},label={textContent:''},checkbox={checked:false};
  const runtime={onMessage:{addListener:fn=>listener=fn},sendMessage:async m=>{calls.push(m);let result;
    if(m.path==='/state')result={...state};
    else if(m.path==='/event'){state.status=m.data.status;if(state.status==='SUBMITTING')state.submit_attempted=true;result={ok:true};}
    else if(m.path==='/poll')result={job:{id:'job',lease:'lease',kind:'IMAGE',prompt:'prompt',references:[]}};
    else result={ok:true};
    if(control.reply)await control.reply(m);return result;
  }};
  const context={chrome:{runtime},location:{href:'https://www.runninghub.ai/workflow/test'},document:{addEventListener(){},removeEventListener(){},querySelectorAll:s=>s==='#prompt'?[input]:s==='#submit'?[button]:[]},
    getComputedStyle:()=>({visibility:'visible'}),HTMLTextAreaElement:Textarea,HTMLInputElement:Textarea,Event:class{},InputEvent:class{},URL,Blob,AbortController,AbortSignal,Uint8Array,atob,btoa,
    setInterval:fn=>{timers.set(++n,fn);return n;},clearInterval:id=>timers.delete(id),fetch:(...args)=>control.fetch?control.fetch(...args):Promise.reject(Error('fixture media offline'))};
  let source=fs.readFileSync(path.join(__dirname,'../blend_workbench/browser_companion/content.js'),'utf8');
  source=source.replace(/\}\)\(\);\s*$/,`globalThis.testApi={submit,fill,capture,poll,setup:b=>{binding=b;job={id:'job',lease:'lease',kind:'IMAGE',prompt:'prompt',references:[]};profile={prompt:'#prompt',submit:'#submit'};root={querySelector:s=>s==='#manualUpload'?globalThis.checkbox:globalThis.label};},clearJob:()=>job=null,inspect:()=>({job,operationAbort}),disconnect:()=>chromeListener({op:'disconnect'},null,()=>{})};})();`);
  // The helper is only inserted into the in-memory test copy, not the packaged script.
  context.checkbox=checkbox;context.label=label;context.chromeListener=(...args)=>listener(...args);
  vm.runInNewContext(source,context);
  const api=context.testApi;api.setup({tab:'tab',service:'RUNNINGHUB',kind:'IMAGE',auto:true});
  return {api,context,input,button,state,calls,control,timers,clicks:()=>clicks};
}
test('disconnect during submit acknowledgement prevents the click',async()=>{const f=fixture();f.control.reply=m=>{if(m.path==='/event'&&m.data.status==='SUBMITTING')f.api.disconnect();};await assert.rejects(f.api.submit());assert.equal(f.clicks(),0);});
test('Blender stop between acknowledgement and click is honored',async()=>{const f=fixture();f.control.reply=m=>{if(m.path==='/event'&&m.data.status==='SUBMITTING')f.state.status='STOPPED';};await assert.rejects(f.api.submit());assert.equal(f.clicks(),0);});
test('hash navigation during readiness check does not click',async()=>{const f=fixture();f.control.reply=m=>{if(m.path==='/state')f.context.location.href+='#other';};await assert.rejects(f.api.submit());assert.equal(f.clicks(),0);assert.equal(f.state.submit_attempted,false);});
test('normal submission clicks once and never replays',async()=>{const f=fixture();await f.api.submit();assert.equal(f.clicks(),1);await assert.rejects(f.api.submit());assert.equal(f.clicks(),1);});
test('late poll after disconnect never writes prompt',async()=>{const f=fixture();f.api.clearJob();f.control.reply=m=>{if(m.path==='/poll')f.api.disconnect();};await f.api.poll();assert.equal(f.input.value,'');assert.equal(f.clicks(),0);});
test('disconnect during fill readiness check preserves page input',async()=>{const f=fixture();f.input.value='user text';f.control.reply=m=>{if(m.path==='/state')f.api.disconnect();};await assert.rejects(f.api.fill({id:'job',lease:'lease',kind:'IMAGE',prompt:'replacement',references:[]}));assert.equal(f.input.value,'user text');});
test('explicit refill does not automatically submit',async()=>{const f=fixture();await f.api.fill({id:'job',lease:'lease',kind:'IMAGE',prompt:'restored',references:[]},false);assert.equal(f.input.value,'restored');assert.equal(f.clicks(),0);assert.equal(f.state.status,'FILLED');});
test('media failure always releases transfer watcher',async()=>{const f=fixture();await assert.rejects(f.api.capture({closest:()=>({currentSrc:'https://cdn.example.test/result.png'})}));assert.equal(f.timers.size,0);assert.equal(f.api.inspect().operationAbort,null);});
test('stopping a long media read aborts the fetch',async()=>{const f=fixture();let aborted=false;f.control.fetch=(_url,{signal})=>new Promise((_resolve,reject)=>{signal.addEventListener('abort',()=>{aborted=true;reject(Error('fixture aborted'));});queueMicrotask(async()=>{f.state.status='STOPPED';await [...f.timers.values()][0]();});});await assert.rejects(f.api.capture({closest:()=>({currentSrc:'https://cdn.example.test/result.png'})}));assert.equal(aborted,true);assert.equal(f.timers.size,0);});
