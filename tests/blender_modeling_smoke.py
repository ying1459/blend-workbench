"""Isolated real Blender scene/checkpoint tests. Model and GPU capture are mocked here; GUI tests cover pixels."""
from pathlib import Path
import copy
import hashlib
import json
import os
import sys
import threading
import time
from unittest.mock import patch
import bpy
import addon_utils

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get("BLENDER_USER_RESOURCES"), "Use an isolated profile"
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
assert addon_utils.enable("blend_workbench", default_set=True, persistent=False)
from blend_workbench import addon as a, workflow as wf, workflow_data as wd, vision, providers, sessions
from test_modeling_tasks import PLAN, REVIEW
from test_vision_stream import png_fixture

checks, requests = [], []
def check(name, value):
    assert value, name + ": " + a.R.status
    checks.append(name)

def blocked(fn):
    try: return fn() == {"CANCELLED"}
    except (RuntimeError, ValueError): return True

def wait_job():
    deadline = time.monotonic() + 12
    while a.R.busy and time.monotonic() < deadline:
        a.tick()
        time.sleep(.01)
    a.tick()
    assert not a.R.busy, a.R.status

code = "bpy.ops.mesh.primitive_cube_add(location=(0,0,2))\nbpy.context.object.name='TaskBlock'"
verdict = "revise"
def generate(config, prompt, cancel=None, images=(), on_event=None):
    assert threading.current_thread() is not threading.main_thread()
    requests.append({"config": copy.deepcopy(config), "prompt": prompt, "images": copy.deepcopy(images)})
    if on_event: on_event({"reply": "测试流式输出", "code_chars": 0, "events": 1, "received": 8})
    schema = config.get("_schema")
    if schema == wd.PLAN_SCHEMA: return copy.deepcopy(PLAN)
    if schema == wd.REVIEW_SCHEMA: return {**REVIEW, "verdict": verdict, "next_changes": "增大主体" if verdict == "revise" else "无"}
    return {"reply": "仅生成代码，待确认", "code": code}

root = ROOT / "test-results" / "modeling-v04-fixtures"
root.mkdir(exist_ok=True)
counter = 0
def capture(context):
    global counter
    counter += 1
    path = root / f"capture-{counter}.png"
    path.write_bytes(png_fixture(32 + counter, 32))
    im = vision.add_file(path)
    im["kind"] = "viewport"
    return im

a.tick()
a.prefs().backup = False  # Workflow checkpoints remain mandatory.
state = bpy.context.window_manager.bw_state
state.selected_skill = "NONE"
state.stream_output = True
scene_id = a.scene_uid(bpy.context.scene)
original = root / "original.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(original), check_existing=False)
original_hash = hashlib.sha256(original.read_bytes()).hexdigest()

