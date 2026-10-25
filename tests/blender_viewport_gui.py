"""Real OpenGL capture in a disposable GUI process. No network / no user file writes."""
from pathlib import Path
import json
import os
import sys
import traceback
from unittest.mock import patch
import bpy
import addon_utils
from mathutils import Euler

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get("BLENDER_USER_RESOURCES")
# Keep Blender's own quit.blend / recovery files inside this test workspace.
recovery_dir = ROOT / "test-results" / "gui-recovery"
recovery_dir.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory = str(recovery_dir)
sys.path.insert(0, str(ROOT))
addon_utils.enable("blend_workbench", default_set=True, persistent=False)
from blend_workbench import addon, vision, vision_ui
bpy.context.preferences.view.show_splash = False
checks = []
def check(name, condition):
    assert condition, name
    checks.append(name)

def run():
    try:
        addon.tick()
        scene = bpy.context.scene
        scene.name = "Viewport Vision QA"
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        bpy.ops.mesh.primitive_monkey_add(location=(-1.3, 0, 1))
        monkey = bpy.context.object
        monkey.name = "Reference form"
        monkey.color = (.12, .55, .9, 1)
        modifier = monkey.modifiers.new("Subdivision", "SUBSURF")
        modifier.levels = 1
        bpy.ops.object.shade_smooth()
        bpy.ops.mesh.primitive_uv_sphere_add(location=(1.4, 0, .9), scale=(.8, .8, .8))
        bpy.context.object.name = "Shape study"
        bpy.context.object.color = (.95, .25, .08, 1)
        bpy.ops.object.shade_smooth()
        bpy.ops.mesh.primitive_plane_add(size=200)
        bpy.context.object.color = (.15, .17, .21, 1)
        for area in bpy.context.window.screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.show_region_ui = True
                space.region_3d.view_rotation = Euler((1.15, 0, -.35)).to_quaternion()
                space.region_3d.view_distance = 8
                space.region_3d.view_location = (0, 0, 1)
                space.shading.color_type = "OBJECT"
                space.shading.light = "STUDIO"
                space.overlay.show_overlays = False
                for region in area.regions:
                    if region.type == "UI" and hasattr(region, "active_panel_category"):
                        try:
                            region.active_panel_category = "AI 工作台"
                        except AttributeError:
                            pass
        state = bpy.context.window_manager.bw_state
        state.prompt = "对比参考图与当前视口，先分析比例再给出建模建议"
        state.show_history = False
        addon.current_session(bpy.context, create=True)
        bpy.app.timers.register(capture_test, first_interval=2)
    except Exception:
        fail()
    return None

def capture_test():
    try:
        render = bpy.context.scene.render
        render.resolution_percentage = 47
        render.filepath = "//keep-me"
        render.resolution_x, render.resolution_y = 777, 333
        # Exercise Blender 5 image/video output restoration, the subtle Mixar edge case.
        if hasattr(render.image_settings, "media_type"):
            render.image_settings.media_type = "VIDEO"
            render.image_settings.file_format = "FFMPEG"
        saved = (render.filepath, render.resolution_x, render.resolution_y, render.resolution_percentage,
                 render.use_file_extension, render.image_settings.file_format, render.image_settings.color_mode,
                 render.image_settings.color_depth, getattr(render.image_settings, "media_type", None))
        item = vision.capture(bpy.context)
        actual = (render.filepath, render.resolution_x, render.resolution_y, render.resolution_percentage,
                  render.use_file_extension, render.image_settings.file_format, render.image_settings.color_mode,
                  render.image_settings.color_depth, getattr(render.image_settings, "media_type", None))
        check("successful viewport capture restores all render settings", actual == saved)
        data = vision.wire_images([item])[0]["data"]
        output = ROOT / "test-results" / "viewport-capture-v0.4.0.png"
        output.write_bytes(data)
        check("real GPU screenshot has useful resolution", item["width"] >= 500 and item["height"] >= 300)
        im = vision.find_image(item["id"])
        values = list(im.pixels[::max(4, int(len(im.pixels)/400))])
        check("GPU screenshot is not a blank image", max(values) - min(values) > .15)
        vision_ui.attach(bpy.context, item)
        with patch("blend_workbench.vision._render_viewport", side_effect=RuntimeError("fixture capture failure")):
            try:
                vision.capture(bpy.context)
                raise AssertionError("expected capture failure")
            except RuntimeError as exc:
                assert "fixture capture failure" in str(exc)
        actual = (render.filepath, render.resolution_x, render.resolution_y, render.resolution_percentage,
                  render.use_file_extension, render.image_settings.file_format, render.image_settings.color_mode,
                  render.image_settings.color_depth, getattr(render.image_settings, "media_type", None))
        check("capture failure restores all render settings", actual == saved)
        addon.R.status = "0.4.0 · 真实视口截图测试完成 · 尚未发送到模型"
        # Coordinates were observed in this isolated 1400x1000 framebuffer.
        # Blender-internal synthetic events never click the user's desktop.
        window = bpy.context.window
        window.event_simulate(type="MOUSEMOVE", value="NOTHING", x=1133, y=605)
        window.event_simulate(type="LEFTMOUSE", value="PRESS", x=1133, y=605)
        window.event_simulate(type="LEFTMOUSE", value="RELEASE", x=1133, y=605)
        bpy.app.timers.register(finish, first_interval=2)
    except Exception:
        fail()
    return None

def finish():
    try:
        categories = [r.active_panel_category for a in bpy.context.window.screen.areas if a.type == "VIEW_3D"
                      for r in a.regions if r.type == "UI"]
        check("native workbench category visible", "AI 工作台" in categories)
        # Blender's own window framebuffer, not the user's desktop.
        result = bpy.ops.screen.screenshot(filepath=str(ROOT / "test-results" / "workbench-v0.4.0.png"))
        check("Blender framebuffer screenshot saved", result == {"FINISHED"})
        report = {"version": "0.4.0", "blender": bpy.app.version_string, "passed": len(checks), "checks": checks}
        (ROOT / "test-results" / "viewport-v0.4.0.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        old_error = ROOT / "test-results" / "viewport-v0.4.0-error.txt"
        if old_error.is_file():
            old_error.unlink()
        print("VIEWPORT_GUI", json.dumps(report), flush=True)
    except Exception:
        fail()
        return None
    bpy.ops.wm.quit_blender()
    return None

def fail():
    error = traceback.format_exc()
    (ROOT / "test-results" / "viewport-v0.4.0-error.txt").write_text(error, encoding="utf-8")
    print(error, flush=True)
    bpy.ops.wm.quit_blender()

bpy.app.timers.register(run, first_interval=2)

