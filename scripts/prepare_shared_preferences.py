"""Prepare a copied Blender preference file, without starting the user's other add-ons.

Run only with --factory-startup and an isolated BLENDER_USER_CONFIG. The caller
backs up and checks the original before applying this prepared preference file.
"""
import json
import os
from pathlib import Path
import bpy
import addon_utils

config = Path(os.environ["BLENDER_USER_CONFIG"]).resolve()
workspace = Path(__file__).resolve().parents[1]
assert config.is_relative_to(workspace / "test-results"), "This helper only edits the copied QA preferences"
assert Path(bpy.utils.user_resource("CONFIG")).resolve() == config
assert (config / "userpref.blend").is_file()
shared = Path(os.environ["BW_SHARED_SCRIPTS"]).resolve()
expected = shared / "addons" / "blend_workbench" / "__init__.py"
assert expected.is_file()

original_enable = addon_utils.enable
skipped = []
def only_workbench(module_name, *args, **kwargs):
    if module_name == "blend_workbench":
        return original_enable(module_name, *args, **kwargs)
    skipped.append(module_name)
    return None

addon_utils.enable = only_workbench
try:
    assert bpy.ops.wm.read_userpref() == {"FINISHED"}
    assert Path(bpy.utils.user_resource("CONFIG")).resolve() == config
    before = set(bpy.context.preferences.addons.keys())
    if os.environ.get("BW_EXPECT_ALREADY_ENABLED") == "1":
        assert "blend_workbench" in before, "Installed preferences did not persist the enabled add-on"
    paths = bpy.context.preferences.filepaths.script_directories
    existing_paths = [(p.name, p.directory) for p in paths]
    if not any(Path(bpy.path.abspath(p.directory)).resolve() == shared for p in paths if p.directory):
        item = paths.new()
        item.name, item.directory = "Plugin", str(shared)
    bpy.utils.refresh_script_paths()
    addon_utils.modules_refresh()
    module = original_enable("blend_workbench", default_set=True, persistent=True)
    assert module is not None
    assert Path(module.__file__).resolve() == expected
    assert module.bl_info["version"] == (0, 6, 0)
    from blend_workbench import addon
    addon.tick()
    assert addon.R.initialized
    assert hasattr(bpy.types.WindowManager, "bw_state")
    assert "WORKFLOW" in {e.identifier for e in addon.BWState.bl_rna.properties["tab"].enum_items}
    after = set(bpy.context.preferences.addons.keys())
    assert before <= after and after - before <= {"blend_workbench"}, "Unrelated addon preference changed"
    assert all(pair in [(p.name, p.directory) for p in paths] for pair in existing_paths)
    assert bpy.ops.wm.save_userpref() == {"FINISHED"}
    report = {"blender": bpy.app.version_string, "module": str(expected), "version": list(module.bl_info["version"]),
              "enabled": True, "initialized": addon.R.initialized, "task_panel": True,
              "shared_script_path": str(shared), "existing_shared_path": bool(existing_paths),
              "existing_enabled_addons_preserved": len(before), "other_addons_started": False,
              "prepared_preferences": str(config / "userpref.blend")}
    report_path = config.parent / "prepared-preferences.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SHARED_PREFERENCES", json.dumps(report, ensure_ascii=False))
finally:
    addon_utils.enable = original_enable
