# SPDX-License-Identifier: GPL-3.0-or-later
"""Observe -> act -> real screenshot -> repair loop. All bpy work is main-thread only."""
import copy
import json
import time
import traceback
from contextlib import contextmanager

import bpy
from bpy.props import StringProperty

from . import agent_data as data, agent_exec, providers, sessions, skills, vision, workflow as wf, workflow_data as wd
from .core import WorkbenchError, redact


def app():
    from . import addon
    return addon


def current(context=None):
    rec = app().current_session(context)
    return rec.get('agent_runs', [])[-1] if rec and rec.get('agent_runs') else None


def event(run, kind, text):
    a = app()
    clean = redact(str(text), (a.R.agent or {}).get('secrets', []))[:4000]
    run['events'].append({'id': wd.uid(), 'at': sessions.now(), 'kind': kind, 'text': clean})
    run['events'] = run['events'][-160:]
    run['notice'] = clean
    a.R.status = clean
    a.persist_store()
    if a.R.chat:
        from . import chat_ui
        chat_ui.publish()


def matching(meta):
    a = app()
    rt = a.R.agent
    if not rt or not meta or meta.get('agent') != rt['run'] or meta.get('grant') != rt['grant'] or meta.get('scene') != rt['scene']:
        return None
    rec = a.R.store.sessions.get(rt['session'])
    run = next((x for x in rec.get('agent_runs', []) if x['id'] == rt['run']), None) if rec else None
    return (rt, rec, run) if run and run['state'] == 'active' else None


@contextmanager
def target(rt):
    a = app()
    if rt['scene'][0] != a.R.epoch or a.R.cancel.is_set():
        raise WorkbenchError('本次运行已停止或项目已切换。')
    win = next((w for wm in bpy.data.window_managers for w in wm.windows if w.as_pointer() == rt['window']), None)
    if not win or a.scene_uid(win.scene) != rt['scene'][1] or a.R.store.active.get(rt['scene'][1]) != rt['session']:
        raise WorkbenchError('目标窗口、场景或会话已切换；已暂停自动建模。')
    area = next((ar for ar in win.screen.areas if ar.type == 'VIEW_3D' and ar.as_pointer() == rt['area']), None)
    if not area:
        raise WorkbenchError('发起建模的 3D 视口已关闭；已暂停。')
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    with bpy.context.temp_override(window=win, area=area, region=region):
        config = a.config_snapshot(bpy.context)
        if a.config_identity(config) != a.config_identity(rt['config']) or config.get('model') != rt['config'].get('model'):
            raise WorkbenchError('模型配置已变更；本轮停止，重新发送时使用新配置。')
        yield bpy.context


def meta_for(rt, rec):
    return {'agent': rt['run'], 'grant': rt['grant'], 'scene': rt['scene'], 'session': rec['id'],
            'provider': rt['config']['provider'], 'model': rt['config'].get('model', ''), 'secrets': rt['secrets']}


def enqueue(kind, meta, label):
    a = app()
    a.R.job += 1
    a.R.busy = True
    a.R.task = {'kind': label, 'state': label, 'started': time.monotonic(), 'meta': meta}
    a.R.queue.put((a.R.job, kind, None, meta, None))


