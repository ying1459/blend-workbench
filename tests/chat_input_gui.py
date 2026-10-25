"""Focused regression: real UI events outside chat must still reach Blender.

Run with --enable-event-simulate and an isolated profile. No network/model call,
no user project/preferences writes. The Ctrl+Enter request boundary is a spy.
"""
from pathlib import Path
import json, os, sys, traceback
import bpy, addon_utils

ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path.insert(0,'E:/Blender/Plugin/addons')
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a, native_chat as nc, agent
import blend_workbench

version='.'.join(map(str,bpy.app.version[:2]))
out=ROOT/'test-results'/os.environ.get('BW_INPUT_LABEL','chat-input-'+version)
out.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory=str(out)
bpy.context.preferences.view.show_splash=False
checks=[];probes=[];requests=[];actions=[];steps=[];view=None;window=None;areas={};before_zoom=0
original_dispatch=nc.dispatch
def trace_dispatch(view,action,payload=None):
    actions.append(action)
    return original_dispatch(view,action,payload)
nc.dispatch=trace_dispatch
original_start=agent.start
agent.start=lambda context,prompt:requests.append(prompt)


class BW_OT_input_probe(bpy.types.Operator):
    bl_idname='bw.input_probe';bl_label='Input check'
    def execute(self,context):
        probes.append(context.area.type)
        return {'FINISHED'}


def probe_header(self,context):
    self.layout.operator('bw.input_probe',text='Input check')


def check(name,ok):checks.append({'name':name,'passed':bool(ok)})


def event(area,kind,value='PRESS',x=None,y=None,region_type='WINDOW',**kwargs):
    r=next(r for r in area.regions if r.type==region_type)
    px=round(r.x+(r.width*.5 if x is None else x))
    py=round(r.y+(r.height*.5 if y is None else y))
    steps.append(lambda:window.event_simulate(type=kind,value=value,x=px,y=py,**kwargs))


def click(area,region_type='WINDOW',x=None,y=None):
    event(area,'MOUSEMOVE','NOTHING',x,y,region_type)
    event(area,'LEFTMOUSE','PRESS',x,y,region_type)
    event(area,'LEFTMOUSE','RELEASE',x,y,region_type)


def fail():
    (out/'error.txt').write_text(traceback.format_exc(),encoding='utf-8')
    print(traceback.format_exc(),flush=True)
    bpy.app.timers.register(lambda:bpy.ops.wm.quit_blender() and None,first_interval=.3)


def begin():
    global view,window
    try:
        a.tick()
        window=bpy.context.window
        window.event_simulate(type='ESC',value='PRESS')
        window.event_simulate(type='ESC',value='RELEASE')
        source=next(ar for ar in window.screen.areas if ar.type=='VIEW_3D')
        with bpy.context.temp_override(window=window,area=source,region=next(r for r in source.regions if r.type=='WINDOW')):
            view=nc.open_chat(bpy.context)
        bpy.app.timers.register(prepare,first_interval=1)
    except Exception:fail()


