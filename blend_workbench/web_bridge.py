# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback-only mailbox for the user-paired browser companion.

No remote generation API, browser-cookie access, arbitrary URL fetching, script
execution or arbitrary file reads. A job can be claimed once by one bound tab.
The Blender owner supplies only explicitly connected image bytes.
"""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlsplit
import uuid

from .core import WorkbenchError

SITES={
    'RUNNINGHUB':('runninghub.ai','runninghub.cn'),
    'TRIPO_WEB':('tripo3d.ai',),
    'CHATGPT_WEB':('chatgpt.com',),
    'CLAUDE_WEB':('claude.ai',),
    'ANTIGRAVITY_WEB':('antigravity.google.com','antigravity.google'),
}
MAX_ASSET=256*1024*1024
MAX_CHUNK=1024*1024
KINDS={'TEXT','IMAGE','VIDEO','MESH'}


def site_url(service,url):
    u=urlsplit(url)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (None,443):
        raise WorkbenchError('请绑定该服务的 HTTPS 正式页面。')
    if not any(u.hostname==h or u.hostname.endswith('.'+h) for h in SITES.get(service,())):
        raise WorkbenchError('页面域名与选择的账号服务不一致。')
    return u.scheme+'://'+u.netloc+u.path


def asset_extension(data,name):
    suffix=Path(name).suffix.lower()
    allowed={'.png':lambda b:b.startswith(b'\x89PNG\r\n\x1a\n'),
             '.jpg':lambda b:b.startswith(b'\xff\xd8'),'.jpeg':lambda b:b.startswith(b'\xff\xd8'),
             '.webp':lambda b:b[:4]==b'RIFF' and b[8:12]==b'WEBP',
             '.glb':lambda b:b[:4]==b'glTF',
             '.mp4':lambda b:b[4:8]==b'ftyp',
             '.webm':lambda b:b[:4]==b'\x1aE\xdf\xa3'}
    if suffix not in allowed or not allowed[suffix](data[:32]):
        raise WorkbenchError('结果应为真实 PNG/JPEG/WebP、GLB 或 MP4/WebM；不接收网页和可执行文件。')
    return suffix


class BrowserBridge:
    def __init__(self,root,on_event):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True)
        self.on_event=on_event;self.lock=threading.RLock();self.jobs={};self.tabs={};self.revoked_tabs=set()
        self.token=secrets.token_urlsafe(32);self.origin=None
        bridge=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def client_origin(self):
                origin=self.headers.get('Origin','')
                if not origin:
                    extension=self.headers.get('X-BW-Extension','')
                    if re.fullmatch(r'[a-p]{32}',extension):origin='chrome-extension://'+extension
                return origin
            def origin_ok(self):
                origin=self.client_origin()
                return bool(re.fullmatch(r'chrome-extension://[a-p]{32}',origin)) and (bridge.origin is None or bridge.origin==origin)
            def check(self):
                return (self.client_address[0]=='127.0.0.1' and self.headers.get('Host')==f'127.0.0.1:{bridge.port}'
                        and self.origin_ok() and secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+bridge.token))
            def answer(self,status,value):
                raw=json.dumps(value,ensure_ascii=False).encode()
                self.send_response(status)
                if self.origin_ok() and self.headers.get('Origin'):self.send_header('Access-Control-Allow-Origin',self.headers['Origin'])
                self.send_header('Vary','Origin');self.send_header('Cache-Control','no-store')
                self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)))
                self.end_headers();self.wfile.write(raw)
            def do_OPTIONS(self):
                if not self.origin_ok():self.answer(403,{'error':'origin'});return
                self.send_response(204);self.send_header('Access-Control-Allow-Origin',self.headers['Origin'])
                self.send_header('Access-Control-Allow-Methods','POST, OPTIONS')
                self.send_header('Access-Control-Allow-Headers','Authorization, Content-Type, X-BW-Extension')
                self.send_header('Access-Control-Allow-Private-Network','true')
                self.send_header('Vary','Origin');self.end_headers()
            def do_POST(self):
                if not self.check():self.answer(403,{'error':'请在 Blender 重新复制配对码。'});return
                try:
                    size=int(self.headers.get('Content-Length','0'))
                    if not 1<=size<=2*1024*1024:raise WorkbenchError('请求大小无效。')
                    value=json.loads(self.rfile.read(size))
                    if not isinstance(value,dict):raise WorkbenchError('请求格式无效。')
                    with bridge.lock:
                        if bridge.origin is None:bridge.origin=self.client_origin()
                        result=bridge.dispatch(self.path,value)
                    self.answer(200,result)
                except Exception as exc:self.answer(400,{'error':str(exc)[:500]})
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=True;self.port=self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,daemon=True,name='BW browser mailbox').start()

    @property
    def pairing(self):return f'http://127.0.0.1:{self.port}/#token={self.token}'

    def close(self):
        with self.lock:
            for job in self.jobs.values():
                if job['status'] not in {'COMPLETE','STOPPED'}:
                    self.abort_upload(job)
                    self.change(job,'STOPPED','Blender 已断开；网页上已提交的任务可能仍在运行。')
        self.server.shutdown();self.server.server_close()

    def snapshot(self,job):
        return {k:v for k,v in job.items() if k not in {'references','upload','lease'}}

    def change(self,job,status,message='',**fields):
        job.update(status=status,message=message,updated=time.time(),**fields)
        if status in {'COMPLETE','STOPPED'}:job['references']=[]
        clean=self.snapshot(job)
        folder=self.root/job['id'];folder.mkdir(exist_ok=True)
        temp=folder/'job.tmp';temp.write_text(json.dumps(clean,ensure_ascii=False,indent=2),encoding='utf-8')
        temp.replace(folder/'job.json')
        self.on_event(job['id'],clean)

    def enqueue(self,service,kind,prompt,references,model='',ident=None):
        if service not in SITES or kind not in KINDS:raise WorkbenchError('此网页服务不支持该节点。')
        with self.lock:
            if not any(t['service']==service and kind in t['kinds'] and time.time()-t['seen']<30 for t in self.tabs.values()):
                raise WorkbenchError('该服务尚未连接：请用浏览器伴侣绑定已登录页面。')
            jid=ident or uuid.uuid4().hex
            if not re.fullmatch(r'[0-9a-f]{32}',jid) or jid in self.jobs:raise WorkbenchError('任务标识无效或已存在，不重复创建。')
            job={'id':jid,'service':service,'kind':kind,'prompt':prompt,'model':model,
                 'references':references,'status':'QUEUED','created':time.time(),'tab':'','lease':'','files':[]}
            # A failed local receipt write must not publish a claimable job.
            self.change(job,'QUEUED','等待已绑定网页领取；不会更换模型或账号。');self.jobs[jid]=job
            return jid

    def stop(self,jid):
        with self.lock:
            job=self.jobs.get(jid)
            if job and job['status'] not in {'COMPLETE','STOPPED'}:
                self.abort_upload(job)
                self.change(job,'STOPPED','已停止本地操作；网页已提交的生成需在网站取消，额度不自动退回。')

    def abort_upload(self,job):
        upload=job.pop('upload',None)
        if upload:
            path=Path(upload['path']).resolve()
            if path.parent==(self.root/job['id']).resolve() and path.name=='transfer.part':
                path.unlink(missing_ok=True)

    def live_tabs(self):
        with self.lock:return [dict(t) for t in self.tabs.values() if time.time()-t['seen']<30]

    def dispatch(self,path,data):
        if path=='/hello':return {'version':2,'name':'Blend Workbench','port':self.port}
        tab=str(data.get('tab',''))
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',tab):raise WorkbenchError('缺少已配对的标签页标识。')
        if path=='/disconnect':
            self.revoked_tabs.add(tab)
            self.tabs.pop(tab,None)
            for job in self.jobs.values():
                if job['tab']==tab and job['status'] not in {'COMPLETE','STOPPED'}:
                    self.abort_upload(job)
                    self.change(job,'NEEDS_ACTION','浏览器绑定已断开；核对原网页结果，或停止本地任务后再连接。',disconnected=True)
            return {'ok':True}
        if path=='/bind':
            service=data.get('service','');url=site_url(service,data.get('url',''))
            kinds=[k for k in data.get('kinds',[]) if k in KINDS]
            old=self.tabs.get(tab)
            if old and (old['url']!=url or old['service']!=service):raise WorkbenchError('旧绑定标识不用于另一网页。')
            self.revoked_tabs.discard(tab)
            self.tabs[tab]={'tab':tab,'service':service,'url':url,'kinds':kinds,'seen':time.time()}
            return {'ok':True}
        if path=='/poll':
            if tab in self.revoked_tabs:raise WorkbenchError('旧页面已解绑；请显式重新绑定，不领取后续任务。')
            service=data.get('service','');url=site_url(service,data.get('url',''))
            kinds=[k for k in data.get('kinds',[]) if k in KINDS]
            old=self.tabs.get(tab)
            if old and (old['service']!=service or old['url']!=url):
                for job in self.jobs.values():
                    if job['tab']==tab and job['status'] not in {'COMPLETE','STOPPED'}:
                        self.change(job,'NEEDS_ACTION','网页发生切换，请确认原任务；不会重复提交。')
                raise WorkbenchError('页面已切换，请重新绑定；原任务请在历史中核对。')
            self.tabs[tab]={'tab':tab,'service':service,'url':url,'kinds':kinds,'seen':time.time()}
            # Claim is permanent, never automatically return a timed-out job to the queue.
            active=next((j for j in self.jobs.values() if j['tab']==tab and j['status'] not in {'COMPLETE','STOPPED'}),None)
            if active:
                if active.get('disconnected'):self.change(active,'NEEDS_ACTION','已重新关联原任务；未重新填入或点击生成。',disconnected=False)
                return {'active':{'id':active['id'],'status':active['status']}}
            job=next((j for j in self.jobs.values() if j['service']==service and j['kind'] in kinds and j['status']=='QUEUED'),None)
            if not job:return {'idle':True}
            job['tab']=tab;job['lease']=secrets.token_urlsafe(24)
            self.change(job,'CLAIMED','网页已领取；提交结果未知时不自动重试。',page=url)
            return {'job':self.for_browser(job)}
        job=self.jobs.get(data.get('id'))
        if not job or job['tab']!=tab or not secrets.compare_digest(str(data.get('lease','')),job.get('lease','')):
            raise WorkbenchError('任务与标签页不匹配。')
        if tab in self.tabs:self.tabs[tab]['seen']=time.time()
        if path=='/state':return {'status':job['status'],'submit_attempted':job.get('submit_attempted',False),'disconnected':job.get('disconnected',False)}
        if job['status'] in {'STOPPED','COMPLETE'}:raise WorkbenchError('该任务已经结束；保留网站上的结果，不再更改节点。')
        if job.get('disconnected'):raise WorkbenchError('此网页已解绑，请先重新关联原任务。')
        if path=='/refill':
            if job.get('submit_attempted'):raise WorkbenchError('原任务已有提交尝试；只取回原结果，不重新填入或提交。')
            return {'job':self.for_browser(job)}
        if path=='/event':
            status=data.get('status')
            if status not in {'FILLED','SUBMITTING','RUNNING','NEEDS_ACTION','FAILED'}:raise WorkbenchError('无效任务状态。')
            if status=='FAILED':status='NEEDS_ACTION'  # A page error is not proof that a paid submission failed.
            if status=='FILLED' and job.get('submit_attempted'):raise WorkbenchError('已提交的任务不重新填入。')
            if status=='SUBMITTING':
                if job.get('submit_attempted'):raise WorkbenchError('该任务已有提交尝试，请核对网站，禁止重复点击。')
                if job['status']!='FILLED':raise WorkbenchError('请先完成本次任务填写。')
                job['submit_attempted']=True
            self.change(job,status,str(data.get('message',''))[:1000]);return {'ok':True}
        if path=='/text':
            if job['kind']!='TEXT':raise WorkbenchError('请返回相应媒体文件，不要把网页文字当成生成完成。')
            content=str(data.get('text','')).strip()
            if not content or len(content)>100000:raise WorkbenchError('文本结果为空或过大。')
            self.change(job,'COMPLETE','已回传用户选择的网页文本。',text=content)
            return {'ok':True}
        if path=='/asset/start':
            name=str(data.get('name',''))
            size=data.get('size',0)
            if type(size)!=int or not 0<size<=MAX_ASSET:raise WorkbenchError('单个结果限制 256 MB。')
            if job.get('upload'):raise WorkbenchError('已有文件在回传。')
            if len(job['files'])>=4:raise WorkbenchError('单任务最多回传 4 个结果。')
            job['upload']={'name':Path(name).name,'size':size,'offset':0,'path':str(self.root/job['id']/'transfer.part')}
            Path(job['upload']['path']).write_bytes(b'');return {'ok':True}
        if path=='/asset/abort':
            self.abort_upload(job)
            return {'ok':True}
        if path=='/asset/chunk':
            upload=job.get('upload')
            if not upload or data.get('offset')!=upload['offset']:raise WorkbenchError('回传序号不一致，请检查任务，不会创建新生成。')
            raw=base64.b64decode(data.get('data',''),validate=True)
            if not 0<len(raw)<=MAX_CHUNK or upload['offset']+len(raw)>upload['size']:raise WorkbenchError('回传块大小无效。')
            with open(upload['path'],'ab') as out:out.write(raw)
            upload['offset']+=len(raw);return {'offset':upload['offset']}
        if path=='/asset/finish':
            upload=job.get('upload')
            if not upload or upload['offset']!=upload['size']:raise WorkbenchError('文件回传尚未完成。')
            path=Path(upload['path'])
            with path.open('rb') as f:suffix=asset_extension(f.read(32),upload['name'])
            expected={'IMAGE':{'.png','.jpg','.jpeg','.webp'},'VIDEO':{'.mp4','.webm'},'MESH':{'.glb'}}
            if suffix not in expected.get(job['kind'],set()):raise WorkbenchError('回传文件与该生成节点类型不一致。')
            dest=path.with_name(f'result-{len(job["files"])+1}'+suffix);path.replace(dest)
            job['files'].append(str(dest));job.pop('upload',None)
            self.change(job,'COMPLETE','网页结果已保存，等待 Blender 创建结果卡片。')
            return {'ok':True}
        raise WorkbenchError('未知浏览器操作。')

    def for_browser(self,job):
        return {**self.snapshot(job),'lease':job['lease'],
                'references':[{'name':f'reference-{i+1}.png','mime':im['mime'],
                               'data':base64.b64encode(im['data']).decode()} for i,im in enumerate(job['references'])]}
