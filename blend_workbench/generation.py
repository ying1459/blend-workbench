# SPDX-License-Identifier: GPL-3.0-or-later
"""Native generative canvas: explicit account jobs -> durable result cards.

Node movement, links, file loading and redraw never submit a remote request.
Workers contain no bpy calls. Paid forms keep the connector's review lifecycle.
"""
import json
from pathlib import Path
import queue
import shutil
import threading
import time
import uuid

import bpy
from bpy.props import StringProperty, EnumProperty, IntProperty
from bpy_extras.io_utils import ImportHelper

from . import canvas, vision, providers, canvas_providers, generation_records
from .core import WorkbenchError, redact
from .streaming import check_cancel
from .tripo import TripoConnection
from .web_bridge import BrowserBridge, SITES

ENGINE=None
KINDS=[('TEXT','文本','写提示词、描述或脚本，不执行场景代码'),('IMAGE','图片','生成或修改图片'),
       ('VIDEO','视频','通过已登录的生成网页'),('MESH','3D 模型','Tripo 白模 / 网页 3D'),
       ('TEXTURE','颜色贴图','在现有 Tripo 模型上生成颜色'),('PBR','PBR 材质','在现有 Tripo 颜色贴图之后生成 PBR')]
PROVIDERS=[('CODEX','Codex · 账号','本机 Codex 的文本 / 内置生图'),('CLAUDE','Claude Code · 账号','本机文本'),
           ('TRIPO','Tripo Studio · 账号','复用账号引擎；原生画布表单，不嵌入工作台'),
           ('RUNNINGHUB','RunningHub · 网页','网页账号；用浏览器伴侣绑定生成页'),
           ('ANTIGRAVITY_WEB','Antigravity · 网页','Remote Control 页面，需绑定当前生成界面'),
           ('CHATGPT_WEB','ChatGPT · 网页','与 Codex CLI 账号通道区分'),('CLAUDE_WEB','Claude · 网页','网页文本'),
           ('TRIPO_WEB','Tripo · 网页','通过浏览器伴侣，不读取登录凭证')]
SUPPORTED={'CODEX':{'TEXT','IMAGE'},'CLAUDE':{'TEXT'},'TRIPO':{'IMAGE','MESH','TEXTURE','PBR'},
           'RUNNINGHUB':{'TEXT','IMAGE','VIDEO','MESH'},'ANTIGRAVITY_WEB':{'TEXT','IMAGE'},
           'CHATGPT_WEB':{'TEXT','IMAGE'},'CLAUDE_WEB':{'TEXT'},'TRIPO_WEB':{'IMAGE','MESH'}}
TERMINAL={'COMPLETE','FAILED','STOPPED','NEEDS_ACTION'}


def app():
    from . import addon
    return addon


def get_engine():
    global ENGINE
    if ENGINE is None:
        root=bpy.utils.user_resource('DATAFILES',path='blend_workbench/canvas',create=True)
        ENGINE=Engine(root)
    return ENGINE


def local_root():
    return Path(bpy.utils.user_resource('DATAFILES',path='blend_workbench/canvas'))


