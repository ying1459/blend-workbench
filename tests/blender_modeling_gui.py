"""Disposable native GUI: real pre/post GPU capture, human gates and task panel. No remote calls."""
from pathlib import Path
import json
import os
import sys
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
import bpy
import addon_utils
from mathutils import Euler

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get("BLENDER_USER_RESOURCES")
sys.path.insert(0, str(ROOT))
recovery = ROOT / "test-results" / "gui-recovery-v04"
recovery.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory = str(recovery)
bpy.context.preferences.view.show_splash = False
addon_utils.enable("blend_workbench", default_set=True, persistent=False)
from blend_workbench import addon as a, workflow as wf, workflow_data as wd, vision, providers
checks = []
patcher = None
deadline = time.monotonic() + 60
stage = 0

def check(name, condition):
    assert condition, name + " :: " + a.R.status
    checks.append(name)

def generate(config, prompt, cancel=None, images=(), on_event=None):
    if on_event:
        on_event({"reply": "正在生成任务测试回复…", "received": 20, "events": 1})
    if config.get("_schema") == wd.REVIEW_SCHEMA:
        check("visual review receives real before after pixels", len(images) == 2 and images[0]["data"] != images[1]["data"])
        return {"reply": "GUI 测试回包：主体已变为橙色，比例更高；请核对实际前后图。", "verdict": "pass",
                "observations": ["此意见来自模拟模型，截图来自真实视口。"], "next_changes": "人工通过后再进入底座步骤。"}
    return {"reply": "仅修改主体比例和颜色。", "code": "obj=bpy.data.objects['StudyForm']\nobj.scale=(.8,.8,1.5)\nobj.color=(.95,.25,.07,1)"}

def start():
    global patcher
    try:
        a.tick()
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        bpy.ops.mesh.primitive_monkey_add(location=(0, 0, 1.5))
        obj = bpy.context.object
        obj.name = "StudyForm"
        obj.color = (.1,.5,.9,1)
        obj.modifiers.new("Subdivision", "SUBSURF").levels = 1
        bpy.ops.object.shade_smooth()
        bpy.ops.mesh.primitive_plane_add(size=200)
        bpy.context.object.color=(.12,.15,.19,1)
        for area in bpy.context.window.screen.areas:
            if area.type == "VIEW_3D":
                sp = area.spaces.active
                sp.show_region_ui = True
                sp.region_3d.view_rotation = Euler((1.2,0,-.25)).to_quaternion()
                sp.region_3d.view_distance = 7
                sp.region_3d.view_location = (0,0,1.5)
                sp.shading.color_type = "OBJECT"
                sp.overlay.show_overlays = False
        rec = a.current_session(bpy.context, create=True)
        rec["workflow"] = task = wd.new("把主体改为更高的橙色造型，检查后再制作底座。")
        wd.set_plan(task, {"reply": "先完成主体并验收，再继续底座。", "title": "主体与底座 · GUI 测试",
                          "steps": [{"title": "调整主体", "instruction": "主体变高并改为橙色", "acceptance": "主体完整、比例较高且为橙色"},
                                    {"title": "添加底座", "instruction": "添加圆形底座", "acceptance": "底座承托主体"}]})
        wd.approve(task)
        state = bpy.context.window_manager.bw_state
        state.tab, state.task_step, state.selected_skill = "WORKFLOW", 0, "NONE"
        a.prefs().codex_model = "GUI deterministic fixture"
        a.persist_store()
        patcher = patch.object(providers, "generate", side_effect=generate)
        patcher.start()
        window = bpy.context.window
        for typ, value in (("MOUSEMOVE","NOTHING"), ("LEFTMOUSE","PRESS"), ("LEFTMOUSE","RELEASE")):
            window.event_simulate(type=typ, value=value, x=1133, y=605)
        bpy.app.timers.register(advance, first_interval=2)
    except Exception:
        fail()
    return None

