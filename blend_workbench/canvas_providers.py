# SPDX-License-Identifier: GPL-3.0-or-later
"""Account-backed canvas workers. No bpy and no scene execution."""
import base64
import json
from pathlib import Path
import queue
import shutil
import tempfile
import time

from . import media
from .core import JsonRpcProcess, WorkbenchError, cli_prefix, redact
from .streaming import check_cancel


def unpack(result):
    if result.get('isError'):
        message=' '.join(x.get('text','') for x in result.get('content',[]) if x.get('type')=='text')
        raise WorkbenchError(redact(message[:1500] or '账号服务返回错误。'))
    value=result.get('structuredContent')
    if isinstance(value,dict):return value
    for block in result.get('content',[]):
        if block.get('type')=='text':
            try:
                value=json.loads(block['text'])
                if isinstance(value,dict):return value
            except (ValueError,KeyError):pass
    raise WorkbenchError('账号连接器没有返回结构化结果。')


def authenticated(value):
    # Studio 0.3.11 nests the session status; never treat the presence of a
    # fingerprint or an account object as a usable logged-in session.
    return (value.get('session') or value).get('authenticated') is True


def downloaded_paths(value):
    result=[]
    def visit(item):
        if isinstance(item,dict):
            candidate=item.get('blender_path') or item.get('path')
            if isinstance(candidate,str):
                path=Path(candidate)
                if path.is_file() and path.suffix.lower() in {'.glb','.gltf','.fbx','.obj','.stl','.png','.jpg','.jpeg','.webp','.mp4','.webm'}:
                    result.append(str(path.resolve()))
            for k,child in item.items():
                if k not in {'path','blender_path','url','download_url','signed_url'}:visit(child)
        elif isinstance(item,list):
            for child in item:visit(child)
    visit(value)
    return list(dict.fromkeys(result))


def image_item(item,output):
    """Accept actual image bytes/path, never a model's claim in its text reply."""
    if item.get('failure'):raise WorkbenchError('Codex 生图未完成：'+redact(str(item['failure'])))
    path=item.get('savedPath')
    if path and Path(path).is_file():
        source=Path(path)
        if source.stat().st_size>32*1024*1024:raise WorkbenchError('Codex 图片超过 32 MB，请在 Codex 查看原图。')
        data=source.read_bytes()
    else:
        result=item.get('result','')
        if result.startswith('data:'):result=result.split(',',1)[-1]
        if not result:raise WorkbenchError('Codex 返回了附件标识，但未给出图片文件；请在 Codex 导出后接收文件。')
        if len(result)>45*1024*1024:raise WorkbenchError('Codex 图片回执过大。')
        try:data=base64.b64decode(result,validate=True)
        except ValueError as exc:raise WorkbenchError('Codex 返回的图片数据格式不正确。') from exc
    mime,_,_=media.dimensions(data)
    dest=Path(output)/('codex-'+item['id'].replace('/','_').replace('\\','_')[:80]+('.png' if mime=='image/png' else '.jpg'))
    dest.write_bytes(data)
    return str(dest)


