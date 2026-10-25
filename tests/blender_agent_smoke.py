"""Real Blender agent state machine and recovery; transport/GPU pixels are fixtures here."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch
import bpy
import addon_utils

ROOT=Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES')
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
assert addon_utils.enable('blend_workbench',default_set=True,persistent=False)
from blend_workbench import addon as a, agent, agent_data, providers, vision, sessions, workflow as wf
from blend_workbench.core import WorkbenchError
from test_vision_stream import png_fixture

out=ROOT/'test-results'/('agent-smoke-'+'.'.join(map(str,bpy.app.version[:2])))
out.mkdir(exist_ok=True)
checks=[]; calls=[]; capture_count=0
def check(name,value):
    assert value,name+' :: '+a.R.status
    checks.append(name)
def capture(context):
    global capture_count
    assert threading.current_thread() is threading.main_thread()
    capture_count+=1
    path=out/f'capture-{capture_count}.png';path.write_bytes(png_fixture(30+capture_count,32))
    im=vision.add_file(path,kind='viewport',label='测试像素');return im
def wait(timeout=15):
    end=time.monotonic()+timeout
    while a.R.busy and time.monotonic()<end:
        a.tick();time.sleep(.015)
    assert not a.R.busy,a.R.status
def new():
    bpy.ops.bw.session(action='NEW');return a.current_session(bpy.context)
def send():
    bpy.context.window_manager.bw_state.prompt='做一个布丁白模'
    check('Send operator starts without dialog '+str(len(checks)),bpy.ops.bw.send()=={'FINISHED'})
def success(config,prompt,cancel=None,images=(),on_event=None):
    calls.append({'prompt':prompt,'images':copy.deepcopy(images)})
    assert threading.current_thread() is not threading.main_thread()
    assert config['_schema']==agent_data.SCHEMA
    if on_event:on_event({'reply':'生成可见操作', 'code_chars':20,'events':1,'received':30})
    if len(calls)==1:
        return {'reply':'创建主体','title':'创建主体','action':'execute','code':"bpy.ops.mesh.primitive_cube_add()\nbpy.context.object.name='AgentBlock'\nraise ValueError('intentional fixture error')"}
    if len(calls)==2:
        assert 'intentional fixture error' in prompt and 'AgentBlock' in prompt
        return {'reply':'根据实际错误接续已有主体','title':'修复主体','action':'execute','code':"bpy.data.objects['AgentBlock'].scale=(.8,.8,1.2)\nprint('repair applied')"}
    assert 'repair applied' in prompt and images and images[-1]['data']
    return {'reply':'检查执行后图后结束测试','title':'检查结束','action':'finish','code':''}

a.tick();a.prefs().backup=False
bpy.context.window_manager.bw_state.selected_skill='NONE'
original=out/'original.blend';bpy.ops.wm.save_as_mainfile(filepath=str(original),check_existing=False)
original_hash=hashlib.sha256(original.read_bytes()).hexdigest()
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=success):
    send();wait()
rec=a.current_session(bpy.context);run=rec['agent_runs'][-1]
check('automatic runtime finished',run['state']=='complete' and a.R.agent is None)
check('real scene mutated without apply confirmation',bpy.data.objects['AgentBlock'].scale.z>1.19)
check('execution error automatically repaired',run['errors']==1 and len(calls)==3)
check('actual partial scene included in repair request','AgentBlock' in calls[1]['prompt'])
check('each action has checkpoint despite legacy backup off',all(s['attempts'][0]['checkpoint'] for s in run['steps']))
check('each action has postexecution capture',all(s['attempts'][0]['captures'] for s in run['steps']))
check('final answer requires observed screenshot',run['visual_checked'])
check('public operation timeline complete',{'observe','generating','executing','error','executed','screenshot','checking','complete'} <= {e['kind'] for e in run['events']})
check('no manual proposal or authorization leaked',not a.R.proposals)
check('saved agent does not contain live grant','grant' not in a.R.store.dumps())
check('original project never overwritten',hashlib.sha256(original.read_bytes()).hexdigest()==original_hash)
sid,runid,stepid=rec['id'],run['id'],run['steps'][0]['id']
afterid=run['steps'][-1]['attempts'][0]['captures'][-1]['images'][0]['id']
bpy.ops.mesh.primitive_cube_add();bpy.context.object.name='ManualAfterAgent'
agent.rollback(bpy.context,runid,stepid)
restored=a.R.store.sessions[sid]['agent_runs'][0]
check('rollback restores full project scene','AgentBlock' not in bpy.data.objects and 'ManualAfterAgent' not in bpy.data.objects)
check('rollback uses new file',Path(bpy.data.filepath)!=original)
check('rollback original hash untouched',hashlib.sha256(original.read_bytes()).hexdigest()==original_hash)
check('rollback retains visual audit',bool(vision.find_image(afterid)))
check('rollback invalidates later executed attempts',all(at['undone'] for s in restored['steps'] for at in s['attempts']))
check('rollback never resumes agent',a.R.agent is None and not a.R.busy)

release=threading.Event();entered=threading.Event()
def late(config,prompt,cancel=None,images=(),on_event=None):
    entered.set();release.wait(4)
    return {'reply':'late','action':'execute','title':'Late','code':"bpy.ops.mesh.primitive_cube_add()\nbpy.context.object.name='MustNotExist'"}
new()
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=late):
    send();a.tick();assert entered.wait(3)
    bpy.ops.bw.cancel();release.set();time.sleep(.15);a.tick()
check('cancel drops late complete code','MustNotExist' not in bpy.data.objects and a.R.agent is None)
check('cancel persisted visibly',a.current_session(bpy.context)['agent_runs'][-1]['phase']=='paused')

new();release.clear();entered.clear()
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=late):
    send();a.tick();assert entered.wait(3)
    bpy.data.objects['Cube'].location.x+=.123
    release.set();wait()
check('manual scene changes block stale automatic edit','MustNotExist' not in bpy.data.objects and a.R.agent is None)

new()
def single(*args,**kwargs):return {'reply':'create','action':'execute','title':'创建','code':"bpy.ops.mesh.primitive_cube_add()\nbpy.context.object.name='MustNotExist'"}
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=single):
    send()
    end=time.monotonic()+4
    while not (a.R.agent or {}).get('pending') and time.monotonic()<end:a.tick();time.sleep(.01)
    check('whole action queued before execution',bool(a.R.agent['pending']) and 'MustNotExist' not in bpy.data.objects)
    nonce=a.R.agent['pending']['nonce'];bpy.ops.bw.cancel();a.tick()
    check('queued action stop revokes permission',bpy.ops.bw.agent_execute(nonce=nonce)=={'CANCELLED'} and 'MustNotExist' not in bpy.data.objects)

new(); request_count=[]
def counted(*args,**kwargs):request_count.append(1);return single()
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=counted),patch('blend_workbench.checkpoints.Checkpoints.create',side_effect=WorkbenchError('fixture disk full')):
    send();wait()
check('checkpoint failure has no scene effects','MustNotExist' not in bpy.data.objects)
check('checkpoint infrastructure failure not retried',len(request_count)==1 and a.current_session(bpy.context)['agent_runs'][-1]['state']=='paused')

new();release.clear();entered.clear()
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=late):
    send();a.tick();assert entered.wait(3)
    a.prefs().codex_model='changed-mid-request'
    release.set();wait()
check('changing selected model pauses previous run','MustNotExist' not in bpy.data.objects and a.R.agent is None)
a.prefs().codex_model=''

new()
def broken(*args,**kwargs):return {'reply':'bad','action':'execute','title':'错误操作','code':'import os'}
with patch.object(vision,'capture',side_effect=capture),patch.object(providers,'generate',side_effect=broken):
    send();wait()
check('repeated script preflight failure bounded',a.current_session(bpy.context)['agent_runs'][-1]['errors']==3)

report={'blender':bpy.app.version_string,'version':'0.5.0','checks':checks,'passed':len(checks),
        'transport':'mock','viewport':'mock','scene_edits_and_checkpoint_restore':'real'}
(out/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print('AGENT_SMOKE',json.dumps(report,ensure_ascii=True),flush=True)
