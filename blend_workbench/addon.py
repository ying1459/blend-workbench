# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Blender workbench; worker threads never touch bpy."""
import contextlib
from datetime import datetime
import io
import json
import os
from pathlib import Path
import queue
import unicodedata
import threading
import time
import traceback
import webbrowser

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import providers, scene_context, sessions, skills, vision, vision_ui, workflow, workflow_data, workflow_ui, agent, chat_ui, floating, native_chat, composer, attachments, canvas, generation
from .core import WorkbenchError, redact
from .host import WorkbenchHost
from .tripo import TripoConnection

PACKAGE = __package__
STORE_TEXT = '.BW Sessions.json'
SCENE_ID = '_bw_scene_id'
PROVIDERS = [('CODEX', 'Codex · 本机登录', ''), ('CLAUDE', 'Claude Code · 本机登录', ''),
             ('RESPONSES', 'OpenAI Responses API', ''), ('CHAT', 'OpenAI 兼容 API / 本地模型', ''),
             ('ANTHROPIC', 'Anthropic API', '')]
API_PREFIX = {'RESPONSES': 'responses', 'CHAT': 'chat', 'ANTHROPIC': 'anthropic'}


class Runtime:
    def __init__(self):
        self.queue = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.job = 0
        self.epoch = sessions.uid()
        self.status = '选择引擎，点击检测连接。插件本身无账号系统。'
        self.task = {}
        self.store = sessions.SessionStore()
        self.scene_ids = {}
        self.proposals = {}
        self.failures = {}
        self.streams = {}
        self.models = []
        self.model_items = [('NONE', '请先刷新模型列表', '')]
        self.skill_items = [('AUTO', '自动选择', ''), ('NONE', '不使用技能', '')]
        self.session_items = [('NONE', '还没有会话', '')]
        self.session_cache = {}
        self.profile_items = [('NONE', '还没有配置预设', '')]
        self.tripo = None
        self.host = None
        self.tripo_config = None
        self.import_results = {}
        self.import_tokens = set()
        self.last_backup = ''
        self.closed = False
        self.initialized = False
        self.last_draw = None
        self.workflow_restore = None
        self.agent = None
        self.chat = None


R = Runtime()


def prefs(context=None):
    return (context or bpy.context).preferences.addons[PACKAGE].preferences


def put_text(name, content):
    text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    text.clear()
    text.write(content)
    text.use_fake_user = True
    return text


def log(message):
    text = bpy.data.texts.get('BW · 运行日志') or bpy.data.texts.new('BW · 运行日志')
    text.write(f'[{datetime.now().strftime("%H:%M:%S")}] {redact(str(message))}\n')


def wrap(layout, message, context, max_lines=14):
    # Chinese glyphs occupy roughly two Latin cells in Blender's UI font.
    # Bound the work too: don't wrap a megabyte-long draft on every redraw.
    # Nested boxes, sidebar tabs and HiDPI text need more margin than the region width alone.
    width = max(16, int((context.region.width if context.region else 330) / 8) - 10)
    lines = []
    for paragraph in str(message).splitlines():
        line, used = '', 0
        for char in paragraph:
            size = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {'W', 'F'} else 1
            if used + size > width:
                lines.append(line)
                line, used = '', 0
                if len(lines) > max_lines:
                    break
            line += char
            used += size
        if len(lines) <= max_lines:
            lines.append(line)
        if len(lines) > max_lines:
            break
    for line in lines[:max_lines]:
        layout.label(text=line)
    if len(lines) > max_lines:
        layout.label(text='… 完整内容见记录', icon='TEXT')


def ensure_scenes():
    # Copied scenes inherit custom properties; the new copy receives its own identity.
    used = {}
    ordered = sorted(bpy.data.scenes, key=lambda s: s.as_pointer() not in R.scene_ids)
    for scene in ordered:
        if scene.library and not scene.override_library:
            # Linked scenes are read-only; no custom-property writes into library data.
            sid = sessions.digest(['linked', bpy.path.abspath(scene.library.filepath), scene.name_full])[:32]
        else:
            sid = scene.get(SCENE_ID)
            if not isinstance(sid, str) or len(sid) != 32 or sid in used:
                sid = sessions.uid()
                scene[SCENE_ID] = sid
        used[sid] = scene.as_pointer()
        R.scene_ids[scene.as_pointer()] = sid
    live = {s.as_pointer() for s in bpy.data.scenes}
    R.scene_ids = {k: v for k, v in R.scene_ids.items() if k in live}


def scene_uid(scene):
    return R.scene_ids.get(scene.as_pointer(), scene.get(SCENE_ID, ''))


def scene_key(context):
    return R.epoch, scene_uid(context.scene)


def current_session(context=None, create=False):
    context = context or bpy.context
    if create:
        ensure_ready()
        ensure_scenes()
    sid = scene_uid(context.scene)
    record = R.store.current(sid)
    if create and not record:
        record = R.store.new(sid)
    return record


def current_proposal(context):
    record = current_session(context)
    proposal = R.proposals.get(record['id']) if record else None
    return proposal if proposal and proposal['scene'] == scene_key(context) else None


def refresh_choices(context=None):
    context = context or bpy.context
    R.session_items = session_items(None, context)
    if context.window_manager and hasattr(context.window_manager, 'bw_state'):
        state = context.window_manager.bw_state
        valid_numbers = {item[4] for item in R.session_items}
        record = current_session(context)
        if state.get('selected_session', 0) not in valid_numbers:
            state.selected_session = record['id'] if record else 'NONE'
    p = prefs(context)
    R.profile_items = [(str(i), v.name, v.provider + ' / ' + v.model) for i, v in enumerate(p.profiles)] or [('NONE', '还没有配置预设', '')]


def session_items(_self, context):
    if not context or not context.scene:
        return R.session_items
    sid = scene_uid(context.scene)
    values = [s for s in R.store.sessions.values() if s['scene'] == sid]
    values.sort(key=lambda s: s['updated'], reverse=True)
    signature = [(s['id'], s['title'], s['updated']) for s in values]
    cached = R.session_cache.get(sid)
    if cached and cached[0] == signature:
        return cached[1]
    items = [(s['id'], s['title'], s['created'], 'NONE', s['number']) for s in values] or [('NONE', '还没有会话', '', 'NONE', 0)]
    R.session_cache[sid] = signature, items
    return items


def persist_store():
    put_text(STORE_TEXT, R.store.dumps())
    refresh_choices()
    for record in R.store.sessions.values():
        name = 'BW · 对话 · ' + record['id'][:8]
        if bpy.data.texts.get(name):
            put_text(name, sessions.transcript(record))


def load_store():
    block = bpy.data.texts.get(STORE_TEXT)
    if block:
        try:
            R.store = sessions.SessionStore.loads(block.as_string())
        except WorkbenchError as exc:
            block.name = '.BW Sessions.recovery.' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json'
            R.store = sessions.SessionStore()
            R.status = str(exc) + ' 原文：' + block.name
            log(R.status)
    else:
        R.store = sessions.SessionStore()
    ensure_scenes()
    refresh_choices()
    R.initialized = True
    generation.after_load()


def ensure_ready():
    if not R.initialized:
        load_store()


def model_field(provider):
    return provider.lower() + '_model'


