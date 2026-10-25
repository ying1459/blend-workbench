# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded local receipts. Reading a .blend or receipt never resumes generation."""
import json
from pathlib import Path
import re

from .core import WorkbenchError

MAX_RECORD=2*1024*1024
FINAL={'COMPLETE','FAILED','STOPPED'}
STATES=FINAL|{'NEEDS_ACTION','QUEUED','CLAIMED','FILLED','SUBMITTING','RUNNING','REVIEW','STAGING'}


def folder(root,ident,create=False):
    if not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}',ident):
        raise WorkbenchError('任务标识无效；不会读取或写入其他目录。')
    if re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])',ident,re.I):
        raise WorkbenchError('任务标识使用了系统保留名称。')
    root=Path(root).resolve();path=(root/ident).resolve()
    if path.parent!=root:raise WorkbenchError('任务目录已改变；请检查本地存储位置。')
    if create:path.mkdir(parents=True,exist_ok=True)
    return path


def decode(raw):
    if not isinstance(raw,str) or len(raw.encode('utf-8'))>MAX_RECORD:raise WorkbenchError('任务记录过大或格式无效。')
    try:r=json.loads(raw)
    except (ValueError,RecursionError) as exc:raise WorkbenchError('任务记录 JSON 损坏。') from exc
    if not isinstance(r,dict):raise WorkbenchError('任务记录应是对象。')
    if not isinstance(r.get('status'),str) or r['status'] not in STATES:raise WorkbenchError('任务状态无效。')
    for key in ('id','provider','kind','session','task_id','review_id','message','text','project_id'):
        if key in {'task_id','review_id','project_id'} and r.get(key) is None:continue
        if key in r and not isinstance(r[key],str):raise WorkbenchError('任务字段类型无效：'+key)
    if not isinstance(r.get('files',[]),list) or len(r.get('files',[]))>16 or any(not isinstance(p,str) for p in r.get('files',[])):
        raise WorkbenchError('任务文件列表无效。')
    return r


def read(root,ident,session):
    directory=folder(root,ident);path=directory/'record.json'
    if not path.is_file():return None
    if path.resolve().parent!=directory or path.stat().st_size>MAX_RECORD:raise WorkbenchError('本地任务记录位置或大小无效。')
    record=decode(path.read_text(encoding='utf-8'))
    if record.get('id')!=ident or record.get('session')!=session:raise WorkbenchError('本地记录与当前画布会话不匹配。')
    return record


def detached(record):
    result=dict(record)
    if result.get('status') not in FINAL:
        message=result.get('message','')
        result.update(restored_state=result.get('restored_state',result.get('status')),status='NEEDS_ACTION',detached=True)
        if not record.get('detached'):
            result['message']='已恢复记录，未继续生成。可读取本地结果；Tripo 可同步原任务。\n'+message[:1200]
    return result