class Engine:
    def __init__(self,root):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.jobs={};self.events=queue.Queue();self.lock=threading.RLock()
        self.connection=None;self.connection_lock=threading.Lock();self.web=None
        self.tools={};self.tripo_status='未连接';self.closed=False;self.last_emit={}

    def folder(self,ident):
        return generation_records.folder(self.root,ident,create=True)

    def update(self,job,status,message='',emit=True,**fields):
        with self.lock:
            if job['cancel'].is_set() and status not in {'STOPPED'}:return
            if job.get('status')=='COMPLETE' and status!='COMPLETE':return
            if type(fields.get('revision')) is int and type(job.get('revision')) is int and fields['revision']<job['revision']:return
            previous=job.get('status');now=time.monotonic()
            job.update(status=status,message=redact(str(message))[:5000],updated=time.time(),**fields)
            # Stream tokens may arrive in bursts. Coalesce presentation only;
            # final outputs, review changes and errors are always persisted.
            if status==previous=='RUNNING' and not fields and now-self.last_emit.get(job['id'],0)<.15:return
            self.last_emit[job['id']]=now
            record={k:v for k,v in job.items() if k not in {'cancel','images','config','worker'}}
            dest=self.folder(job['id'])/'record.json';temp=dest.with_suffix('.tmp')
            temp.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(dest)
            if emit:self.events.put((job['id'],record))
            return record

    def connector(self,config):
        with self.connection_lock:
            if self.closed:raise WorkbenchError('画布已经关闭。')
            if self.connection is None:
                self.connection=TripoConnection(config.get('tripo_config',''),config.get('blender_path',''))
                self.tools={n:t.get('inputSchema',{}) for n,t in self.connection.tool_map.items()}
            return self.connection

    def probe(self,config,login=False):
        def work():
            try:
                connection=self.connector(config)
                value=canvas_providers.unpack(connection.call('tripo_auth_login' if login else 'tripo_auth_status',{},timeout=180))
                self.tripo_status='账号已连接' if canvas_providers.authenticated(value) else '需要在 Tripo 登录'
            except Exception as exc:self.tripo_status=str(exc)[:250]
        threading.Thread(target=work,daemon=True,name='BW account probe').start()

    def browser(self):
        if self.web is None:
            self.web=BrowserBridge(self.root/'web',lambda ident,record:self.events.put((ident,{'web':record})))
        return self.web

    def new(self,node,tree,config,prompt,images,params,project):
        if node.job_id and node.job_id in self.jobs and self.jobs[node.job_id]['status'] not in {'COMPLETE','STOPPED','FAILED'}:
            raise WorkbenchError('当前节点已有任务，请等待或停止；不会重复生成。')
        if sum(j['status'] not in TERMINAL for j in self.jobs.values())>=4:raise WorkbenchError('画布最多同时跟踪 4 个任务。')
        ident=uuid.uuid4().hex
        job={'id':ident,'tree':tree.name,'node':node.name,'session':tree.session_id,'kind':node.kind,'provider':node.provider,
             'status':'QUEUED','message':'准备账号任务','prompt':prompt,'params':params,'project_id':project,
             'images':images,'config':config,'cancel':threading.Event(),'created':time.time(),'files':[],'text':''}
        self.jobs[ident]=job;node.job_id=ident;node.result_seen=''
        node.record=json.dumps(self.update(job,'QUEUED','准备账号任务'),ensure_ascii=False)
        if node.provider in SITES:
            try:self.browser().enqueue(node.provider,node.kind,prompt,images,ident=ident)
            except Exception as exc:
                node.record=json.dumps(self.update(job,'FAILED','尚未交给网页：'+str(exc)),ensure_ascii=False)
                raise
        else:
            thread=threading.Thread(target=self.work,args=(job,),daemon=True,name='BW canvas '+ident[:8]);job['worker']=thread;thread.start()
        return job

    def work(self,job,resume=False):
        try:
            check_cancel(job['cancel'])
            if resume and job.get('provider')!='TRIPO':raise WorkbenchError('此通道没有原任务同步操作；不会重新发起生成。')
            def progress(status,message):self.update(job,status,message)
            if job['provider']=='TRIPO':self.tripo_work(job,resume);return
            self.update(job,'RUNNING','正在连接 '+job['provider']+' 账号…')
            if job['kind']=='IMAGE':
                result=canvas_providers.codex_image(job['config'],job['prompt'],job['images'],self.folder(job['id']),job['cancel'],progress)
            else:
                cfg=dict(job['config']);cfg['provider']=job['provider']
                cfg['_system']='You are a creative text assistant. Return JSON with string fields reply and code. Always set code="". Answer the user request as text; do not execute code or tools.'
                response=providers.generate(cfg,job['prompt'],cancel=job['cancel'],images=job['images'],on_event=lambda e:self.update(job,'RUNNING',e.get('reply') or '正在生成文本…'))
                result={'text':response['reply'],'files':[]}
            self.update(job,'COMPLETE','实际结果已接收。',**result)
        except Exception as exc:
            if not job['cancel'].is_set():self.update(job,'NEEDS_ACTION',str(exc)+'\n不会自动重试，请先核对账号任务。')

    def tripo_work(self,job,resume=False):
        connection=self.connector(job['config'])
        def call(name,args=None,**kw):return canvas_providers.unpack(connection.call(name,args or {},**kw))
        auth=call('tripo_auth_status')
        if not canvas_providers.authenticated(auth):raise WorkbenchError('Tripo 账号需要登录；在画布「账号」中选择登录。')
        self.tripo_status='账号已连接'
        review_id=job.get('review_id');task_id=job.get('task_id')
        if not resume:
            params=dict(job['params']);paths=[]
            for index,image in enumerate(job['images']):
                path=self.folder(job['id'])/f'reference-{index+1}.png';path.write_bytes(image['data']);paths.append(str(path))
            kind=job['kind']
            if kind=='IMAGE':
                tool='tripo_generate_image';params['prompt']=job['prompt']
                if paths:params['image_paths']=paths
            elif kind=='MESH':
                tool='tripo_generate_model'
                if len(paths)>1:raise WorkbenchError('单图建模只接一张图；多视图请在 Tripo 网页模式指定前/左/后/右，不把多图误当多视角。')
                params['mode']='image' if paths else 'text'
                params['image_path' if paths else 'prompt']=paths[0] if paths else job['prompt']
            elif kind=='TEXTURE':
                tool='tripo_generate_texture';params.update(project_id=job['project_id'],mode='image' if paths else 'text')
                params['image_path' if paths else 'prompt']=paths[0] if paths else job['prompt']
                if len(paths)>1:raise WorkbenchError('贴图节点请连接一张参考图。')
            else:tool='tripo_generate_pbr';params={'project_id':job['project_id']}
            check_cancel(job['cancel'])
            # ONLY invoked from an explicit native "configuration form" button.
            self.update(job,'STAGING','创建原生配置表单；连接器保留 60 秒自动提交规则。',submitted_params=params)
            response=call(tool,params,timeout=180)
            review=response.get('review',{})
            review_id=review.get('review_id')
            if not review_id:raise WorkbenchError('连接器未返回配置表单标识；请在任务记录核对，不重复创建。')
            job['review_id']=review_id
            if job['cancel'].is_set():
                # A stop pressed while staging still applies to the form that
                # just came back; don't leave its automatic deadline running.
                try:connection.call('tripo_ui_review',{'review_id':review_id,'action':'cancel'},from_ui=True,timeout=45)
                finally:self.update(job,'STOPPED','已请求取消原表单；请在账号记录核对取消状态。',review_id=review_id)
                return
        while not task_id:
            check_cancel(job['cancel'])
            response=call('tripo_get_configuration_review',{'review_id':review_id,'wait_ms':0},timeout=40)
            review=response.get('review',{});task=response.get('task',{})
            if review.get('status') in {'canceled','cancelled','failed'}:
                self.update(job,'STOPPED' if review['status']!='failed' else 'FAILED','Tripo 表单 '+review['status']);return
            task_id=task.get('task_id') if review.get('status')=='submitted' else None
            if task_id:break
            self.update(job,'REVIEW','Tripo 配置表单：查看报价，确认 / 暂停修改 / 取消。',review_id=review_id,
                        review_status=review.get('status'),revision=review.get('revision'),deadline=review.get('deadline_at'),
                        quote=review.get('quote'),review_input=review.get('input',{}))
            job['cancel'].wait(2)
        self.update(job,'RUNNING','Tripo 任务已提交，正在等待真实结果。',task_id=task_id,review_id=review_id)
        start=time.monotonic()
        while True:
            check_cancel(job['cancel'])
            value=call('tripo_task_wait',{'task_id':task_id,'timeout_seconds':30},timeout=60)
            task=value.get('task',value);status=task.get('status','')
            remote=task.get('remote') or {}
            project=remote.get('project_id') or (remote.get('project_ids') or [''])[0] or task.get('project_id') or job.get('project_id','')
            self.update(job,'RUNNING','Tripo · '+str(status),task_id=task_id,project_id=project)
            if status in {'succeeded','completed','success'}:break
            if status in {'failed','canceled','cancelled','expired','banned','outcome_unknown'}:raise WorkbenchError('Tripo 任务状态：'+str(status))
            if time.monotonic()-start>1800:raise WorkbenchError('Tripo 仍在运行；保留任务 ID，稍后点击「同步原任务」。')
        check_cancel(job['cancel'])
        artifact='image' if job['kind']=='IMAGE' else 'model'
        value=call('tripo_download',{'task_id':task_id,'artifact':artifact},timeout=240)
        files=canvas_providers.downloaded_paths(value)
        if not files:raise WorkbenchError('任务已完成但本地文件尚未接收，点击「同步原任务」取回；不重新生成。')
        self.update(job,'COMPLETE','Tripo 实际文件已接收。',files=files,project_id=project)

    def review_action(self,job,action,edits=None):
        # Called exclusively by native user buttons. Never automatic confirmation.
        def work():
            try:
                connection=self.connector(job['config']);params={'review_id':job['review_id'],'action':action}
                if job.get('revision') is not None:params['revision']=job['revision']
                if edits is not None:params['input']=edits
                value=canvas_providers.unpack(connection.call('tripo_ui_review',params,timeout=180,from_ui=True))
                r=value.get('review',{})
                task_id=value.get('task',{}).get('task_id')
                fields={'task_id':task_id} if task_id else {}
                self.update(job,'RUNNING' if r.get('status')=='submitted' else 'REVIEW','Tripo 表单已更新。',revision=r.get('revision'),review_status=r.get('status'),deadline=r.get('deadline_at'),quote=r.get('quote'),review_input=r.get('input',{}),**fields)
            except Exception as exc:self.update(job,'REVIEW',str(exc)+'；请刷新原表单，不会另建任务。')
        threading.Thread(target=work,daemon=True,name='BW native review').start()

    def stop(self,ident):
        job=self.jobs.get(ident)
        if not job:return
        if job['provider'] in SITES and self.web:self.web.stop(ident)
        elif job['provider']=='TRIPO' and self.connection:
            def cancel_remote():
                try:
                    if job.get('task_id'):self.connection.call('tripo_task_cancel',{'task_id':job['task_id']},timeout=45)
                    elif job.get('review_id'):self.connection.call('tripo_ui_review',{'review_id':job['review_id'],'action':'cancel'},from_ui=True,timeout=45)
                except Exception:pass  # Do not claim remote cancellation succeeded.
            threading.Thread(target=cancel_remote,daemon=True,name='BW stop account task').start()
        job['cancel'].set();self.update(job,'STOPPED','已停止本地跟踪；远端提交/取消请查看账号记录，保留任务 ID。')

    def close(self):
        self.closed=True
        for job in self.jobs.values():job['cancel'].set()
        if self.web:self.web.close()
        if self.connection:self.connection.close()


