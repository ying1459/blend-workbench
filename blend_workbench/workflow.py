# SPDX-License-Identifier: GPL-3.0-or-later
"""Human-gated modeling tasks. All scene/checkpoint/image work runs on Blender's main thread."""
import copy
import json
from pathlib import Path
import tempfile
import threading

import bpy

from . import providers, sessions, skills, vision, workflow_data as wd
from .checkpoints import Checkpoints
from .core import WorkbenchError, redact


def app():
    from . import addon
    return addon


def record(context, orphan=False):
    a = app()
    result = a.current_session(context)
    if result and result.get("workflow"):
        return result
    if orphan:
        scenes = {a.scene_uid(s) for s in bpy.data.scenes}
        return next((s for s in a.R.store.sessions.values() if s.get("workflow") and s["scene"] not in scenes), result)
    return result


def require(context, sid="", scene=True):
    a = app()
    rec = a.R.store.sessions.get(sid) if sid else record(context, orphan=not scene)
    if not rec or not rec.get("workflow"):
        raise WorkbenchError("请先创建建模任务。")
    if scene and (rec is not a.current_session(context) or rec["scene"] != a.scene_uid(context.scene)):
        raise WorkbenchError("请切回该任务的场景和会话。")
    return rec, rec["workflow"]


def fingerprint(context):
    """Geometry-aware guard, bounded and explicitly not a complete scene transaction hash."""
    import hashlib
    import array
    a = app()
    sha = hashlib.sha256(json.dumps(a.scene_snapshot(context, "ALL", 500), sort_keys=True, ensure_ascii=False).encode())
    remaining = 2_000_000
    for obj in sorted(context.scene.objects, key=lambda o: o.name)[:500]:
        if obj.type != "MESH":
            continue
        if obj.mode == "EDIT":
            obj.update_from_editmode()
        mesh = obj.data
        if len(mesh.vertices) > remaining:
            sha.update(b"geometry-budget-exceeded")
            continue
        remaining -= len(mesh.vertices)
        values = array.array("f", [0]) * (len(mesh.vertices) * 3)
        mesh.vertices.foreach_get("co", values)
        sha.update(values.tobytes())
        if len(mesh.loops) <= 4_000_000:
            loops = array.array("i", [0]) * len(mesh.loops)
            mesh.loops.foreach_get("vertex_index", loops)
            sha.update(loops.tobytes())
    return sha.hexdigest()


def cache():
    a = app()
    root = bpy.utils.user_resource("DATAFILES", path="blend_workbench/checkpoints", create=True)
    return Checkpoints(root, a.R.store.document, a.prefs().checkpoint_budget_mb * 1024**2)


def save_copy(path):
    result = bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True, check_existing=False, compress=True, relative_remap=True)
    if "FINISHED" not in result:
        raise WorkbenchError("检查点保存未完成，脚本尚未执行。")


def owner(rec, task, step, attempt):
    return {"session": rec["id"], "task": task["id"], "step": step["id"], "attempt": attempt["id"]}


def current_step(task):
    step = wd.current(task)
    if task["state"] != "active" or not step:
        raise WorkbenchError("请先确认计划或恢复任务，并按顺序处理当前步骤。")
    return step


def attached(rec, attempt=None, capture=None, enabled=True):
    # Explicit task UI policy: up to two reference images plus before/after screenshots.
    items = [im for im in rec.get("images", []) if im["kind"] == "reference"][:2] if enabled else []
    if attempt and capture:
        items += attempt.get("before", [])[:1] + capture["images"][:1]
    unique = []
    for item in items:
        if not any(x["id"] == item["id"] for x in unique):
            unique.append(item)
    return vision.wire_images(unique)


