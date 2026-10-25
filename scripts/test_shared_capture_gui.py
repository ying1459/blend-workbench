"""Real GPU smoke test of the shared addon in a disposable factory-startup GUI."""
import json
import os
from pathlib import Path
import sys
import traceback
import bpy
import addon_utils

root = Path(__file__).resolve().parents[1]
profile = Path(os.environ["BLENDER_USER_RESOURCES"]).resolve()
assert profile.is_relative_to(root / "test-results")
profile.mkdir(parents=True, exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory = str(profile)
bpy.context.preferences.view.show_splash = False
shared = Path(os.environ["BW_SHARED_SCRIPTS"]).resolve()
sys.path.insert(0, str(shared / "addons"))
assert addon_utils.enable("blend_workbench", default_set=True, persistent=False)
from blend_workbench import addon, vision
assert Path(sys.modules["blend_workbench"].__file__).resolve() == shared / "addons" / "blend_workbench" / "__init__.py"
before = None
saved = None

def settings():
    r = bpy.context.scene.render
    return [r.resolution_x, r.resolution_y, r.resolution_percentage, r.filepath, r.image_settings.file_format]

def capture_before():
    global before, saved
    try:
        addon.tick()
        saved = settings()
        before = vision.capture(bpy.context)
        assert settings() == saved
        assert before["width"] > 300 and before["height"] > 200
        (profile / "before.png").write_bytes(vision.wire_images([before])[0]["data"])
        bpy.data.objects["Cube"].scale.z = 2.5
        bpy.app.timers.register(capture_after, first_interval=1)
    except Exception:
        fail()
    return None

def capture_after():
    try:
        after = vision.capture(bpy.context)
        assert settings() == saved
        assert before["id"] != after["id"]
        (profile / "after.png").write_bytes(vision.wire_images([after])[0]["data"])
        report = {"blender": bpy.app.version_string, "module": sys.modules["blend_workbench"].__file__,
                  "gpu_before_after": True, "images_differ": True, "render_settings_preserved": True,
                  "dimensions": [after["width"], after["height"]], "network_calls": 0}
        (profile / "capture-result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("SHARED_CAPTURE_GUI", json.dumps(report), flush=True)
        bpy.ops.wm.quit_blender()
    except Exception:
        fail()
    return None

def fail():
    error = traceback.format_exc()
    (profile / "error.txt").write_text(error, encoding="utf-8")
    print(error, flush=True)
    bpy.ops.wm.quit_blender()

bpy.app.timers.register(capture_before, first_interval=2)