def start(context, prompt):
    a = app()
    from . import viewport_sketch
    if viewport_sketch.ACTIVE:
        if not context.area or viewport_sketch.ACTIVE['area'] != context.area.as_pointer():
            raise WorkbenchError('请先完成正在绘制的视口草稿。')
        viewport_sketch.finish()
    a.ensure_ready()
    a.ensure_scenes()
    if a.R.busy:
        raise WorkbenchError('已有任务在运行；可先停止，或使用聊天窗口追加要求。')
    prompt = prompt.strip()
    wd.string(prompt, 64000, False)
    win = context.window
    area = context.area if context.area and context.area.type == 'VIEW_3D' else next((x for x in win.screen.areas if x.type == 'VIEW_3D'), None) if win else None
    if not win or not area:
        raise WorkbenchError('请在有 3D 视口的 Blender 窗口中发送。')
    config = a.config_snapshot(context)
    selected = next((m for m in a.R.models if m['id'] == config.get('model')), {})
    if selected.get('input_modalities') and 'image' not in selected['input_modalities']:
        raise WorkbenchError('自动截图检查需要视觉模型；请换一个支持图片的模型。')
    secret = [config.get('key', ''), providers.api_key(config)]
    rec = a.current_session(context, create=True)
    state = context.window_manager.bw_state
    references = copy.deepcopy(rec.get('images', [])) if state.share_images else []
    if len(references) > 3:
        raise WorkbenchError('Agent 最多发送 3 张参考图，另留 1 张给自动截图；请移除一张或在画布选择本次参考。')
    # Validate all chosen images before recording a run. Never silently omit an attachment.
    if references:vision.wire_images(references)
    runs = rec.setdefault('agent_runs', [])
    if len(runs) >= data.MAX_RUNS:
        raise WorkbenchError('此会话已有 20 次自动任务；请新建会话，历史检查点仍保留。')
    if rec.get('workflow'):
        wd.invalidate(rec['workflow'], '正在使用直接建模；手动任务已暂停。')
    run = data.new(redact(prompt, secret), a.prefs(context).agent_actions)
    runs.append(run)
    state = context.window_manager.bw_state
    skill, names = skills.choose_skill(prompt, state.selected_skill, bpy.path.abspath(a.prefs(context).skills_dir) if a.prefs(context).skills_dir else '')
    rt = {'run': run['id'], 'session': rec['id'], 'grant': wd.uid(), 'scene': a.scene_key(context),
          'window': win.as_pointer(), 'area': area.as_pointer(), 'config': config, 'secrets': secret,
          'skill': skill, 'skills': names, 'initial': None, 'after': None, 'pending': None,
          'started': time.monotonic(), 'stream': state.stream_output, 'share_scene': state.share_scene,
          'references': references, 'capture_requests': 0}
    a.R.agent = rt
    a.R.cancel.clear()
    a.R.proposals.pop(rec['id'], None)
    a.R.failures.pop(rec['id'], None)
    a.R.store.append(rec['id'], 'user', run['goal'], secret, images=references)
    event(run, 'observe', '已接收需求，读取当前场景并拍摄视口。')
    enqueue('AGENT_OBSERVE', meta_for(rt, rec), '查看场景')


def request(context, rt, rec, run):
    a = app()
    if run['rounds'] >= run['limit'] + 4 or time.monotonic() - rt['started'] > 1800:
        raise WorkbenchError('已达到本次自动任务的轮次 / 30 分钟上限；保留当前结果。')
    images = list(rt['references'])
    if rt['after']:
        images += [rt['after']]
    elif rt['initial']:
        images += [rt['initial']]
    # Send real current pixels, never infer a successful action from generated code.
    images = vision.wire_images(images)
    shared = a.scene_snapshot(context, 'ALL', a.prefs(context).context_limit)
    if not rt['share_scene']:
        shared = {'blender': bpy.app.version_string, 'scene_context_shared': False}
    actual = wd.model_context(run)
    prompt = ('用户目标：\n' + run['goal'] + '\n实际动作与执行结果（撤销版本已排除）：\n' +
              json.dumps(actual, ensure_ascii=False) + '\n剩余场景操作次数：' + str(run['limit'] - len(run['steps'])) +
              '\n最近追加要求：' + '\n'.join(rt.get('interjections', [])))
    if len(run['steps']) >= run['limit']:
        prompt += '\n本轮已到动作上限，只检查截图后 finish 或 ask；不要继续返回 execute。'
    history = [{'role': m['role'], 'content': m['content'].split('```python')[0], 'images': []}
               for m in rec['messages'][-12:] if m['role'] != 'system']
    full = providers.prompt_text(redact(prompt, rt['secrets']), shared, history, rt['skill'], system=data.SYSTEM)
    config = {**rt['config'], '_schema': data.SCHEMA, '_system': data.SYSTEM}
    meta = {**meta_for(rt, rec), 'fingerprint': wf.fingerprint(context),
            'seen_after': rt['after']['id'] if rt['after'] else '', 'round': run['rounds'] + 1,
            'interjections': len(rt.get('interjections', []))}
    run['rounds'] += 1
    run['phase'] = 'checking' if rt['after'] else 'generating'
    event(run, run['phase'], '正在检查实际截图，决定完成或修订。' if rt['after'] else '模型正在准备第一步场景操作。')
    runtime, job = a.R, a.R.job + 1
    def on_event(value):
        if runtime is a.R and runtime.job == job and not runtime.closed and not runtime.cancel.is_set() and runtime.queue.qsize() < 5:
            runtime.queue.put((job, 'STREAM', value, meta, None))
    a.R.streams[rec['id']] = {'state': '截图检查中' if rt['after'] else '正在生成建模动作',
                             'reply': '', 'events': 0, 'received': 0, 'provider': config['provider'], 'model': config.get('model', '')}
    a.persist_store()
    a.submit('AGENT', lambda cancel: providers.generate(config, full, cancel, images=images,
                                                       on_event=on_event if rt['stream'] else None), meta)
    a.R.task['kind'] = '截图检查 / 接续' if rt['after'] else '生成场景操作'