def request(context, rec, task, phase, step=None, capture=None, config=None):
    a = app()
    if a.R.busy:
        raise WorkbenchError("已有请求在运行。")
    state = context.window_manager.bw_state
    config = dict(config or a.config_snapshot(context))
    secret = [providers.api_key(config), config.get("key", "")]
    current = a.scene_snapshot(context)
    shared = current if state.share_scene else {"blender": bpy.app.version_string, "scene_context_shared": False}
    instructions = providers.SYSTEM
    if phase in {"plan", "review"}:
        schema = wd.PLAN_SCHEMA if phase == "plan" else wd.REVIEW_SCHEMA
        instructions = instructions.replace('Return ONLY a JSON object with string fields reply and code. Use code="" for discussion.',
            "Return ONLY JSON matching this schema, with no executable code: " + json.dumps(schema))
        instructions = instructions.replace("The only available action is returning code for review; Mixar-specific tool names are NOT available here.",
                                            "Only return the requested plan or visual assessment. No tool calls or code execution are available.")
        config["_schema"], config["_system"] = schema, instructions
    attempt = wd.latest(step) if step else None
    if phase == "plan":
        prompt = "把建模目标拆为 1–8 个有顺序、可单独确认和撤销的步骤。每步包含明确的可见验收标准。仅规划，不生成代码。目标：\n" + task["goal"]
        images = attached(rec, enabled=state.share_images)
    elif phase == "code":
        prompt = ("仅实现当前一步，代码执行需用户确认，不提前执行后续步骤。若有之前失败/待修订结果，应接续实际现状，避免重复创建。\n"
                  "当前步骤：" + json.dumps({k: step[k] for k in ("title", "instruction", "acceptance")}, ensure_ascii=False) +
                  "\n用户补充：" + state.task_feedback + "\n任务当前事实（撤销的执行已排除）：\n" +
                  json.dumps(wd.model_context(task), ensure_ascii=False))
        last_capture = attempt["captures"][-1] if attempt and attempt["captures"] else None
        images = attached(rec, attempt if state.share_images else None, last_capture if state.share_images else None, state.share_images)
    else:
        if not capture:
            raise WorkbenchError("需要本次执行后的实际截图。")
        prompt = ("根据实际执行后截图、可用的执行前图和参考图验收这一步；不要假设代码意图就是结果。"
                  "只给出 pass / revise / uncertain、可见观察、差异和下一次修订建议，不返回代码。"
                  "截图未显示的拓扑、尺寸和遮挡结构应标记为不确定；有执行异常时不要建议通过。\n"
                  "本步：" + json.dumps({k: step[k] for k in ("title", "instruction", "acceptance")}, ensure_ascii=False) +
                  "\n实际回执：" + json.dumps(attempt["receipt"], ensure_ascii=False) +
                  "\n用户补充：" + state.task_feedback)
        images = attached(rec, attempt, capture)
    selected = next((m for m in a.R.models if m["id"] == config.get("model")), {})
    if images and selected.get("input_modalities") and "image" not in selected["input_modalities"]:
        raise WorkbenchError("当前模型未声明图片输入，请选择视觉模型。")
    skill, names = skills.choose_skill(task["goal"], state.selected_skill, bpy.path.abspath(a.prefs().skills_dir) if a.prefs().skills_dir else "")
    full = providers.prompt_text(redact(prompt, secret), shared, [], skill, system=instructions)
    guard = fingerprint(context)
    if phase == "code":
        step["state"] = "generating"
    elif phase == "review":
        capture.update(error="", review=None, human_accepted=False, human_override=False)
    wd.touch(task)
    meta = {"scene": a.scene_key(context), "session": rec["id"], "prompt": redact(prompt, secret),
            "fingerprint": sessions.digest(current), "scope": state.scene_scope, "limit": a.prefs().context_limit,
            "skills": names, "secrets": secret, "provider": config["provider"], "model": config["model"],
            "wf": {"task": task["id"], "step": step["id"] if step else "", "phase": phase, "revision": task["revision"],
                   "attempt": attempt["id"] if attempt else "", "capture": capture["id"] if capture else ""},
            "wf_fingerprint": guard}
    runtime, job, stream = a.R, a.R.job + 1, state.stream_output
    def on_event(event):
        if runtime is a.R and job == runtime.job and not runtime.cancel.is_set() and runtime.queue.qsize() < 4:
            runtime.queue.put((job, "STREAM", event, meta, None))
    a.R.proposals.pop(rec["id"], None)
    a.persist_store()
    a.submit("WORKFLOW", lambda cancel: providers.generate(config, full, cancel, images=images,
                                                          on_event=on_event if stream else None), meta)
    a.R.task["kind"] = {"plan": "生成步骤计划", "code": "生成本步提案", "review": "截图验收"}[phase]
    a.R.streams[rec["id"]] = {"state": a.R.task["kind"], "reply": "", "provider": config["provider"],
                             "model": config["model"], "received": 0, "events": 0}