def config_snapshot(context):
    p = prefs(context)
    prefix = API_PREFIX.get(p.provider)
    return {'provider': p.provider, 'model': getattr(p, model_field(p.provider)),
            'reasoning_effort': p.codex_effort if p.provider == 'CODEX' else 'default',
            'codex_path': bpy.path.abspath(p.codex_path) if p.codex_path else '',
            'claude_path': bpy.path.abspath(p.claude_path) if p.claude_path else '',
            'base_url': getattr(p, prefix + '_url') if prefix else '',
            'key_env': getattr(p, prefix + '_key_env') if prefix else '',
            'key': context.window_manager.bw_state.api_key if prefix else '', 'timeout': p.timeout}


def config_identity(config):
    return tuple(config.get(k, '') for k in ('provider', 'base_url', 'key_env', 'codex_path', 'claude_path', 'reasoning_effort'))


def scene_snapshot(context, scope=None, limit=None):
    state = context.window_manager.bw_state
    return scene_context.snapshot(context, scope or state.scene_scope, limit or prefs(context).context_limit)


def submit(kind, work, meta=None):
    if R.busy:
        raise WorkbenchError('已有请求在运行。')
    R.busy = True
    R.job += 1
    job = R.job
    R.cancel = threading.Event()
    cancel, runtime = R.cancel, R
    R.task = {'kind': kind, 'started': time.monotonic(), 'state': '等待响应', 'meta': meta or {}}
    R.status = kind + '…'
    def worker():
        try:
            result = work(cancel)
            if runtime.closed or job != runtime.job:
                if kind == '打开工作台' and result:
                    result['host'].close()
                    result['connection'].close()
                return
            runtime.queue.put((job, kind, result, meta, None))
        except Exception as exc:
            known = meta.get('secrets', []) if isinstance(meta, dict) else []
            runtime.queue.put((job, kind, None, meta, redact(str(exc), known)))
    threading.Thread(target=worker, name='BlendWorkbench', daemon=True).start()


def finish_task(state):
    R.busy = False
    R.task.setdefault('started', time.monotonic())
    R.task.update(state=state, duration=round(time.monotonic() - R.task.get('started', time.monotonic()), 1))


def install_proposal(context, result, meta):
    """Main-thread commit, isolated to the originating scene and conversation."""
    sid = meta['session']
    if meta['scene'][0] != R.epoch or sid not in R.store.sessions:
        return
    record = R.store.sessions[sid]
    R.streams.pop(sid, None)
    secrets = meta.get('secrets', [])
    code, reply = redact(result['code'], secrets), redact(result['reply'], secrets)
    fence = chr(96) * 3
    R.store.append(sid, 'assistant', reply + ('\n' + fence + 'python\n' + code + '\n' + fence if code else ''), secrets)
    if code:
        name = 'BW · 提案 · ' + sid[:8] + '.py'
        put_text(name, code)
        R.proposals[sid] = {**meta, 'id': sessions.uid(), 'code': code, 'text': name, 'reply': reply}
    R.status = ('提案已就绪，请先查看代码。' if code else '回复已完成。') + ' 会话：' + record['title']
    persist_store()


def import_model(path):
    path = Path(path)
    if not path.is_file():
        raise WorkbenchError('模型文件不存在。')
    suffix = path.suffix.lower()
    if suffix not in {'.glb', '.gltf', '.fbx', '.obj', '.stl'}:
        raise WorkbenchError('支持 GLB / GLTF / FBX / OBJ / STL；压缩包请先解压。')
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    before = set(bpy.context.scene.objects)
    if suffix in {'.glb', '.gltf'}:
        result = bpy.ops.import_scene.gltf(filepath=str(path))
    elif suffix == '.fbx':
        result = bpy.ops.import_scene.fbx(filepath=str(path))
    elif suffix == '.obj':
        result = bpy.ops.wm.obj_import(filepath=str(path))
    else:
        result = bpy.ops.wm.stl_import(filepath=str(path))
    if 'FINISHED' not in result:
        raise WorkbenchError('Blender 导入器未完成导入。')
    added = [o for o in bpy.context.scene.objects if o not in before]
    if not added:
        raise WorkbenchError('文件已读取，但没有新增场景对象。')
    group = bpy.data.collections.new('Tripo · ' + path.stem)
    bpy.context.scene.collection.children.link(group)
    for obj in added:
        group.objects.link(obj)
        for collection in list(obj.users_collection):
            if collection != group:
                collection.objects.unlink(obj)
    return f'已导入 {len(added)} 个对象 → {group.name}'


def process_import(path, meta):
    host, rid = meta['host'], meta['receipt']
    if meta['scene'] != scene_key(bpy.context):
        host.finish_import(rid, 'blocked', '目标场景为“' + meta['label'] + '”；请切回该场景，或从新场景重新打开工作台。')
        return
    if R.busy:
        host.finish_import(rid, 'blocked', 'Blender 工作台正忙，请在当前请求结束后重试导入。')
        return
    host.finish_import(rid, 'running', 'Blender 正在导入…')
    try:
        bpy.ops.bw.import_download('EXEC_DEFAULT', filepath=path, receipt_id=rid)
        receipt = R.import_results.pop(rid, {'state': 'failed', 'message': '没有收到 Blender 导入结果；请检查场景，不自动重放。'})
        host.finish_import(rid, receipt['state'], receipt['message'])
    except Exception as exc:
        receipt = R.import_results.pop(rid, None)
        host.finish_import(rid, 'failed', receipt['message'] if receipt else str(exc))