def stop(message='已停止；已完成的操作和检查点仍保留。'):
    a = app()
    rt = a.R.agent
    a.R.cancel.set()
    a.R.job += 1
    a.finish_task('已停止')
    if rt:
        rec = a.R.store.sessions.get(rt['session'])
        run = next((r for r in rec.get('agent_runs', []) if r['id'] == rt['run']), None) if rec else None
        if run:
            run.update(state='paused', phase='paused')
            rt['pending'] = None
            event(run, 'stopped', message)
        if rec and rec['id'] in a.R.streams:
            a.R.streams[rec['id']]['state'] = '已停止 · 草稿未执行'
    a.R.agent = None
    a.R.status = message
    a.persist_store()


def handle(kind, result, meta, error=None):
    a = app()
    match = matching(meta)
    if not match:
        return
    rt, rec, run = match
    try:
        if error:
            raise WorkbenchError(error)
        with target(rt) as context:
            if kind == 'AGENT_OBSERVE':
                rt['initial'] = vision.capture(context)
                rt['initial']['label'] = '当前视口 · 执行前'
                event(run, 'screenshot', '已读取真实视口，发送给当前模型。')
                request(context, rt, rec, run)
            elif kind == 'AGENT':
                if wf.fingerprint(context) != meta['fingerprint']:
                    raise WorkbenchError('等待模型期间场景已改变；已暂停，避免覆盖手工修改。')
                if meta.get('interjections', 0) != len(rt.get('interjections', [])):
                    event(run, 'interjection', '已收到追加要求，旧动作未执行，正在重新接续。')
                    request(context, rt, rec, run)
                    return
                value = data.result(result)
                value = sessions.scrub(value, rt['secrets'])
                a.R.streams.pop(rec['id'], None)
                a.R.store.append(rec['id'], 'assistant', value['reply'], rt['secrets'])
                event(run, 'assistant', value['reply'])
                if value['action'] == 'execute':
                    if len(run['steps']) >= run['limit']:
                        raise WorkbenchError('模型仍请求修改，但本轮动作上限已到；已保留现有结果。')
                    for old in run['steps']:
                        if wd.latest(old) and wd.latest(old)['receipt'].get('state') == 'applied':
                            old['state'] = 'accepted'
                    step = {'id': wd.uid(), 'title': value['title'][:120] or '场景操作', 'instruction': value['reply'][:4000] or run['goal'][:4000],
                            'acceptance': run['goal'][:4000], 'state': 'ready', 'attempts': []}
                    run['steps'].append(step)
                    rt['pending'] = {'code': value['code'], 'step': step['id'], 'fingerprint': meta['fingerprint'], 'nonce': wd.uid(),
                                     'interjections': len(rt.get('interjections', []))}
                    run['phase'] = 'executing'
                    event(run, 'action', '即将执行：' + step['title'])
                    enqueue('AGENT_EXECUTE', meta_for(rt, rec), '保存检查点并执行')
                elif value['action'] == 'capture':
                    rt['capture_requests'] += 1
                    if rt['capture_requests'] > 2:
                        raise WorkbenchError('连续截图请求已到上限；没有反复调用模型。')
                    enqueue('AGENT_CAPTURE', meta_for(rt, rec), '刷新视口截图')
                elif value['action'] == 'finish':
                    last = wd.latest(run['steps'][-1]) if run['steps'] else None
                    if not last or last.get('receipt', {}).get('state') != 'applied' or not meta.get('seen_after'):
                        raise WorkbenchError('未取得成功执行回执和执行后截图检查，本轮未标为建模完成。')
                    run.update(state='complete', phase='complete', visual_checked=True)
                    for step in run['steps']:
                        if wd.latest(step) and wd.latest(step)['receipt'].get('state') == 'applied':
                            step['state'] = 'accepted'
                    event(run, 'complete', '建模与截图检查结束；可继续提出修改，或撤销任一步。')
                    a.finish_task('完成')
                    a.R.agent = None
                else:
                    stop('等待你的补充：' + value['reply'][:2000])
            elif kind == 'AGENT_EXECUTE':
                pending = rt.get('pending')
                if not pending or wf.fingerprint(context) != pending['fingerprint']:
                    raise WorkbenchError('执行前场景已变更或动作已消费；未重复执行。')
                if pending.get('interjections', 0) != len(rt.get('interjections', [])):
                    run['steps'] = [s for s in run['steps'] if s['id'] != pending['step']]
                    rt['pending'] = None
                    request(context, rt, rec, run)
                    return
                bpy.ops.bw.agent_execute('EXEC_DEFAULT', nonce=pending['nonce'])
            elif kind == 'AGENT_CAPTURE':
                context.view_layer.update()
                rt['after'] = vision.capture(context)
                rt['after']['label'] = '当前视口 · 最新实际结果'
                if run['steps']:
                    attempt = wd.latest(run['steps'][-1])
                    if attempt:
                        attempt['captures'].append({'id': wd.uid(), 'at': sessions.now(), 'images': [rt['after']],
                            'fingerprint': wf.fingerprint(context), 'stale': False, 'review': None,
                            'error': '', 'human_accepted': False, 'human_override': False})
                event(run, 'screenshot', '执行后截图已保存，交回模型检查。')
                if run['errors'] >= 3:
                    raise WorkbenchError('累计 3 次执行错误，已停止自动重试；可检查回执或撤销。')
                request(context, rt, rec, run)
    except Exception as exc:
        stop('自动建模已暂停：' + redact(str(exc), rt['secrets']))