def advance():
    global stage
    try:
        assert time.monotonic() < deadline, "GUI workflow timed out"
        a.tick()
        if a.R.busy:
            return .2
        rec, task = wf.require(bpy.context)
        if stage == 0:
            check("task tab active", bpy.context.window_manager.bw_state.tab == "WORKFLOW")
            bpy.ops.bw.task(action="GENERATE")
        elif stage == 1:
            check("code awaiting confirmation has not changed scale", bpy.data.objects["StudyForm"].scale.z == 1)
            bpy.ops.bw.apply(confirmed=True)
        elif stage == 2:
            step = task["steps"][0]
            at = wd.latest(step)
            check("actual scene changed after explicit execution", bpy.data.objects["StudyForm"].scale.z == 1.5)
            check("automatic postexecution GPU capture completed", len(at["before"]) == 1 and len(at["captures"]) == 1)
            before, after = at["before"][0], at["captures"][0]["images"][0]
            check("before and after screenshots differ", before["id"] != after["id"])
            check("after screenshot useful native resolution", after["width"] > 500 and after["height"] > 300)
            for name, im in (("before", before), ("after", after)):
                (ROOT / "test-results" / f"modeling-{name}-v0.4.0.png").write_bytes(vision.wire_images([im])[0]["data"])
            check("AI pass not auto applied to acceptance", step["state"] == "review" and task["steps"][1]["state"] == "pending")
            # Validate every workflow UI branch against native RNA/icons, including historical versions.
            icons = {i.identifier for i in bpy.types.UILayout.bl_rna.functions['label'].parameters['icon'].enum_items}
            class Layout:
                def label(self, **kw):
                    if "icon" in kw: assert kw["icon"] in icons, kw
                def prop(self, obj, name, **kw): getattr(obj, name)
                def row(self, **kw): return Layout()
                def box(self): return Layout()
                def separator(self): pass
                def template_icon(self, **kw): pass
                def operator(self, name, **kw):
                    if "icon" in kw: assert kw["icon"] in icons, kw
                    assert hasattr(getattr(bpy.ops, name.split(".")[0]), name.split(".")[1])
                    return SimpleNamespace()
            original = task["state"]
            bpy.context.window_manager.bw_state.task_history = True
            for status in ("draft", "active", "paused", "complete"):
                task["state"] = status
                a.BW_PT_panel.draw(SimpleNamespace(layout=Layout()), bpy.context)
            task["state"] = original
            bpy.context.window_manager.bw_state.task_history = False
            check("task UI controls RNA and icons valid", True)
            bpy.app.timers.register(finish, first_interval=2)
            return None
        stage += 1
        return .2
    except Exception:
        fail()
        return None

def finish():
    try:
        check("native task category visible", any(r.active_panel_category == "AI 工作台" for area in bpy.context.window.screen.areas
              if area.type == "VIEW_3D" for r in area.regions if r.type == "UI"))
        bpy.ops.screen.screenshot(filepath=str(ROOT / "test-results" / "modeling-panel-v0.4.0.png"))
        report = {"version": "0.4.0", "blender": bpy.app.version_string, "passed": len(checks), "checks": checks,
                  "model": "mock replies; screenshots and scene edits are real"}
        (ROOT / "test-results" / "modeling-gui-v0.4.0.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("MODELING_GUI", json.dumps(report), flush=True)
        # Scroll only the disposable Blender sidebar to photograph the screenshot/review controls.
        window = bpy.context.window
        window.event_simulate(type="MOUSEMOVE", value="NOTHING", x=1030, y=500)
        for _ in range(18): window.event_simulate(type="WHEELDOWNMOUSE", value="PRESS", x=1030, y=500)
        bpy.app.timers.register(finish_bottom, first_interval=2)
    except Exception:
        fail()
    return None

def finish_bottom():
    bpy.ops.screen.screenshot(filepath=str(ROOT / "test-results" / "modeling-review-panel-v0.4.0.png"))
    if patcher: patcher.stop()
    bpy.ops.wm.quit_blender()
    return None

def fail():
    error = traceback.format_exc()
    (ROOT / "test-results" / "modeling-gui-v0.4.0-error.txt").write_text(error, encoding="utf-8")
    print(error, flush=True)
    if patcher: patcher.stop()
    bpy.ops.wm.quit_blender()

bpy.app.timers.register(start, first_interval=2)