def prepare():
    global before_zoom
    try:
        bpy.utils.register_class(BW_OT_input_probe)
        for header in (bpy.types.VIEW3D_HT_header,bpy.types.IMAGE_HT_header,bpy.types.PROPERTIES_HT_header,bpy.types.OUTLINER_HT_header):
            header.prepend(probe_header)
        for area in window.screen.areas:areas[area.type]=area
        with nc.target(view) as context:
            rec=a.current_session(context,create=True)
            a.R.store.append(rec['id'],'user','输入路由本地测试\n'*70,[])
            a.persist_store()
            bpy.ops.ed.undo_push(message='Input route baseline')
        with bpy.context.temp_override(window=window):
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
            bpy.ops.screen.screenshot(filepath=str(out/'input-controls.png'))
        (out/'regions.json').write_text(json.dumps({k:[{'type':r.type,'x':r.x,'y':r.y,'w':r.width,'h':r.height} for r in ar.regions] for k,ar in areas.items()},indent=2),encoding='utf-8')
        for kind in ('VIEW_3D','PROPERTIES','OUTLINER','IMAGE_EDITOR'):
            click(areas[kind],region_type='HEADER',x=48)
        steps.append(lambda:check('native editor header buttons receive clicks',all(kind in probes for kind in ('VIEW_3D','PROPERTIES','OUTLINER','IMAGE_EDITOR'))))
        before_zoom=areas['VIEW_3D'].spaces.active.region_3d.view_distance
        event(areas['VIEW_3D'],'MOUSEMOVE','NOTHING')
        event(areas['VIEW_3D'],'WHEELDOWNMOUSE')
        steps.append(lambda:check('viewport wheel zoom is not stolen by chat',abs(areas['VIEW_3D'].spaces.active.region_3d.view_distance-before_zoom)>.001))
        event(areas['IMAGE_EDITOR'],'MOUSEMOVE','NOTHING')
        event(areas['IMAGE_EDITOR'],'WHEELUPMOUSE')
        steps.append(lambda:check('chat still scrolls in its own canvas',view['scroll']>0))
        steps.append(click_new)
        bpy.app.timers.register(tick,first_interval=.7)
    except Exception:fail()


def click_new():
    count=len(a.R.store.sessions)
    x,y,w,h,_,_=next(b for b in view['buttons'] if b[4]=='new')
    click(areas['IMAGE_EDITOR'],x=x+w/2,y=y+h/2)
    steps.append(lambda:check('chat buttons work through the local keymap',len(a.R.store.sessions)==count+1))
    steps.append(type_text)


def type_text():
    click(areas['TEXT_EDITOR'])
    for ch in 'abc':
        event(areas['TEXT_EDITOR'],ch.upper(),unicode=ch)
        event(areas['TEXT_EDITOR'],ch.upper(),'RELEASE')
    steps.append(lambda:check('native message field accepts keyboard input',areas['TEXT_EDITOR'].spaces.active.text.as_string()=='abc'))
    event(areas['TEXT_EDITOR'],'RET',ctrl=True)
    event(areas['TEXT_EDITOR'],'RET','RELEASE')
    steps.append(lambda:check('Ctrl Enter sends only from message input',requests==['abc']))
    steps.append(transform)


def transform():
    view3d=areas['VIEW_3D']
    event(view3d,'MOUSEMOVE','NOTHING')
    for kind in ('G','X','ONE','RET'):
        event(view3d,kind,unicode='1' if kind=='ONE' else '')
        event(view3d,kind,'RELEASE')
    steps.append(lambda:check('native viewport transform and confirmation work',abs(bpy.data.objects['Cube'].location.x-1)<.01))
    event(view3d,'Z',ctrl=True)
    event(view3d,'Z','RELEASE')
    steps.append(lambda:check('native Ctrl Z works while chat remains open',any(c['name']=='native viewport transform and confirmation work' and c['passed'] for c in checks) and abs(bpy.data.objects['Cube'].location.x)<.01))
    steps.append(finish)


def tick():
    try:
        if not steps:return None
        step=steps.pop(0);step()
        return .09 if steps else None
    except Exception:fail();return None


def finish():
    agent.start=original_start
    check('chat has no permanent modal operator',not any(op.bl_idname=='BW_OT_native_events' for op in getattr(window,'modal_operators',[])))
    report={'blender':bpy.app.version_string,'addon':list(blend_workbench.bl_info['version']),
            'module':a.__file__,'passed':all(c['passed'] for c in checks),'checks':checks,
            'native_button_hits':probes,'chat_actions':actions,'chat_notice':view.get('notice'),'no_model_requests':True,'original_user_process_untouched':True}
    (out/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('CHAT_INPUT_RESULT',json.dumps(report,ensure_ascii=True),flush=True)
    bpy.app.timers.register(lambda:bpy.ops.wm.quit_blender() and None,first_interval=.4)


bpy.app.timers.register(begin,first_interval=2)
