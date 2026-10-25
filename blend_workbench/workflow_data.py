# SPDX-License-Identifier: GPL-3.0-or-later
"""Validated task state, independent of Blender. No saved proposal is executable on load."""
import copy
import json
import uuid

from .core import WorkbenchError
from .media import metadata

MAX_STEPS, MAX_ATTEMPTS = 8, 10
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"reply": {"type": "string"}, "title": {"type": "string"},
        "steps": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "properties": {k: {"type": "string"} for k in ("title", "instruction", "acceptance")},
            "required": ["title", "instruction", "acceptance"]}}},
    "required": ["reply", "title", "steps"]}
REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"reply": {"type": "string"}, "verdict": {"type": "string", "enum": ["pass", "revise", "uncertain"]},
                   "observations": {"type": "array", "items": {"type": "string"}}, "next_changes": {"type": "string"}},
    "required": ["reply", "verdict", "observations", "next_changes"]}
TASK_STATES = {"planning", "draft", "active", "paused", "complete"}
STEP_STATES = {"pending", "generating", "ready", "executing", "review", "accepted"}


def uid():
    return uuid.uuid4().hex


def identifier(value, size=32):
    if not isinstance(value, str) or len(value) != size or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("invalid identity")
    return value


def string(value, limit=8000, empty=True):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValueError("invalid text")
    return value


def plan_result(data):
    try:
        result = {"reply": string(data["reply"]), "title": string(data["title"], 100, False)}
        items = data["steps"]
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_STEPS:
            raise ValueError("step count")
        result["steps"] = [{k: string(s[k], 120 if k == "title" else 4000, False)
                            for k in ("title", "instruction", "acceptance")} for s in items]
        return result
    except (ValueError, TypeError, KeyError) as exc:
        raise WorkbenchError("计划格式错误：需要 1–8 个步骤，每步包含标题、操作说明和验收标准。") from exc


def review_result(data):
    try:
        if data["verdict"] not in {"pass", "revise", "uncertain"}:
            raise ValueError("verdict")
        observations = data["observations"]
        if not isinstance(observations, list) or len(observations) > 12:
            raise ValueError("observations")
        return {"reply": string(data["reply"]), "verdict": data["verdict"],
                "observations": [string(x, 2000) for x in observations],
                "next_changes": string(data["next_changes"])}
    except (ValueError, TypeError, KeyError) as exc:
        raise WorkbenchError("验收格式错误；没有将本步标为通过，请重新验收。") from exc


def new(goal):
    return {"id": uid(), "goal": string(goal, 64000, False), "title": "待生成计划", "state": "planning",
            "revision": 1, "steps": [], "notice": "", "sequence": 0}


def set_plan(task, result):
    data = plan_result(result)
    task.update(title=data["title"], state="draft", notice=data["reply"],
                steps=[{**s, "id": uid(), "state": "pending", "attempts": []} for s in data["steps"]])
    touch(task)


def touch(task):
    task["revision"] += 1


def current(task):
    return next((s for s in task["steps"] if s["state"] != "accepted"), None)


def active_attempts(step):
    return [a for a in step["attempts"] if not a.get("undone")]


def latest(step):
    items = active_attempts(step)
    return items[-1] if items else None


def approve(task):
    if task["state"] != "draft" or not task["steps"]:
        raise WorkbenchError("请先生成并查看计划。")
    task["state"] = "active"
    touch(task)


def accept(task, step, fingerprint, override=False):
    if task["state"] != "active" or current(task) is not step or step["state"] != "review":
        raise WorkbenchError("请按顺序验收当前步骤。")
    attempt = latest(step)
    if not attempt or attempt.get("receipt", {}).get("state") != "applied":
        raise WorkbenchError("本步尚未成功执行；请修订或撤销。")
    capture = attempt.get("captures", [])[-1] if attempt.get("captures") else None
    if not capture or not capture.get("review") or capture.get("error") or capture.get("stale") or capture["fingerprint"] != fingerprint:
        raise WorkbenchError("需要当前场景的有效截图验收；请重新截图验收。")
    if capture["review"]["verdict"] != "pass" and not override:
        raise WorkbenchError("AI 尚未建议通过；请修订，或勾选人工复核覆盖。")
    step["state"] = "accepted"
    capture["human_accepted"] = True
    capture["human_override"] = bool(override)
    if current(task) is None:
        task["state"] = "complete"
    touch(task)


def invalidate(task, notice):
    """Undo, load or scene-changing recovery never preserves an executable authorization."""
    for step in task["steps"]:
        if active_attempts(step):
            step["state"] = "review"
            for attempt in active_attempts(step):
                for capture in attempt.get("captures", []):
                    capture["stale"] = True
        elif step["state"] != "pending":
            step["state"] = "pending"
    if task["state"] not in {"planning", "draft"}:
        task["state"] = "paused"
    task["notice"] = notice
    touch(task)