def supported(node):
    if node.kind not in SUPPORTED[node.provider]:raise WorkbenchError('所选账号通道不支持这个节点类型，请更换服务。')


def connected(node):
    """Only concrete outputs; provenance links never run upstream generators."""
    images={};notes=[];projects=[];seen=set();visiting=set()
    def visit(n):
        ptr=n.as_pointer()
        if ptr in visiting:raise WorkbenchError('画布连线存在循环。')
        if ptr in seen:return
        visiting.add(ptr)
        if n.bl_idname=='BWCanvasImage':images[n.image_id]=canvas.metadata(n)
        elif n.bl_idname=='BWCanvasText':notes.append(n.body)
        elif n.bl_idname=='BWCanvasAsset':
            if n.project_id:projects.append(n.project_id)
            else:raise WorkbenchError('此模型没有 Tripo 项目 ID；贴图前请在 Tripo 导入模型。')
        elif n.bl_idname=='BWCanvasNote':
            notes.append(n.body)
            for s in n.inputs:
                for link in s.links:visit(link.from_node)
        else:raise WorkbenchError('请连接已生成的图片 / 文本 / 模型结果卡片，不直接连接生成器。')
        visiting.remove(ptr);seen.add(ptr)
    for socket in node.inputs:
        for link in socket.links:visit(link.from_node)
    if len(images)>4:raise WorkbenchError('当前节点最多接收 4 张参考图。')
    if len(set(projects))>1:raise WorkbenchError('贴图/PBR 节点只能连接一个 Tripo 模型项目。')
    return list(images.values()),notes,projects[0] if projects else ''


def parameters(node):
    if node.provider!='TRIPO':return {}
    result={}
    if node.kind=='MESH':result.update(tier='smart_mesh',face_limit=node.faces,quad=True,amount=1)
    if node.kind=='IMAGE':result.update(amount=1,scale=node.ratio,resolution='1K')
    if node.kind=='TEXTURE':result.update(quality='standard',alignment='original_image',delight=True)
    if node.model.strip() and node.kind in {'MESH','IMAGE'}:result['model_version']=node.model.strip()
    return result


