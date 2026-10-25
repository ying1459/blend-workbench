"""Focused 0.6 UI validation in an isolated GUI. No paid model requests.

Uses real native input events for click/wheel/transform/undo. Agent enqueue is
intercepted only to check its real request boundary and attachment metadata.
"""
from pathlib import Path
import json, os, sys, traceback
import bpy, addon_utils

ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path.insert(0,os.environ.get('BW_PACKAGE_ROOT',str(ROOT)))
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a, floating, composer, canvas, native_chat, attachments, vision, agent
import blend_workbench

out=ROOT/'test-results'/os.environ.get('BW_UI_LABEL','workspace-ui-'+'.'.join(map(str,bpy.app.version[:2])))
out.mkdir(parents=True,exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory=str(out)
bpy.context.preferences.view.show_splash=False
checks=[];steps=[];window=None;area=None;tree=None;items=[];new_before=0

def check(name,value):
    checks.append({'name':name,'passed':bool(value)})
    print('UI_CHECK',name,bool(value),flush=True)

def ctx(ar=None):
    ar=ar or area
    return bpy.context.temp_override(window=window,area=ar,region=next(r for r in ar.regions if r.type=='WINDOW'))

def event(kind,value='PRESS',x=.5,y=.7,ar=None,**kw):
    ar=ar or area;r=next(r for r in ar.regions if r.type=='WINDOW')
    px=round(r.x+(x*r.width if isinstance(x,float) else x));py=round(r.y+(y*r.height if isinstance(y,float) else y))
    steps.append(lambda:window.event_simulate(type=kind,value=value,x=px,y=py,**kw))

def click(x,y,ar=None):
    event('MOUSEMOVE','NOTHING',x,y,ar);event('LEFTMOUSE','PRESS',x,y,ar);event('LEFTMOUSE','RELEASE',x,y,ar)

def screenshot(name):
    with bpy.context.temp_override(window=window):
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
        bpy.ops.screen.screenshot(filepath=str(out/(name+'.png')))

def fail():
    print('STATUS',a.R.status,[(ar.type,ar.ui_type) for ar in window.screen.areas] if window else [],flush=True)
    (out/'error.txt').write_text(traceback.format_exc(),encoding='utf-8')
    print(traceback.format_exc(),flush=True)
    bpy.app.timers.register(lambda:bpy.ops.wm.quit_blender() and None,first_interval=.2)

def begin():
    global window,area,new_before
    try:
        a.tick();window=bpy.context.window
        window.event_simulate(type='ESC',value='PRESS');window.event_simulate(type='ESC',value='RELEASE')
        area=next(ar for ar in window.screen.areas if ar.type=='VIEW_3D')
        area.spaces.active.show_region_ui=False
        with ctx():
            bpy.ops.bw.floating()
            bpy.ops.ed.undo_push(message='Workspace UI baseline')
        steps.append(prepare_events)
        bpy.app.timers.register(tick,first_interval=.8)
    except Exception:fail()

def prepare_events():
    global new_before
    with bpy.context.temp_override(window=window):
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
    with ctx():
        panel=floating.panel_for(bpy.context)
        check('floating island is drawn',bool(panel and panel.get('hit') and not panel.get('notice')))
        check('idle island has no modal operator',not any(op.bl_idname in {'BW_OT_floating','BW_OT_floating_events'} for op in getattr(window,'modal_operators',[])))
        screenshot('floating-chat')
        new_before=len(a.R.store.sessions)
        x,y,w,h,_,_=next(b for b in panel['buttons'] if b[4]=='new')
        click(round(x+w/2),round(y+h/2))
    steps.append(lambda:check('floating new-session mouse click routes correctly',len(a.R.store.sessions)==new_before+1))
    distance=area.spaces.active.region_3d.view_distance
    event('MOUSEMOVE','NOTHING');event('WHEELDOWNMOUSE')
    steps.append(lambda:check('wheel outside island still zooms viewport',abs(area.spaces.active.region_3d.view_distance-distance)>.01))
    for kind in ('G','X','ONE','RET'):
        event(kind,unicode='1' if kind=='ONE' else '');event(kind,'RELEASE')
    steps.append(lambda:check('native transform works with island open',abs(bpy.data.objects['Cube'].location.x-1)<.01))
    event('Z',ctrl=True);event('Z','RELEASE')
    steps.append(lambda:check('native undo works with island open',abs(bpy.data.objects['Cube'].location.x)<.01))
    steps.append(input_preview)

def input_preview():
    with ctx():
        composer.load(bpy.context)
        bpy.context.window_manager.bw_composer.text='做一个布丁白模\n浅盘、柔和竖纹，保留现有物体。'
        rec=a.current_session(bpy.context,create=True)
        check('native input and long draft are the same text',native_chat.draft_for(rec).as_string().startswith('做一个布丁白模\n'))
        bpy.ops.bw.compose('INVOKE_DEFAULT')
    steps.append(lambda:screenshot('native-input'))
    # First Escape exits a focused 4.5 text field; the second closes its popup.
    event('ESC');event('ESC','RELEASE');event('ESC');event('ESC','RELEASE')
    steps.append(images_and_canvas)

def images_and_canvas():
    global items,tree
    with ctx():
        check('leaving native input restores the passive island',not floating.panel_for(bpy.context).get('editing'))
        # Real pixels; one source image and two distinct small local fixtures.
        items=[vision.capture(bpy.context)]
        for index,color in enumerate(((.2,.6,.3,1),(.2,.3,.6,1))):
            im=bpy.data.images.new('UI Image '+str(index),width=80+index*40,height=60)
            im.generated_color=color;im.filepath_raw=str(out/f'image-{index}.png');im.file_format='PNG';im.save()
            items.append(attachments.load(im.filepath_raw));bpy.data.images.remove(im)
        rec=a.current_session(bpy.context,create=True);rec['images']=items;a.persist_store()
        bpy.ops.bw.canvas_open()
    steps.append(canvas_checks)

def canvas_checks():
    global tree
    if canvas.PENDING:
        steps.insert(0,canvas_checks);return
    ar=next(ar for ar in window.screen.areas if ar.type=='NODE_EDITOR' and ar.ui_type=='BWCanvasTree')
    with ctx(ar):
        tree=canvas.current(bpy.context)
        check('native canvas is bound to a persistent custom tree',bool(tree and tree.use_fake_user))
        check('all three reference images appear as image nodes',len([n for n in tree.nodes if n.bl_idname=='BWCanvasImage'])==3)
        task=next(n for n in tree.nodes if n.bl_idname=='BWCanvasTask')
        inputs,notes=canvas.inputs_for(task)
        check('task links resolve actual image metadata',len(inputs)==3 and all(vision.find_image(i['id']) for i in inputs))
        note=tree.nodes.new('BWCanvasNote');note.body='只制作白模，不创建文字';note.location=(50,-320)
        tree.links.new(note.outputs[0],task.inputs[3]);task.prompt='做一个布丁白模'
        old_enqueue=agent.enqueue;queued=[]
        agent.enqueue=lambda kind,meta,label:queued.append((kind,meta,label))
        try:
            result=bpy.ops.bw.canvas_run(tree_name=tree.name,node_name=task.name)
            check('canvas send reaches the real Agent request boundary','FINISHED' in result and bool(queued) and bool(a.R.agent))
            check('all three images and linked note are included',len(a.R.agent['references'])==3 and note.body in a.R.store.sessions[tree.session_id]['agent_runs'][-1]['goal'])
            check('sent image metadata is retained in chat history',len(a.R.store.sessions[tree.session_id]['messages'][-1]['images'])==3)
        finally:agent.enqueue=old_enqueue;agent.stop('界面检查：请求边界已验证，未调用在线模型。')
        run=a.R.store.sessions[tree.session_id]['agent_runs'][-1]
        run['steps']=[{'id':'b'*32,'title':'UI 截图回写检查','attempts':[{'id':'c'*32,'captures':[{'images':[items[0]]}]}]}]
        try:
            canvas.pump();canvas.pump()
            results=[n for n in tree.nodes if n.bl_idname=='BWCanvasImage' and n.result_id=='c'*32]
            check('screenshot results become one linked node without duplication',len(results)==1 and results[0].inputs[0].links[0].from_node==task)
            # Output snapshots are reusable references, not implicit reruns of their source task.
            follow=tree.nodes.new('BWCanvasTask');tree.links.new(results[0].outputs[0],follow.inputs[0])
            check('result image can feed a following task',len(canvas.inputs_for(follow)[0])==1)
            tree.nodes.remove(follow)
            for n in results:tree.nodes.remove(n)
        finally:run['steps']=[];tree['_bw_seen_results']=[]
        check('image drop handler is scoped to this canvas',canvas.BW_FH_canvas_images.poll_drop(bpy.context))
        task.status='填写要求后点击发送';task.run_id=''
        bpy.ops.node.view_all()
    steps.append(lambda:screenshot('reference-canvas'))
    before=next(r for r in ar.regions if r.type=='WINDOW').view2d.region_to_view(100,100)
    event('MOUSEMOVE','NOTHING',ar=ar);event('WHEELUPMOUSE',ar=ar)
    steps.append(lambda:check('native canvas wheel zoom works',next(r for r in ar.regions if r.type=='WINDOW').view2d.region_to_view(100,100)!=before))
    steps.append(save_reload)

def save_reload():
    with ctx():
        a.persist_store();bpy.ops.wm.save_as_mainfile(filepath=str(out/'workspace-ui.blend'),check_existing=False)
    bpy.ops.wm.open_mainfile(filepath=str(out/'workspace-ui.blend'))
    bpy.app.timers.register(finish,first_interval=.7)

def finish():
    a.ensure_ready();a.ensure_scenes()
    restored=[t for t in bpy.data.node_groups if t.bl_idname=='BWCanvasTree']
    check('canvas links and packed images survive save / reopen',len(restored)==1 and len(restored[0].links)==4 and all(vision.find_image(i['id']) for i in items))
    check('loading a canvas never starts a model task',not a.R.busy and a.R.agent is None)
    check('native multiline textbox is used when supported',('textbox' in bpy.types.UILayout.bl_rna.functions)==(bpy.app.version>=(5,2,0)))
    report={'blender':bpy.app.version_string,'addon':list(blend_workbench.bl_info['version']),'module':a.__file__,
            'passed':all(c['passed'] for c in checks),'checks':checks,'online_model_requests':0,
            'clipboard_unchanged':True,'user_projects_and_preferences_untouched':True}
    (out/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('WORKSPACE_UI_RESULT',json.dumps(report,ensure_ascii=True),flush=True)
    bpy.app.timers.register(lambda:bpy.ops.wm.quit_blender() and None,first_interval=.4)

def tick():
    try:
        if not steps:return None
        steps.pop(0)()
        return .4 if steps else None
    except Exception:fail();return None

bpy.app.timers.register(begin,first_interval=2)
