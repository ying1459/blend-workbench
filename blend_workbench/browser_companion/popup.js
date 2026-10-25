const $=s=>document.getElementById(s);
async function call(message){const r=await chrome.runtime.sendMessage(message);if(r?.error)throw Error(r.error);return r;}
async function act(fn){try{$('status').textContent=await fn();}catch(e){$('status').textContent=e.message;}}
$('pairButton').onclick=()=>act(async()=>{await call({op:'pair',value:$('pair').value});$('pair').value='';return '已配对。现在绑定已登录的生成页面。';});
$('bindButton').onclick=()=>act(async()=>{const [tab]=await chrome.tabs.query({active:true,currentWindow:true});await call({op:'bind',tabId:tab.id,url:tab.url,service:$('service').value,kind:$('kind').value,auto:$('auto').checked});return '已绑定；页面右下角可标记输入框、提交按钮和回传结果。';});
$('disconnect').onclick=()=>act(async()=>{const [tab]=await chrome.tabs.query({active:true,currentWindow:true});await call({op:'unbind',tabId:tab.id});return '已断开。网站上已提交的任务仍由网站管理。';});