class BWCanvasGenerator(canvas.CanvasNode,bpy.types.Node):
    bl_idname='BWCanvasGenerator';bl_label='生成';bl_icon='NODETREE'
    kind:EnumProperty(name='生成内容',items=KINDS,default='IMAGE')
    provider:EnumProperty(name='账号服务',items=PROVIDERS,default='CODEX')
    prompt:StringProperty(name='要求')
    model:StringProperty(name='模型 ID',description='留空沿用该账号通道的默认模型；网页通道使用网页选择')
    faces:IntProperty(name='面数',default=10000,min=500,max=25000)
    ratio:EnumProperty(name='画幅',items=[(s,s,'') for s in ('1:1','16:9','9:16','4:3','3:4')])
    job_id:StringProperty();record:StringProperty();result_seen:StringProperty()
    def init(self,context):
        self.width=330;self.use_custom_color=True;self.color=(.18,.25,.36)
        for label in ('提示 / 说明','参考图 1','参考图 2','模型 / 参考图 3'):self.inputs.new('BWCanvasSocket',label)
        self.outputs.new('BWCanvasSocket','实际生成结果')
    def copy(self,source):
        # Duplicating a recipe must not duplicate its active paid-task identity.
        self.job_id='';self.record='';self.result_seen=''
    def draw_buttons(self,context,layout):
        record=read_record(self);status=record.get('status','')
        running=bool(self.job_id and status not in {'COMPLETE','STOPPED','FAILED'})
        identity=layout.column();identity.enabled=not running
        identity.prop(self,'kind',text='');identity.prop(self,'provider',text='')
        fields=layout.column();fields.enabled=not running or record.get('review_status')=='editing'
        if self.kind not in SUPPORTED[self.provider]:layout.label(text='请选择支持此类型的服务',icon='ERROR')
        if hasattr(fields,'textbox'):fields.textbox(self,'prompt',initial_visible_lines=4,placeholder='描述要生成的内容…')
        else:
            fields.prop(self,'prompt',text='')
            op=fields.operator('bw.canvas_prompt',text='多行编辑提示词',icon='TEXT');op.tree_name=self.id_data.name;op.node_name=self.name
        if self.provider in SITES:
            fields.label(text='模型 / 尺寸 / 时长：沿用网页选择',icon='URL')
        elif self.kind not in {'TEXTURE','PBR'}:
            fields.prop(self,'model',text='对话模型' if self.provider=='CODEX' and self.kind=='IMAGE' else '模型')
            if self.provider=='CODEX' and self.kind=='IMAGE':fields.label(text='生图引擎由 Codex 内置工具选择')
        if self.provider=='TRIPO':
            if self.kind=='MESH':fields.prop(self,'faces');fields.label(text='Smart Mesh 白模；颜色 / PBR 独立节点')
            if self.kind=='IMAGE':fields.prop(self,'ratio')
        if status:
            layout.label(text={'COMPLETE':'已完成','REVIEW':'配置确认','RUNNING':'进行中','STOPPED':'已停止','NEEDS_ACTION':'需要处理','QUEUED':'等待接收','STAGING':'创建表单','FAILED':'失败'}.get(status,status),icon='CHECKMARK' if status=='COMPLETE' else 'INFO')
            for line in text_lines(record.get('message',''),34,4):layout.label(text=line)
        if record.get('review_id') and status=='REVIEW':
            if record.get('deadline'):
                seconds=max(0,int(record['deadline']/1000-time.time()))
                layout.label(text=f'连接器自动提交倒计时：{seconds} 秒',icon='TIME')
            quote=record.get('quote')
            cost=quote.get('estimated_credits') if isinstance(quote,dict) and quote.get('status')!='unknown' else None
            layout.label(text=f'预计 {cost} 账号积分' if isinstance(cost,(int,float)) else '报价未知，以账号/网站为准')
            frozen=record.get('review_input') or {}
            if frozen.get('model_version'):
                for line in text_lines('实际模型：'+frozen['model_version'],34,2):layout.label(text=line)
            row=layout.row(align=True)
            for action,label in [('edit','暂停修改'),('save','保存并提交')] if record.get('review_status')=='editing' else [('edit','暂停修改'),('confirm','确认提交')]:
                op=row.operator('bw.canvas_review',text=label);op.tree_name=self.id_data.name;op.node_name=self.name;op.action=action
        row=layout.row(align=True)
        if running:
            op=row.operator('bw.canvas_job_action',text='停止',icon='CANCEL');op.action='STOP'
        else:
            op=row.operator('bw.canvas_generate',text='配置表单' if self.provider=='TRIPO' else '发送生成',icon='PLAY')
        op.tree_name=self.id_data.name;op.node_name=self.name
        if record.get('provider')=='TRIPO' and (record.get('task_id') or record.get('review_id')):
            op=row.operator('bw.canvas_job_action',text='同步原任务',icon='FILE_REFRESH');op.action='SYNC';op.tree_name=self.id_data.name;op.node_name=self.name
        if record:
            op=layout.operator('bw.canvas_job_action',text='完整记录 / 报价',icon='TEXT');op.action='DETAIL';op.tree_name=self.id_data.name;op.node_name=self.name
        if self.job_id and (not ENGINE or self.job_id not in ENGINE.jobs):
            op=layout.operator('bw.canvas_job_action',text='读取本地记录（不联网）',icon='FILE_REFRESH');op.action='LOCAL';op.tree_name=self.id_data.name;op.node_name=self.name
        if status=='COMPLETE':
            op=layout.operator('bw.canvas_job_action',text='恢复结果卡片（不重新生成）',icon='FILE_REFRESH');op.action='RESTORE';op.tree_name=self.id_data.name;op.node_name=self.name
        if self.kind!='TEXT' and (self.provider in SITES or (self.kind=='IMAGE' and self.job_id)):
            op=layout.operator('bw.canvas_receive',text='接收网站下载文件',icon='IMPORT');op.tree_name=self.id_data.name;op.node_name=self.name


