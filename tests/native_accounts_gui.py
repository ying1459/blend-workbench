"""Disposable GUI for real input inspection; no model/network generation."""
import json,os,sys,time,traceback
from pathlib import Path
import bpy,addon_utils

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,os.environ.get('BW_PACKAGE_ROOT',str(ROOT)))
profile=Path(os.environ['BLENDER_USER_RESOURCES']).resolve()
assert profile.is_relative_to(ROOT/'test-results')
out=ROOT/'test-results'/os.environ['BW_UI_LABEL'];out.mkdir(parents=True,exist_ok=True)
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a,canvas,floating,inline_input,composer,generation,native_chat,agent
import blend_workbench
received=[]
original=agent.start
agent.start=lambda context,prompt,*args,**kwargs:received.append(prompt)
window=None;area=None;start=time.monotonic();clicked=False

def setup():
    global window,area
    try:
        a.tick();window=bpy.context.window;area=next(ar for ar in window.screen.areas if ar.type=='VIEW_3D')
        bpy.context.preferences.view.show_splash=False
        bpy.context.preferences.filepaths.temporary_directory=str(out)
        area.spaces.active.show_region_ui=False
        with bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
            bpy.ops.bw.floating();bpy.ops.ed.undo_push(message='QA baseline')
        bpy.ops.wm.save_as_mainfile(filepath=str(out/('BW-0.7-UI-'+str(bpy.app.version[0])+'.blend')),check_existing=False)
        bpy.app.timers.register(monitor,first_interval=.5)
    except Exception:(out/'error.txt').write_text(traceback.format_exc(),encoding='utf-8')

def monitor():
    global clicked
    try:
        a.tick()
        if not clicked:
            with bpy.context.temp_override(window=window):bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=1)
            with bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW')):
                panel=floating.panel_for(bpy.context)
                if panel and panel.get('input_rect'):
                    bpy.ops.bw.compose('INVOKE_DEFAULT')
                    clicked=True
        editor=next(iter(inline_input.EDITORS.values()),None)
        record={'version':bpy.app.version_string,'addon':blend_workbench.bl_info['version'],'module':blend_workbench.__file__,
            'native_child':bool(editor),'same_process_parent':bool(editor and inline_input.api()[2].IsWindow(editor['parent'])),
            'input':inline_input.get_text(editor) if editor else '',
            'drafts':[t.as_string() for t in bpy.data.texts if t.get('_bw_native_draft')],
            'received':received,'cube_location':list(bpy.data.objects['Cube'].location),
            'float_notice':[p.get('notice') for p in floating.PANELS.values() if p.get('notice')],
            'modal_operators':[op.bl_idname for op in getattr(window,'modal_operators',[])],
            'areas':[(ar.type,ar.ui_type) for ar in window.screen.areas],
            'canvas_nodes':[n.bl_idname for t in bpy.data.node_groups if t.bl_idname=='BWCanvasTree' for n in t.nodes],
            'status':a.R.status,'network_generation_calls':0}
        if (out/'snapshot.request').exists():
            with bpy.context.temp_override(window=window):bpy.ops.screen.screenshot(filepath=str(out/'layout.png'))
            (out/'snapshot.request').unlink()
        (out/'live.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
        marker=out/'canvas.request'
        if marker.exists() and not record['canvas_nodes']:
            with bpy.context.temp_override(window=window,area=area,region=next(r for r in area.regions if r.type=='WINDOW')):bpy.ops.bw.canvas_open()
        if (out/'finish.request').exists() or time.monotonic()-start>1200:
            hwnd=editor['hwnd'] if editor else None
            agent.start=original;floating.close_all()
            record['native_child_destroyed']=not hwnd or not inline_input.api()[2].IsWindow(hwnd)
            record['no_network_generation']=not generation.ENGINE or not generation.ENGINE.jobs
            (out/'result.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
            bpy.ops.wm.quit_blender();return None
    except Exception:
        (out/'error.txt').write_text(traceback.format_exc(),encoding='utf-8');return None
    return .5

bpy.app.timers.register(setup,first_interval=1.5)