def tick():
    try:
        ensure_ready()
        ensure_scenes()
        refresh_choices()
        native_chat.pump()
        floating.pump()
        canvas.pump()
        generation.pump()
        chat_ui.pump()
        while True:
            try:
                job, kind, result, meta, error = R.queue.get_nowait()
            except queue.Empty:
                break
            if kind == 'IMPORT':
                process_import(result, meta)
                continue
            if job != R.job:
                if kind == '打开工作台' and result:
                    result['host'].close()
                    result['connection'].close()
                continue
            if kind == 'STREAM':
                sid = meta['session']
                if meta['scene'][0] == R.epoch and sid in R.store.sessions:
                    safe = sessions.scrub(result, meta.get('secrets', []))
                    R.streams[sid] = {**safe, 'state': '流式接收中', 'provider': meta['provider'], 'model': meta['model']}
                    put_text('BW · 流式草稿 · ' + sid[:8], '未完成草稿 · 不可执行\n\n' + safe.get('reply', '') +
                             '\n\n脚本已接收字符：' + str(safe.get('code_chars', 0)) + '\n' + safe.get('preview', ''))
                    name = 'BW · 对话 · ' + sid[:8]
                    if bpy.data.texts.get(name):
                        put_text(name, sessions.transcript(R.store.sessions[sid]) + '\n\n[实时接收]\n' + safe.get('reply', ''))
                continue
            finish_task('失败' if error else '完成')
            if kind.startswith('AGENT'):
                agent.handle(kind, result, meta, error)
                # Let Blender paint the public action before the next main-thread operation.
                break
            if error:
                R.status = error
                if kind == 'WORKFLOW':
                    workflow.failed(meta, error)
                if kind == 'AI 生成提案' and meta['session'] in R.store.sessions:
                    if meta['session'] in R.streams:
                        R.streams[meta['session']]['state'] = '已中断 · 未生成提案'
                    R.store.append(meta['session'], 'system', '请求失败：' + error, meta.get('secrets', []))
                    persist_store()
                log(error)
                continue
            if kind == 'WORKFLOW':
                try:
                    workflow.completed(result, meta)
                except Exception as exc:
                    workflow.failed(meta, redact(str(exc), meta.get('secrets', [])))
                    R.task['state'] = '失败 · 未推进任务'
            elif kind == 'WF_CAPTURE':
                workflow.queued_capture(meta)
            elif kind == 'AI 生成提案':
                install_proposal(bpy.context, result, meta)
                R.task['state'] = '待审阅' if result['code'] else '完成'
            elif kind == '刷新模型':
                if config_identity(config_snapshot(bpy.context)) != meta:
                    R.status = '配置已切换，已丢弃旧配置的模型列表。请重新刷新。'
                    continue
                R.models = result
                R.model_items = [(m['id'], m['name'], m['id']) for m in result] or [('NONE', '没有返回模型；可手填 ID', '')]
                R.status = f'已读取 {len(result)} 个模型。'
            elif kind == '检测连接':
                put_text('BW · 连接报告', json.dumps(result, ensure_ascii=False, indent=2))
                R.status = result['provider'] + ': ' + result.get('status', '')
            elif kind == '打开工作台':
                R.tripo, R.host = result['connection'], result['host']
                R.tripo_config = meta
                webbrowser.open(R.host.url)
                R.status = 'Tripo 工作台已打开；导入锁定打开时的场景，生成使用 Studio 额度。'
            log(R.status)
        # Idle timers do not force viewport redraws; busy requests still display elapsed time.
        signature = (R.status, scene_key(bpy.context), len(R.proposals), len(R.models))
        if R.busy or R.last_draw != signature:
            for wm in bpy.data.window_managers:
                for window in wm.windows:
                    for area in window.screen.areas:
                        if area.type == 'VIEW_3D':
                            area.tag_redraw()
            R.last_draw = signature
        chat_ui.publish()
    except Exception as exc:
        R.status = '工作台更新错误：' + redact(str(exc))
    return 0.1 if R.busy else 0.5


def on_provider(self, context):
    R.models = []
    R.model_items = [('NONE', '请先刷新模型列表', '')]
    if context and context.window_manager and hasattr(context.window_manager, 'bw_state'):
        context.window_manager.bw_state.api_key = ''


class BWProfile(bpy.types.PropertyGroup):
    name: StringProperty()
    provider: StringProperty()
    model: StringProperty()
    base_url: StringProperty()
    key_env: StringProperty()
    codex_path: StringProperty()
    claude_path: StringProperty()
    timeout: IntProperty(default=300)


class BWPreferences(bpy.types.AddonPreferences):
    bl_idname = PACKAGE
    provider: EnumProperty(name='引擎', items=PROVIDERS, default='CODEX', update=on_provider)
    codex_path: StringProperty(name='Codex 可执行文件', subtype='FILE_PATH')
    claude_path: StringProperty(name='Claude Code 可执行文件', subtype='FILE_PATH')
    codex_model: StringProperty(name='模型 ID', description='留空使用 CLI 默认模型；也可刷新列表后选择')
    codex_effort: EnumProperty(name='Codex 推理强度', items=[('low','快速','更快开始操作'),('medium','均衡','日常建模默认'),
                                                          ('high','深入','复杂造型耗时更长'),('default','跟随 CLI','采用 Codex 全局配置')], default='medium')
    claude_model: StringProperty(name='模型 ID / 别名', description='留空使用 CLI 默认模型')
    responses_model: StringProperty(name='API 模型 ID')
    chat_model: StringProperty(name='API 模型 ID')
    anthropic_model: StringProperty(name='API 模型 ID')
    responses_url: StringProperty(name='API Base URL', default='https://api.openai.com/v1')
    chat_url: StringProperty(name='API Base URL', default='http://127.0.0.1:11434/v1')
    anthropic_url: StringProperty(name='API Base URL', default='https://api.anthropic.com/v1')
    responses_key_env: StringProperty(name='密钥环境变量', default='OPENAI_API_KEY')
    chat_key_env: StringProperty(name='密钥环境变量', default='OPENAI_API_KEY')
    anthropic_key_env: StringProperty(name='密钥环境变量', default='ANTHROPIC_API_KEY')
    # Legacy fields are kept solely for migration from 0.1.
    api_model: StringProperty(options={'HIDDEN'})
    base_url: StringProperty(default='https://api.openai.com/v1', options={'HIDDEN'})
    key_env: StringProperty(default='OPENAI_API_KEY', options={'HIDDEN'})
    migrated: BoolProperty(default=False, options={'HIDDEN'})
    profiles: CollectionProperty(type=BWProfile)
    timeout: IntProperty(name='请求超时（秒）', default=300, min=30, max=1800)
    context_limit: IntProperty(name='上下文对象上限', default=100, min=10, max=500)
    tripo_config: StringProperty(name='Tripo .mcp.json', subtype='FILE_PATH', description='留空自动发现已安装的 Tripo Studio 连接器')
    skills_dir: StringProperty(name='附加技能目录', subtype='DIR_PATH', description='只读取可信的 SKILL.md；不自动执行技能脚本')
    backup: BoolProperty(name='执行代码前保存场景副本', default=True)
    checkpoint_budget_mb: IntProperty(name='每项目检查点空间上限（MiB）', default=2048, min=256, max=32768,
                                     description='多步骤执行始终保存检查点；达到上限时停止执行，不自动删除历史')
    agent_actions: IntProperty(name='每轮自动建模动作上限', default=6, min=1, max=8,
                               description='每个动作后上传真实视口检查，最多 3 次执行错误；停止后不会自动恢复')
    def draw(self, context):
        layout = self.layout
        layout.label(text='本插件无平台账号与积分；模型提供方使用你的已有账号 / API。', icon='INFO')
        for prop in ('codex_path', 'codex_effort', 'claude_path', 'timeout', 'context_limit', 'tripo_config', 'skills_dir', 'backup', 'checkpoint_budget_mb', 'agent_actions'):
            layout.prop(self, prop)
        layout.operator('bw.detect', icon='PLUGIN')