def text_lines(value,width=34,limit=5):
    lines=[]
    for paragraph in str(value).splitlines():
        for start in range(0,len(paragraph),width):
            lines.append(paragraph[start:start+width])
            if len(lines)>=limit:return lines
    return lines


def read_record(node):
    try:return generation_records.decode(node.record) if node.record else {}
    except (WorkbenchError,TypeError):
        return {'status':'NEEDS_ACTION','message':'保存的任务记录无效；请读取本地记录或停止原任务，不会自动重新生成。'}


def restore_local(tree,node,root=None):
    """Read only an owned local receipt. No worker, browser or connector startup."""
    if not node.job_id:return read_record(node)
    record=read_record(node)
    try:
        cached=generation_records.read(root or (ENGINE.root if ENGINE else local_root()),node.job_id,tree.session_id)
        if cached is not None:record=cached
    except (OSError,WorkbenchError) as exc:
        # Older local receipts may lack an owner field. Keep an already saved
        # completion instead of downgrading it or trusting a mismatched cache.
        if record.get('status')=='COMPLETE':record={**record,'local_record_warning':str(exc)}
        else:record={**record,'status':'NEEDS_ACTION','message':'本地记录未恢复：'+str(exc)}
    if not ENGINE or node.job_id not in ENGINE.jobs:record=generation_records.detached(record)
    node.record=json.dumps(record,ensure_ascii=False)
    return record


def after_load():
    for tree in bpy.data.node_groups:
        if tree.bl_idname=='BWCanvasTree':
            for node in tree.nodes:
                if node.bl_idname=='BWCanvasGenerator' and node.job_id:restore_local(tree,node)


class BWCanvasText(canvas.CanvasNode,bpy.types.Node):
    bl_idname='BWCanvasText';bl_label='文本结果';bl_icon='TEXT'
    body:StringProperty();result_id:StringProperty()
    def init(self,context):
        self.width=290;self.use_custom_color=True;self.color=(.22,.24,.31)
        self.inputs.new('BWCanvasSocket','来源');self.outputs.new('BWCanvasSocket','文本')
    def draw_buttons(self,context,layout):
        for line in text_lines(self.body,30,9):layout.label(text=line)
        op=layout.operator('bw.canvas_prompt',text='完整文本',icon='TEXT');op.tree_name=self.id_data.name;op.node_name=self.name


class BWCanvasAsset(canvas.CanvasNode,bpy.types.Node):
    bl_idname='BWCanvasAsset';bl_label='生成文件';bl_icon='FILE'
    filepath:StringProperty(subtype='FILE_PATH');kind:StringProperty();project_id:StringProperty();result_id:StringProperty()
    def init(self,context):
        self.width=290;self.use_custom_color=True;self.color=(.20,.26,.33)
        self.inputs.new('BWCanvasSocket','来源');self.outputs.new('BWCanvasSocket','模型 / 视频')
    def draw_buttons(self,context,layout):
        path=Path(self.filepath)
        layout.label(text='3D 模型' if self.kind=='MESH' else '视频结果',icon='OUTLINER_OB_MESH' if self.kind=='MESH' else 'SEQUENCE')
        layout.label(text=path.name[:35]);layout.prop(self,'filepath',text='')
        if not path.is_file():layout.label(text='文件已移动，请重新指定',icon='ERROR');return
        layout.label(text=f'{path.stat().st_size/1024/1024:.1f} MB · 已保存真实文件')
        op=layout.operator('bw.canvas_asset',text='导入建模视口' if self.kind=='MESH' else '在 Blender 预览',icon='IMPORT' if self.kind=='MESH' else 'PLAY')
        op.tree_name=self.id_data.name;op.node_name=self.name
        if self.project_id:layout.label(text='可连接颜色贴图 / PBR 节点')


def locate(operator):
    tree=bpy.data.node_groups.get(operator.tree_name)
    node=tree.nodes.get(operator.node_name) if tree and tree.bl_idname=='BWCanvasTree' else None
    if not node:raise WorkbenchError('画布节点已经移除。')
    return tree,node


def configuration(context,node):
    a=app();p=a.prefs(context);cfg=a.config_snapshot(context)
    cfg.update(tripo_config=bpy.path.abspath(p.tripo_config) if p.tripo_config else '',blender_path=bpy.app.binary_path)
    if node.provider in {'CODEX','CLAUDE'}:
        cfg.update(provider=node.provider,model=node.model.strip() or getattr(p,a.model_field(node.provider)),key='',base_url='')
    return cfg


