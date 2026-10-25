"""Regression fixtures for actual Blender components. No online providers."""
import base64,json,tempfile,threading
from pathlib import Path
import bpy
from blend_workbench import canvas,generation,inline_input,native_chat
from blend_workbench.core import WorkbenchError

PNG=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAAGklEQVR4nGN48OLDf0oww6gBowaMGjBcDAAA+rW3LuPej24AAAAASUVORK5CYII=')


def input_checks(ck,context,panel,editor,rec,out):
    u=inline_input.api()[2];rect=panel.pop('input_rect')
    value='保留未发送的草稿\n中文与 emoji 🍮'
    u.SetWindowTextW(editor['hwnd'],value.replace('\n','\r\n'))
    inline_input.pump()
    ck('tiny_viewport_hides_native_child',not u.IsWindowVisible(editor['hwnd']))
    ck('hidden_input_preserves_unsent_draft',native_chat.draft_for(rec).as_string()==value)
    panel['input_rect']=rect;inline_input.focus(context,panel)
    ck('return_to_input_keeps_draft',inline_input.get_text(editor)==value)
    from blend_workbench.attachments import load
    original_images=rec.get('images',[]);expanded=panel['expanded']
    with tempfile.TemporaryDirectory(prefix='bw-layout-') as folder:
        path=Path(folder)/'layout.png';path.write_bytes(PNG);item=load(str(path))
        try:
            rec['images']=[dict(item,label=f'Local UI fixture {i}') for i in range(3)]
            panel['expanded']=False;u.SetFocus(editor['parent'])
            with bpy.context.temp_override(window=context.window):
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP',iterations=2)
                bpy.ops.screen.screenshot(filepath=str(out/'native-chat-layout.png'))
            x,y,w,h=panel['input_rect'];px,py,pw,ph=panel['hit']
            ck('three_attachments_keep_input_inside_panel',x>=px and x+w<=px+pw and y>=py and y+h<=py+ph)
        finally:rec['images']=original_images;panel['expanded']=expanded
    native_chat.draft_for(rec).clear();inline_input.flush()


def canvas_checks(ck,tree,out):
    text=tree.nodes.new('BWCanvasGenerator');text.kind='TEXT';text.job_id='qa-recover';text.prompt='recipe'
    record={'kind':'TEXT','status':'COMPLETE','text':'实际保存的测试文本','files':[]}
    text.record=json.dumps(record,ensure_ascii=False)
    generation.deliver(tree,text,record)
    result=next(n for n in tree.nodes if n.bl_idname=='BWCanvasText' and n.result_id==text.job_id)
    result.location=(1500,1200);generation.deliver(tree,text,record)
    ck('restoring_preserves_existing_card_position',tuple(result.location)==(1500,1200))
    tree.nodes.remove(result);generation.deliver(tree,text,record)
    ck('deleted_result_recovers_without_generation',sum(getattr(n,'result_id','')==text.job_id for n in tree.nodes)==1)
    clone=tree.copy()
    try:
        copy=clone.nodes[text.name]
        ck('duplicated_recipe_drops_task_identity',not copy.job_id and not copy.record and copy.prompt=='recipe')
    finally:bpy.data.node_groups.remove(clone)
    with tempfile.TemporaryDirectory(prefix='bw-audit-') as folder:
        folder=Path(folder);source=folder/'website-result.png';source.write_bytes(PNG)
        image=tree.nodes.new('BWCanvasGenerator');image.kind='IMAGE';image.provider='RUNNINGHUB';image.job_id='qa-atomic'
        before=len(tree.nodes);limit=canvas.MAX_NODES;canvas.MAX_NODES=before+1
        try:
            try:generation.deliver(tree,image,{'kind':'IMAGE','files':[str(source),str(source)]})
            except WorkbenchError:pass
            else:raise AssertionError('Expected a capacity error')
            ck('full_canvas_has_no_partial_duplicate_outputs',len(tree.nodes)==before)
        finally:canvas.MAX_NODES=limit
        engine=generation.Engine(folder/'jobs');previous=generation.ENGINE;generation.ENGINE=engine
        try:
            old={'id':'qa-old-web','provider':'RUNNINGHUB','kind':'IMAGE','cancel':threading.Event(),'status':'RUNNING','files':[]}
            engine.jobs[old['id']]=old;image.job_id=old['id'];image.record=json.dumps({k:v for k,v in old.items() if k!='cancel'})
            result=bpy.ops.bw.canvas_receive(tree_name=tree.name,node_name=image.name,filepath=str(source))
            ck('manual_receipt_uses_a_new_identity',result=={'FINISHED'} and image.job_id!=old['id'] and old['cancel'].is_set())
            engine.events.put((old['id'],{'status':'RUNNING','files':[]}))
            generation.pump();received=generation.read_record(image)
            ck('late_old_events_do_not_replace_received_result',received['status']=='COMPLETE' and received.get('received_locally'))
            source.unlink()
            ck('received_download_has_a_managed_copy',Path(received['files'][0]).is_file() and Path(received['files'][0]).parent.parent==engine.root)
            stream={'id':'qa-stream','cancel':threading.Event(),'status':'QUEUED'}
            for n in range(100):engine.update(stream,'RUNNING',f'token-{n}')
            engine.update(stream,'COMPLETE','finished',text='final response',files=[])
            ck('stream_updates_coalesced_final_saved',engine.events.qsize()<10 and json.loads((engine.folder(stream['id'])/'record.json').read_text(encoding='utf-8'))['text']=='final response')
            engine.update(stream,'STOPPED','stale');ck('completed_result_rejects_late_status',stream['status']=='COMPLETE')
        finally:
            engine.close();generation.ENGINE=previous
