"""Read copied preferences and test only the shared addon, without rewriting originals."""
from pathlib import Path
import os,sys,json
import bpy,addon_utils
root=Path(__file__).resolve().parents[1]
config=Path(os.environ['BLENDER_USER_CONFIG']).resolve()
assert config.is_relative_to((root/'test-results').resolve()) and (config/'userpref.blend').is_file()
shared=Path(os.environ['BW_SHARED_SCRIPTS']).resolve()
sys.path.insert(0,str(shared/'addons'))
original=addon_utils.enable
def only_workbench(name,*args,**kwargs):
    if name=='blend_workbench':return original(name,*args,**kwargs)
    return None
addon_utils.enable=only_workbench
try:
    bpy.ops.wm.read_userpref()
    assert 'blend_workbench' in bpy.context.preferences.addons
    assert any(Path(bpy.path.abspath(p.directory)).resolve()==shared for p in bpy.context.preferences.filepaths.script_directories if p.directory)
    module=original('blend_workbench',default_set=True,persistent=False)
    assert module.bl_info['version']==(0,6,0)
    assert Path(module.__file__).resolve()==shared/'addons'/'blend_workbench'/'__init__.py'
    from blend_workbench import addon as a,core
    a.tick();p=a.prefs()
    resolved=core.executable('codex',bpy.path.abspath(p.codex_path) if p.codex_path else '')
    report={'blender':bpy.app.version_string,'enabled_saved':True,'shared_path_saved':True,
            'module':module.__file__,'provider':p.provider,'model':p.codex_model,
            'codex_executable_exists':Path(resolved).is_file(),'codex_effort':p.codex_effort,
            'preferences_not_written':True,'native_operator':hasattr(bpy.ops.bw,'native_chat')}
    (config.parent/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('SHARED_PREFS_READONLY',json.dumps(report,ensure_ascii=False))
finally:addon_utils.enable=original
