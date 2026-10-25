# SPDX-License-Identifier: GPL-3.0-or-later
"""Reviewable task timeline, explicit execution/acceptance gates and recovery UI."""
import json
import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty

from . import providers, workflow as wf, workflow_data as wd, vision_ui
from .core import WorkbenchError, redact

STATES = {"planning": "规划中", "draft": "待确认计划", "active": "进行中", "paused": "已暂停", "complete": "已完成",
          "pending": "待生成", "generating": "生成中", "ready": "待确认执行", "executing": "执行中", "review": "待验收", "accepted": "已通过"}


class BW_OT_task(bpy.types.Operator):
    bl_idname = "bw.task"
    bl_label = "建模任务"
    bl_description = "分步建模：计划、代码与验收均需人工确认；回退使用完整项目检查点"
    action: EnumProperty(items=[(x, y, "") for x, y in (
        ("NEW", "新建任务并规划"), ("PLAN", "重新规划"), ("APPROVE", "确认计划"), ("EDIT", "编辑步骤"),
        ("GENERATE", "生成本步 / 修订"), ("CAPTURE", "补拍并验收"), ("REVIEW", "AI 验收已有截图"),
        ("ACCEPT", "确认本步通过"), ("PAUSE", "暂停任务"), ("RESUME", "恢复并重新复核"),
        ("ROLLBACK", "回退至本次执行前"), ("SELECT", "查看步骤"), ("AUDIT", "查看执行记录"))])
    session_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    task_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    step_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    attempt_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    revision: IntProperty(default=0, options={"HIDDEN", "SKIP_SAVE"})
    confirmed: BoolProperty(name="我已查看上述内容并确认", default=False, options={"SKIP_SAVE"})
    override: BoolProperty(name="AI 未建议通过；我已人工复核并仍确认通过", default=False, options={"SKIP_SAVE"})
    goal: StringProperty(name="建模目标", options={"SKIP_SAVE"})
    title: StringProperty(name="步骤标题", options={"SKIP_SAVE"})
    instruction: StringProperty(name="操作说明", options={"SKIP_SAVE"})
    acceptance: StringProperty(name="验收标准", options={"SKIP_SAVE"})

    def invoke(self, context, event):
        a = wf.app()
        try:
            self.confirmed = self.override = False
            if self.action == "NEW":
                state = context.window_manager.bw_state
                block = bpy.data.texts.get("BW · 多行输入")
                self.goal = (block.as_string() if state.use_text and block else state.prompt).strip()
            else:
                rec, task = wf.require(context, self.session_id, scene=self.action != "ROLLBACK")
                self.session_id, self.task_id, self.revision = rec["id"], task["id"], task["revision"]
                step = next((s for s in task["steps"] if s["id"] == self.step_id), None) if self.step_id else wd.current(task)
                if step:
                    self.step_id = step["id"]
                if self.action == "EDIT" and step:
                    self.title, self.instruction, self.acceptance = step["title"], step["instruction"], step["acceptance"]
            if self.action in {"NEW", "APPROVE", "ACCEPT", "ROLLBACK", "EDIT"}:
                return context.window_manager.invoke_props_dialog(self, width=660)
            return self.execute(context)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

    def draw(self, context):
        a, layout = wf.app(), self.layout
        if self.action == "NEW":
            layout.prop(self, "goal")
            a.wrap(layout, "创建 1–8 步可检查的计划，仅规划，不执行代码。当前会话已有任务时会另开会话，旧任务保留。", context, 4)
            a.wrap(layout, "使用当前引擎 / 模型及已选技能；最多发送前两张参考图（遵循对话的图片开关），使用提供方额度。", context, 4)
        elif self.action == "EDIT":
            for key in ("title", "instruction", "acceptance"):
                layout.prop(self, key)
        else:
            if self.action == "ROLLBACK":
                a.wrap(layout, "回退整个 .blend 至本次执行前：所有场景和之后的手工修改都会回退，不是仅删除本步对象。", context, 4)
                a.wrap(layout, "先保存撤销前安全副本，再打开新的恢复文件；原项目不覆盖。恢复后请另存为。外部文件 / 网络副作用不随检查点回退。", context, 5)
            elif self.action == "APPROVE":
                a.wrap(layout, "确认计划后，只开放第一步代码生成；每次执行和每步验收仍需单独确认。不会自动执行整套计划。", context, 4)
            else:
                a.wrap(layout, "确认你已查看本次执行后截图、代码回执和 AI 意见。本步通过后才开放下一步；AI 意见不是自动批准。", context, 4)
                layout.prop(self, "override")
            layout.prop(self, "confirmed")

    def execute(self, context):
        a, state = wf.app(), context.window_manager.bw_state
        try:
            a.ensure_ready()
            if a.R.busy and self.action not in {"SELECT", "AUDIT"}:
                raise WorkbenchError("请先等待请求结束，或停止本地等待。")
            if self.action == "NEW":
                goal = self.goal.strip()
                wd.string(goal, 64000, False)
                previous = a.current_session(context, create=True)
                rec = a.R.store.new(a.scene_uid(context.scene)) if previous.get("workflow") else previous
                if rec is not previous:
                    rec["images"] = list(previous.get("images", []))
                state.selected_session, state.tab, state.task_step = rec["id"], "WORKFLOW", 0
                config = a.config_snapshot(context)
                rec["workflow"] = task = wd.new(redact(goal, [config.get("key", ""), providers.api_key(config)]))
                a.R.store.append(rec["id"], "user", "[多步骤建模任务] " + task["goal"])
                try:
                    wf.request(context, rec, task, "plan")
                except Exception:
                    task["state"] = "draft"
                    a.persist_store()
                    raise
                return {"FINISHED"}
            rec, task = wf.require(context, self.session_id, scene=self.action not in {"ROLLBACK", "AUDIT"})
            if self.task_id and self.task_id != task["id"] or self.revision and self.revision != task["revision"]:
                raise WorkbenchError("任务状态已变化，请重新查看后操作。")
            step = next((s for s in task["steps"] if s["id"] == self.step_id), None) if self.step_id else wd.current(task)
            if self.action in {"APPROVE", "ACCEPT", "ROLLBACK"} and not self.confirmed:
                raise WorkbenchError("请勾选本次操作确认。")
            if self.action == "PLAN":
                if task["state"] != "draft" or any(s["attempts"] for s in task["steps"]):
                    raise WorkbenchError("执行过的计划保留为记录；请新建任务。")
                wf.request(context, rec, task, "plan")
            elif self.action == "APPROVE":
                wd.approve(task)
                state.task_step = 0
                a.R.status = "计划已确认，请生成并审阅第一步代码。"
            elif self.action == "EDIT":
                if not step or step["attempts"] or task["state"] not in {"draft", "active"}:
                    raise WorkbenchError("仅支持编辑尚未执行的步骤；已执行步骤请用修订意见接续。")
                step.update(title=wd.string(self.title, 120, False), instruction=wd.string(self.instruction, 4000, False),
                            acceptance=wd.string(self.acceptance, 4000, False), state="pending")
                a.R.proposals.pop(rec["id"], None)
                wd.touch(task)
            elif self.action in {"GENERATE", "CAPTURE", "REVIEW", "ACCEPT"}:
                if step is not wf.current_step(task):
                    raise WorkbenchError("请按顺序处理当前未通过的步骤。")
                if self.action == "GENERATE":
                    wf.request(context, rec, task, "code", step)
                elif self.action == "CAPTURE":
                    # Also discard an unexecuted repair proposal before recording current geometry.
                    a.R.proposals.pop(rec["id"], None)
                    step["state"] = "review"
                    wf.capture_after(context, rec, task, step)
                elif self.action == "REVIEW":
                    attempt = wd.latest(step)
                    cap = attempt["captures"][-1] if attempt and attempt["captures"] else None
                    if not cap or cap["stale"] or cap["fingerprint"] != wf.fingerprint(context):
                        raise WorkbenchError("场景或截图已变化，请使用补拍并验收。")
                    wf.request(context, rec, task, "review", step, cap)
                else:
                    wd.accept(task, step, wf.fingerprint(context), self.override)
                    a.R.proposals.pop(rec["id"], None)
                    a.R.status = "任务已逐步确认完成。" if task["state"] == "complete" else "本步已通过；请生成下一步。"
                    if wd.current(task):
                        state.task_step = task["steps"].index(wd.current(task))
            elif self.action == "PAUSE":
                if task["state"] != "active":
                    raise WorkbenchError("当前任务未在进行中。")
                task["state"] = "paused"
                wd.touch(task)
                a.R.proposals.pop(rec["id"], None)
                a.R.status = "任务已暂停，旧提案失效。"
            elif self.action == "RESUME":
                if task["state"] != "paused":
                    raise WorkbenchError("当前任务无需恢复。")
                wd.invalidate(task, "已恢复；请按顺序重新截图复核已执行的步骤。")
                task["state"] = "active"
                state.task_step = 0
            elif self.action == "ROLLBACK":
                attempt = next((v for v in step["attempts"] if v["id"] == self.attempt_id), None) if step else None
                if not attempt:
                    raise WorkbenchError("执行版本不存在。")
                wf.rollback(context, rec, task, step, attempt)
                return {"FINISHED"}
            elif self.action == "SELECT":
                if step:
                    state.task_step = task["steps"].index(step)
            else:
                name = "BW · 任务审计 · " + task["id"][:8]
                a.put_text(name, json.dumps(step if step else task, ensure_ascii=False, indent=2))
                bpy.ops.bw.text(name=name)
            a.persist_store()
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            a.R.status = str(exc)
            return {"CANCELLED"}
        return {"FINISHED"}