class BWState(bpy.types.PropertyGroup):
    tab: EnumProperty(items=[('CHAT', '对话', ''), ('WORKFLOW', '任务', ''), ('TASKS', '回执', ''), ('TRIPO', '3D 生成', ''), ('SKILLS', '技能', ''), ('SETTINGS', '设置', '')], default='CHAT', options={'SKIP_SAVE'})
    prompt: StringProperty(name='需求', options={'SKIP_SAVE'})
    execution_mode: EnumProperty(name='工作模式', items=[('AGENT', '直接建模', '发送后自动操作、截图检查和有限修复'),
                                                     ('REVIEW', '先审阅代码', '只生成提案，手动确认执行')], default='AGENT', options={'SKIP_SAVE'})
    show_options: BoolProperty(name='模型 / 附件 / 高级选项', default=False, options={'SKIP_SAVE'})
    api_key: StringProperty(name='临时 API Key', subtype='PASSWORD', options={'SKIP_SAVE'})
    use_text: BoolProperty(name='多行输入', default=False, options={'SKIP_SAVE'})
    share_scene: BoolProperty(name='附加场景摘要', default=True, options={'SKIP_SAVE'}, description='发送下列范围的结构摘要；不上传完整 blend 或图片像素')
    scene_scope: EnumProperty(name='范围', items=[('ALL', '全场景（限量）', ''), ('SELECTED', '所选对象及子级', ''), ('COLLECTION', '活动集合', '')], default='ALL', options={'SKIP_SAVE'})
    selected_skill: EnumProperty(name='技能', items=lambda s, c: R.skill_items, options={'SKIP_SAVE'})
    selected_model: EnumProperty(name='可用模型', items=lambda s, c: R.model_items, options={'SKIP_SAVE'})
    selected_session: EnumProperty(name='历史会话', items=session_items, options={'SKIP_SAVE'})
    selected_profile: EnumProperty(name='模型预设', items=lambda s, c: R.profile_items, options={'SKIP_SAVE'})
    profile_name: StringProperty(name='预设名称', default='我的配置', options={'SKIP_SAVE'})
    show_history: BoolProperty(name='显示最近消息', default=True, options={'SKIP_SAVE'})
    share_images: BoolProperty(name='发送以上图片给所选模型', default=True, options={'SKIP_SAVE'})
    stream_output: BoolProperty(name='流式输出', default=True, options={'SKIP_SAVE'}, description='真实逐段接收；端点不支持 SSE 时可关闭后手动重试')
    task_feedback: StringProperty(name='本步补充 / 修订意见', options={'SKIP_SAVE'})
    task_step: IntProperty(default=0, min=0, max=7, options={'SKIP_SAVE'})
    task_history: BoolProperty(name='展开历史版本截图', default=False, options={'SKIP_SAVE'})


class BW_OT_detect(bpy.types.Operator):
    bl_idname = 'bw.detect'
    bl_label = '检测当前连接'
    def execute(self, context):
        config = config_snapshot(context)
        def work(cancel):
            provider = config['provider']
            if provider in {'CODEX', 'CLAUDE'}:
                name = provider.lower()
                result = providers.check_cli(name, config.get(name + '_path', ''))
            else:
                models = providers.list_models(config)
                result = {'status': f'端点模型目录可达，返回 {len(models)} 项；推理权限需实际请求确认。', 'model_count': len(models)}
            return {**result, 'provider': provider}
        try:
            submit('检测连接', work)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_models(bpy.types.Operator):
    bl_idname = 'bw.models'
    bl_label = '刷新模型列表'
    def execute(self, context):
        config = config_snapshot(context)
        try:
            submit('刷新模型', lambda cancel: providers.list_models(config), config_identity(config))
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_pick_model(bpy.types.Operator):
    bl_idname = 'bw.pick_model'
    bl_label = '使用所选模型'
    def execute(self, context):
        model = context.window_manager.bw_state.selected_model
        if model == 'NONE':
            return {'CANCELLED'}
        p = prefs(context)
        setattr(p, model_field(p.provider), model)
        return {'FINISHED'}


class BW_OT_profile(bpy.types.Operator):
    bl_idname = 'bw.profile'
    bl_label = '模型配置预设'
    action: EnumProperty(items=[('SAVE', '保存预设', ''), ('LOAD', '加载预设', ''), ('DELETE', '删除预设', '')])
    def execute(self, context):
        p, state = prefs(context), context.window_manager.bw_state
        if self.action == 'SAVE':
            name = state.profile_name.strip()
            if not name:
                self.report({'WARNING'}, '请填写预设名称。')
                return {'CANCELLED'}
            if len(p.profiles) >= 40 and p.profiles.get(name) is None:
                self.report({'WARNING'}, '最多保存 40 个预设。')
                return {'CANCELLED'}
            item = p.profiles.get(name)
            if item is None:
                item = p.profiles.add()
            item.name = name
            config = config_snapshot(context)
            for key in ('provider', 'model', 'base_url', 'key_env', 'codex_path', 'claude_path', 'timeout'):
                setattr(item, key, config[key])
            R.status = '已保存预设（不含密钥）。随 Blender 偏好设置保存。'
        else:
            try:
                index = int(state.selected_profile)
                if index < 0:
                    return {'CANCELLED'}
                item = p.profiles[index]
            except (ValueError, IndexError):
                return {'CANCELLED'}
            if self.action == 'DELETE':
                p.profiles.remove(index)
            else:
                if item.provider not in {x[0] for x in PROVIDERS}:
                    return {'CANCELLED'}
                p.provider = item.provider
                setattr(p, model_field(p.provider), item.model)
                prefix = API_PREFIX.get(p.provider)
                if prefix:
                    setattr(p, prefix + '_url', item.base_url)
                    setattr(p, prefix + '_key_env', item.key_env)
                p.codex_path, p.claude_path, p.timeout = item.codex_path, item.claude_path, item.timeout
                state.api_key = ''
                R.status = '已加载预设：' + item.name
        refresh_choices(context)
        return {'FINISHED'}


def start_request(context, prompt):
    if R.busy:
        raise WorkbenchError('已有请求在运行。')
    if len(prompt) > 64_000:
        raise WorkbenchError('单条需求请控制在 64,000 字符内。')
    p, state = prefs(context), context.window_manager.bw_state
    config = config_snapshot(context)
    secrets = [config.get('key', ''), providers.api_key(config)]
    record = current_session(context, create=True)
    sid = record['id']
    if record.get('workflow') and record['workflow']['state'] not in {'draft', 'planning', 'complete'}:
        workflow_data.invalidate(record['workflow'], '切换为普通对话；建模任务已暂停，恢复时需重新复核。')
    images = vision.wire_images(record.get('images', [])) if state.share_images else []
    selected = next((m for m in R.models if m['id'] == config.get('model')), {})
    modalities = selected.get('input_modalities', [])
    if images and modalities and 'image' not in modalities:
        raise WorkbenchError('所选模型目录未声明图片输入，请选择视觉模型或取消发送图片。')
    skill, names = skills.choose_skill(prompt, state.selected_skill, bpy.path.abspath(p.skills_dir) if p.skills_dir else '')
    snapshot = scene_snapshot(context)
    shared = snapshot if state.share_scene else {'blender': bpy.app.version_string, 'scene_context_shared': False}
    clean_prompt = redact(prompt, secrets)
    full = providers.prompt_text(clean_prompt, shared, record['messages'], skill)
    meta = {'scene': scene_key(context), 'session': sid, 'prompt': clean_prompt, 'fingerprint': sessions.digest(snapshot),
            'scope': state.scene_scope, 'limit': p.context_limit, 'skills': names, 'secrets': secrets,
            'provider': config['provider'], 'model': config['model']}
    R.store.append(sid, 'user', clean_prompt, secrets, images=images)
    persist_store()
    runtime, next_job, stream = R, R.job + 1, state.stream_output
    def on_event(event):
        if runtime is R and runtime.job == next_job and not runtime.closed and not runtime.cancel.is_set() and runtime.queue.qsize() < 4:
            runtime.queue.put((next_job, 'STREAM', event, meta, None))
    # Capture image bytes on the main thread; workers never access Blender data.
    submit('AI 生成提案', lambda cancel: providers.generate(config, full, cancel, images=images,
                                                          on_event=on_event if stream else None), meta)
    R.streams.pop(sid, None)
    if stream:
        R.streams[sid] = {'state': '等待首段输出', 'reply': '', 'received': 0, 'events': 0,
                         'provider': config['provider'], 'model': config['model']}
        put_text('BW · 流式草稿 · ' + sid[:8], '等待输出；本次请求尚未完成。')
    R.proposals.pop(sid, None)


