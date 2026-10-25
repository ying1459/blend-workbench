"""Run the existing integration suites against the exact shared installation in isolated Blender."""
import os
from pathlib import Path
import runpy
import sys
import bpy
import addon_utils

root = Path(__file__).resolve().parents[1]
assert os.environ.get("BLENDER_USER_RESOURCES")
shared = Path(os.environ["BW_SHARED_SCRIPTS"]).resolve()
# Only this addon is imported; no existing shared addon is enabled.
sys.path.insert(0, str(shared / "addons"))
import blend_workbench
assert Path(blend_workbench.__file__).resolve() == shared / "addons" / "blend_workbench" / "__init__.py"
args = sys.argv[sys.argv.index("--") + 1:]
assert len(args) == 1 and args[0] in {"blender_smoke.py", "blender_vision_smoke.py", "blender_modeling_smoke.py", "blender_modeling_gui.py", "blender_viewport_gui.py", "blender_agent_smoke.py", "agent_live_gui.py", "native_chat_gui.py"}
print("SHARED_INSTALL_TEST", bpy.app.version_string, str(blend_workbench.__file__), args[0], flush=True)
runpy.run_path(str(root / "tests" / args[0]), run_name="__main__")