class BW_OT_canvas_generate(bpy.types.Operator):
    bl_idname='bw.canvas_generate';bl_label='生成画布内容'
    tree_name:StringProperty();node_name:StringProperty()
    def execute(self,context):
        try:
            tree,node=locate(self);supported(node)
            if node.bl_idname!='BWCanvasGenerator':raise WorkbenchError('请选择生成节点。')
            previous=read_record(node)
            if node.job_id and previous.get('status') not in {None,'','COMPLETE','FAILED','STOPPED'}:
                raise WorkbenchError('此节点仍有关联任务；请先同步或停止原任务，再明确发起新的生成。')
            images,notes,project=connected(node);prompt=node.prompt.strip()
            if notes:prompt+='\n\n'+'\n'.join(notes)
            if not prompt.strip() and not (node.kind in {'PBR','MESH'} and (project or images)):raise WorkbenchError('请先填写提示词或连接上游文本。')
            if node.kind in {'TEXTURE','PBR'} and not project:raise WorkbenchError('请连接已有 Tripo 模型结果，不重新生成几何体。')
            get_engine().new(node,tree,configuration(context,node),prompt,vision.wire_images(images),parameters(node),project)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_canvas_generation_add(bpy.types.Operator):
    bl_idname='bw.canvas_generation_add';bl_label='新增生成节点';bl_options={'REGISTER','UNDO'}
    kind:EnumProperty(items=KINDS)
    def execute(self,context):
        tree=canvas.current(context)
        if not tree:return {'CANCELLED'}
        if len(tree.nodes)>=canvas.MAX_NODES:self.report({'WARNING'},'画布节点已满。');return {'CANCELLED'}
        node=tree.nodes.new('BWCanvasGenerator');node.kind=self.kind
        node.provider='TRIPO' if self.kind in {'MESH','TEXTURE','PBR'} else 'RUNNINGHUB' if self.kind=='VIDEO' else 'CODEX'
        node.label=dict((k,t) for k,t,_ in KINDS)[self.kind]+'生成'
        r=next((r for r in context.area.regions if r.type=='WINDOW'),None)
        position=r.view2d.region_to_view(r.width*.35,r.height*.65) if r else (0,0)
        node.location=canvas.free_position(tree,position,ignore=(node,))
        for n in tree.nodes:n.select=n==node
        tree.nodes.active=node
        return {'FINISHED'}


class BW_OT_canvas_review(bpy.types.Operator):
    bl_idname='bw.canvas_review';bl_label='Tripo 原生配置'
    tree_name:StringProperty();node_name:StringProperty();action:StringProperty()
    def execute(self,context):
        try:
            _,node=locate(self);engine=get_engine();job=engine.jobs.get(node.job_id)
            if not job:raise WorkbenchError('请先同步原任务。')
            if self.action not in {'edit','save','confirm'}:raise WorkbenchError('未知表单操作。')
            edits=None
            if self.action=='save':
                edits={**job.get('review_input',{}),**parameters(node)}
                if not node.model.strip() and node.kind in {'IMAGE','MESH'}:edits.pop('model_version',None)
                if 'prompt' in edits:edits['prompt']=node.prompt
            engine.review_action(job,self.action,edits)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_canvas_job_action(bpy.types.Operator):
    bl_idname='bw.canvas_job_action';bl_label='生成任务操作'
    tree_name:StringProperty();node_name:StringProperty();action:StringProperty()
    def execute(self,context):
        try:
            tree,node=locate(self);engine=get_engine()
            if self.action=='STOP':
                if node.job_id in engine.jobs:engine.stop(node.job_id)
                else:
                    record=read_record(node);record.update(status='STOPPED',message='本地已停止；原账号任务请在服务端核对。')
                    node.record=json.dumps(record,ensure_ascii=False)
            elif self.action=='DETAIL':
                name='BW 生成记录 · '+(node.job_id or node.name)[:12]
                app().put_text(name,json.dumps(read_record(node),ensure_ascii=False,indent=2))
                bpy.ops.bw.text(name=name)
            elif self.action=='RESTORE':
                record=read_record(node)
                if record.get('status')!='COMPLETE':raise WorkbenchError('原任务尚未完成，请先同步原任务。')
                deliver(tree,node,record)
            elif self.action=='LOCAL':
                record=restore_local(tree,node)
                if record.get('status')=='COMPLETE':deliver(tree,node,record)
            elif self.action=='SYNC':
                record=restore_local(tree,node)
                if record.get('provider')!='TRIPO' or record.get('kind') not in SUPPORTED['TRIPO']:
                    raise WorkbenchError('此通道只支持读取本地记录，不会把同步变成新的生成。')
                if record.get('id')!=node.job_id or record.get('session')!=tree.session_id:raise WorkbenchError('原任务身份与画布不匹配。')
                engine.folder(node.job_id)
                if not record.get('task_id') and not record.get('review_id'):raise WorkbenchError('没有原任务标识，不创建替代任务。')
                job=engine.jobs.get(node.job_id)
                if job and job.get('worker') and job['worker'].is_alive():return {'FINISHED'}
                job={**record,'id':node.job_id,'tree':tree.name,'node':node.name,'session':tree.session_id,
                     'cancel':threading.Event(),'config':configuration(context,node),'images':[]}
                engine.jobs[node.job_id]=job
                worker=threading.Thread(target=engine.work,args=(job,True),daemon=True);job['worker']=worker;worker.start()
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_canvas_prompt(bpy.types.Operator):
    bl_idname='bw.canvas_prompt';bl_label='画布提示词'
    tree_name:StringProperty();node_name:StringProperty()
    def execute(self,context):
        try:
            tree,node=locate(self)
            name='BW 画布输入 · '+uuid.uuid4().hex[:8]
            text=bpy.data.texts.new(name);text.write(node.prompt if node.bl_idname=='BWCanvasGenerator' else node.body)
            text['_bw_canvas_tree']=tree.name;text['_bw_canvas_node']=node.name
            # Use Blender's actual multiline Text Editor, scoped to a duplicate area.
            area=context.area;before={w.as_pointer() for w in context.window_manager.windows}
            bpy.ops.screen.area_dupli('INVOKE_DEFAULT')
            def show():
                windows=[w for w in bpy.context.window_manager.windows if w.as_pointer() not in before]
                if windows:
                    ar=max(windows[-1].screen.areas,key=lambda a:a.width*a.height);ar.type='TEXT_EDITOR';ar.spaces.active.text=text
                    ar.spaces.active.show_word_wrap=True;ar.spaces.active.font_size=16
            bpy.app.timers.register(show,first_interval=.15)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


def draft_header(self,context):
    text=getattr(context.space_data,'text',None)
    if text and text.get('_bw_canvas_tree'):
        self.layout.operator('bw.canvas_prompt_apply',text='应用到生成节点',icon='CHECKMARK')


