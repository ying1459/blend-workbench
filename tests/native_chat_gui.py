"""Isolated native UI acceptance: Blender areas, IME-ready drafts, drop route, canvas."""
from pathlib import Path
import os,sys,json,traceback
import bpy,addon_utils
ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a,native_chat as nc,vision
from test_vision_stream import png_fixture
out=ROOT/'test-results'/('native-chat-'+'.'.join(map(str,bpy.app.version[:2])))
out.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory=str(out)
checks=[];view=None;before=0;windows=0
def check(name,value):
    assert value,name
    checks.append(name)
def save(name,data):
    (out/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
def fail():
    error=traceback.format_exc();print(error,flush=True);(out/'error.txt').write_text(error,encoding='utf-8')
    print('NATIVE_FAIL_VIEW',str(view),flush=True)
    bpy.ops.screen.screenshot(filepath=str(out/'native-failure.png'))
def start():
    global view,before,windows
    try:
        a.tick();bpy.context.preferences.view.show_splash=False
        p=a.prefs();p.provider='CODEX';p.codex_path=os.environ.get('BW_CODEX_PATH','');p.timeout=360
        before=len(bpy.context.window.screen.areas);windows=len(bpy.context.window_manager.windows)
        area=next(ar for ar in bpy.context.window.screen.areas if ar.type=='VIEW_3D')
        with bpy.context.temp_override(area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
            view=nc.open_chat(bpy.context,'DOCK')
        bpy.app.timers.register(after_layout,first_interval=1)
    except Exception:fail()
def after_layout():
    try:
        check('deferred layout completed',not view.get('creating') and 'area' in view)
        check('docked chat is inside original Blender window',len(bpy.context.window_manager.windows)==windows)
        check('chat and draft are native Blender areas',len(bpy.context.window.screen.areas)==before+2)
        with nc.target(view) as ctx:
            rec=a.current_session(ctx,create=True);draft=nc.draft_for(rec);draft.write('做一个布丁白模\n保留这个中文多行需求草稿。')
        check('native text draft contains Chinese and newlines','\n' in draft.as_string())
        nc.pump()
        chat=next(ar for ar in bpy.context.window.screen.areas if ar.as_pointer()==view['area'])
        fixture=out/'drop-test.png';fixture.write_bytes(png_fixture(128,128))
        with bpy.context.temp_override(area=chat,region=next(r for r in chat.regions if r.type=='WINDOW')):
            # This is the same native image-open operator used by the Image Editor's file drop.
            bpy.ops.image.open(filepath=str(fixture))
        nc.pump()
        check('native image drop route attaches actual pixels',len(rec['images'])==1 and bool(vision.wire_images(rec['images'])[0]['data']))
        check('chat canvas restored after native image open',bool(chat.spaces.active.image.get(nc.TAG)))
        with bpy.context.temp_override(area=chat,region=next(r for r in chat.regions if r.type=='WINDOW')):
            old=a.prefs().codex_model
            check('native model menu operator sets selected model',bpy.ops.bw.native_choice(kind='model',value='fixture-choice')=={'FINISHED'} and a.prefs().codex_model=='fixture-choice')
            bpy.ops.bw.native_choice(kind='model',value=old)
        original_id=rec['id'];original_draft=draft.as_string()
        nc.dispatch(view,'new');nc.pump()
        with nc.target(view) as ctx:
            other=a.current_session(ctx);check('new session has separate draft and references',not nc.draft_for(other).as_string() and not other.get('images'))
        with bpy.context.temp_override(area=chat,region=next(r for r in chat.regions if r.type=='WINDOW')):
            bpy.ops.bw.native_choice(kind='session',value=original_id)
        nc.pump()
        check('switching session restores prior draft',nc.draft_for(rec).as_string()==original_draft)
        save('connection.json',{'pid':os.getpid(),'blender':bpy.app.version_string,'window':view['window'],'source_window':view['source_window']})
        bpy.app.timers.register(sketch,first_interval=3)
    except Exception:fail()
def sketch():
    try:
        window=next(w for w in bpy.context.window_manager.windows if w.as_pointer()==view['window'])
        chat=next(ar for ar in window.screen.areas if ar.as_pointer()==view['area'])
        with bpy.context.temp_override(window=window,area=chat,region=next(r for r in chat.regions if r.type=='WINDOW')):
            bpy.ops.screen.screenshot(filepath=str(out/'native-docked-chat.png'))
            check('native viewport annotation starts',bpy.ops.bw.native_sketch()=={'FINISHED'})
        bpy.app.timers.register(finish,first_interval=3)
    except Exception:fail()
def finish():
    try:
        from blend_workbench import viewport_sketch as vs
        check('sketch stays in the original 3D viewport',vs.ACTIVE['area']==view['source_area'] and len(bpy.context.window_manager.windows)==1)
        vs.ACTIVE['strokes'].append({'mode':'ARROW','points':[(.2,.2),(.7,.7)],'width':.006,'color':vs.COLORS[0]})
        item=vs.finish()
        check('annotated viewport attaches as reference',bool(item) and vs.ACTIVE is None)
        with nc.target(view) as ctx:
            rec=a.current_session(ctx)
            check('annotation and dropped image coexist',len(rec['images'])==2)
            check('annotation gets first reference slot',rec['images'][0]['id']==item['id'])
            check('draft survives attachment operations','中文多行' in nc.draft_for(rec).as_string())
        check('chat renderer has no reported error',not view['notice'].startswith('聊天绘制：'))
        with nc.target(view) as ctx:
            native=nc.open_chat(ctx,'WINDOW')
            check('standalone chat belongs to Blender window manager',native['window']!=view['window'] and len(bpy.context.window_manager.windows)==2)
        bpy.app.timers.register(reload_ui,first_interval=2)
    except Exception:fail()
def reload_ui():
    try:
        native=next(v for v in nc.VIEWS.values() if v['window']!=view['window'])
        window=next(w for w in bpy.context.window_manager.windows if w.as_pointer()==native['window'])
        with bpy.context.temp_override(window=window):
            bpy.ops.screen.screenshot(filepath=str(out/'native-blender-chat-window.png'))
        path=out/'native-chat-drafts.blend'
        bpy.ops.wm.save_as_mainfile(filepath=str(path),check_existing=False)
        bpy.ops.wm.open_mainfile(filepath=str(path),load_ui=False,use_scripts=False)
        a.tick()
        check('saved native chat areas rebind without running agent',len(nc.VIEWS)==2 and a.R.agent is None and not a.R.busy)
        check('saved annotation keeps packed pixels',any(im.get(vision.IMAGE_TAG) and im.packed_file for im in bpy.data.images))
        save('result.json',{'blender':bpy.app.version_string,'module':a.__file__,'passed':len(checks),'checks':checks,'drop_route':'native image.open; OS drag gesture not simulated','real_model':False})
        print('NATIVE_CHAT_SUCCESS',len(checks),flush=True)
    except Exception:fail()
bpy.app.timers.register(start,first_interval=3)
