"""One focused acceptance path: native sketch -> pointer strokes -> pixels -> Agent.

Use --enable-event-simulate and an isolated Blender profile. Never saves the input
project. Optional live vision request only describes the annotation; no model edit.
"""
from pathlib import Path
import json, math, os, sys, time, traceback
import bpy, addon_utils

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path.insert(0, 'E:/Blender/Plugin/addons')
assert addon_utils.enable('blend_workbench', default_set=True, persistent=False)
from blend_workbench import addon as a, native_chat as nc, viewport_sketch as vs, vision

out = ROOT/'test-results'/os.environ.get('BW_ANNOTATION_LABEL', 'viewport-annotation-'+'.'.join(map(str,bpy.app.version[:2])))
out.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory = str(out)
live = os.environ.get('BW_ANNOTATION_LIVE') == '1'
queue = []; view = None; record = None; started = time.monotonic()
result = {'blender':bpy.app.version_string, 'installed_module':a.__file__, 'live_vision':live}


def fail():
    error = traceback.format_exc()
    print(error, flush=True)
    (out/'error.txt').write_text(error, encoding='utf-8')
    return None


def screenshot(name):
    window, _, _ = vs.source({'window':view['source_window'], 'area':view['source_area']})
    with bpy.context.temp_override(window=window):
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)
        bpy.ops.screen.screenshot(filepath=str(out/name))


def start():
    global view, record
    try:
        a.tick();nc.pump()
        view = next(iter(nc.VIEWS.values()))
        p = a.prefs();p.provider='CODEX';p.codex_effort='medium'
        p.codex_path=os.environ['BW_CODEX_PATH'];p.timeout=180
        with nc.target(view) as context:
            record=a.current_session(context, create=True)
            record['images']=[]
        window=next(w for w in bpy.context.window_manager.windows if w.as_pointer()==view['window'])
        chat=next(ar for ar in window.screen.areas if ar.as_pointer()==view['area'])
        count=len(bpy.context.window_manager.windows)
        with bpy.context.temp_override(window=window,area=chat,region=next(r for r in chat.regions if r.type=='WINDOW')):
            assert bpy.ops.bw.native_sketch() == {'FINISHED'}
        assert vs.ACTIVE and len(bpy.context.window_manager.windows)==count
        result['no_new_window']=True
        result['source_is_3d_viewport']=vs.ACTIVE['area']==view['source_area']
        bpy.app.timers.register(draw_events,first_interval=.8)
    except Exception:return fail()


def draw_events():
    try:
        state=vs.ACTIVE
        window,area,region=vs.source(state)
        x,y,w,h=vs.box(state,region)
        def event(kind,value,px,py,**kwargs):
            queue.append((window,dict(type=kind,value=value,x=round(region.x+px),y=round(region.y+py),**kwargs)))
        points=[(x+w*(.50+.20*math.cos(t*math.tau/48)),y+h*(.46+.18*math.sin(t*math.tau/48))) for t in range(49)]
        event('MOUSEMOVE','NOTHING',*points[0])
        event('LEFTMOUSE','PRESS',*points[0])
        for p in points[1:]:event('MOUSEMOVE','NOTHING',*p)
        event('LEFTMOUSE','RELEASE',*points[-1])
        bx,by,bw,bh,_=next(b for b in state['buttons'] if b[4]=='ARROW')
        event('MOUSEMOVE','NOTHING',bx+bw/2,by+bh/2)
        event('LEFTMOUSE','PRESS',bx+bw/2,by+bh/2)
        event('LEFTMOUSE','RELEASE',bx+bw/2,by+bh/2)
        event('MOUSEMOVE','NOTHING',x+w*.82,y+h*.74)
        event('LEFTMOUSE','PRESS',x+w*.82,y+h*.74)
        event('MOUSEMOVE','NOTHING',x+w*.61,y+h*.57)
        event('LEFTMOUSE','RELEASE',x+w*.61,y+h*.57)
        bpy.app.timers.register(feed,first_interval=.03)
    except Exception:return fail()


def feed():
    try:
        if queue:
            window,kwargs=queue.pop(0);window.event_simulate(**kwargs)
            return .025
        bpy.app.timers.register(done,first_interval=.8)
    except Exception:return fail()
    return None


def done():
    try:
        assert vs.ACTIVE and len(vs.ACTIVE['strokes'])==2, str(vs.ACTIVE)
        result['pointer_strokes']=len(vs.ACTIVE['strokes'])
        result['arrow_mode']=vs.ACTIVE['strokes'][-1]['mode']=='ARROW'
        screenshot('drawing-in-viewport.png')
        window,area,region=vs.source(vs.ACTIVE)
        window.event_simulate(type='RET',value='PRESS',x=region.x+region.width//2,y=region.y+region.height//2)
        window.event_simulate(type='RET',value='RELEASE',x=region.x+region.width//2,y=region.y+region.height//2)
        bpy.app.timers.register(attached,first_interval=.8)
    except Exception:return fail()


def attached():
    try:
        assert vs.ACTIVE is None, 'Annotation did not finish'
        assert record['images'][0]['label'].startswith(vs.LABEL)
        image=record['images'][0];wire=vision.wire_images([image])[0]
        (out/'viewport-annotation.png').write_bytes(wire['data'])
        result['packed_annotation_sent_as_pixels']=len(wire['data'])>10000
        result['annotation_first_reference']=True
        result['image_id']=image['id']
        result['dimensions']=[image['width'],image['height']]
        result['share_images_enabled']=bpy.context.window_manager.bw_state.share_images
        if live:
            draft=nc.draft_for(record);draft.clear()
            draft.write('只查看我刚画的视口草稿。请说出主体是什么，以及彩色标注的形状、位置和指向；不要修改模型，不要生成代码。')
            with nc.target(view):nc.dispatch(view,'send')
            assert a.R.agent and a.R.agent['references'][0]['id']==image['id']
            bpy.app.timers.register(wait_vision,first_interval=.3)
        else:finish()
    except Exception:return fail()


def wait_vision():
    try:
        a.tick()
        if time.monotonic()-started>200:raise RuntimeError('Vision request timed out')
        if a.R.busy:return .3
        reply=next(m['content'] for m in reversed(record['messages']) if m['role']=='assistant')
        result['actual_model_reply']=reply
        assert '红' in reply and ('箭' in reply or '圈' in reply), reply
        finish()
    except Exception:return fail()
    return None


def finish():
    result['completed']=True
    result['elapsed_seconds']=round(time.monotonic()-started,1)
    screenshot('annotation-in-agent.png')
    (out/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('ANNOTATION_OK',json.dumps(result,ensure_ascii=True),flush=True)
    if not live:bpy.app.timers.register(lambda:bpy.ops.wm.quit_blender() and None,first_interval=.5)


bpy.app.timers.register(start,first_interval=4)