def button(layout, action, label, rec=None, step=None, attempt=None, icon="NONE", depress=False):
    op = layout.operator("bw.task", text=label, icon=icon, depress=depress)
    op.action = action
    if rec:
        op.session_id = rec["id"]
    if step:
        op.step_id = step["id"]
    if attempt:
        op.attempt_id = attempt["id"]
    return op


def draw(layout, context):
    a, state = wf.app(), context.window_manager.bw_state
    rec = wf.record(context, orphan=True)
    task = rec.get("workflow") if rec else None
    config = a.config_snapshot(context)
    a.wrap(layout, config["provider"] + " · " + (config["model"] or "默认模型") + "（在对话页配置）", context, 2)
    row = layout.row(align=True)
    row.prop(state, "selected_session", text="")
    row.operator("bw.session", text="", icon="CHECKMARK").action = "SWITCH"
    row = layout.row()
    row.enabled = not a.R.busy
    button(row, "NEW", "新建任务并生成计划", icon="ADD")
    a.wrap(layout, "计划 → 审阅代码 → 确认执行 → 截图验收 → 人工通过 / 修订。每次最多上传 2 张参考图 + 执行前后图，使用所选模型额度。", context, 4)
    if not task:
        a.wrap(layout, "新建任务时可沿用对话页的目标、参考图和技能。每个会话保留一项任务；旧任务可从会话列表切回。", context, 4)
        return
    box = layout.box()
    box.label(text=task["title"][:50], icon="OUTLINER_OB_MESH")
    box.label(text=STATES[task["state"]] + f' · {sum(s["state"] == "accepted" for s in task["steps"])} / {len(task["steps"])}')
    a.wrap(box, task["goal"], context, 3)
    if task["notice"]:
        a.wrap(box, task["notice"], context, 4)
    controls = box.row(align=True)
    controls.enabled = not a.R.busy
    if task["state"] == "draft":
        button(controls, "PLAN", "重新规划", rec, icon="FILE_REFRESH")
        if task["steps"]:
            button(controls, "APPROVE", "确认计划", rec, icon="CHECKMARK")
    elif task["state"] == "paused":
        button(controls, "RESUME", "恢复并重新复核", rec, icon="PLAY")
    elif task["state"] == "active":
        button(controls, "PAUSE", "暂停", rec, icon="PAUSE")
    button(box, "AUDIT", "完整任务记录", rec, icon="TEXT")
    vision_ui.draw_stream(layout, context, rec)
    for i, step in enumerate(task["steps"]):
        row = layout.row()
        button(row, "SELECT", f'{i+1}. {step["title"][:25]} · {STATES[step["state"]]}', rec, step,
               icon="CHECKMARK" if step["state"] == "accepted" else "RADIOBUT_ON" if step is wd.current(task) else "RADIOBUT_OFF",
               depress=i == state.task_step)
    if not task["steps"]:
        return
    step = task["steps"][min(state.task_step, len(task["steps"]) - 1)]
    box = layout.box()
    a.wrap(box, "操作：" + step["instruction"], context, 6)
    a.wrap(box, "验收：" + step["acceptance"], context, 6)
    if not step["attempts"] and task["state"] in {"draft", "active"}:
        row = box.row()
        row.enabled = not a.R.busy
        button(row, "EDIT", "编辑此步", rec, step, icon="GREASEPENCIL")
    current = step is wd.current(task) and task["state"] == "active" and rec is a.current_session(context)
    if current:
        box.prop(state, "task_feedback")
        row = box.row()
        row.enabled = not a.R.busy
        button(row, "GENERATE", "根据结果生成修订" if wd.latest(step) else "生成本步代码", rec, step, icon="PLAY")
        proposal = a.current_proposal(context)
        if proposal and proposal.get("wf", {}).get("step") == step["id"]:
            row = box.row(align=True)
            row.operator("bw.text", text="查看 / 编辑代码", icon="TEXT").name = proposal["text"]
            row.operator("bw.apply", text="确认执行", icon="CHECKMARK")
    latest = wd.latest(step)
    if latest:
        box.label(text="最近执行：" + latest["receipt"].get("state", "未完成"), icon="CONSOLE")
        if latest["receipt"].get("error"):
            a.wrap(box, latest["receipt"]["error"].splitlines()[-1], context, 3)
        if latest.get("capture_error"):
            a.wrap(box, latest["capture_error"], context, 3)
        cap = latest["captures"][-1] if latest["captures"] else None
        images = latest["before"][:1] + (cap["images"][:1] if cap else [])
        for item in images:
            vision_ui.draw_image(box, item, thumbnail=True, thumbnail_scale=6)
        if cap:
            if cap["stale"]:
                box.label(text="历史截图 · 请重新拍摄复核", icon="ERROR")
            review = cap.get("review")
            if review:
                box.label(text="AI 意见：" + {"pass": "建议通过", "revise": "建议修订", "uncertain": "尚不确定"}[review["verdict"]])
                a.wrap(box, review["reply"], context, 5)
                for observation in review["observations"]:
                    a.wrap(box, "• " + observation, context, 3)
                a.wrap(box, "修订建议：" + review["next_changes"], context, 5)
            if cap.get("error"):
                a.wrap(box, cap["error"], context, 3)
        if current:
            row = box.row(align=True)
            row.enabled = not a.R.busy
            button(row, "CAPTURE", "补拍并验收", rec, step, icon="RESTRICT_VIEW_OFF")
            if cap:
                button(row, "REVIEW", "AI 验收已有图", rec, step)
            if cap and cap.get("review") and latest["receipt"].get("state") == "applied":
                row = box.row()
                row.enabled = not a.R.busy
                button(row, "ACCEPT", "确认本步通过", rec, step, icon="CHECKMARK")
    if step["attempts"]:
        button(box, "AUDIT", "代码 / 回执 / 历史记录", rec, step, icon="TEXT")
        box.prop(state, "task_history")
        for i, attempt in reversed(list(enumerate(step["attempts"]))):
            row = box.row()
            if attempt.get("undone"):
                row.label(text=f'版本 {i+1} · 已撤销（仅历史记录）', icon="LOOP_BACK")
            elif attempt.get("checkpoint"):
                row.enabled = not a.R.busy
                button(row, "ROLLBACK", f'回退至版本 {i+1} 执行前…', rec, step, attempt, "LOOP_BACK")
            if state.task_history:
                history = box.box()
                history.label(text=f'版本 {i+1} · {attempt["at"][:19]}')
                for item in attempt["before"]:
                    vision_ui.draw_image(history, item)
                for j, capture in enumerate(attempt["captures"]):
                    history.label(text=f'验收截图 {j+1} · ' + (capture.get("review") or {}).get("verdict", "未验收"))
                    for item in capture["images"]:
                        vision_ui.draw_image(history, item)
    a.wrap(layout, "回退会恢复整个项目及后续改动；先保存安全副本，再打开恢复文件。检查点保存在本机，不随 .blend 自动迁移。", context, 4)


CLASSES = (BW_OT_task,)