def matched(meta):
    a = app()
    if not meta or not meta.get("wf") or meta.get("scene", [None])[0] != a.R.epoch:
        return None
    rec = a.R.store.sessions.get(meta["session"])
    task = rec.get("workflow") if rec else None
    wf = meta["wf"]
    if not task or task["id"] != wf["task"] or task["revision"] != wf["revision"]:
        return None
    step = next((s for s in task["steps"] if s["id"] == wf["step"]), None)
    return rec, task, step


def failed(meta, error):
    match = matched(meta)
    if not match:
        return
    a = app()
    rec, task, step = match
    if step:
        step["state"] = "review" if wd.latest(step) else "pending"
        attempt = wd.latest(step)
        if meta["wf"]["phase"] == "review" and attempt:
            capture = next((c for c in attempt["captures"] if c["id"] == meta["wf"]["capture"]), None)
            if capture:
                capture.update(error=str(error)[:4000], review=None)
    elif task["state"] == "planning":
        task["state"] = "draft"
    task["notice"] = str(error)[:4000]
    wd.touch(task)
    a.R.status = task["notice"]
    if rec["id"] in a.R.streams:
        a.R.streams[rec["id"]]["state"] = "已中断 · 未推进任务"
    a.persist_store()


def completed(result, meta):
    match = matched(meta)
    if not match:
        return
    a = app()
    rec, task, step = match
    result = sessions.scrub(result, meta.get("secrets", []))
    phase = meta["wf"]["phase"]
    if phase == "plan":
        wd.set_plan(task, result)
        a.R.status = "步骤计划已就绪；查看每步验收标准后确认计划。"
        a.R.store.append(rec["id"], "assistant", "[建模计划]\n" + json.dumps(result, ensure_ascii=False))
    elif phase == "code":
        if not result.get("code") or len(result["code"]) > 64000:
            raise WorkbenchError("本步需要非空、最多 64,000 字符的可审阅脚本；请缩小步骤后重试。")
        step["state"] = "ready"
        wd.touch(task)
        meta["wf"]["revision"] = task["revision"]
        a.install_proposal(bpy.context, result, meta)
        a.R.status = "本步提案待审阅；执行后将截图，下一步仍需人工确认。"
    else:
        attempt = wd.latest(step)
        capture = next((c for c in attempt["captures"] if c["id"] == meta["wf"]["capture"]), None) if attempt else None
        if not capture or attempt["id"] != meta["wf"]["attempt"]:
            return
        capture["review"] = wd.review_result(result)
        capture["stale"] = False
        capture["error"] = ""
        step["state"] = "review"
        task["notice"] = "AI 验收：" + result["verdict"] + "；请查看截图并决定通过或修订。"
        a.R.status = task["notice"]
        wd.touch(task)
        a.R.store.append(rec["id"], "assistant", "[步骤截图验收 · " + step["title"] + "]\n" + json.dumps(result, ensure_ascii=False))
    a.R.streams.pop(rec["id"], None)
    a.persist_store()


def before_execute(context, proposal, code):
    a = app()
    match = matched(proposal)
    if not match:
        raise WorkbenchError("任务提案已失效，请重新生成本步。")
    rec, task, step = match
    if current_step(task) is not step or step["state"] != "ready":
        raise WorkbenchError("本步尚未准备执行，或前一步尚未确认通过。")
    if len(code) > 64000 or len(step["attempts"]) >= wd.MAX_ATTEMPTS:
        raise WorkbenchError("每步最多 10 次执行版本、每次代码最多 64,000 字符。")
    before = []
    try:
        before = [vision.capture(context)]
        before[0]["label"] = "执行前 · " + step["title"][:60]
    except Exception as exc:
        task["notice"] = "执行前截图未取得：" + str(exc)[:1000]
    task["sequence"] += 1
    attempt = {"id": wd.uid(), "sequence": task["sequence"], "code": redact(code, proposal.get("secrets", [])),
               "at": sessions.now(), "before": before, "captures": [], "checkpoint": None, "receipt": {},
               "capture_error": "", "undone": False}
    step["attempts"].append(attempt)
    step["state"] = "executing"
    # Keep revision stable until the code execution receipt is committed.
    a.persist_store()
    attempt["checkpoint"] = cache().create(save_copy, owner(rec, task, step, attempt))
    a.persist_store()
    return attempt


