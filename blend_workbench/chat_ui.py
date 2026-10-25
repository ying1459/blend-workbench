# SPDX-License-Identifier: GPL-3.0-or-later
"""Native controls and a dedicated local chat window sharing one agent/runtime."""
import base64
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import time
import webbrowser

import bpy
from bpy.props import BoolProperty, StringProperty

from . import agent, sessions, vision, workflow_data as wd
from .chat_host import ChatHost
from .core import WorkbenchError, redact


def app():
    from . import addon
    return addon


def image_items(rec):
    if not rec:
        return []
    items = list(rec.get('images', []))
    for run in rec.get('agent_runs', [])[-3:]:
        for step in run['steps']:
            for attempt in step['attempts']:
                items += attempt['before'] + [i for c in attempt['captures'] for i in c['images']]
    return items


def publish():
    a = app()
    host = a.R.chat
    if not host or host.closed:
        return
    context = bpy.context
    rec = a.current_session(context)
    p = a.prefs(context)
    runs = copy_runs(rec)
    models = [{'id': m['id'], 'name': m['name']} for m in a.R.models]
    snapshot = {'ready': True, 'version': '0.5.0', 'scene': context.scene.name, 'binding': [a.R.epoch, a.scene_uid(context.scene), rec['id'] if rec else ''],
                'session': rec['id'] if rec else '', 'title': rec['title'] if rec else '新对话',
                'sessions': [{'id': s['id'], 'title': s['title']} for s in a.R.store.sessions.values() if s['scene'] == a.scene_uid(context.scene)],
                'busy': a.R.busy, 'agent_busy': bool(a.R.agent), 'status': a.R.status,
                'task': {k: a.R.task.get(k, '') for k in ('kind', 'state')},
                'elapsed': round(time.monotonic() - a.R.task.get('started', time.monotonic()), 1) if a.R.busy else a.R.task.get('duration', 0),
                'provider': p.provider, 'model': getattr(p, a.model_field(p.provider)), 'models': models,
                'messages': rec['messages'][-40:] if rec else [], 'stream': a.R.streams.get(rec['id']) if rec else None,
                'runs': runs, 'images': rec.get('images', []) if rec else [],
                'limit': p.agent_actions, 'mode': context.window_manager.bw_state.execution_mode}
    pixels = {}
    for im in image_items(rec):
        if im['id'] not in host.images:
            found = vision.find_image(im['id'])
            if found:
                pixels[im['id']] = bytes(found.packed_file.data)
    # No live object references, credentials, code execution grants or provider configs cross this boundary.
    host.publish(json.loads(json.dumps(snapshot, ensure_ascii=False)), pixels)


def copy_runs(rec):
    return [{k: r[k] for k in ('id', 'title', 'state', 'phase', 'rounds', 'limit', 'notice', 'events', 'steps', 'visual_checked')}
            for r in rec.get('agent_runs', [])[-3:]] if rec else []