class BW_OT_send(bpy.types.Operator):
    bl_idname = 'bw.send'
    bl_label = '发送'
    def execute(self, context):
        state = context.window_manager.bw_state
        text = bpy.data.texts.get('BW · 多行输入')
        prompt = (text.as_string() if state.use_text and text else '' if state.use_text else state.prompt).strip()
        if not prompt:
            self.report({'WARNING'}, '请先填写需求。')
            return {'CANCELLED'}
        try:
            if state.execution_mode == 'AGENT':
                if R.agent:
                    agent.interject(prompt)
                else:
                    agent.start(context, prompt)
            else:
                start_request(context, prompt)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_repair(bpy.types.Operator):
    bl_idname = 'bw.repair'
    bl_label = '根据错误生成修复提案'
    @classmethod
    def poll(cls, context):
        record = current_session(context)
        return bool(record and record['id'] in R.failures and not R.busy)
    def execute(self, context):
        failure = R.failures[current_session(context)['id']]
        prompt = ('修复上次执行错误。场景可能已有部分修改，先根据当前状态接续，避免重复创建对象。只返回新的待审阅提案。\n'
                  + '上次代码：\n' + failure['code'][-32000:] + '\n错误：\n' + failure['error'][-12000:])
        try:
            start_request(context, prompt)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_cancel(bpy.types.Operator):
    bl_idname = 'bw.cancel'
    bl_label = '停止'
    def execute(self, context):
        if R.agent:
            agent.stop('已停止后续建模和本地等待；已提交的模型请求仍可能使用额度。')
            return {'FINISHED'}
        R.cancel.set()
        R.job += 1
        finish_task('已停止等待')
        R.status = '已停止本地等待；远端已提交的请求仍可能执行和计费。'
        meta = R.task.get('meta')
        if isinstance(meta, dict) and meta.get('wf'):
            workflow.failed(meta, R.status)
        if isinstance(meta, dict) and meta.get('session') in R.store.sessions:
            if meta['session'] in R.streams:
                R.streams[meta['session']]['state'] = '已取消 · 未生成提案'
            R.store.append(meta['session'], 'system', R.status)
            persist_store()
        return {'FINISHED'}


class BW_OT_text(bpy.types.Operator):
    bl_idname = 'bw.text'
    bl_label = '查看文本'
    name: StringProperty()
    def execute(self, context):
        block = bpy.data.texts.get(self.name) or put_text(self.name, '')
        if context.area and not bpy.app.background:
            try:
                before = set(context.window_manager.windows)
                bpy.ops.screen.area_dupli('EXEC_DEFAULT')
                new_window = next(w for w in context.window_manager.windows if w not in before)
                area = new_window.screen.areas[0]
            except (RuntimeError, StopIteration):
                area = context.area
            area.type = 'TEXT_EDITOR'
            area.spaces.active.text = block
        return {'FINISHED'}


class BW_OT_context(bpy.types.Operator):
    bl_idname = 'bw.context'
    bl_label = '预览发送的场景摘要'
    def execute(self, context):
        shared = context.window_manager.bw_state.share_scene
        data = scene_snapshot(context) if shared else {'blender': bpy.app.version_string, 'scene_context_shared': False}
        put_text('BW · 场景上下文.json', json.dumps(data, ensure_ascii=False, indent=2))
        bpy.ops.bw.text(name='BW · 场景上下文.json')
        return {'FINISHED'}


def save_receipt(sid, receipt, secrets):
    R.store.receipt(sid, receipt, secrets)
    persist_store()
    # Append-only local data journal. It is never read as an executable replay queue.
    root = Path(bpy.utils.user_resource('DATAFILES', path='blend_workbench/journal', create=True))
    record = {'document': R.store.document, 'session': sid, 'receipt': R.store.sessions[sid]['receipts'][-1]}
    path = root / (sessions.digest(R.store.document)[:32] + '.jsonl')
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