class BW_OT_canvas_prompt_apply(bpy.types.Operator):
    bl_idname='bw.canvas_prompt_apply';bl_label='应用画布提示词'
    def execute(self,context):
        text=context.space_data.text;tree=bpy.data.node_groups.get(text.get('_bw_canvas_tree',''))
        node=tree.nodes.get(text.get('_bw_canvas_node','')) if tree else None
        if not node:self.report({'WARNING'},'原节点已移除。');return {'CANCELLED'}
        record=read_record(node) if node.bl_idname=='BWCanvasGenerator' else {}
        if record.get('status') not in TERMINAL|{None,''} and record.get('review_status')!='editing':
            self.report({'WARNING'},'任务进行中；先暂停表单修改。');return {'CANCELLED'}
        if node.bl_idname=='BWCanvasGenerator':node.prompt=text.as_string()
        else:node.body=text.as_string()
        self.report({'INFO'},'已写回画布节点。');return {'FINISHED'}


class BW_OT_canvas_receive(bpy.types.Operator,ImportHelper):
    bl_idname='bw.canvas_receive';bl_label='接收网页生成结果'
    tree_name:StringProperty();node_name:StringProperty()
    filename_ext=''
    filter_glob:StringProperty(default='*.png;*.jpg;*.jpeg;*.webp;*.glb;*.mp4;*.webm',options={'HIDDEN'})
    def execute(self,context):
        try:
            from .web_bridge import asset_extension, MAX_ASSET
            tree,node=locate(self);path=Path(self.filepath)
            if not path.is_file() or not 0<path.stat().st_size<=MAX_ASSET:raise WorkbenchError('请选择 256 MB 以内的实际结果文件。')
            with path.open('rb') as f:suffix=asset_extension(f.read(32),path.name)
            kind='IMAGE' if suffix in {'.png','.jpg','.jpeg','.webp'} else 'MESH' if suffix=='.glb' else 'VIDEO'
            if kind!=node.kind:raise WorkbenchError('所选文件与此节点的生成类型不符。')
            if kind=='IMAGE':
                from .attachments import load
                load(str(path))  # Decode before replacing the original job association.
            old=read_record(node);engine=get_engine();ident=uuid.uuid4().hex
            # Local reception has its own identity. Never clear an old worker's
            # cancellation flag or let its delayed event overwrite this result.
            dest=engine.folder(ident)/('result'+suffix);shutil.copyfile(path,dest)
            record={'id':ident,'session':tree.session_id,'kind':node.kind,'provider':node.provider,'status':'COMPLETE',
                    'message':'已接收用户选择的网站下载文件。','files':[str(dest)],'text':'',
                    'source_job':{k:old[k] for k in ('id','provider','task_id','review_id') if k in old},'received_locally':True}
            if node.job_id in engine.jobs:engine.stop(node.job_id)
            node.job_id=ident;node.result_seen='';node.record=json.dumps(record,ensure_ascii=False)
            engine.update({**record,'cancel':threading.Event()},'COMPLETE',record['message'])
            deliver(tree,node,record)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_canvas_asset(bpy.types.Operator):
    bl_idname='bw.canvas_asset';bl_label='打开生成资产';bl_options={'REGISTER','UNDO'}
    tree_name:StringProperty();node_name:StringProperty()
    def execute(self,context):
        from . import composer
        try:
            tree,node=locate(self)
            if not Path(node.filepath).is_file():raise WorkbenchError('结果文件已移动。')
            if node.kind=='MESH':
                with composer.target(composer.origin(context)) as ctx:
                    if app().current_session(ctx,create=True)['id']!=tree.session_id:raise WorkbenchError('请切回此画布的场景会话，再导入模型。')
                    app().R.status=app().import_model(node.filepath)
            else:
                clip=bpy.data.movieclips.load(node.filepath,check_existing=True)
                before={w.as_pointer() for w in context.window_manager.windows};bpy.ops.screen.area_dupli('INVOKE_DEFAULT')
                def show():
                    windows=[w for w in bpy.context.window_manager.windows if w.as_pointer() not in before]
                    if windows:
                        area=max(windows[-1].screen.areas,key=lambda a:a.width*a.height);area.type='CLIP_EDITOR';area.spaces.active.clip=clip
                bpy.app.timers.register(show,first_interval=.15)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_canvas_accounts(bpy.types.Operator):
    bl_idname='bw.canvas_accounts';bl_label='生成账号连接'
    def invoke(self,context,event):get_engine();return context.window_manager.invoke_popup(self,width=510)
    def draw(self,context):
        engine=get_engine();layout=self.layout
        layout.label(text='账号通道，不嵌入网站整页，不要求 API Key',icon='USER')
        box=layout.box();box.label(text='Tripo Studio · '+engine.tripo_status)
        row=box.row(align=True)
        row.operator('bw.canvas_connect',text='检测现有账号').action='PROBE'
        row.operator('bw.canvas_connect',text='登录 Tripo').action='LOGIN'
        box=layout.box();box.label(text='网页伴侣 · RunningHub / Antigravity / 其他网页')
        row=box.row(align=True);row.operator('bw.canvas_connect',text='复制配对码').action='PAIR';row.operator('bw.canvas_connect',text='扩展文件夹').action='FOLDER'
        box.label(text='浏览器扩展 → 加载已解压扩展 → 配对 → 绑定当前页')
        if engine.web:
            tabs=engine.web.live_tabs()
            for tab in tabs:box.label(text=tab['service']+' · '+', '.join(tab['kinds'])+' · 已连接',icon='CHECKMARK')
            if not tabs:box.label(text='尚未绑定生成页；打开网址不代表已经接通')
        box=layout.box();box.label(text='Codex / Claude Code：复用 AI 工作台设置中的本机登录')
        box.label(text='Codex 支持内置生图；Claude Code 只用于文本')
    def execute(self,context):return {'FINISHED'}


