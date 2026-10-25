"""Real model + real Blender + real GPU images. Isolated GUI acceptance harness.

BW_LIVE_START=0 waits for Send in the actual dedicated chat page.
No generated geometry, responses or screenshots are substituted by this harness.
"""
from pathlib import Path
import json
import os
import sys
import time
import traceback
import bpy
import addon_utils

ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path.insert(0,str(ROOT))
if os.environ.get('BW_USE_SHARED')=='1':
    sys.path.insert(0,str(Path(os.environ['BW_SHARED_SCRIPTS'])/'addons'))
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a, agent, chat_ui, vision, floating, native_chat, workflow
out=ROOT/'test-results'/os.environ.get('BW_LIVE_LABEL','agent-live-'+'.'.join(map(str,bpy.app.version[:2])))
out.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory=str(out)
bpy.context.preferences.view.show_splash=False
started=time.monotonic();phase=0;seen=False;stream_updates=0;last_stream=None;pending_finish=False
initial_objects=[]
fingerprints=[]
original_fingerprint=workflow.fingerprint
def traced_fingerprint(context):
    value=original_fingerprint(context)
    fingerprints.append({'hash':value,'snapshot':a.scene_snapshot(context,'ALL',500)})
    (out/'fingerprints.json').write_text(json.dumps(fingerprints,ensure_ascii=False,indent=2),encoding='utf-8')
    return value
workflow.fingerprint=traced_fingerprint