def after_execute(context, proposal, receipt, auto_review):
    a = app()
    match = matched(proposal)
    if not match:
        return
    rec, task, step = match
    attempt = wd.latest(step)
    if not attempt or step["state"] != "executing":
        step["state"] = "review" if attempt else "pending"
        task["notice"] = "本步未执行，请检查回执后重新生成。"
        wd.touch(task)
        a.persist_store()
        return
    attempt["receipt"] = {k: receipt[k] for k in ("state", "output", "error", "code_hash") if k in receipt}
    step["state"] = "review"
    wd.touch(task)
    meta = {**proposal, "wf": {**proposal["wf"], "revision": task["revision"], "attempt": attempt["id"]},
            "auto_review": auto_review, "window": context.window.as_pointer() if context.window else 0,
            "config": a.config_snapshot(context)}
    a.persist_store()
    a.R.job += 1
    a.R.cancel = threading.Event()
    a.R.busy = True
    import time
    a.R.task = {"kind": "执行后截图", "started": time.monotonic(), "state": "等待视口更新", "meta": meta}
    a.R.queue.put((a.R.job, "WF_CAPTURE", None, meta, None))


def capture_after(context, rec, task, step, auto_review=True, config=None):
    a = app()
    attempt = wd.latest(step)
    if not attempt:
        raise WorkbenchError("本步尚无实际执行结果。")
    if len(attempt["captures"]) >= 6:
        raise WorkbenchError("此执行版本已保留 6 次截图；请使用已有截图验收，或创建新的修订版本。")
    context.view_layer.update()
    im = vision.capture(context)
    im["label"] = "执行后 · " + step["title"][:60]
    capture = {"id": wd.uid(), "at": sessions.now(), "images": [im], "fingerprint": fingerprint(context),
               "stale": False, "review": None, "error": "", "human_accepted": False, "human_override": False}
    attempt["captures"].append(capture)
    attempt["capture_error"] = ""
    task["notice"] = "执行后截图已保存；尚未人工确认通过。"
    wd.touch(task)
    a.persist_store()
    if auto_review:
        request(context, rec, task, "review", step, capture, config)
    else:
        a.R.status = "截图已保存；点击“AI 验收已有截图”后再确认通过。"
    return capture


def queued_capture(meta):
    a = app()
    match = matched(meta)
    if not match:
        return
    rec, task, step = match
    try:
        window = next((w for wm in bpy.data.window_managers for w in wm.windows if w.as_pointer() == meta["window"]), None)
        if not window or a.scene_uid(window.scene) != rec["scene"] or a.R.store.active.get(rec["scene"]) != rec["id"]:
            raise WorkbenchError("请切回发起执行的窗口、场景和会话后补拍截图验收。")
        with bpy.context.temp_override(window=window):
            capture_after(bpy.context, rec, task, step, meta["auto_review"], meta["config"])
    except Exception as exc:
        attempt = wd.latest(step)
        if attempt:
            attempt["capture_error"] = redact(str(exc), meta.get("secrets", []))[:4000]
        task["notice"] = "执行已有回执，但截图/验收未完成：" + redact(str(exc), meta.get("secrets", []))[:1500]
        a.R.status = task["notice"]
        wd.touch(task)
        a.persist_store()


def invalidate_all(message):
    a = app()
    for rec in a.R.store.sessions.values():
        if rec.get("workflow"):
            wd.invalidate(rec["workflow"], message)
    a.R.proposals.clear()
    a.persist_store()


