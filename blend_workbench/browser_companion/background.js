/* SPDX-License-Identifier: GPL-3.0-or-later */
const HOSTS={RUNNINGHUB:['runninghub.ai','runninghub.cn'],TRIPO_WEB:['tripo3d.ai'],CHATGPT_WEB:['chatgpt.com'],CLAUDE_WEB:['claude.ai'],ANTIGRAVITY_WEB:['antigravity.google.com','antigravity.google']};
function cleanURL(service,value){const u=new URL(value);if(u.protocol!=='https:'||u.username||u.password||(u.port&&u.port!=='443')||!HOSTS[service]?.some(h=>u.hostname===h||u.hostname.endsWith('.'+h)))throw Error('请打开所选服务的正式 HTTPS 生成页。');return u.origin+u.pathname;}
async function pageKey(value){const u=new URL(value);const hash=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(u.href));return [...new Uint8Array(hash)].map(v=>v.toString(16).padStart(2,'0')).join('');}
async function rpc(path,data,candidate=null){
  const pair=candidate||(await chrome.storage.session.get('pair')).pair;if(!pair)throw Error('先在伴侣中配对 Blender。');
  const r=await fetch(pair.base+path,{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+pair.token,'X-BW-Extension':chrome.runtime.id},body:JSON.stringify(data),signal:AbortSignal.timeout(20000),credentials:'omit',redirect:'error'});
  const v=await r.json();if(!r.ok||v.error)throw Error(v.error||'Blender 已断开。');
  if(!candidate){const now=(await chrome.storage.session.get('pair')).pair;if(!now||now.base!==pair.base||now.token!==pair.token)throw Error('配对已改变，旧请求的返回不再使用。');}
  return v;
}
async function handle(m,sender){
  const fromPopup=!sender.tab&&sender.url===chrome.runtime.getURL('popup.html');
  if(m.op==='pair'&&fromPopup){
    const u=new URL(m.value);const token=new URLSearchParams(u.hash.slice(1)).get('token');
    if(u.protocol!=='http:'||u.hostname!=='127.0.0.1'||!u.port||!token||token.length<32||u.username||u.password)throw Error('配对码格式无效。');
    const pair={base:u.origin,token};const answer=await rpc('/hello',{},pair);
    if(answer.version<2||!answer.version)throw Error('请先重启 Blender 载入 0.7.2，再使用此版本网页伴侣。');
    const previous=await chrome.storage.session.get(null);
    if(previous.pair&&(previous.pair.base!==pair.base||previous.pair.token!==pair.token)){
      for(const key of Object.keys(previous).filter(k=>k.startsWith('tab:')))await chrome.tabs.sendMessage(Number(key.slice(4)),{op:'disconnect'}).catch(()=>{});
      await chrome.storage.session.remove(Object.keys(previous).filter(k=>k.startsWith('tab:')||k.startsWith('job:')));
    }
    await chrome.storage.session.set({pair});return answer;
  }
  if(m.op==='bind'&&fromPopup){
    const url=cleanURL(m.service,m.url),page_key=await pageKey(m.url);
    if(!['TEXT','IMAGE','VIDEO','MESH'].includes(m.kind))throw Error('用途无效。');
    const key='tab:'+m.tabId,old=(await chrome.storage.session.get(key))[key];
    let reusable=false;
    if(old){
      const prior=(await chrome.storage.session.get('job:'+old.tab))['job:'+old.tab];
      if(prior){
        let state;try{state=await rpc('/state',{tab:old.tab,id:prior.id,lease:prior.lease});}catch(e){throw Error('原任务状态尚未核对：'+e.message);}
        if(!['COMPLETE','STOPPED'].includes(state.status)){
          if(old.service!==m.service||old.kind!==m.kind||old.url!==url||(old.page_key&&old.page_key!==page_key))throw Error('此页仍关联原任务。先回传结果，或在 Blender 停止原任务，再改绑。');
          reusable=true;
        }
      }
      if(!reusable)await rpc('/disconnect',{tab:old.tab});
    }
    const binding={tab:reusable?old.tab:'tab-'+m.tabId+'-'+crypto.randomUUID(),service:m.service,url,page_key,kind:m.kind,auto:m.auto===true};
    await chrome.storage.session.set({[key]:binding});
    try{
      await rpc('/bind',{tab:binding.tab,service:binding.service,url:binding.url,kinds:[binding.kind]});
      await chrome.scripting.executeScript({target:{tabId:m.tabId},files:['content.js']});
      const answer=await chrome.tabs.sendMessage(m.tabId,{op:'bound',binding});if(answer?.error)throw Error(answer.error);
    }catch(e){if(!reusable)await rpc('/disconnect',{tab:binding.tab}).catch(()=>{});if(old)await chrome.storage.session.set({[key]:old});else await chrome.storage.session.remove(key);throw e;}
    return {ok:true};
  }
  if(m.op==='unbind'&&fromPopup){const key='tab:'+m.tabId,b=(await chrome.storage.session.get(key))[key];if(b)await rpc('/disconnect',{tab:b.tab});await chrome.storage.session.remove(key);await chrome.tabs.sendMessage(m.tabId,{op:'disconnect'}).catch(()=>{});return {ok:true};}
  if(!sender.tab||sender.frameId!==0)throw Error('未绑定页面。');
  const key='tab:'+sender.tab.id;const values=await chrome.storage.session.get(key);const b=values[key];
  if(!b||new URL(sender.url).origin!==new URL(b.url).origin)throw Error('页面已断开；请重新绑定。');
  if(m.binding_id!==b.tab)throw Error('页面绑定已更新，请刷新网页后重新绑定。');
  const page=cleanURL(b.service,m.page||sender.url),changed=page!==b.url||!b.page_key||await pageKey(m.page||sender.url)!==b.page_key;
  const profileKey='profile:'+(b.page_key||b.url)+':'+b.kind;
  if(m.op==='settingsGet')return (await chrome.storage.local.get(profileKey))[profileKey]||{};
  if(m.op==='settingsSet'){
    const out={};for(const k of ['prompt','submit','files'])if(typeof m.value?.[k]==='string'&&m.value[k].length<1500)out[k]=m.value[k];
    if(changed)throw Error('页面已改变，请重新绑定后标记控件。');
    await chrome.storage.local.set({[profileKey]:out});return {ok:true};
  }
  if(m.op==='request'){
    if(!['/poll','/state','/refill','/event','/text','/asset/start','/asset/chunk','/asset/finish','/asset/abort'].includes(m.path))throw Error('未知操作。');
    if(changed&&(['/poll','/refill'].includes(m.path)||m.path==='/event'&&['FILLED','SUBMITTING'].includes(m.data?.status)))throw Error('当前网页已切换；暂停填入和提交。原结果可继续选中回传，下一任务请重新绑定当前页。');
    const data={...m.data,tab:b.tab};
    if(m.path==='/poll')Object.assign(data,{service:b.service,url:b.url,kinds:[b.kind]});
    const r=await rpc(m.path,data);
    const latest=(await chrome.storage.session.get(key))[key];if(latest?.tab!==b.tab||latest?.page_key!==b.page_key)throw Error('绑定已改变，旧响应不再交给当前页面。');
    if(m.path==='/state')r.page_changed=changed;
    if(r.job)await chrome.storage.session.set({['job:'+b.tab]:{...r.job,references:[],original_reference_count:r.job.references.length,resumed:true}});
    else if(r.active){const previous=(await chrome.storage.session.get('job:'+b.tab))['job:'+b.tab];if(previous?.id===r.active.id)r.resume=previous;}
    return r;
  }
  throw Error('操作未公开。');
}
chrome.runtime.onMessage.addListener((m,sender,reply)=>{handle(m,sender).then(reply,e=>reply({error:e.message}));return true;});
chrome.tabs.onRemoved.addListener(async id=>{const key='tab:'+id,b=(await chrome.storage.session.get(key))[key];if(b)await rpc('/disconnect',{tab:b.tab}).catch(()=>{});await chrome.storage.session.remove(key);});