def open_chat(context, launch=True):
    a = app()
    a.current_session(context, create=True)
    if not a.R.chat or a.R.chat.closed:
        runtime = a.R
        a.R.chat = ChatHost(lambda: runtime.cancel.set())
    publish()
    if launch:
        url = a.R.chat.url
        edge = Path(os.environ.get('PROGRAMFILES(X86)', 'C:/Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
        if os.name == 'nt' and edge.is_file():
            subprocess.Popen([str(edge), '--app=' + url, '--window-size=720,900', '--no-first-run'])
        else:
            webbrowser.open(url)
    return a.R.chat


def pump():
    a = app()
    host = a.R.chat
    if not host:
        return
    # Bound UI-origin work per Blender tick.
    for _ in range(4):
        try:
            command = host.commands.get_nowait()
        except queue.Empty:
            break
        try:
            action = command['action']
            rec = a.current_session(bpy.context)
            binding = [a.R.epoch, a.scene_uid(bpy.context.scene), rec['id'] if rec else '']
            if command.get('binding') != binding:
                raise WorkbenchError('聊天窗口对应的项目 / 会话已变化，请等界面同步后重试。')
            if action == 'stop':
                if a.R.agent:
                    agent.stop()
                elif a.R.busy:
                    bpy.ops.bw.cancel()
            elif action == 'send':
                text = command.get('text', '').strip()
                if a.R.agent:
                    agent.interject(text)
                else:
                    agent.start(bpy.context, text)
            elif a.R.busy:
                raise WorkbenchError('请先停止运行，再更换模型、会话或执行撤销。')
            elif action == 'undo':
                if command.get('confirmed') is not True:
                    raise WorkbenchError('撤销将回退整个项目，请确认。')
                agent.rollback(bpy.context, command.get('run', ''), command.get('step', ''))
            elif action == 'new':
                bpy.ops.bw.session(action='NEW')
            elif action == 'switch':
                a.R.store.select(a.scene_uid(bpy.context.scene), command['session'])
                a.persist_store()
            elif action == 'models':
                bpy.ops.bw.models()
            elif action == 'model':
                model = command.get('model', '')
                if not isinstance(model, str) or len(model) > 200:
                    raise WorkbenchError('模型 ID 格式错误。')
                setattr(a.prefs(), a.model_field(a.prefs().provider), model)
            elif action == 'capture':
                from .vision_ui import attach
                attach(bpy.context, vision.capture(bpy.context))
            elif action == 'reference':
                from .vision_ui import attach
                encoded = command.get('data', '')
                if not isinstance(encoded, str) or len(encoded) > 6_000_000:
                    raise WorkbenchError('参考图请控制在 4 MB 内。')
                raw = base64.b64decode(encoded, validate=True)
                from . import media
                media.dimensions(raw)
                with tempfile.TemporaryDirectory(prefix='bw-chat-ref-') as folder:
                    path = Path(folder) / 'reference.png'
                    path.write_bytes(raw)
                    attach(bpy.context, vision.add_file(path, label=str(command.get('name', '参考图'))[:100]))
            elif action == 'remove_image':
                if rec:
                    rec['images'] = [i for i in rec.get('images', []) if i['id'] != command.get('image')]
                    a.persist_store()
            elif action == 'tripo':
                bpy.ops.bw.tripo()
            host.finish(command['id'], 'done')
        except Exception as exc:
            host.finish(command['id'], 'failed', redact(str(exc)))
    publish()


class BW_OT_chat(bpy.types.Operator):
    bl_idname = 'bw.chat'
    bl_label = '打开专用聊天窗口'
    bl_description = '本机专用聊天界面：实时消息、操作时间线、截图、停止与撤销；无需插件账号'
    def execute(self, context):
        try:
            open_chat(context)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_agent_prompt(bpy.types.Operator):
    bl_idname = 'bw.agent_prompt'
    bl_label = '发送并开始建模'
    prompt: StringProperty(name='需求', options={'SKIP_SAVE'})
    def invoke(self, context, event):
        self.prompt = context.window_manager.bw_state.prompt
        return context.window_manager.invoke_props_dialog(self, width=560, confirm_text='发送并建模')
    def draw(self, context):
        self.layout.prop(self, 'prompt')
        self.layout.label(text='发送后直接操作场景，自动保存检查点、截图检查和有限修复。')
    def execute(self, context):
        try:
            context.window_manager.bw_state.prompt = self.prompt
            if app().R.agent:
                agent.interject(self.prompt)
            else:
                agent.start(context, self.prompt)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_agent_undo(bpy.types.Operator):
    bl_idname = 'bw.agent_undo'
    bl_label = '撤销 Agent 操作'
    run_id: StringProperty(options={'HIDDEN'})
    step_id: StringProperty(options={'HIDDEN'})
    confirmed: BoolProperty(name='回退整个项目到该操作之前', default=False, options={'SKIP_SAVE'})
    def invoke(self, context, event):
        self.confirmed = False
        return context.window_manager.invoke_props_dialog(self, width=560)
    def draw(self, context):
        self.layout.label(text='会回退所有场景及之后的手工改动；先自动保留撤销前副本。')
        self.layout.label(text='原文件不覆盖；恢复到新文件后请另存为。')
        self.layout.prop(self, 'confirmed')
    def execute(self, context):
        if not self.confirmed:
            return {'CANCELLED'}
        try:
            agent.rollback(context, self.run_id, self.step_id)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


def draw_agent(layout, context, rec):
    a = app()
    run = agent.current(context)
    if run:
        box = layout.box()
        a.wrap(box, run['notice'], context, 4)
        for step in run['steps'][-3:]:
            at = wd.latest(step)
            row = box.row(align=True)
            row.label(text=step['title'][:24], icon='CHECKMARK' if at and at['receipt'].get('state') == 'applied' else 'TIME')
            if at and at.get('checkpoint') and not a.R.busy:
                op = row.operator('bw.agent_undo', text='', icon='LOOP_BACK')
                op.run_id, op.step_id = run['id'], step['id']
        if run['steps']:
            at = wd.latest(run['steps'][-1])
            if at and at['captures']:
                from .vision_ui import draw_image
                draw_image(box, at['captures'][-1]['images'][0], thumbnail=True, thumbnail_scale=6)


CLASSES = (BW_OT_chat, BW_OT_agent_prompt, BW_OT_agent_undo)