class BW_OT_canvas_connect(bpy.types.Operator):
    bl_idname='bw.canvas_connect';bl_label='连接账号通道'
    action:StringProperty()
    def execute(self,context):
        try:
            engine=get_engine();p=app().prefs(context)
            if self.action in {'PROBE','LOGIN'}:
                engine.tripo_status='正在连接…';engine.probe({'tripo_config':bpy.path.abspath(p.tripo_config) if p.tripo_config else '',
                                                          'blender_path':bpy.app.binary_path},self.action=='LOGIN')
            elif self.action=='PAIR':
                context.window_manager.clipboard=engine.browser().pairing
                self.report({'INFO'},'一次性配对码已复制；仅粘贴到网页伴侣，不要发送给网站。')
            elif self.action=='FOLDER':bpy.ops.wm.path_open(filepath=str(Path(__file__).parent/'browser_companion'))
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}


class BW_MT_generation(bpy.types.Menu):
    bl_idname='BW_MT_generation';bl_label='生成'
    def draw(self,context):
        for kind,label,_ in KINDS:self.layout.operator('bw.canvas_generation_add',text=label).kind=kind
        self.layout.separator();self.layout.operator('bw.canvas_add',text='Agent 建模任务').kind='BWCanvasTask'
        self.layout.operator('bw.canvas_add',text='说明 / 提示词').kind='BWCanvasNote'


def deliver(tree,node,record):
    selected=[n.name for n in tree.nodes if n.select];active=tree.nodes.active
    results=[];created=[]
    try:
        expected=[]
        if record.get('text') and record.get('kind',node.kind)=='TEXT':expected.append((node.job_id,'TEXT',record['text']))
        for index,path in enumerate(record.get('files',[])):expected.append((node.job_id+':'+str(index),'FILE',path))
        if not expected:raise WorkbenchError('任务没有可展示的实际文本或文件。')
        existing={getattr(n,'result_id',''):n for n in tree.nodes if getattr(n,'result_id','')}
        missing=[entry for entry in expected if entry[0] not in existing]
        if len(tree.nodes)+len(missing)>canvas.MAX_NODES:raise WorkbenchError('画布已满；整理节点后点「恢复结果卡片」，不会重新生成。')
        for ident,kind,value in missing:
            if kind=='FILE' and not Path(value).is_file():raise WorkbenchError('结果文件已移动：'+str(value))
        for ident,kind,value in expected:
            if ident in existing:
                results.append(existing[ident]);continue
            if kind=='TEXT':
                result=tree.nodes.new('BWCanvasText');created.append(result)
                result.body=value;result.result_id=ident;results.append(result);continue
            path=value
            p=Path(path)
            if p.suffix.lower() in {'.png','.jpeg','.jpg','.webp'}:
                from .attachments import load
                item=load(str(p));item['label']=node.label or '生成图片'
                result=canvas.add_image(tree,item,result_id=ident);created.append(result)
                result.label='图片结果';result['_bw_generated']=True
            else:
                result=tree.nodes.new('BWCanvasAsset');created.append(result);result.filepath=str(p);result.kind='VIDEO' if p.suffix.lower() in {'.mp4','.webm'} else 'MESH'
                result.project_id=record.get('project_id','');result.result_id=ident
                result.label='视频结果' if result.kind=='VIDEO' else '3D 结果'
            results.append(result)
        unplaced=list(created)
        for index,result in enumerate(results):
            if result in created:
                result.location=canvas.free_position(tree,(node.location.x+400,node.location.y-index*420),width=result.width,ignore=unplaced)
                unplaced.remove(result)
            if not any(link.from_node==node for link in result.inputs[0].links):tree.links.new(node.outputs[0],result.inputs[0])
        node.result_seen=node.job_id
    except Exception:
        for result in created:tree.nodes.remove(result)
        raise
    finally:
        for n in tree.nodes:n.select=n.name in selected
        tree.nodes.active=active


def pump():
    if ENGINE is None:return
    latest={}
    while True:
        try:ident,record=ENGINE.events.get_nowait();latest[ident]=record
        except queue.Empty:break
    for ident,record in latest.items():
        if 'web' in record:
            web=record['web'];job=ENGINE.jobs.get(ident)
            if not job:continue
            record=ENGINE.update(job,web['status'],web.get('message',''),files=web.get('files',[]),text=web.get('text',''),emit=False)
            if record is None:continue
        # Locate by durable job id, never a stale bpy pointer from a worker.
        for tree in bpy.data.node_groups:
            if tree.bl_idname!='BWCanvasTree':continue
            for node in tree.nodes:
                if node.bl_idname!='BWCanvasGenerator' or node.job_id!=ident:continue
                node.record=json.dumps(record,ensure_ascii=False)
                if record.get('status')=='COMPLETE':
                    try:deliver(tree,node,record)
                    except Exception as exc:
                        record['message']='文件已接收，显示待处理：'+str(exc);node.record=json.dumps(record,ensure_ascii=False)
    if latest:canvas.redraw()


def close():
    global ENGINE
    if ENGINE:ENGINE.close();ENGINE=None


def register_ui():bpy.types.TEXT_HT_header.append(draft_header)
def unregister_ui():close();bpy.types.TEXT_HT_header.remove(draft_header)


CLASSES=(BWCanvasGenerator,BWCanvasText,BWCanvasAsset,BW_OT_canvas_generate,BW_OT_canvas_generation_add,
         BW_OT_canvas_review,BW_OT_canvas_job_action,BW_OT_canvas_prompt,BW_OT_canvas_prompt_apply,
         BW_OT_canvas_receive,BW_OT_canvas_asset,BW_OT_canvas_accounts,BW_OT_canvas_connect,BW_MT_generation)