def codex_image(config,prompt,images,output,cancel,progress):
    media.validate(images);events=queue.Queue(maxsize=512);overflow=False
    def notification(message):
        nonlocal overflow
        if message.get('method') not in {'item/started','item/completed','item/agentMessage/delta','turn/completed','error'}:return
        try:events.put_nowait(message)
        except queue.Full:overflow=True
    with tempfile.TemporaryDirectory(prefix='bw-image-account-') as temp:
        rpc=JsonRpcProcess(cli_prefix('codex',config.get('codex_path',''))+['app-server'],cwd=temp,on_notification=notification)
        try:
            rpc.call('initialize',{'clientInfo':{'name':'blend_workbench_canvas','version':'0.7.0'},'capabilities':{'experimentalApi':True}},timeout=30)
            rpc.notify('initialized');check_cancel(cancel)
            auth=rpc.call('account/read',{'refreshToken':False},timeout=30).get('account')
            if not auth or auth.get('type') not in {'chatgpt','chatgptAuthTokens'}:
                raise WorkbenchError('生图节点使用 Codex 账号额度；请先在 Codex 登录 ChatGPT 账号。API 密钥登录不会被自动改作计费通道。')
            effective=rpc.call('config/read',{'includeLayers':False,'cwd':temp},timeout=30).get('config',{})
            features={name:False for name in ('shell_tool','unified_exec','apply_patch_freeform','apps','plugins','codex_hooks','hooks','plugin_hooks',
                'multi_agent','multi_agent_v2','collab','computer_use','browser_use','memory_tool','code_mode','code_mode_host','code_mode_only','skill_search','view_image')}
            features['image_generation']=True
            overrides={'mcp_servers':{n:{'enabled':False} for n in (effective.get('mcp_servers') or {})},
                'plugins':{**{n:{'enabled':False} for n in (effective.get('plugins') or {})},'_default':{'enabled':False}},
                'apps':{**{n:{'enabled':False} for n in (effective.get('apps') or {})},'_default':{'enabled':False}},
                'features':features,'web_search':'disabled','skills':{'include_instructions':False},'agents':{'enabled':False},'notify':[]}
            system=('You generate the single image requested by the user using the built-in image generation tool. '
                    'Use the attached references, if any. Call image generation exactly once. Do not invoke shell, '
                    'files, browsing, MCP or other tools. Do not generate code, an SVG or a mock placeholder instead. '
                    'Return the actual generated image; if generation fails, report that failure without retrying.')
            started=rpc.call('thread/start',{'cwd':temp,'ephemeral':True,'sandbox':'read-only','approvalPolicy':'never',
                'baseInstructions':system,'developerInstructions':'','config':overrides,'environments':[],'dynamicTools':[],
                **({'model':config['model']} if config.get('model') else {})},timeout=45)
            tid=started['thread']['id'];inputs=[{'type':'text','text':prompt}]
            for i,im in enumerate(images):
                path=Path(temp)/f'reference-{i}.png';path.write_bytes(im['data']);inputs.append({'type':'localImage','path':str(path)})
            check_cancel(cancel)
            turn=rpc.call('turn/start',{'threadId':tid,'input':inputs,'environments':[]},timeout=45)
            turn_id=turn['turn']['id'];start=time.monotonic();files=[];seen=set();reply=''
            progress('RUNNING','Codex 正在调用内置生图；使用账号额度，不是图片 API。')
            while True:
                check_cancel(cancel)
                if overflow:raise WorkbenchError('生图事件队列溢出；不自动重试。')
                if time.monotonic()-start>max(300,config.get('timeout',600)):raise WorkbenchError('Codex 生图等待超时；请核对账号任务，不自动再生成。')
                try:message=events.get(timeout=.2)
                except queue.Empty:
                    if rpc.closed:raise WorkbenchError('Codex 生图进程已结束；不自动重复提交。')
                    continue
                p=message.get('params',{});method=message['method']
                if p.get('threadId')!=tid or p.get('turnId',turn_id)!=turn_id:continue
                if method=='item/agentMessage/delta':
                    reply=(reply+p.get('delta',''))[-4000:];progress('RUNNING',reply)
                elif method=='item/started' and p.get('item',{}).get('type')=='imageGeneration':
                    progress('RUNNING','正在生成图片…')
                elif method=='item/completed':
                    item=p.get('item',{})
                    if item.get('type')=='imageGeneration' and item.get('id') not in seen:
                        files.append(image_item(item,output));seen.add(item['id'])
                        progress('RUNNING','图片已生成，正在接收实际文件。')
                        # This node requests one image, not a follow-up conversation.
                        return {'files':files,'text':reply}
                elif method=='error' and not p.get('willRetry',False):raise WorkbenchError(redact(str(p.get('error','Codex 生图失败'))))
                elif method=='turn/completed':
                    if files:return {'files':files,'text':reply}
                    raise WorkbenchError('Codex 没有返回实际图片：'+reply[:700])
        finally:rpc.close()
