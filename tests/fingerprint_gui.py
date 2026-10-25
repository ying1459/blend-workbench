"""Diagnose actual GUI-context fingerprint stability without any model request."""
from pathlib import Path
import sys, os, json, time
import bpy, addon_utils
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
bpy.context.preferences.filepaths.temporary_directory=str(ROOT/'test-results')
sys.path.insert(0,str(ROOT))
addon_utils.enable('blend_workbench',default_set=True)
from blend_workbench import addon as a, workflow as wf, agent, providers
original=wf.fingerprint
observations=[]
def traced(context):
    value=original(context)
    observations.append({'fingerprint':value,'snapshot':a.scene_snapshot(context,'ALL',500)})
    (ROOT/'test-results'/'fingerprint-gui.json').write_text(json.dumps(observations,ensure_ascii=False,indent=2),encoding='utf-8')
    return value
wf.fingerprint=traced
def result(*args,**kwargs):
    time.sleep(5)
    return {'action':'ask','reply':'diagnostic complete','title':'diagnostic','code':''}
providers.generate=result
def start():
    a.tick();bpy.context.window_manager.bw_state.prompt='fingerprint test'
    bpy.ops.bw.send()
    bpy.app.timers.register(done,first_interval=8)
def done():
    print('FP_DIAGNOSTIC',a.R.status,flush=True)
    bpy.ops.wm.quit_blender()
bpy.app.timers.register(start,first_interval=2)
