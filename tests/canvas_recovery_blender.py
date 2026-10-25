"""Actual .blend save/reopen and local-result reconciliation; no account generation."""
import json,os,sys,threading,traceback,uuid
from pathlib import Path
import bpy,addon_utils

ROOT=Path(__file__).resolve().parents[1]
profile=Path(os.environ['BLENDER_USER_RESOURCES']).resolve()
assert profile.is_relative_to((ROOT/'test-results').resolve())
sys.path.insert(0,os.environ.get('BW_PACKAGE_ROOT',str(ROOT)))
out=ROOT/'test-results'/os.environ['BW_UI_LABEL'];out.mkdir(parents=True,exist_ok=True)
checks={};calls=[]
def ck(name,value):
    checks[name]=bool(value);assert value,name
def forbidden(*args,**kwargs):calls.append('remote');raise AssertionError('No account calls in this fixture')
try:
    assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
    import blend_workbench
    from blend_workbench import addon as a,generation as g,canvas,providers,canvas_providers
    from blend_workbench.core import WorkbenchError
    a.tick();providers.generate=forbidden;canvas_providers.codex_image=forbidden;g.Engine.connector=forbidden
    tree=canvas.new_tree(bpy.context);node=next(n for n in tree.nodes if n.bl_idname=='BWCanvasGenerator')
    node.kind='TEXT';node.provider='RUNNINGHUB';node.prompt='local fixture'
    engine=g.get_engine();assert engine.root.resolve().is_relative_to(profile)
    bridge=engine.browser();page={'tab':'qa-page','service':'RUNNINGHUB','url':'https://www.runninghub.ai/workflow/fixture','kinds':['TEXT']}
    bridge.dispatch('/bind',page)
    job=engine.new(node,tree,{},'local fixture',[],{},'')
    ck('new_job_receipt_exists_before_any_timer',g.read_record(node).get('id')==job['id'] and g.read_record(node)['status']=='QUEUED')
    pending=tree.nodes.new('BWCanvasGenerator');pending.kind='TEXT';pending.provider='CLAUDE';pending.job_id=uuid.uuid4().hex
    unfinished={'id':pending.job_id,'session':tree.session_id,'provider':'CLAUDE','kind':'TEXT','cancel':threading.Event(),'status':'QUEUED','files':[]}
    engine.jobs[pending.job_id]=unfinished;pending.record=json.dumps(engine.update(unfinished,'RUNNING','local fixture pending'))
    tree_name,node_name,pending_name=tree.name,node.name,pending.name
    old_file=out/'saved-before-completion.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(old_file),check_existing=False)
    claimed=bridge.dispatch('/poll',page)['job'];scope={'tab':'qa-page','id':job['id'],'lease':claimed['lease']}
    bridge.dispatch('/text',{**scope,'text':'真正保存到本地记录的测试回复'})
    g.pump()
    ck('web_result_applied_in_one_main_thread_pump',g.read_record(node)['status']=='COMPLETE')
    ck('result_card_uses_actual_received_text',any(n.bl_idname=='BWCanvasText' and n.body=='真正保存到本地记录的测试回复' for n in tree.nodes))
    # Queue another web completion and use the actual save handler before any timer.
    second=tree.nodes.new('BWCanvasGenerator');second.kind='TEXT';second.provider='RUNNINGHUB'
    j2=engine.new(second,tree,{},'second local fixture',[],{},'');c2=bridge.dispatch('/poll',page)['job']
    bridge.dispatch('/text',{'tab':'qa-page','id':j2['id'],'lease':c2['lease'],'text':'save boundary'})
    a.on_save(None)
    ck('save_flushes_pending_web_result',g.read_record(second)['status']=='COMPLETE')
    bpy.ops.wm.open_mainfile(filepath=str(old_file),load_ui=False)
    tree=bpy.data.node_groups[tree_name];node=tree.nodes[node_name];pending=tree.nodes[pending_name]
    ck('reopen_reads_newer_local_completion',g.read_record(node)['status']=='COMPLETE' and g.read_record(node)['text']=='真正保存到本地记录的测试回复')
    ck('unfinished_job_reopens_as_needs_action',g.read_record(pending)['status']=='NEEDS_ACTION' and g.read_record(pending).get('detached'))
    ck('reopen_does_not_start_engine_or_account',g.ENGINE is None and not calls)
    result=bpy.ops.bw.canvas_job_action(tree_name=tree.name,node_name=node.name,action='RESTORE')
    ck('explicit_restore_uses_local_result_without_generation',result=={'FINISHED'} and any(n.bl_idname=='BWCanvasText' and n.body=='真正保存到本地记录的测试回复' for n in tree.nodes) and not calls)
    pending.record='[]'
    ck('malformed_node_receipt_is_displayable',g.read_record(pending)['status']=='NEEDS_ACTION')
    # Even a receipt with a remote-looking ID must not turn a non-Tripo sync into generation.
    engine=g.get_engine();cached=engine.folder(pending.job_id)/'record.json';value=json.loads(cached.read_text(encoding='utf-8'));value['task_id']='fixture-not-an-executable-task';cached.write_text(json.dumps(value),encoding='utf-8')
    try:result=bpy.ops.bw.canvas_job_action(tree_name=tree.name,node_name=pending.name,action='SYNC')
    except RuntimeError:result={'CANCELLED'}
    ck('non_tripo_sync_does_not_create_generation',result=={'CANCELLED'} and not calls)
    try:engine.folder('../outside')
    except WorkbenchError:blocked=True
    else:blocked=False
    ck('restored_identifier_cannot_escape_storage',blocked)
    legacy=tree.nodes.new('BWCanvasGenerator');legacy.kind='IMAGE';legacy.provider='RUNNINGHUB';legacy.job_id=uuid.uuid4().hex
    legacy_record={'id':legacy.job_id,'status':'COMPLETE','provider':'RUNNINGHUB','kind':'IMAGE','files':[],'received_locally':True}
    legacy.record=json.dumps(legacy_record);(engine.folder(legacy.job_id)/'record.json').write_text(legacy.record,encoding='utf-8')
    restored=g.restore_local(tree,legacy)
    ck('legacy_saved_completion_survives_unowned_cache',restored['status']=='COMPLETE' and bool(restored.get('local_record_warning')))
    # Read the native-control save boundary fixture when supplied by the GUI check.
    fixture=os.environ.get('BW_DRAFT_FIXTURE')
    if fixture:
        bpy.ops.wm.open_mainfile(filepath=fixture,load_ui=False)
        from blend_workbench import native_chat
        found=[t.as_string() for t in bpy.data.texts if t.get(native_chat.DRAFT)]
        ck('native_last_characters_survive_real_file_reopen','保存前最后一秒的文字：布丁🍮' in found)
    addon_utils.disable('blend_workbench')
except Exception:
    (out/'error.txt').write_text(traceback.format_exc(),encoding='utf-8');print(traceback.format_exc())
finally:
    report={'blender':bpy.app.version_string,'module':blend_workbench.__file__,'version':blend_workbench.bl_info['version'],'checks':checks,'passed':bool(checks) and all(checks.values()) and not (out/'error.txt').exists(),'account_calls':len(calls),'scope':'real local .blend save/reopen; no remote generation'}
    (out/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print('RECOVERY_RESULT',json.dumps(report,ensure_ascii=False))
