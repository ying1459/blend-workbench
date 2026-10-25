"""Read-only baseline audit of the installed workbench in a disposable Blender.

The model response is a fixture (no account request); the Send operator, queue,
conversation, and proposal lifecycle are the installed production implementation.
No proposal is executed and no user preferences or project are opened or saved.
"""
import ast
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

import bpy
import addon_utils

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES'), 'Use an isolated factory-startup profile'
shared = Path(os.environ['BW_SHARED_SCRIPTS']).resolve() / 'addons'
sys.path.insert(0, str(shared))
import blend_workbench
assert Path(blend_workbench.__file__).resolve().parent == shared / 'blend_workbench'
assert addon_utils.enable('blend_workbench', default_set=True, persistent=False)
from blend_workbench import addon as a, providers

a.tick()
state = bpy.context.window_manager.bw_state
state.prompt = '帮我做一个布丁白模'
state.selected_skill = 'NONE'
calls = []


def fixture(config, prompt, cancel=None, images=(), on_event=None):
    calls.append({'provider': config['provider'], 'image_count': len(images),
                  'stream_callback': bool(on_event)})
    if on_event:
        on_event({'reply': '正在生成布丁主体的场景操作。', 'code_chars': 30,
                  'events': 1, 'received': 60})
    return {'reply': '代码将新增布丁主体，保留现有物体。',
            'code': "bpy.ops.mesh.primitive_uv_sphere_add()\nbpy.context.object.name='AuditPudding'"}


before = sorted(o.name for o in bpy.context.scene.objects)
with patch.object(providers, 'generate', side_effect=fixture):
    result = bpy.ops.bw.send()
    deadline = time.monotonic() + 10
    while a.R.busy and time.monotonic() < deadline:
        a.tick()
        time.sleep(.01)
    a.tick()
    assert not a.R.busy
    # Give the event loop extra opportunities: this is not a timing-only observation.
    for _ in range(5):
        a.tick()
        time.sleep(.02)
record = a.current_session(bpy.context)
proposal = a.current_proposal(bpy.context)
after = sorted(o.name for o in bpy.context.scene.objects)
source = (shared / 'blend_workbench' / 'addon.py').read_text(encoding='utf-8')
tree = ast.parse(source)
panel = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'BW_PT_panel')
draw = ast.get_source_segment(source, panel)
chat = draw.split("if state.tab == 'CHAT':", 1)[1].split("elif state.tab == 'WORKFLOW':", 1)[0]
report = {
    'blender': bpy.app.version_string,
    'installed_version': list(blend_workbench.bl_info['version']),
    'module_path': str(Path(blend_workbench.__file__).resolve()),
    'method': 'Real Blender Send operator with mocked model response; no paid requests, no script execution',
    'send_result': sorted(result),
    'objects_before': before, 'objects_after': after,
    'scene_unchanged_after_successful_reply': before == after,
    'pending_code_exists': bool(proposal and proposal['code']),
    'execution_receipt_count': len(record['receipts']),
    'model_request_count': len(calls),
    'status': a.R.status,
    'ui': {
        'recent_message_limit_four': "record['messages'][-4:]" in chat,
        'system_receipts_hidden_in_chat': "if msg['role'] == 'system':" in chat,
        'stream_below_history': chat.index('draw_stream(') > chat.index('show_history'),
        'execution_below_composer': chat.index('draw_proposal(') > chat.index("'bw.send'"),
    },
}
assert report['scene_unchanged_after_successful_reply']
assert report['pending_code_exists'] and report['execution_receipt_count'] == 0
assert all(report['ui'].values())
out = ROOT / 'test-results' / ('mixar-gap-baseline-' + '.'.join(map(str, bpy.app.version[:2])) + '.json')
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('GAP_BASELINE ' + json.dumps(report, ensure_ascii=True), flush=True)
