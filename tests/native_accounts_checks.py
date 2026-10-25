"""Focused native component + canvas checks, NOT a simulated live generation.

Chinese text is set on our actual native EDIT control. This checks its UTF-16
roundtrip/lifecycle and shared send boundary, not physical IME keystrokes.
"""
import base64,json,os,sys,time,traceback
from pathlib import Path
import bpy,addon_utils
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,os.environ.get('BW_PACKAGE_ROOT',str(ROOT)))
out=ROOT/'test-results'/os.environ['BW_UI_LABEL'];out.mkdir(parents=True,exist_ok=True)
assert os.environ.get('BLENDER_USER_RESOURCES')
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a,canvas,floating,inline_input,composer,generation,native_chat,agent
import blend_workbench
bpy.context.preferences.view.show_splash=False
def offline_only(*args,**kwargs):raise RuntimeError('本地 UI 检查不提交远端生成。')
generation.Engine.new=offline_only
generation.Engine.probe=offline_only
checks={};window=None;area=None;tree=None;native_hwnd=None;draw_wait=0;focus_wait_started=None

def ck(name,value):
    checks[name]=bool(value);print('CHECK',name,bool(value),flush=True)
    assert value,name

def context():return bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW'))
def fail():
    (out/'error.txt').write_text(traceback.format_exc(),encoding='utf-8')
    print(traceback.format_exc(),flush=True);finish()