with patch.object(providers, "generate", side_effect=generate), patch.object(vision, "capture", side_effect=capture):
    check("task creation starts async planning", bpy.ops.bw.task(action="NEW", goal="建立主体并添加材质") == {"FINISHED"})
    wait_job()
    rec, task = wf.require(bpy.context)
    sid, taskid = rec["id"], task["id"]
    check("plan has two reviewable steps", task["state"] == "draft" and len(task["steps"]) == 2)
    check("plan never executes geometry", "TaskBlock" not in bpy.data.objects)
    check("plan transport uses dedicated schema", requests[-1]["config"]["_schema"] == wd.PLAN_SCHEMA)
    check("step generation blocked before plan confirmation", blocked(lambda: bpy.ops.bw.task(action="GENERATE")))
    check("plan approval needs checkbox", blocked(lambda: bpy.ops.bw.task(action="APPROVE")))
    first, second = task["steps"]
    check("step instructions editable before execution", bpy.ops.bw.task(action="EDIT", step_id=first["id"], title="主体", instruction="创建一个主体方块", acceptance="主体完整且位于地面以上") == {"FINISHED"})
    bpy.ops.bw.task(action="APPROVE", confirmed=True)
    check("approved task active", task["state"] == "active")
    check("later step generation blocked", blocked(lambda: bpy.ops.bw.task(action="GENERATE", step_id=second["id"])))
    bpy.ops.bw.task(action="GENERATE")
    wait_job()
    check("generated script awaiting confirmation", first["state"] == "ready" and "TaskBlock" not in bpy.data.objects)
    check("unconfirmed script stays unexecuted", bpy.ops.bw.apply(confirmed=False) == {"CANCELLED"})
    bpy.ops.bw.apply(confirmed=True)
    check("apply performs real scene edit", "TaskBlock" in bpy.data.objects)
    check("postexecution capture queued not worker bpy", a.R.busy and a.R.task["kind"] == "执行后截图")
    first_attempt = wd.latest(first)
    check("checkpoint required even when legacy backup off", bool(first_attempt["checkpoint"]))
    cp_path = wf.cache().resolve(first_attempt["checkpoint"], wf.owner(rec, task, first, first_attempt))
    check("actual full project checkpoint exists", cp_path.stat().st_size > 1000)
    check("checkpoint copies do not redirect original", Path(bpy.data.filepath) == original)
    wait_job()
    cap = first_attempt["captures"][-1]
    check("postexecution capture persisted", len(cap["images"]) == 1)
    check("actual before and after image bytes sent", len(requests[-1]["images"]) == 2 and all(im["data"] for im in requests[-1]["images"]))
    check("review received real receipt", '"state": "applied"' in requests[-1]["prompt"])
    check("review cannot install script proposal", not a.R.proposals)
    check("AI revise does not approve", first["state"] == "review" and task["state"] == "active")
    check("nonpass acceptance requires explicit override", blocked(lambda: bpy.ops.bw.task(action="ACCEPT", confirmed=True)))
    code = "bpy.data.objects['TaskBlock'].scale=(1.25,1.25,1.25)\nprint('repair complete')"
    bpy.ops.bw.task(action="GENERATE")
    wait_job()
    check("repair receives observed feedback and last code", "增大主体" in requests[-1]["prompt"] and "primitive_cube_add" in requests[-1]["prompt"])
    check("repair is not automatic execution", bpy.data.objects["TaskBlock"].scale.x == 1)
    bpy.ops.bw.apply(confirmed=True, auto_review=False)
    wait_job()
    latest = wd.latest(first)
    check("unchecked auto review only captures locally", latest["captures"][-1]["review"] is None and not a.R.busy)
    check("audit screenshot opens through image operator", bpy.ops.bw.image(ident=latest["captures"][-1]["images"][0]["id"], action="VIEW") == {"FINISHED"})
    verdict = "pass"
    bpy.ops.bw.task(action="REVIEW")
    wait_job()
    check("AI pass still requires human approval", first["state"] == "review" and second["state"] == "pending")
    saved_x = bpy.data.objects["TaskBlock"].location.x
    bpy.data.objects["TaskBlock"].location.x += 1
    check("changed scene blocks acceptance", blocked(lambda: bpy.ops.bw.task(action="ACCEPT", confirmed=True)))
    bpy.data.objects["TaskBlock"].location.x = saved_x
    bpy.ops.bw.task(action="ACCEPT", confirmed=True)
    check("human approval unlocks next step", first["state"] == "accepted" and wd.current(task) is second)
    code = "bpy.data.objects['TaskBlock'].modifiers.new('TaskBevel','BEVEL').width=.1"
    bpy.ops.bw.task(action="GENERATE")
    wait_job()
    bpy.ops.bw.apply(confirmed=True)
    wait_job()
    bpy.ops.bw.task(action="ACCEPT", confirmed=True)
    check("task completes only after all steps accepted", task["state"] == "complete")
    check("step two actual geometry modifier", "TaskBevel" in bpy.data.objects["TaskBlock"].modifiers)
    img_ids = [im["id"] for s in task["steps"] for at in s["attempts"] for c in at["captures"] for im in c["images"]]
    extra = bpy.data.objects.new("ManualLaterChange", None)
    bpy.context.scene.collection.objects.link(extra)
    check("rollback requires explicit whole project confirmation", blocked(lambda: bpy.ops.bw.task(action="ROLLBACK", step_id=first["id"], attempt_id=first_attempt["id"])))
    bpy.ops.bw.task(action="ROLLBACK", confirmed=True, step_id=first["id"], attempt_id=first_attempt["id"])
    rec, task = wf.require(bpy.context)
    first, second = task["steps"]
    check("rollback retains same task and session identity", rec["id"] == sid and task["id"] == taskid)
    check("checkpoint restored actual geometry", "TaskBlock" not in bpy.data.objects and "ManualLaterChange" not in bpy.data.objects)
    check("rollback opens a new recovery file", Path(bpy.data.filepath) != original and Path(bpy.data.filepath) != cp_path)
    check("original on disk never overwritten by workflow", hashlib.sha256(original.read_bytes()).hexdigest() == original_hash)
    check("safety copy available before rollback", Path(a.R.last_backup).is_file())
    check("rollback marks all affected versions undone", all(at["undone"] for s in task["steps"] for at in s["attempts"]))
    check("later steps reset after rollback", [s["state"] for s in task["steps"]] == ["pending", "pending"])
    check("rollback preserves packed audit screenshots", all(vision.find_image(i) for i in img_ids))
    check("rollback does not restore executable proposals", not a.R.proposals)
    code = "bpy.ops.mesh.primitive_cube_add()\nbpy.context.object.name='TaskBlock'\nraise RuntimeError('partial fixture')"
    bpy.ops.bw.task(action="GENERATE")
    wait_job()
    check("new request excludes all undone execution results", "TaskBevel" not in requests[-1]["prompt"] and "repair complete" not in requests[-1]["prompt"])
    bpy.ops.bw.apply(confirmed=True)
    wait_job()
    check("partial failure has checkpoint and actual error", wd.latest(first)["receipt"]["state"] == "failed" and "partial fixture" in wd.latest(first)["receipt"]["error"])
    check("AI pass cannot approve failed execution", blocked(lambda: bpy.ops.bw.task(action="ACCEPT", confirmed=True, override=True)))
    code = "bpy.data.objects['TaskBlock'].scale=(2,2,2)"
    bpy.ops.bw.task(action="GENERATE")
    wait_job()
    with patch.object(wf, "save_copy", side_effect=RuntimeError("checkpoint disk fixture")):
        bpy.ops.bw.apply(confirmed=True)
    wait_job()
    check("checkpoint failure prevents model code execution", bpy.data.objects["TaskBlock"].scale.x == 1)
    check("checkpoint error receipt has no scene effects", wd.latest(first)["receipt"]["state"] == "failed_no_effect")
    bpy.ops.bw.task(action="GENERATE")
    wait_job()
    # Move an interior vertex while bounding box remains unchanged: full geometry guard.
    obj = bpy.data.objects["TaskBlock"]
    fp = wf.fingerprint(bpy.context)
    obj.data.vertices[0].co.x += .1
    check("geometry checksum detects same-bounds edits", wf.fingerprint(bpy.context) != fp)
    check("changed geometry blocks queued proposal", bpy.ops.bw.apply(confirmed=True) == {"CANCELLED"})
    with patch.object(vision, "capture", side_effect=RuntimeError("GPU fixture unavailable")):
        bpy.ops.bw.apply(confirmed=True, accept_changed=True)
        wait_job()
    check("capture failure is visible and never advances", first["state"] == "review" and "GPU fixture" in wd.latest(first)["capture_error"])
    bpy.ops.bw.task(action="CAPTURE")
    wait_job()
    check("manual capture retry works", bool(wd.latest(first)["captures"][-1]["review"]))
    # Cancel while mock provider is still blocked; ensure late replies cannot revive anything.
    release = threading.Event()
    def stalled(*args, **kwargs):
        release.wait(2)
        return {"reply": "late", "code": "raise AssertionError('late must not run')"}
    with patch.object(providers, "generate", side_effect=stalled):
        bpy.ops.bw.task(action="GENERATE")
        bpy.ops.bw.cancel()
        release.set()
        time.sleep(.05)
        a.tick()
    check("cancel restores nonexecutable task state", first["state"] == "review" and not a.R.proposals)
    # Invalid structured results are not silently treated as accepted plans.
    with patch.object(providers, "generate", return_value={"reply": "bad", "verdict": "unrecognized"}):
        bpy.ops.bw.task(action="REVIEW")
        wait_job()
    check("invalid review response preserves review gate", first["state"] == "review" and "验收格式" in task["notice"])
    check("failed rereview cannot reuse previous pass verdict", wd.latest(first)["captures"][-1]["review"] is None)
    # Unknown / text-only model selection must fail before advancing the task state.
    refs = []
    for index in range(2):
        path = root / f"reference-{index}.png"
        path.write_bytes(png_fixture(90 + index, 40))
        refs.append(vision.add_file(path))
    rec["images"] = refs
    a.R.models = [{"id": a.config_snapshot(bpy.context)["model"], "input_modalities": ["text"]}]
    check("nonvisual model rejected before task enters generating", blocked(lambda: bpy.ops.bw.task(action="GENERATE")) and first["state"] == "review")
    a.R.models = []
    bpy.ops.bw.task(action="REVIEW")
    wait_job()
    check("review includes two references and available after-image", len(requests[-1]["images"]) == 3)
    code = "bpy.data.objects['TaskBlock'].location.z=3"
    bpy.ops.bw.task(action="GENERATE")
    origin = bpy.context.scene
    foreign = bpy.data.scenes.new("Other task scene")
    bpy.context.window.scene = foreign
    wait_job()
    check("late task proposal isolated from visible foreign scene", a.current_proposal(bpy.context) is None and sid in a.R.proposals)
    bpy.context.window.scene = origin
    a.tick()
    bpy.ops.bw.apply(confirmed=True)
    bpy.context.window.scene = foreign
    wait_job()
    check("postexecution screenshot refuses changed scene", not wd.latest(first)["captures"] and bool(wd.latest(first)["capture_error"]))
    bpy.context.window.scene = origin
    a.tick()
    bpy.ops.bw.task(action="CAPTURE")
    wait_job()
    check("return to task scene allows capture retry", bool(wd.latest(first)["captures"]))
    check("review includes four images when before-image available", len(requests[-1]["images"]) == 4)
    bpy.data.scenes.remove(foreign)
    # Load from disk normalizes metadata, never recreates a proposal or runs an AI job.
    a.on_undo(None)
    check("native undo invalidates task and screenshots", task["state"] == "paused" and all(c["stale"] for at in wd.active_attempts(first) for c in at["captures"]))
    bpy.ops.bw.task(action="RESUME")
    check("resume requires renewed visual review", first["state"] == "review" and task["state"] == "active")
    save = root / "task-roundtrip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(save), check_existing=False)
    bpy.ops.wm.open_mainfile(filepath=str(save), load_ui=False, use_scripts=False)
    rec, task = wf.require(bpy.context)
    check("normal reload pauses in-flight task", task["state"] == "paused")
    check("normal reload never recreates authorization", not a.R.proposals and not a.R.busy)
    check("task audit survives reload", bool(task["steps"][0]["attempts"]))
    check("task screenshot still available after reload", all(vision.find_image(i) for i in img_ids))

report = {"version": "0.4.0", "blender": bpy.app.version_string, "passed": len(checks), "checks": checks,
          "providers": "deterministic mocks", "viewport": "synthetic PNGs; separate GUI test uses GPU capture"}
(ROOT / "test-results" / "modeling-v0.4.0.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("MODELING_TASKS", json.dumps(report, ensure_ascii=False))