class BW_OT_apply(bpy.types.Operator):
    bl_idname = 'bw.apply'
    bl_label = '确认并执行提案'
    bl_options = {'REGISTER', 'UNDO'}
    confirmed: BoolProperty(name='我已查看代码，允许该脚本修改当前 Blender 场景', default=False, options={'SKIP_SAVE'})
    accept_changed: BoolProperty(name='场景摘要已变更；我已复核代码并仍要执行', default=False, options={'SKIP_SAVE'})
    proposal_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    auto_review: BoolProperty(name='执行后自动 AI 验收（上传图片、使用模型额度）',
                             default=True, options={'SKIP_SAVE'})
    @classmethod
    def poll(cls, context):
        return bool(current_proposal(context)) and not R.busy
    def invoke(self, context, event):
        self.confirmed = self.accept_changed = False
        self.proposal_id = current_proposal(context)['id']
        return context.window_manager.invoke_props_dialog(self, width=640)
    def draw(self, context):
        self.layout.label(text='Python 拥有 Blender 进程权限；这不是安全沙箱。', icon='ERROR')
        self.layout.label(text='执行使用当前会话提案文本中的代码。已执行的提案不会重放。')
        self.layout.prop(self, 'confirmed')
        self.layout.prop(self, 'accept_changed')
        proposal = current_proposal(context)
        if proposal and proposal.get('wf'):
            self.layout.label(text='本次执行前必存完整项目检查点；执行后自动保存本地视口截图。')
            self.layout.prop(self, 'auto_review')
            self.layout.label(text='发送最多 2 张参考图 + 执行前后图；取消勾选仅保存本地截图。')
            self.layout.label(text='AI 意见不自动批准，后续代码也需另行确认。')
    def execute(self, context):
        proposal = current_proposal(context)
        if not proposal or (self.proposal_id and proposal['id'] != self.proposal_id):
            self.report({'WARNING'}, '提案已消费或被替换。请重新生成。')
            return {'CANCELLED'}
        if not self.confirmed:
            self.report({'WARNING'}, '请勾选代码执行确认。')
            return {'CANCELLED'}
        self.proposal_id = proposal['id']
        if proposal.get('wf'):
            try:
                match = workflow.matched(proposal)
                if not match or workflow.current_step(match[1]) is not match[2] or match[2]['state'] != 'ready':
                    raise WorkbenchError('任务提案已失效，请重新生成本步。')
                if workflow.fingerprint(context) != proposal['wf_fingerprint'] and not self.accept_changed:
                    raise WorkbenchError('任务场景几何已变化，请重新生成或复核后勾选场景变更确认。')
            except Exception as exc:
                self.report({'WARNING'}, str(exc))
                return {'CANCELLED'}
        before = scene_snapshot(context, proposal['scope'], proposal['limit'])
        if sessions.digest(before) != proposal['fingerprint'] and not self.accept_changed:
            self.report({'WARNING'}, '场景已变化。请重新生成，或复核后勾选场景变更确认。')
            return {'CANCELLED'}
        sid, secrets = proposal['session'], proposal['secrets']
        block = bpy.data.texts.get(proposal['text'])
        code = block.as_string() if block else proposal['code']
        output, started = io.StringIO(), time.monotonic()
        receipt = {'id': proposal['id'], 'state': 'prepared', 'at': sessions.now(), 'code_hash': sessions.digest(code),
                   'provider': proposal['provider'], 'model': proposal['model'], 'backup': ''}
        ran = False
        # Consume before mutations. Even a partial failure is not replayable.
        R.proposals.pop(sid, None)
        try:
            compiled = compile(code, proposal['text'], 'exec')
            save_receipt(sid, receipt, secrets)
            if proposal.get('wf'):
                attempt = workflow.before_execute(context, proposal, code)
                R.last_backup = receipt['backup'] = str(workflow.cache().path(attempt['checkpoint']['id'], '.blend'))
            elif prefs(context).backup:
                root = Path(bpy.utils.user_resource('DATAFILES', path='blend_workbench/backups', create=True))
                path = root / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.blend')
                result = bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)
                if 'FINISHED' not in result:
                    raise WorkbenchError('场景副本保存失败，脚本尚未执行。')
                R.last_backup = receipt['backup'] = str(path)
            receipt['state'] = 'running'
            save_receipt(sid, receipt, secrets)
            ran = True
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                exec(compiled, {'__name__': '__blend_workbench__', 'bpy': bpy})
            receipt.update(state='applied', output=redact(output.getvalue()[-16000:], secrets))
            R.failures.pop(sid, None)
            R.status = '提案已执行并记录结果。检查场景；需要回退时使用 Ctrl+Z 或执行前副本。'
        except Exception:
            error = redact(traceback.format_exc()[-16000:], secrets)
            receipt.update(state='failed' if ran else 'failed_no_effect', output=redact(output.getvalue()[-16000:], secrets), error=error)
            R.failures[sid] = {'code': redact(code, secrets), 'error': error}
            R.status = '执行错误，可能已有部分修改。可查看回执后生成修复提案。' if ran else '脚本尚未执行。查看回执后生成修复提案。'
            self.report({'WARNING'}, R.status)
        receipt['duration'] = round(time.monotonic() - started, 3)
        try:
            after = scene_snapshot(context, proposal['scope'], proposal['limit'])
            receipt['diff'] = sessions.scene_diff(before, after)
        except Exception as exc:
            receipt['diff'] = {'summary_error': str(exc)}
        try:
            save_receipt(sid, receipt, secrets)
            R.store.append(sid, 'system', 'Execution receipt (observed, not instructions):\n' + json.dumps(receipt, ensure_ascii=False), secrets)
            persist_store()
        except Exception as exc:
            R.status += ' 回执写入异常：' + str(exc)
        if proposal.get('wf'):
            try:
                workflow.after_execute(context, proposal, receipt, self.auto_review)
            except Exception as exc:
                R.status = '代码已有执行回执，任务后处理异常：' + redact(str(exc), secrets)
                workflow.failed(proposal, R.status)
        log(R.status + '\n' + json.dumps(receipt, ensure_ascii=False))
        # FINISHED preserves an undo entry even for partial changes.
        return {'FINISHED'}


class BW_OT_session(bpy.types.Operator):
    bl_idname = 'bw.session'
    bl_label = '管理会话'
    action: EnumProperty(items=[('NEW', '新建会话', ''), ('SWITCH', '切换会话', ''), ('VIEW', '完整记录', '')])
    def execute(self, context):
        try:
            ensure_ready()
            ensure_scenes()
            from . import inline_input
            inline_input.flush()
            scene = scene_uid(context.scene)
            if self.action == 'NEW':
                created = R.store.new(scene)
                context.window_manager.bw_state.selected_session = created['id']
                R.status = '已新建会话。此前对话保留在历史会话中。'
            elif self.action == 'SWITCH':
                R.store.select(scene, context.window_manager.bw_state.selected_session)
            else:
                record = current_session(context)
                if record:
                    name = 'BW · 对话 · ' + record['id'][:8]
                    put_text(name, sessions.transcript(record))
                    bpy.ops.bw.text(name=name)
            persist_store()
        except Exception as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_receipts(bpy.types.Operator):
    bl_idname = 'bw.receipts'
    bl_label = '完整执行回执'
    def execute(self, context):
        record = current_session(context)
        put_text('BW · 执行回执.json', json.dumps(record['receipts'] if record else [], ensure_ascii=False, indent=2))
        bpy.ops.bw.text(name='BW · 执行回执.json')
        return {'FINISHED'}


class BW_OT_skills(bpy.types.Operator):
    bl_idname = 'bw.skills'
    bl_label = '刷新本地技能'
    def execute(self, context):
        p = prefs(context)
        try:
            entries = skills.scan_skills(bpy.path.abspath(p.skills_dir) if p.skills_dir else '')
            R.skill_items = [('AUTO', '自动选择', ''), ('NONE', '不使用技能', '')] + [(s['id'], s['name'], s['description']) for s in entries]
            put_text('BW · 技能来源', '\n\n'.join(s['name'] + '\n' + s['description'] + '\n' + s['id'] for s in entries))
            R.status = f'已发现 {len(entries)} 个本地技能。'
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_tripo(bpy.types.Operator):
    bl_idname = 'bw.tripo'
    bl_label = '打开 Tripo 工作台'
    def execute(self, context):
        if R.busy:
            return {'CANCELLED'}
        ensure_scenes()
        config = bpy.path.abspath(prefs(context).tripo_config) if prefs(context).tripo_config else ''
        identity = (config, scene_key(context))
        if R.host and R.tripo_config == identity:
            webbrowser.open(R.host.url)
            return {'FINISHED'}
        if R.host:
            R.host.close()
            R.host = None
        if R.tripo:
            R.tripo.close()
            R.tripo = None
        blender_path, target, label, runtime = bpy.app.binary_path, scene_key(context), context.scene.name, R
        def work(cancel):
            connection = TripoConnection(config, blender_path)
            try:
                def imported(path, rid):
                    runtime.queue.put((0, 'IMPORT', path, {'host': host, 'receipt': rid, 'scene': target, 'label': label}, None))
                host = WorkbenchHost(connection, imported, target_label=label)
                return {'connection': connection, 'host': host}
            except Exception:
                connection.close()
                raise
        try:
            submit('打开工作台', work, identity)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BW_OT_import_download(bpy.types.Operator):
    bl_idname = 'bw.import_download'
    bl_label = '导入工作台模型'
    bl_options = {'REGISTER', 'UNDO'}
    filepath: StringProperty(subtype='FILE_PATH')
    receipt_id: StringProperty(options={'HIDDEN'})
    def execute(self, context):
        if self.receipt_id and self.receipt_id in R.import_tokens:
            return {'FINISHED'}
        if self.receipt_id:
            R.import_tokens.add(self.receipt_id)
        before = set(context.scene.objects)
        try:
            R.status = import_model(self.filepath)
            state = 'succeeded'
        except Exception as exc:
            partial = len(set(context.scene.objects) - before)
            R.status = str(exc) + (f' 已新增 {partial} 个对象，请先检查或撤销。' if partial else '')
            state = 'failed'
            self.report({'WARNING'}, R.status)
        if self.receipt_id:
            R.import_results[self.receipt_id] = {'state': state, 'message': R.status}
        log(R.status)
        return {'FINISHED'}