def frame(context, delta):
    from mathutils import Vector
    names = delta.get('added') or delta.get('changed') or []
    objects = [context.scene.objects.get(n) for n in names]
    objects = [o for o in objects if o and o.type in {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT'} and not o.hide_get()]
    if not objects:
        return
    points = [o.matrix_world @ Vector(c) for o in objects for c in o.bound_box]
    lo = Vector(tuple(min(p[i] for p in points) for i in range(3)))
    hi = Vector(tuple(max(p[i] for p in points) for i in range(3)))
    area = context.area
    if area and area.type == 'VIEW_3D':
        rv = area.spaces.active.region_3d
        rv.view_perspective = 'PERSP'
        rv.view_location = (lo + hi) / 2
        rv.view_distance = max(2, (hi - lo).length * 1.3)
        area.tag_redraw()


class BW_OT_agent_execute(bpy.types.Operator):
    bl_idname = 'bw.agent_execute'
    bl_label = 'Agent 场景操作'
    bl_options = {'INTERNAL', 'UNDO'}
    nonce: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        a = app()
        rt = a.R.agent
        pending = rt.get('pending') if rt else None
        if not pending or pending['nonce'] != self.nonce or a.R.cancel.is_set():
            return {'CANCELLED'}
        # One-time in-memory grant, never restored from Text or a .blend file.
        rt['pending'] = None
        rec = a.R.store.sessions[rt['session']]
        run = next(x for x in rec['agent_runs'] if x['id'] == rt['run'])
        step = next(s for s in run['steps'] if s['id'] == pending['step'])
        run['sequence'] += 1
        attempt = {'id': wd.uid(), 'sequence': run['sequence'], 'at': sessions.now(), 'code': pending['code'],
                   'before': [rt['after'] or rt['initial']], 'captures': [], 'checkpoint': None,
                   'receipt': {}, 'capture_error': '', 'undone': False}
        step['attempts'].append(attempt)
        step['state'] = 'executing'
        receipt = {'id': attempt['id'], 'at': attempt['at'], 'state': 'prepared', 'code_hash': sessions.digest(pending['code']),
                   'provider': rt['config']['provider'], 'model': rt['config'].get('model', ''), 'backup': ''}
        output, ran, started, interrupted = agent_exec.Output(), False, time.monotonic(), False
        before = a.scene_snapshot(context, 'ALL', 500)
        stage = 'preflight'
        try:
            compiled = agent_exec.preflight(pending['code'])
            stage = 'checkpoint'
            a.save_receipt(rec['id'], receipt, rt['secrets'])
            event(run, 'checkpoint', '保存执行前完整项目检查点。')
            attempt['checkpoint'] = wf.cache().create(wf.save_copy, wf.owner(rec, run, step, attempt))
            a.R.last_backup = receipt['backup'] = str(wf.cache().path(attempt['checkpoint']['id'], '.blend'))
            receipt['state'] = 'running'
            a.save_receipt(rec['id'], receipt, rt['secrets'])
            event(run, 'executing', '正在操作 Blender：' + step['title'])
            stage = 'execution'
            ran = True
            agent_exec.execute(compiled, a.R.cancel, output)
            receipt['state'] = 'applied'
        except agent_exec.Interrupted as exc:
            interrupted = True
            receipt.update(state='failed' if ran else 'failed_no_effect', error=str(exc))
        except Exception:
            receipt.update(state='failed' if ran else 'failed_no_effect', error=redact(traceback.format_exc()[-12000:], rt['secrets']))
        receipt.update(output=redact(output.value, rt['secrets']), duration=round(time.monotonic() - started, 3))
        try:
            context.view_layer.update()
            receipt['diff'] = sessions.scene_diff(before, a.scene_snapshot(context, 'ALL', 500))
            if receipt['state'] == 'applied':
                frame(context, receipt['diff'])
        except Exception as exc:
            receipt['diff'] = {'summary_error': str(exc)}
        attempt['receipt'] = {k: receipt[k] for k in ('state', 'code_hash', 'output', 'error') if k in receipt}
        step['state'] = 'review'
        try:
            a.save_receipt(rec['id'], receipt, rt['secrets'])
        except Exception as exc:
            stop('执行已有结果，但回执保存失败：' + str(exc))
            return {'FINISHED'}
        if receipt['state'] != 'applied':
            run['errors'] += 1
            event(run, 'error', (receipt.get('error') or '执行未完成').splitlines()[-1])
        else:
            d = receipt.get('diff', {})
            event(run, 'executed', f"已执行：{step['title']} · 新增 {len(d.get('added', []))} / 修改 {len(d.get('changed', []))} / 移除 {len(d.get('removed', []))}")
        if stage == 'checkpoint' and receipt['state'] != 'applied':
            stop('检查点或回执保存失败，脚本未执行；没有自动重试模型请求。')
        elif interrupted or a.R.cancel.is_set():
            stop('已停止执行；部分修改可能保留，可使用检查点撤销。')
        else:
            enqueue('AGENT_CAPTURE', meta_for(rt, rec), '执行后截图')
        return {'FINISHED'}


def interject(text):
    a = app()
    rt = a.R.agent
    if not rt:
        raise WorkbenchError('当前没有运行中的自动任务。')
    wd.string(text, 8000, False)
    rec = a.R.store.sessions[rt['session']]
    run = next(r for r in rec['agent_runs'] if r['id'] == rt['run'])
    additions = rt.setdefault('interjections', [])
    if len(additions) >= 12:
        raise WorkbenchError('本轮追加要求已达上限；请停止后开启下一轮。')
    additions.append(redact(text, rt['secrets']))
    a.R.store.append(rec['id'], 'user', text, rt['secrets'])
    event(run, 'interjection', '追加要求已排队，将在下一次模型请求时采用：' + text)


def rollback(context, run_id='', step_id=''):
    a = app()
    if a.R.busy:
        raise WorkbenchError('请先停止当前运行，再撤销。')
    rec = a.current_session(context)
    runs = rec.get('agent_runs', []) if rec else []
    run = next((r for r in runs if r['id'] == run_id), None) if run_id else (runs[-1] if runs else None)
    steps = [s for s in run['steps'] if wd.latest(s) and wd.latest(s).get('checkpoint')] if run else []
    step = next((s for s in steps if s['id'] == step_id), None) if step_id else (steps[-1] if steps else None)
    if not step:
        raise WorkbenchError('没有可撤销的执行检查点。')
    attempt = wd.latest(step)
    cp = wf.cache()
    cp.resolve(attempt['checkpoint'], wf.owner(rec, run, step, attempt))
    safety = cp.create(wf.save_copy, {'recovery_before': run['id'], 'attempt': attempt['id']})
    working = cp.working_copy(attempt['checkpoint'], wf.owner(rec, run, step, attempt))
    archive = json.loads(a.R.store.dumps())
    for s in archive['sessions'].values():
        if s.get('workflow'):
            wd.invalidate(s['workflow'], '整个项目已回退，请重新复核手动任务。')
        for r in s.get('agent_runs', []):
            for st in r['steps']:
                for at in st['attempts']:
                    if at['at'] >= attempt['at']:
                        at['undone'] = True
            wd.invalidate(r, '项目已回退；已撤销动作仅保留审计，不作为当前结果。')
            r.update(phase='paused', visual_checked=False)
    sessions.SessionStore.loads(json.dumps(archive, ensure_ascii=False))
    images = [(im[vision.IMAGE_TAG], bytes(im.packed_file.data)) for im in bpy.data.images if im.get(vision.IMAGE_TAG) and im.packed_file]
    a.R.workflow_restore = {'archive': archive, 'images': images, 'scene': rec['scene'], 'session': rec['id'],
                           'safety': str(cp.path(safety['id'], '.blend')), 'working': str(working), 'document': a.R.store.document,
                           'tab': 'CHAT'}
    a.R.cancel.set()
    a.R.job += 1
    a.R.agent = None
    a.R.proposals.clear()
    try:
        bpy.ops.wm.open_mainfile(filepath=str(working), load_ui=False, use_scripts=False)
    finally:
        a.R.workflow_restore = None


CLASSES = (BW_OT_agent_execute,)