def save_json(name,data):
    (out/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')


def start():
    global initial_objects
    try:
        a.tick();p=a.prefs()
        p.provider='CODEX';p.codex_path=os.environ['BW_CODEX_PATH'];p.timeout=360
        p.codex_model=os.environ.get('BW_LIVE_MODEL','')
        state=bpy.context.window_manager.bw_state
        state.execution_mode='AGENT';state.stream_output=True;state.selected_skill='AUTO'
        state.prompt='做一个布丁白模'
        for area in bpy.context.window.screen.areas:
            if area.type=='VIEW_3D':
                area.spaces.active.show_region_ui=True
                area.spaces.active.region_3d.view_distance=10
                for region in area.regions:
                    if region.type=='UI':
                        try:region.active_panel_category='AI 工作台'
                        except Exception:pass
        initial_objects=sorted(o.name for o in bpy.context.scene.objects)
        if os.environ.get('BW_NATIVE_CHAT')=='1':
            area=next(ar for ar in bpy.context.window.screen.areas if ar.type=='VIEW_3D')
            with bpy.context.temp_override(area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
                view=native_chat.open_chat(bpy.context)
            with native_chat.target(view) as ctx:
                native_chat.draft_for(a.current_session(ctx,create=True)).write('做一个布丁白模')
            save_json('connection.json',{'pid':os.getpid(),'blender':bpy.app.version_string,'native_chat':True,'output':str(out)})
            if os.environ.get('BW_LIVE_START','1')=='1':
                def send_native():
                    window=next(w for w in bpy.context.window_manager.windows if w.as_pointer()==view['window'])
                    area=next(ar for ar in window.screen.areas if ar.as_pointer()==view['draft_area'])
                    with bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
                        assert bpy.ops.bw.native_send()=={'FINISHED'}
                    return None
                bpy.app.timers.register(send_native,first_interval=.8)
        else:
            host=chat_ui.open_chat(bpy.context,launch=False)
            save_json('connection.json',{'url':host.url,'pid':os.getpid(),'blender':bpy.app.version_string,'output':str(out)})
            if os.environ.get('BW_LIVE_START','1')=='1':
                bpy.ops.bw.send()
        bpy.app.timers.register(monitor,first_interval=.3)
        print('AGENT_LIVE_READY',str(out),flush=True)
    except Exception:fail()
    return None


def monitor():
    global seen,stream_updates,last_stream,pending_finish
    try:
        if time.monotonic()-started>1500:raise RuntimeError('Live acceptance exceeded 25 minutes')
        a.tick()
        rec=a.current_session(bpy.context)
        run=agent.current(bpy.context)
        live=a.R.streams.get(rec['id']) if rec else None
        if live and live!=last_stream:
            stream_updates+=1;last_stream=dict(live)
        save_json('progress.json',{'busy':a.R.busy,'status':a.R.status,'stream_updates':stream_updates,
                                  'run':run,'initial_objects':initial_objects,
                                  'objects':[{'name':o.name,'type':o.type,'vertices':len(o.data.vertices) if o.type=='MESH' else 0} for o in bpy.context.scene.objects]})
        if run:seen=True
        if seen and not a.R.busy and not pending_finish:
            pending_finish=True
            if not run or run['state']!='complete':
                raise RuntimeError('Actual agent did not complete: '+a.R.status)
            assert run['visual_checked'],'No observed postexecution screenshot check'
            assert any(o.name not in initial_objects and o.type=='MESH' for o in bpy.context.scene.objects),'No real new model mesh'
            assert stream_updates>1,'No real incremental updates'
            # Open native floating panel only after the agent finishes; it must not contaminate screenshot observations.
            area=next(ar for ar in bpy.context.window.screen.areas if ar.type=='VIEW_3D')
            region=next(r for r in area.regions if r.type=='WINDOW')
            if os.environ.get('BW_NATIVE_CHAT')!='1':
                with bpy.context.temp_override(area=area,region=region):
                    bpy.ops.bw.floating('INVOKE_DEFAULT')
            bpy.app.timers.register(finish,first_interval=3)
            return None
        return .35
    except Exception:
        fail();return None


def finish():
    try:
        rec=a.current_session(bpy.context);run=agent.current(bpy.context)
        final=run['steps'][-1]['attempts'][-1]['captures'][-1]['images'][0]
        (out/'pudding-viewport.png').write_bytes(vision.wire_images([final])[0]['data'])
        bpy.ops.screen.screenshot(filepath=str(out/'blender-floating-chat.png'))
        if os.environ.get('BW_NATIVE_CHAT')=='1':
            bpy.ops.screen.screenshot(filepath=str(out/'blender-native-agent.png'))
        floating.close_all()
        blend=out/'pudding-white-model.blend'
        bpy.ops.wm.save_as_mainfile(filepath=str(blend),check_existing=False)
        added=[o for o in bpy.context.scene.objects if o.name not in initial_objects]
        for o in bpy.context.view_layer.objects:o.select_set(False)
        for o in added:
            if o.name in bpy.context.view_layer.objects:o.select_set(True)
        if added:bpy.context.view_layer.objects.active=added[0]
        export=bpy.ops.export_scene.gltf(filepath=str(out/'pudding-white-model.glb'),export_format='GLB',use_selection=True)
        import blend_workbench
        result={'version':'0.5.0','blender':bpy.app.version_string,'prompt':'做一个布丁白模',
                'provider':a.prefs().provider,'model':a.prefs().codex_model or 'CLI configured default',
                'module_path':blend_workbench.__file__,'real_model':True,'real_gpu_captures':True,
                'stream_updates':stream_updates,'state':run['state'],'visual_checked':run['visual_checked'],
                'actions':len(run['steps']),'execution_errors':run['errors'],
                'objects_added':[{'name':o.name,'type':o.type,'vertices':len(o.data.vertices) if o.type=='MESH' else 0} for o in added],
                'original_objects_preserved':all(n in bpy.data.objects for n in initial_objects),
                'all_actions_checkpointed':all(s['attempts'][-1].get('checkpoint') for s in run['steps'] if s['attempts'][-1]['receipt']['state']=='applied'),
                'blend':str(blend),'glb_export':'FINISHED' in export,'elapsed_seconds':round(time.monotonic()-started,1)}
        save_json('result.json',result);save_json('session.json',rec)
        print('AGENT_LIVE_SUCCESS',json.dumps(result,ensure_ascii=True),flush=True)
        if os.environ.get('BW_KEEP_GUI')=='1':
            save_json('ready-for-inspection.json',{'ready':True})
        else:
            bpy.app.timers.register(quit_later,first_interval=8)
    except Exception:fail()
    return None


def quit_later():
    bpy.ops.wm.quit_blender();return None
def fail():
    error=traceback.format_exc();(out/'error.txt').write_text(error,encoding='utf-8');print(error,flush=True)
    save_json('failure.json',{'status':a.R.status,'run':agent.current(bpy.context),'stream_updates':stream_updates})
    if os.environ.get('BW_KEEP_GUI')!='1':bpy.app.timers.register(quit_later,first_interval=2)

bpy.app.timers.register(start,first_interval=2)