class BW_OT_import_file(bpy.types.Operator, ImportHelper):
    bl_idname = 'bw.import_file'
    bl_label = '导入已有模型'
    bl_options = {'REGISTER', 'UNDO'}
    filename_ext = '.glb'
    filter_glob: StringProperty(default='*.glb;*.gltf;*.fbx;*.obj;*.stl', options={'HIDDEN'})
    def execute(self, context):
        return bpy.ops.bw.import_download(filepath=self.filepath)


def draw_proposal(layout, context):
    proposal = current_proposal(context)
    if proposal:
        box = layout.box()
        box.label(text='待审阅的场景操作', icon='FILE_SCRIPT')
        wrap(box, '技能：' + (', '.join(proposal['skills']) or '未使用'), context, 2)
        row = box.row(align=True)
        row.operator('bw.text', text='查看 / 编辑代码', icon='TEXT').name = proposal['text']
        row.operator('bw.apply', text='确认执行', icon='CHECKMARK')
    record = current_session(context)
    if record and record['id'] in R.failures and not record.get('workflow'):
        row = layout.row()
        row.enabled = not R.busy
        row.operator('bw.repair', icon='TOOL_SETTINGS')


class BW_PT_panel(bpy.types.Panel):
    bl_label = 'Blend Workbench · 0.7'
    bl_idname = 'BW_PT_panel'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'AI 工作台'
    def draw(self, context):
        layout = self.layout
        state, p = context.window_manager.bw_state, prefs(context)
        record = current_session(context)
        layout.label(text='本地优先 · 自带模型 · 无插件积分', icon='NODETREE')
        layout.prop(state, 'tab', expand=True)
        layout.separator()
        if state.tab == 'CHAT':
            row = layout.row(align=True)
            row.operator('bw.floating', text='悬浮聊天', icon='OVERLAY')
            row.operator('bw.canvas_open', text='生成画布', icon='NODETREE')
            layout.operator('bw.native_chat', text='完整聊天 / 长文输入', icon='WINDOW')
            layout.operator('bw.native_chat', text='Blender 内新聊天窗口', icon='DUPLICATE').mode = 'WINDOW'
            layout.prop(state, 'execution_mode', expand=True)
            box = layout.box()
            box.prop(state, 'prompt', text='')
            row = box.row(align=True)
            send = row.row()
            send.enabled = not R.busy or bool(R.agent)
            send.operator('bw.send', text='追加要求' if R.agent else '发送并建模' if state.execution_mode == 'AGENT' else '发送提案', icon='PLAY')
            if R.busy:
                row.operator('bw.cancel', text='停止', icon='CANCEL')
            row.operator('bw.session', text='', icon='ADD').action = 'NEW'
            wrap(box, R.status, context, 3)
            if state.execution_mode == 'AGENT':
                wrap(box, '自动备份 → 场景操作 → 截图上传当前模型检查 → 修订。', context, 2)
            vision_ui.draw_stream(layout, context, record)
            chat_ui.draw_agent(layout, context, record)
            if state.execution_mode == 'REVIEW':
                draw_proposal(layout, context)
            box = layout.box()
            box.operator('bw.session', text='完整对话（实时更新）', icon='TEXT').action = 'VIEW'
            if record:
                for msg in [m for m in record['messages'] if m['role'] != 'system'][-4:]:
                    bubble = box.box()
                    bubble.label(text='你' if msg['role'] == 'user' else 'AI', icon='USER' if msg['role'] == 'user' else 'OUTLINER_OB_FONT')
                    wrap(bubble, msg['content'].split(chr(96) * 3 + 'python')[0], context, 8)
            layout.prop(state, 'show_options', icon='PREFERENCES')
            if not state.show_options:
                return
            layout.prop(p, 'provider', text='')
            layout.prop(p, model_field(p.provider))
            row = layout.row(align=True)
            row.enabled = not R.busy
            row.operator('bw.models', text='刷新模型', icon='FILE_REFRESH')
            row.operator('bw.detect', text='连接检测', icon='PLUGIN')
            if R.models:
                row = layout.row(align=True)
                row.prop(state, 'selected_model', text='')
                row.operator('bw.pick_model', text='', icon='CHECKMARK')
            prefix = API_PREFIX.get(p.provider)
            if prefix:
                layout.prop(p, prefix + '_url')
                layout.prop(p, prefix + '_key_env')
                layout.prop(state, 'api_key')
            box = layout.box()
            wrap(box, '会话：' + (record['title'] if record else '新对话') + ' · ' + context.scene.name, context, 2)
            row = box.row(align=True)
            row.prop(state, 'selected_session', text='')
            row.operator('bw.session', text='', icon='CHECKMARK').action = 'SWITCH'
            row.operator('bw.session', text='', icon='ADD').action = 'NEW'
            vision_ui.draw_images(layout, context, record)
            layout.prop(state, 'selected_skill')
            box = layout.box()
            box.label(text='下一步要做什么？', icon='GREASEPENCIL')
            row = box.row(align=True)
            row.prop(state, 'use_text')
            row.operator('bw.text', text='编辑', icon='TEXT').name = 'BW · 多行输入'
            box.prop(state, 'share_scene')
            box.prop(state, 'stream_output')
            row = box.row(align=True)
            row.prop(state, 'scene_scope', text='')
            row.operator('bw.context', text='', icon='VIEWZOOM')
        elif state.tab == 'WORKFLOW':
            workflow_ui.draw(layout, context)
        elif state.tab == 'TASKS':
            layout.label(text='当前会话的执行回执', icon='CONSOLE')
            draw_proposal(layout, context)
            if record:
                for receipt in reversed(record['receipts'][-4:]):
                    box = layout.box()
                    box.label(text=receipt['state'] + ' · ' + str(receipt.get('duration', 0)) + ' 秒', icon='CHECKMARK' if receipt['state'] == 'applied' else 'INFO')
                    delta = receipt.get('diff', {})
                    box.label(text=f"新增 {len(delta.get('added', []))} / 移除 {len(delta.get('removed', []))} / 变化 {len(delta.get('changed', []))}")
                    if receipt.get('error'):
                        wrap(box, receipt['error'].splitlines()[-1], context, 3)
                    if receipt.get('output'):
                        wrap(box, receipt['output'], context, 3)
            layout.operator('bw.receipts', icon='TEXT')
            wrap(layout, '回执是限量场景摘要的前后比较，不是完整几何 diff。执行失败可能留下部分修改；修复也需重新审阅。', context)
        elif state.tab == 'TRIPO':
            box = layout.box()
            box.label(text='Tripo Studio · 会员账号', icon='MESH_MONKEY')
            wrap(box, '复用已有 Studio 连接器。无需 Tripo API Key，登录和额度沿用你自己的 Studio 账号。', context)
            row = box.row()
            row.scale_y = 1.5
            row.enabled = not R.busy
            row.operator('bw.tripo', icon='WINDOW')
            layout.label(text='模型库 · 文 / 图生 3D · 多视图', icon='ASSET_MANAGER')
            layout.label(text='纹理 / PBR · 重拓扑 · 绑定 · 导出', icon='MOD_ARMATURE')
            wrap(layout, '导入锁定打开工作台时的场景。浏览器会收到真实导入结果；重复点击不会重复导入同一下载文件。', context)
            layout.operator('bw.import_file', icon='IMPORT')
            layout.prop(p, 'tripo_config')
        elif state.tab == 'SKILLS':
            layout.prop(state, 'selected_skill')
            layout.prop(p, 'skills_dir')
            layout.operator('bw.skills', icon='FILE_REFRESH')
            layout.operator('bw.text', text='查看技能与来源', icon='TEXT').name = 'BW · 技能来源'
            wrap(layout, '内置 5 个本地技能：1 个根据 Mixar 公开场景规范改编，4 个原创。公开仓库未发现原版 SKILL.md 包。技能只提供任务指导，不直接运行脚本。', context)
        else:
            box = layout.box()
            box.label(text='模型配置预设 · 不保存密钥', icon='PRESET')
            box.prop(state, 'profile_name')
            box.operator('bw.profile', text='保存当前引擎配置', icon='ADD').action = 'SAVE'
            box.prop(state, 'selected_profile')
            row = box.row(align=True)
            row.operator('bw.profile', text='加载', icon='CHECKMARK').action = 'LOAD'
            row.operator('bw.profile', text='删除', icon='REMOVE').action = 'DELETE'
            for prop in ('codex_path', 'claude_path', 'timeout', 'context_limit', 'backup', 'checkpoint_budget_mb', 'agent_actions', 'tripo_config'):
                layout.prop(p, prop)
            row = layout.row()
            row.enabled = not R.busy
            row.operator('bw.detect', icon='PLUGIN')
            layout.operator('bw.text', text='连接报告', icon='TEXT').name = 'BW · 连接报告'
            wrap(layout, '会话随 .blend 保存；临时 Key 不写入设置或项目。分享项目时请留意其中的对话文本。', context)
            if R.last_backup:
                wrap(layout, '最近副本：' + R.last_backup, context, 6)
        layout.separator()
        box = layout.box()
        if R.task:
            elapsed = time.monotonic() - R.task['started'] if R.busy else R.task.get('duration', 0)
            box.label(text=R.task['state'] + f' · {elapsed:.0f} 秒', icon='TIME')
        wrap(box, R.status, context, 4)
        if R.busy:
            box.operator('bw.cancel', icon='CANCEL')
        box.operator('bw.text', text='运行日志', icon='CONSOLE').name = 'BW · 运行日志'


