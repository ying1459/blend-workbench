"""Open the already-generated acceptance model in the installed native Agent UI.

No model request, no geometry edits. Only an isolated QA profile and its screenshot.
"""
from pathlib import Path
import os,sys,json,traceback
import bpy,addon_utils
ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path.insert(0,str(Path(os.environ['BW_SHARED_SCRIPTS'])/'addons'))
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a,native_chat as nc
out=ROOT/'test-results'/os.environ.get('BW_PREVIEW_LABEL','delivery-preview')
out.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory=str(out)
bpy.context.preferences.view.show_splash=False
def ready():
    try:
        a.tick();a.prefs().codex_path=os.environ.get('BW_CODEX_PATH','')
        assert nc.VIEWS,'Native chat layout did not restore'
        assert not a.R.busy and a.R.agent is None,'Loading a model must not resume an agent'
        main=next(w for w in bpy.context.window_manager.windows if any(ar.type=='VIEW_3D' for ar in w.screen.areas))
        with bpy.context.temp_override(window=main):
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
            bpy.ops.screen.screenshot(filepath=str(out/'blender-native-agent.png'))
            if os.environ.get('BW_NORMALIZE_DELIVERY')=='1':
                path=Path(bpy.data.filepath).resolve()
                assert path.is_relative_to(Path('E:/Blender/Plugin/blend_workbench_examples').resolve())
                # Save the normal native window state, rather than the minimized QA startup state.
                bpy.ops.wm.save_as_mainfile(filepath=str(path),check_existing=False)
        (out/'result.json').write_text(json.dumps({'blender':bpy.app.version_string,'module':a.__file__,
                'native_chat_restored':True,'auto_execution':False,'pid':os.getpid()},indent=2),encoding='utf-8')
        print('DELIVERY_PREVIEW_READY',os.getpid(),flush=True)
        if os.environ.get('BW_PREVIEW_QUIT')=='1':
            bpy.app.timers.register(lambda:bpy.ops.wm.quit_blender() and None,first_interval=1)
    except Exception:
        error=traceback.format_exc();print(error,flush=True);(out/'error.txt').write_text(error,encoding='utf-8')
bpy.app.timers.register(ready,first_interval=4)