def finish():
    record={'blender':bpy.app.version_string,'version':blend_workbench.bl_info['version'],'module':blend_workbench.__file__,
            'checks':checks,'passed':all(checks.values()) and not (out/'error.txt').exists(),
            'online_generation_calls':0,'physical_ime_typing_verified':False,
            'scope':'native component, lifecycle, request boundary, canvas outputs; website live generation not tested'}
    (out/'result.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    bpy.ops.wm.quit_blender()

def setup():
    global window,area
    try:
        a.tick();window=bpy.context.window;area=next(ar for ar in window.screen.areas if ar.type=='VIEW_3D')
        bpy.context.preferences.view.show_splash=False;area.spaces.active.show_region_ui=False
        if os.environ.get('BW_WAIT_FOCUS'):
            bpy.ops.wm.save_as_mainfile(filepath=str(out/('BW-selfcheck-'+os.environ['BW_UI_LABEL']+'.blend')),check_existing=False)
        with context():bpy.ops.bw.floating()
        bpy.app.timers.register(check_input,first_interval=.4)
    except Exception:fail()

def check_input():
    global native_hwnd,tree,draw_wait,focus_wait_started
    try:
        if os.environ.get('BW_WAIT_FOCUS') and not inline_input.api()[2].GetActiveWindow():
            if focus_wait_started is None:focus_wait_started=time.monotonic()
            if time.monotonic()-focus_wait_started<90:return .5
            raise RuntimeError('Isolated QA Blender did not receive focus; no physical input verification performed.')
        with bpy.context.temp_override(window=window):bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
        with context():
            panel=floating.panel_for(bpy.context)
            if not panel.get('input_rect') and draw_wait<16:
                area.tag_redraw();draw_wait+=1;return .5
            ck('floating_drawn',bool(panel.get('input_rect')))
            ck('no_gpu_draw_error',not panel.get('notice'))
            result=bpy.ops.bw.compose('INVOKE_DEFAULT');ck('input_operator_finished_not_popup',result=={'FINISHED'})
            editor=inline_input.EDITORS[(window.as_pointer(),area.as_pointer())];native_hwnd=editor['hwnd']
            ck('native_child_created',inline_input.api()[2].IsWindow(native_hwnd))
            ck('file_drop_enabled',bool(inline_input.api()[2].GetWindowLongPtrW(native_hwnd,-20)&0x10))
            message='做一个布丁白模\n第二行：保留原有物体'
            inline_input.api()[2].SetWindowTextW(native_hwnd,message.replace('\n','\r\n'));inline_input.flush()
            rec=a.current_session(bpy.context,create=True)
            ck('chinese_multiline_roundtrip',native_chat.draft_for(rec).as_string()==message)
            received=[];original=agent.start
            agent.start=lambda ctx,prompt,*args,**kw:received.append(prompt)
            try:composer.send(bpy.context)
            finally:agent.start=original
            ck('send_actual_shared_draft',received==[message])
            ck('input_cleared_after_send',inline_input.get_text(editor)=='' and native_chat.draft_for(rec).as_string()=='')
            if os.environ.get('BW_AUDIT_071'):
                sys.path.insert(0,str(Path(__file__).parent))
                from selfcheck071 import input_checks
                input_checks(ck,bpy.context,panel,editor,rec,out)
            if os.environ.get('BW_AUDIT_072'):
                sys.path.insert(0,str(Path(__file__).parent))
                from selfcheck072 import input_checks
                input_checks(ck,bpy.context,editor,rec,out)
            inline_input.api()[2].SetFocus(editor['parent']);inline_input.pump()
            ck('blur_does_not_cover_blender_popovers',not inline_input.api()[2].IsWindowVisible(native_hwnd))
            ck('no_permanent_modal',not any(op.bl_idname.startswith('BW_OT') for op in getattr(window,'modal_operators',[])))
            floating.close_all();ck('native_child_destroyed',not inline_input.api()[2].IsWindow(native_hwnd))
            tree=canvas.new_tree(bpy.context)
            node=next(n for n in tree.nodes if n.bl_idname=='BWCanvasGenerator')
            ck('default_is_image_generation_not_agent_reference_task',node.kind=='IMAGE')
            node.kind='TEXT';node.job_id='qa-text-only';node.prompt='QA fixture only'
            record={'kind':'TEXT','status':'COMPLETE','text':'三段构图描述（本地测试替身）','files':[]}
            generation.deliver(tree,node,record);count=len(tree.nodes);generation.deliver(tree,node,record)
            ck('result_delivery_idempotent',len(tree.nodes)==count)
            output=next(n for n in tree.nodes if n.bl_idname=='BWCanvasText')
            second=tree.nodes.new('BWCanvasGenerator');second.kind='MESH';second.provider='TRIPO';second.location=(810,50)
            tree.links.new(output.outputs[0],second.inputs[0]);images,notes,project=generation.connected(second)
            ck('text_result_feeds_downstream',notes==[output.body] and not images)
            args=generation.parameters(second)
            ck('smart_mesh_no_unrequested_texture',args=={'tier':'smart_mesh','face_limit':10000,'quad':True,'amount':1})
            video=tree.nodes.new('BWCanvasGenerator');video.kind='VIDEO';video.provider='RUNNINGHUB';video.location=(0,-400)
            generation.supported(video)
            ck('runninghub_video_account_node',video.provider in generation.SITES)
            if os.environ.get('BW_AUDIT_071'):
                from selfcheck071 import canvas_checks
                canvas_checks(ck,tree,out)
            source={'source_window':window.as_pointer(),'source_area':area.as_pointer()}
            # Use a separate existing editor, preserving the 3D origin.
            target=area
            canvas.configure(window,target,tree,source)
        bpy.app.timers.register(check_canvas,first_interval=.8)
    except Exception:fail()

def check_canvas():
    try:
        with bpy.context.temp_override(window=window):
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
            bpy.ops.screen.screenshot(filepath=str(out/'native-canvas.png'))
        ck('registered_nodes_draw_in_native_editor',any(ar.type=='NODE_EDITOR' and ar.ui_type=='BWCanvasTree' for ar in window.screen.areas))
        ck('no_generation_on_draw_or_link',generation.ENGINE is None)
        path=out/'canvas-fixture.blend'
        bpy.ops.wm.save_as_mainfile(filepath=str(path),check_existing=False)
        ck('canvas_saved',path.is_file())
        addon_utils.disable('blend_workbench');ck('unregister_clean',not inline_input.EDITORS)
        finish()
    except Exception:fail()

bpy.app.timers.register(setup,first_interval=1.2)