def rewind(task, step_id, attempt_id):
    step = next((s for s in task["steps"] if s["id"] == step_id), None)
    target = next((a for a in active_attempts(step) if a["id"] == attempt_id), None) if step else None
    if not target:
        raise WorkbenchError("该执行版本已撤销或不存在。")
    for s in task["steps"]:
        touched = False
        for a in s["attempts"]:
            if a["sequence"] >= target["sequence"]:
                a["undone"] = True
                touched = True
        if touched or s["state"] in {"ready", "generating"}:
            s["state"] = "review" if active_attempts(s) else "pending"
            for a in active_attempts(s):
                for capture in a["captures"]:
                    capture["stale"] = True
    task["state"] = "active"
    task["notice"] = "已回退检查点；撤销的执行仅保留审计，不作为当前场景事实。请重新生成或验收。"
    touch(task)


def restore(raw, live=False):
    """Strict bounded schema load. Stored code is audit text, not a pending proposal."""
    if raw is None:
        return None
    try:
        task = {"id": identifier(raw["id"]), "goal": string(raw["goal"], 64000),
                "title": string(raw["title"], 100), "notice": string(raw.get("notice", ""), 16000),
                "state": raw["state"], "revision": raw["revision"], "sequence": raw.get("sequence", 0), "steps": []}
        if task["state"] not in TASK_STATES or type(task["revision"]) is not int or not 1 <= task["revision"] <= 10**9:
            raise ValueError("task state")
        if type(task["sequence"]) is not int or not 0 <= task["sequence"] <= MAX_STEPS * MAX_ATTEMPTS:
            raise ValueError("sequence")
        if not isinstance(raw["steps"], list) or len(raw["steps"]) > MAX_STEPS:
            raise ValueError("steps")
        ids, sequences = set(), set()
        for s in raw["steps"]:
            step = {k: string(s[k], 120 if k == "title" else 4000, False) for k in ("title", "instruction", "acceptance")}
            step.update(id=identifier(s["id"]), state=s["state"], attempts=[])
            if step["id"] in ids or step["state"] not in STEP_STATES:
                raise ValueError("step identity")
            ids.add(step["id"])
            if not isinstance(s["attempts"], list) or len(s["attempts"]) > MAX_ATTEMPTS:
                raise ValueError("attempts")
            for a in s["attempts"]:
                seq = a["sequence"]
                if type(seq) is not int or not 1 <= seq <= task["sequence"] or seq in sequences:
                    raise ValueError("attempt sequence")
                sequences.add(seq)
                attempt = {"id": identifier(a["id"]), "sequence": seq, "undone": bool(a.get("undone")),
                           "code": string(a["code"], 250000), "at": string(a["at"], 100),
                           "before": metadata(a.get("before", [])), "captures": [], "checkpoint": None,
                           "capture_error": string(a.get("capture_error", ""), 4000)}
                cp = a.get("checkpoint")
                if cp is not None:
                    attempt["checkpoint"] = {"id": identifier(cp["id"]), "sha256": identifier(cp["sha256"], 64)}
                receipt = a.get("receipt", {})
                if not isinstance(receipt, dict):
                    raise ValueError("receipt")
                attempt["receipt"] = {k: string(receipt[k], 16000) for k in ("state", "output", "error", "code_hash") if k in receipt}
                if not isinstance(a.get("captures"), list) or len(a["captures"]) > 6:
                    raise ValueError("captures")
                for c in a["captures"]:
                    capture = {"id": identifier(c["id"]), "at": string(c["at"], 100),
                               "images": metadata(c["images"]), "fingerprint": identifier(c["fingerprint"], 64),
                               "stale": bool(c.get("stale")) if live else True, "review": review_result(c["review"]) if c.get("review") else None,
                               "error": string(c.get("error", ""), 4000), "human_accepted": bool(c.get("human_accepted")),
                               "human_override": bool(c.get("human_override"))}
                    attempt["captures"].append(capture)
                step["attempts"].append(attempt)
            if step["state"] in {"generating", "ready", "executing"}:
                step["state"] = "review" if active_attempts(step) else "pending"
            task["steps"].append(step)
        # Loading alone is never permission to resume execution or trust old screenshots.
        if not live and task["state"] not in {"planning", "draft", "complete"}:
            task["state"] = "paused"
            task["notice"] = "项目已重新载入；请恢复任务并重新截图复核，旧提案只作记录。"
        if not live and task["state"] == "planning":
            task["state"] = "draft"
            task["notice"] = "计划请求已中断；可以重新生成计划。"
        return task
    except (TypeError, ValueError, KeyError, WorkbenchError) as exc:
        raise WorkbenchError("建模任务数据格式错误。") from exc


def model_context(task):
    """No undone code/results or external checkpoint paths enter model context."""
    return {"goal": task["goal"], "title": task["title"], "notice": task["notice"],
            "steps": [{"title": s["title"], "instruction": s["instruction"], "acceptance": s["acceptance"], "state": s["state"],
                       "last_execution": ({k: v for k, v in latest(s).items() if k in {"code", "receipt"}} if latest(s) else None),
                       "last_review": ({"result": latest(s)["captures"][-1].get("review"),
                                        "stale": latest(s)["captures"][-1]["stale"],
                                        "note": "历史截图的意见，不保证仍反映当前场景"}
                                       if latest(s) and latest(s)["captures"] else None)}
                      for s in task["steps"]]}