def rollback(context, rec, task, step, attempt):
    """Full-project restore into a NEW working file, never overwrite the original project."""
    a = app()
    cp = cache()
    if attempt.get("undone") or not attempt.get("checkpoint"):
        raise WorkbenchError("该版本没有可用的执行前检查点。")
    cp.resolve(attempt["checkpoint"], owner(rec, task, step, attempt))
    # Safety snapshot first; a failed safety save aborts restoration.
    safety = cp.create(save_copy, {"recovery_before": task["id"], "attempt": attempt["id"]})
    working = cp.working_copy(attempt["checkpoint"], owner(rec, task, step, attempt))
    archive = json.loads(a.R.store.dumps())
    for sid, s in archive["sessions"].items():
        flow = s.get("workflow")
        if flow:
            if sid == rec["id"]:
                wd.rewind(flow, step["id"], attempt["id"])
            else:
                wd.invalidate(flow, "项目检查点回退后，其他任务须重新复核当前场景。")
        for run in s.get('agent_runs', []):
            for agent_step in run['steps']:
                for agent_attempt in agent_step['attempts']:
                    if agent_attempt['at'] >= attempt['at']:
                        agent_attempt['undone'] = True
            wd.invalidate(run, '项目检查点回退后，自动任务的旧执行结果已失效。')
            run.update(phase='paused', visual_checked=False)
    # Validate the complete audit payload BEFORE loading a different project file.
    sessions.SessionStore.loads(json.dumps(archive, ensure_ascii=False))
    # Preserve packed visual audit evidence created AFTER the checkpoint.
    images = []
    for im in bpy.data.images:
        if im.get(vision.IMAGE_TAG) and im.packed_file:
            images.append((im[vision.IMAGE_TAG], bytes(im.packed_file.data)))
    payload = {"archive": archive, "images": images, "scene": rec["scene"], "session": rec["id"],
               "safety": str(cp.path(safety["id"], ".blend")), "working": str(working), "document": a.R.store.document}
    a.R.workflow_restore = payload
    a.R.cancel.set()
    a.R.job += 1
    a.R.busy = False
    a.R.proposals.clear()
    if a.R.host:
        a.R.host.close()
        a.R.host = None
    if a.R.tripo:
        a.R.tripo.close()
        a.R.tripo = None
    try:
        result = bpy.ops.wm.open_mainfile(filepath=str(working), load_ui=False, use_scripts=False)
        if "FINISHED" not in result:
            raise WorkbenchError("恢复副本未打开；原场景仍待确认。")
    finally:
        # Normally consumed by load_post. Never apply this payload on a future unrelated load.
        a.R.workflow_restore = None


def after_load():
    a = app()
    payload = a.R.workflow_restore
    if not payload or Path(bpy.data.filepath).resolve() != Path(payload["working"]).resolve():
        return
    a.R.workflow_restore = None
    archive = payload["archive"]
    a.R.store = sessions.SessionStore.loads(json.dumps(archive, ensure_ascii=False))
    for sid, rec in archive["sessions"].items():
        if rec.get("workflow"):
            a.R.store.sessions[sid]["workflow"] = wd.restore(rec["workflow"], live=True)
    # Reinsert missing packed audit images; no network or user-source paths.
    with tempfile.TemporaryDirectory(prefix="bw-restore-images-") as temp:
        for ident, data in payload["images"]:
            if not vision.find_image(ident):
                path = Path(temp) / (ident + ".png")
                path.write_bytes(data)
                restored = vision.add_file(path)
                if restored["id"] != ident:
                    raise WorkbenchError("历史截图校验不匹配。")
    a.ensure_scenes()
    scene = next((s for s in bpy.data.scenes if a.scene_uid(s) == payload["scene"]), None)
    if scene and bpy.context.window:
        bpy.context.window.scene = scene
    a.R.store.active[payload["scene"]] = payload["session"]
    a.R.store.append(payload["session"], "system", "已恢复执行前检查点。后续已撤销执行不是当前事实；任务修订仅使用未撤销的执行结果。")
    bpy.context.window_manager.bw_state.tab = payload.get('tab', 'WORKFLOW')
    a.R.status = "已回退并打开恢复副本。原项目未覆盖，请另存为；撤销前副本：" + payload["safety"]
    a.R.last_backup = payload["safety"]
    a.persist_store()

