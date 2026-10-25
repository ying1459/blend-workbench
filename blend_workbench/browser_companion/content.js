/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Visible DOM only. No fetch/XHR interception, cookie access, private endpoint or hidden submit. */
(()=>{
if(globalThis.__blendWorkbenchPage)return;globalThis.__blendWorkbenchPage=true;
let binding=null,profile={},job=null,timer=null,busy=false,operating=false,epoch=0,operationAbort=null,host=null,root=null,picker=null;
const request=async m=>{const r=await chrome.runtime.sendMessage({...m,page:location.href,binding_id:binding?.tab});if(r?.error)throw Error(r.error);return r;};
const rpc=(path,data={},target=job)=>request({op:'request',path,data:{...data,id:target?.id,lease:target?.lease}});
const stamp=(target=job)=>({epoch,tab:binding?.tab,id:target?.id,page:location.href});
function unchanged(s,checkPage=true,checkJob=true){if(epoch!==s.epoch||binding?.tab!==s.tab||(checkJob&&job?.id!==s.id)||(checkPage&&location.href!==s.page))throw Error('页面、任务或连接已改变；旧操作已停止。');}
async function guarded(fn){if(busy||operating)throw Error('正在处理本次操作，请稍等。');operating=true;try{return await fn();}finally{operating=false;}}
const visible=e=>e&&e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
function unique(s,allowHidden=false){if(!s)throw Error('请先标记对应控件。');const all=[...document.querySelectorAll(s)].filter(e=>allowHidden||visible(e));if(all.length!==1)throw Error('页面结构变了或控件不唯一，请重新标记；没有自动提交。');return all[0];}
function selector(el){
  if(el.id){const s='#'+CSS.escape(el.id);if(document.querySelectorAll(s).length===1)return s;}
  for(const a of ['data-testid','data-test-id','name','aria-label']){const v=el.getAttribute(a);if(v){const s=el.tagName.toLowerCase()+'['+a+'='+JSON.stringify(v)+']';if(document.querySelectorAll(s).length===1)return s;}}
  const parts=[];for(let e=el;e&&e!==document.body;e=e.parentElement){const siblings=[...e.parentElement.children].filter(x=>x.tagName===e.tagName);parts.unshift(e.tagName.toLowerCase()+':nth-of-type('+(siblings.indexOf(e)+1)+')');}
  return 'body > '+parts.join(' > ');
}
function note(value){if(root)root.querySelector('#state').textContent=value;}
async function event(status,message,target=job){note(message);return rpc('/event',{status,message},target);}
function unpick(){if(picker){document.removeEventListener('click',picker,true);picker=null;}}
function pick(fn){unpick();note('点击网页中的目标；按 Esc 结束标记。');picker=async e=>{if(e.composedPath().includes(host))return;e.preventDefault();e.stopImmediatePropagation();const target=e.target;unpick();try{await fn(target);}catch(error){note(error.message);}};document.addEventListener('click',picker,true);}
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&picker){unpick();note('已结束标记。');}},true);
async function mark(kind){
  if(kind==='files'){
    const candidates=[...document.querySelectorAll('input[type=file]')];
    if(candidates.length===1){profile.files=selector(candidates[0]);await save();note('已标记唯一文件上传控件。');return;}
  }
  pick(async el=>{
    if(kind==='prompt'){el=el.closest('textarea,input,[contenteditable=true]');if(!el||el.type==='password'||el.type==='file')throw Error('请点提示词文本框，不要点账号输入框。');}
    if(kind==='submit'){el=el.closest('button,[role=button],input[type=submit]');if(!el)throw Error('请点真正的生成/发送按钮。');}
    if(kind==='files'&&!el.matches('input[type=file]'))throw Error('请标记文件上传控件；复杂网站可手动上传参考图后继续。');
    profile[kind]=selector(el);await save();note('已标记 '+({prompt:'提示词',submit:'生成按钮',files:'参考图上传'}[kind])+'。');
  });
}
const save=()=>request({op:'settingsSet',value:profile});
function ui(){
  host?.remove();host=document.createElement('div');host.style.cssText='position:fixed;right:18px;bottom:18px;z-index:2147483647';root=host.attachShadow({mode:'closed'});
  root.innerHTML=`<style>:host{color-scheme:dark}.box{font:12px/1.5 system-ui;width:292px;background:#171d27;color:#e4eaf5;border:1px solid #5b7397;border-radius:12px;box-shadow:0 8px 30px #0006;padding:12px}h4{margin:0 0 8px;font-size:14px}button{background:#2c3d56;color:inherit;border:1px solid #526684;border-radius:6px;padding:6px;margin:2px;cursor:pointer}#state{white-space:pre-wrap;max-height:120px;overflow:auto;color:#b7c9e4;margin:8px 0}.small{color:#9faec4;font-size:11px}</style><div class=box><h4>Blend Workbench · 网页账号</h4><div class=small id=service></div><div><button data-mark=prompt>① 标记输入</button><button data-mark=submit>② 标记发送</button><button data-mark=files>标记上传</button></div><div id=state>等待 Blender 画布任务</div><button id=send>提交本次已填任务</button><button id=result>选择本次结果回画布</button><button id=hide>收起</button><div class=small>不读取登录凭证；当前网页的模型与额度规则不变。刷新后不重复提交。结果由你明确选取。</div></div>`;
  document.documentElement.appendChild(host);root.querySelector('#service').textContent=binding.service+' · '+binding.kind+(binding.auto?' · 自动提交已标记按钮':' · 仅填入');
  root.querySelectorAll('[data-mark]').forEach(b=>b.onclick=()=>mark(b.dataset.mark).catch(e=>note(e.message)));
  const refill=document.createElement('button');refill.textContent='填入本次任务';root.querySelector('#send').before(refill);
  const uploaded=document.createElement('label');uploaded.className='small';uploaded.innerHTML='<input type="checkbox" id="manualUpload">本次参考图已在网页手动上传';refill.before(uploaded);
  refill.onclick=()=>guarded(async()=>{if(!job)throw Error('尚无当前任务。');const target=job,s=stamp();const r=await rpc('/refill',{},target);unchanged(s);await fill(r.job,false);}).catch(e=>note(e.message));
  root.querySelector('#send').onclick=()=>guarded(submit).catch(e=>note(e.message));
  root.querySelector('#result').onclick=()=>{if(!job)return note('尚无已领取的画布任务。');pick(el=>guarded(()=>capture(el)));};
  root.querySelector('#hide').onclick=()=>{const box=root.querySelector('.box');box.style.width=box.style.width?'':'160px';for(const el of box.children)if(el.tagName!=='H4'&&el.id!=='hide')el.hidden=!el.hidden;root.querySelector('#hide').textContent=root.querySelector('#hide').textContent==='收起'?'展开':'收起';};
}
async function fill(j,allowAuto=true){
  if(j.resumed)throw Error('请显式点击「填入本次任务」恢复未提交的内容；已提交任务只取回原结果。');
  job=j;
  const s=stamp(j),state=await rpc('/state',{},j);unchanged(s);
  if(state.submit_attempted||state.page_changed||state.disconnected||['STOPPED','COMPLETE'].includes(state.status))throw Error('原任务状态或网页已改变，未填入或重复提交。');
  const input=unique(profile.prompt);
  input.focus();
  if(input.matches('textarea,input')){const proto=input.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(proto,'value').set.call(input,j.prompt);input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));}
  else if(input.isContentEditable){input.textContent=j.prompt;input.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:j.prompt}));}
  else throw Error('标记的控件不是文本输入框。');
  if(j.references.length&&!root.querySelector('#manualUpload').checked){
    const field=unique(profile.files,true);
    if(!field.matches('input[type=file]')||(!field.multiple&&j.references.length>1))throw Error('网页上传控件不接受这些参考图。请手动上传、勾选已上传，再点「填入本次任务」；未丢弃参考图。');
    const dt=new DataTransfer();for(const ref of j.references){const bytes=Uint8Array.from(atob(ref.data),c=>c.charCodeAt(0));dt.items.add(new File([bytes],ref.name,{type:ref.mime}));}
    field.files=dt.files;field.dispatchEvent(new Event('change',{bubbles:true}));
  }
  unchanged(s);await event('FILLED','已填入提示词/参考图；模型、尺寸、时长使用网页当前设置。',j);unchanged(s);
  // Upload widgets may still be processing. Never race their async validation.
  if(allowAuto&&binding.auto&&!j.references.length)await submit();
  else note('请核对网页参数和参考图上传完成状态，再点「提交本次已填任务」。');
}
async function submit(){
  if(!job)throw Error('尚无本次任务。');
  const target=job,s=stamp(),selector=profile.submit;
  const {status,submit_attempted,page_changed,disconnected}=await rpc('/state',{},target);unchanged(s);
  if(page_changed||disconnected)throw Error('当前网页已切换或解绑；请核对原任务，不在新页面点击生成。');
  if(submit_attempted)throw Error('该任务已有提交尝试，请检查网站；不会重复点击生成。');
  if(status!=='FILLED')throw Error('尚未完成填写或状态未明；请先处理提示并填入本次任务。');
  const button=unique(profile.submit);
  if(button.disabled||button.getAttribute('aria-disabled')==='true')throw Error('网页生成按钮仍不可用：检查登录、额度、参考图或必填参数。');
  // Write-ahead status: a crash after this point must NOT replay a paid click.
  await event('SUBMITTING','正在点击已标记的网页按钮；遇到验证/额度提示请在网页处理。',target);unchanged(s);
  const ready=await rpc('/state',{},target);unchanged(s);
  if(ready.status!=='SUBMITTING'||ready.disconnected||ready.page_changed)throw Error('任务已停止或连接改变，没有点击网页生成按钮。');
  if(profile.submit!==selector||unique(selector)!==button||button.isConnected===false||button.disabled||button.getAttribute('aria-disabled')==='true')throw Error('网页按钮已改变，没有点击生成；请核对原任务。');
  button.click();unchanged(s,false);
  await event('RUNNING','已点击网页生成；网站真实进度请看网页，完成后选择本次结果回传。',target);
}
async function capture(element){
  const target=job,s=stamp();
  if(!target)throw Error('当前任务已结束。');
  const send=(path,data={})=>{unchanged(s,false);return rpc(path,data,target);};
  const {status}=await send('/state');if(['STOPPED','COMPLETE'].includes(status))throw Error('该画布任务已结束。');
  if(target.kind==='TEXT'){
    const value=window.getSelection()?.toString().trim()||element.innerText?.trim();if(!value)throw Error('请选中本次回答的文本。');
    await send('/text',{text:value});note('文本已回到 Blender 画布。');job=null;return;
  }
  const el=element.closest(target.kind==='IMAGE'?'img':target.kind==='VIDEO'?'video,a':'a');
  const src=el?.currentSrc||el?.src||el?.href;if(!src)throw Error('请点本次生成的图片、视频或 GLB 下载链接。');
  const url=new URL(src,location.href);
  if(!['https:','blob:','data:'].includes(url.protocol))throw Error('结果地址不是网页媒体。');
  note('正在取回所选文件…');
  const controller=new AbortController();operationAbort=controller;
  let checking=false;
  const watch=setInterval(async()=>{
    if(checking)return;checking=true;
    try{unchanged(s,false);const state=await rpc('/state',{},target);unchanged(s,false);if(state.disconnected||['STOPPED','COMPLETE'].includes(state.status))controller.abort();}
    catch(_){controller.abort();}finally{checking=false;}
  },2500);
  try{
    const response=await fetch(url.href,{credentials:'same-origin',signal:AbortSignal.any([controller.signal,AbortSignal.timeout(120000)])});unchanged(s,false);
    if(!response.ok)throw Error('网页文件下载未成功。');
    const length=Number(response.headers.get('content-length')||0);if(length>256*1024*1024)throw Error('结果超过 256 MB，请从网站下载后在 Blender 导入。');
    const reader=response.body.getReader();let received=0;const parts=[];
    for(;;){const {done,value}=await reader.read();unchanged(s,false);if(done)break;received+=value.byteLength;if(received>256*1024*1024){await reader.cancel();throw Error('结果超过 256 MB。');}parts.push(value);}
    const blob=new Blob(parts,{type:response.headers.get('content-type')||''});
    const header=new Uint8Array(await blob.slice(0,32).arrayBuffer());
    const extension=target.kind==='MESH'?'.glb':target.kind==='VIDEO'?(header[0]===0x1a?'.webm':'.mp4'):(header[0]===0x89?'.png':header[0]===0xff?'.jpg':'.webp');
    await send('/asset/abort');
    await send('/asset/start',{name:'result'+extension,size:blob.size});
    for(let offset=0;offset<blob.size;offset+=1024*1024){
      const bytes=new Uint8Array(await blob.slice(offset,offset+1024*1024).arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
      await send('/asset/chunk',{offset,data:btoa(binary)});note('结果回传 '+Math.min(100,Math.round((offset+bytes.length)/blob.size*100))+'%');
    }
    await send('/asset/finish');job=null;note('结果已保存到 Blender 生成画布。');
  }catch(e){await rpc('/asset/abort',{},target).catch(()=>{});throw Error((controller.signal.aborted?'回传已停止或 Blender 连接已断开。':e.message)+' 可重新选择同一结果回传，或正常下载后点节点「接收网站下载文件」；无需重新生成。');}
  finally{clearInterval(watch);if(operationAbort===controller)operationAbort=null;}
}
async function poll(){
  if(busy||operating||!binding)return;busy=true;
  const s=stamp();
  try{
    if(job){const state=await rpc('/state');unchanged(s,false);if(['STOPPED','COMPLETE'].includes(state.status)){note(state.status==='STOPPED'?'Blender 已停止本地操作；网站任务请自行核对。':'结果已送回画布。');job=null;}return;}
    const r=await rpc('/poll');unchanged(s,true,false);
    if(r.job){root.querySelector('#manualUpload').checked=false;try{await fill(r.job);}catch(e){if(epoch===s.epoch&&binding?.tab===s.tab)await event('NEEDS_ACTION',e.message,r.job);}}
    else if(r.resume){job=r.resume;note('已恢复原任务关联；为防止重复计费不再点击生成。请检查网站，选择已完成结果回传。');}
  }catch(e){note(e.message);}finally{busy=false;}
}
chrome.runtime.onMessage.addListener((m,_s,reply)=>{
  if(m.op==='disconnect'){epoch++;operationAbort?.abort();clearInterval(timer);unpick();host?.remove();binding=null;job=null;reply({ok:true});return;}
  if(m.op==='bound'){
    if(busy||operating){reply({error:'正在处理本次操作，完成后再绑定。'});return;}
    const sequence=++epoch;binding=m.binding;job=null;clearInterval(timer);
    request({op:'settingsGet'}).then(v=>{if(sequence!==epoch)return reply({error:'连接已更改。'});profile=v;ui();timer=setInterval(poll,2500);poll();reply({ok:true});},e=>reply({error:e.message}));return true;
  }
});
})();
