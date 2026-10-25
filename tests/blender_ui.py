"""Disposable GUI instance for visual QA; never saves user preferences."""
from pathlib import Path
import sys
import bpy
import addon_utils
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon
bpy.context.preferences.view.show_splash=False
for area in bpy.context.screen.areas:
    if area.type=='VIEW_3D':
        area.spaces.active.show_region_ui=True
        area.spaces.active.region_3d.view_distance=9
state=bpy.context.window_manager.bw_state
state.prompt='检查选中模型的拓扑，给出非破坏式优化建议'
bpy.context.scene.name='Blend Workbench UI QA'
addon.R.status='界面验收实例 · 未发起模型生成'
bpy.ops.wm.save_as_mainfile(filepath=str(ROOT/'test-results'/'ui-qa.blend'))