CLASSES = (BWProfile, BWPreferences, BWState, BW_OT_detect, BW_OT_models, BW_OT_pick_model, BW_OT_profile,
           BW_OT_send, BW_OT_repair, BW_OT_cancel, BW_OT_text, BW_OT_context, BW_OT_apply, BW_OT_session,
           BW_OT_receipts, BW_OT_skills, BW_OT_tripo, BW_OT_import_download, BW_OT_import_file,
           *vision_ui.CLASSES, *workflow_ui.CLASSES, *agent.CLASSES, *chat_ui.CLASSES, *composer.CLASSES,
           *attachments.CLASSES, *canvas.CLASSES, *generation.CLASSES, *floating.CLASSES, *native_chat.CLASSES, BW_PT_panel)


@persistent
def on_load(_):
    floating.close_all(sync_data=False)
    generation.close()
    canvas.clear()
    attachments.close()
    native_chat.on_load()
    R.cancel.set()
    R.job += 1
    R.busy = False
    R.epoch = sessions.uid()
    R.proposals.clear()
    R.failures.clear()
    R.streams.clear()
    R.scene_ids.clear()
    R.task.clear()
    R.agent = None
    R.status = '已恢复保存的会话；旧提案仅作记录，执行需重新生成。'
    load_store()
    try:
        workflow.after_load()
    except Exception as exc:
        R.status = '恢复文件已载入，但任务审计恢复异常；请查看运行日志：' + str(exc)
        log(R.status)


@persistent
def on_save(_):
    try:
        ensure_ready()
        ensure_scenes()
        from . import inline_input
        inline_input.flush()
        generation.pump()
        native_chat.pack_sketches()
        persist_store()
    except Exception as exc:
        log('保存会话记录失败：' + str(exc))


@persistent
def on_undo(_):
    # Undo restores scene/Text state. In-memory history remains an audit record.
    R.proposals.clear()
    if R.agent:
        agent.stop('已撤销 / 重做，自动建模停止；重新发送才继续。')
    for rec in R.store.sessions.values():
        for run in rec.get('agent_runs', []):
            workflow_data.invalidate(run, '场景发生原生撤销 / 重做；历史截图需重新复核。')
            run.update(phase='paused', visual_checked=False)
    R.cancel.set()
    R.job += 1
    finish_task('已撤销 / 重做，旧请求失效')
    for stream in R.streams.values():
        stream['state'] = '已中断 · 场景已撤销 / 重做'
    R.status = '已撤销 / 重做场景操作；旧提案已失效。执行回执保留为历史，不代表当前几何状态。'
    workflow.invalidate_all(R.status)


def register():
    global R
    R = Runtime()
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.bw_state = PointerProperty(type=BWState, options={'SKIP_SAVE'})
    bpy.types.WindowManager.bw_composer = PointerProperty(type=composer.BWComposerState, options={'SKIP_SAVE'})
    native_chat.register_ui()
    floating.register_ui()
    canvas.register_ui()
    generation.register_ui()
    p = prefs()
    if not p.migrated:
        prefix = API_PREFIX.get(p.provider)
        if prefix:
            setattr(p, prefix + '_model', p.api_model)
            setattr(p, prefix + '_url', p.base_url)
            setattr(p, prefix + '_key_env', p.key_env)
        p.migrated = True
    entries = skills.scan_skills(bpy.path.abspath(p.skills_dir) if p.skills_dir else '')
    R.skill_items += [(s['id'], s['name'], s['description']) for s in entries]
    # register() runs inside Blender's restricted-data context. Initialize on the timer.
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, persistent=True)
    for handlers, fn in ((bpy.app.handlers.load_post, on_load), (bpy.app.handlers.save_pre, on_save),
                         (bpy.app.handlers.undo_post, on_undo), (bpy.app.handlers.redo_post, on_undo)):
        if fn not in handlers:
            handlers.append(fn)


def unregister():
    R.closed = True
    R.cancel.set()
    R.job += 1
    floating.unregister_ui()
    generation.unregister_ui()
    canvas.unregister_ui()
    attachments.close()
    native_chat.unregister_ui()
    if R.chat:
        R.chat.close()
        R.chat = None
    try:
        if R.initialized:
            persist_store()
    except Exception:
        pass
    if R.host:
        R.host.close()
    if R.tripo:
        R.tripo.close()
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    for handlers, fn in ((bpy.app.handlers.load_post, on_load), (bpy.app.handlers.save_pre, on_save),
                         (bpy.app.handlers.undo_post, on_undo), (bpy.app.handlers.redo_post, on_undo)):
        if fn in handlers:
            handlers.remove(fn)
    if hasattr(bpy.types.WindowManager, 'bw_state'):
        del bpy.types.WindowManager.bw_state
    if hasattr(bpy.types.WindowManager, 'bw_composer'):
        del bpy.types.WindowManager.bw_composer
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
