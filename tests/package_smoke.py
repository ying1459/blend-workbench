from pathlib import Path
import json
import os
import bpy
import addon_utils

root=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_SCRIPTS'), 'Set an isolated BLENDER_USER_SCRIPTS before running this install test.'
archive=root/'release'/'blend_workbench-0.6.0.zip'
result=bpy.ops.preferences.addon_install(filepath=str(archive),overwrite=False)
assert result=={'FINISHED'},result
assert addon_utils.enable('blend_workbench',default_set=True)
import blend_workbench
assert blend_workbench.bl_info['version']==(0,6,0)
assert hasattr(bpy.types.WindowManager,'bw_state')
from blend_workbench import skills, addon
addon.tick()
assert addon.R.initialized
assert len(skills.scan_skills())==5
assert 'WORKFLOW' in {x.identifier for x in addon.BWState.bl_rna.properties['tab'].enum_items}
assert hasattr(bpy.ops.bw, 'task')
assert addon.prefs().checkpoint_budget_mb == 2048
package=Path(blend_workbench.__file__).parent
assert package.resolve()==(Path(os.environ['BLENDER_USER_SCRIPTS'])/'addons'/'blend_workbench').resolve(), package
assert (package/'LICENSE').is_file()
assert (package/'THIRD_PARTY_NOTICES.md').is_file()
assert (package/'references'/'mixar-scene-graph.md').is_file()
assert bpy.context.window_manager.bw_state.execution_mode == 'AGENT'
assert addon.prefs().agent_actions == 6
assert addon.prefs().codex_effort == 'medium'
for name in ('workflow.py','workflow_data.py','workflow_ui.py','checkpoints.py',
             'agent.py','agent_data.py','agent_exec.py','chat_ui.py','chat_host.py','chat.html','floating.py','native_chat.py'):
    assert (package/name).is_file()
report={'version':'0.6.0','zip_install':True,'enable':True,'initialize':True,'skills':5,'license_and_attribution':True,'blender':bpy.app.version_string}
(root/'test-results'/('package-v0.6.0-'+'.'.join(map(str,bpy.app.version[:2]))+'.json')).write_text(json.dumps(report,indent=2),encoding='utf-8')
addon_utils.disable('blend_workbench',default_set=True)
print('PACKAGE_SMOKE',json.dumps(report))
