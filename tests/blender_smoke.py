"""Run in an isolated factory-startup Blender; remote providers are mocked."""
from pathlib import Path
import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import bpy
import addon_utils

ROOT = Path(__file__).resolve().parents[1]
assert os.environ.get('BLENDER_USER_RESOURCES'), 'Set isolated BLENDER_USER_RESOURCES before running this test.'
sys.path.insert(0, str(ROOT))
assert addon_utils.enable('blend_workbench', default_set=True, persistent=False)
from blend_workbench import addon, sessions
from blend_workbench.host import WorkbenchHost

checks = []
def check(name, condition):
    if not condition:
        raise AssertionError(name)
    checks.append(name)

def wait_job():
    deadline = time.monotonic() + 5
    while addon.R.busy and time.monotonic() < deadline:
        addon.tick()
        time.sleep(.01)
    addon.tick()
    assert not addon.R.busy, addon.R.status

def proposal(code, reply='Fixture proposal'):
    record = addon.current_session(bpy.context, create=True)
    snapshot = addon.scene_snapshot(bpy.context)
    meta = {'scene': addon.scene_key(bpy.context), 'session': record['id'], 'prompt': 'Fixture',
            'fingerprint': sessions.digest(snapshot), 'scope': 'ALL', 'limit': 100,
            'skills': ['fixture'], 'secrets': [], 'provider': 'CODEX', 'model': 'fixture'}
    addon.install_proposal(bpy.context, {'reply': reply, 'code': code}, meta)
    return addon.current_proposal(bpy.context)

addon.tick()
check('registration completes outside restricted context', addon.R.initialized)
check('preferences', 'blend_workbench' in bpy.context.preferences.addons)
check('timer', bpy.app.timers.is_registered(addon.tick))
check('skills', len(addon.R.skill_items) == 7)
p = addon.prefs()
p.backup = False
state = bpy.context.window_manager.bw_state
original_scene = bpy.context.scene
original_scene.name = 'BW Scene A'
snap = addon.scene_snapshot(bpy.context)
check('scene summary counts', snap['object_count'] == 3)
check('world bbox present', 'bounds_world' in snap['objects'][0])
check('selected scope', addon.scene_snapshot(bpy.context, 'SELECTED')['included'] == 1)
bpy.ops.object.select_all(action='DESELECT')
check('empty selection never falls back to full scene', addon.scene_snapshot(bpy.context, 'SELECTED')['objects'] == [])
bpy.data.objects['Cube'].select_set(True)
bpy.context.view_layer.objects.active = bpy.data.objects['Cube']
child = bpy.data.objects.new('BW Child', None)
original_scene.collection.objects.link(child)
child.parent = bpy.data.objects['Cube']
check('selection includes children', addon.scene_snapshot(bpy.context, 'SELECTED')['included'] == 2)
check('bounded context', addon.scene_snapshot(bpy.context, 'ALL', 2)['truncated'])
material = bpy.data.materials.new('BW Material')
material.use_nodes = True
bpy.data.objects['Cube'].data.materials.append(material)
snap = addon.scene_snapshot(bpy.context)
check('material node sockets included', any(m['name'] == material.name and m['nodes'] for m in snap['materials']))
a = addon.current_session(bpy.context, create=True)
addon.R.store.append(a['id'], 'user', 'Scene A session')
addon.persist_store()
proposal('print("Scene A proposal")')
scene_b = bpy.data.scenes.new('BW Scene B')
bpy.context.window.scene = scene_b
addon.tick()
check('different scene hides previous proposal', addon.current_proposal(bpy.context) is None)
check('different scene has no leaked history', addon.current_session(bpy.context) is None)
b = addon.current_session(bpy.context, create=True)
addon.R.store.append(b['id'], 'user', 'Scene B session')
bpy.context.window.scene = original_scene
addon.tick()
check('switch back restores pending proposal', addon.current_proposal(bpy.context) is not None)
copied = original_scene.copy()
addon.ensure_scenes()
check('duplicate scene gets independent identity', copied[addon.SCENE_ID] != original_scene[addon.SCENE_ID])
bpy.data.scenes.remove(copied)

bpy.ops.bw.session(action='NEW')
second = addon.current_session(bpy.context)
check('new conversation retains old', second['id'] != a['id'] and a['id'] in addon.R.store.sessions)
state.selected_session = a['id']
bpy.ops.bw.session(action='SWITCH')
check('switch conversation', addon.current_session(bpy.context)['id'] == a['id'])
chosen = state.selected_session
addon.R.store.append(second['id'], 'user', 'New title for second session')
addon.refresh_choices()
check('enum selection survives label/order changes', state.selected_session == chosen)

before = set(original_scene.objects.keys())
code = 'import bpy\nbpy.ops.mesh.primitive_uv_sphere_add(location=(3,0,1))\nbpy.context.object.name="BW_Smoke"\nprint("created smoke")'
prop = proposal(code)
result = bpy.ops.bw.apply(confirmed=False)
check('confirmation blocks execution', result == {'CANCELLED'} and 'BW_Smoke' not in bpy.data.objects)
bpy.data.objects['Cube'].location.x += 1
result = bpy.ops.bw.apply(confirmed=True)
check('changed scene blocked without reapproval', result == {'CANCELLED'} and 'BW_Smoke' not in bpy.data.objects)
bpy.ops.bw.apply(confirmed=True, accept_changed=True)
check('approved execution', 'BW_Smoke' in original_scene.objects)
check('existing scene preserved', before.issubset(original_scene.objects.keys()))
check('applied proposal consumed', addon.current_proposal(bpy.context) is None)
receipt = a['receipts'][-1]
check('execution receipt includes changes', receipt['state'] == 'applied' and 'BW_Smoke' in receipt['diff']['added'])
check('execution output fed into history', 'created smoke' in a['messages'][-1]['content'])
check('execution time and hash', receipt['duration'] >= 0 and len(receipt['code_hash']) == 64)
journal_root = Path(bpy.utils.user_resource('DATAFILES', path='blend_workbench/journal'))
check('durable receipt journal', any(journal_root.glob('*.jsonl')))

proposal('import bpy\nobj=bpy.data.objects.new("BW_Partial",None)\nbpy.context.scene.collection.objects.link(obj)\nraise RuntimeError("expected smoke failure")')
bpy.ops.bw.apply(confirmed=True)
check('partial failure captured', 'BW_Partial' in original_scene.objects and a['receipts'][-1]['state'] == 'failed')
check('failed proposal also consumed', addon.current_proposal(bpy.context) is None)
check('repair available with exact error', addon.BW_OT_repair.poll(bpy.context) and 'expected smoke failure' in addon.R.failures[a['id']]['error'])
with patch('blend_workbench.providers.generate', return_value={'reply': 'repair proposal', 'code': 'print("repair ready")'}) as generate:
    bpy.ops.bw.repair()
    wait_job()
    check('repair receives error and code', 'expected smoke failure' in generate.call_args.args[1] and 'BW_Partial' in generate.call_args.args[1])
    check('repair remains proposal, not auto executed', addon.current_proposal(bpy.context) is not None and a['receipts'][-1]['state'] == 'failed')
proposal('if:')
bpy.ops.bw.apply(confirmed=True)
check('edited syntax failure has no scene effects', a['receipts'][-1]['state'] == 'failed_no_effect')
proposal('print("pending")')
addon.on_undo(None)
check('undo invalidates pending proposal', not addon.R.proposals)

# Provider profiles retain separate endpoints and never store temporary keys.
p.provider = 'CHAT'
p.chat_url, p.chat_model, p.chat_key_env = 'http://127.0.0.1:11434/v1', 'local-fixture', 'BW_TEST_NO_KEY'
state.api_key = 'temporary-api-value'
state.profile_name = 'Local fixture'
bpy.ops.bw.profile(action='SAVE')
p.provider = 'ANTHROPIC'
p.anthropic_model = 'fixture-anthropic'
check('provider switch clears temporary secret', state.api_key == '')
check('provider endpoint isolated', p.anthropic_url == 'https://api.anthropic.com/v1' and p.chat_model == 'local-fixture')
state.selected_profile = '0'
bpy.ops.bw.profile(action='LOAD')
check('profile load restores correct provider and model', p.provider == 'CHAT' and p.chat_model == 'local-fixture')
check('profile excludes key property', 'key' not in p.profiles[0].bl_rna.properties and not state.api_key)

# Asynchronous answers are committed to their originating conversation, not the visible scene.
def delayed(*args, **kwargs):
    time.sleep(.08)
    return {'reply': 'originating conversation', 'code': 'print("origin")'}
with patch('blend_workbench.providers.generate', side_effect=delayed):
    addon.start_request(bpy.context, 'asynchronous fixture')
    bpy.context.window.scene = scene_b
    wait_job()
    check('background answer not applied to visible scene', addon.current_proposal(bpy.context) is None)
    check('background answer routed to original session', 'originating conversation' in addon.R.store.sessions[a['id']]['messages'][-1]['content'])
bpy.context.window.scene = original_scene
addon.tick()
check('background answer available on return', addon.current_proposal(bpy.context) is not None)

with patch('blend_workbench.providers.generate', side_effect=delayed):
    addon.start_request(bpy.context, 'cancelled fixture')
    bpy.ops.bw.cancel()
    time.sleep(.15)
    addon.tick()
    check('cancelled late answer discarded', addon.current_proposal(bpy.context) is None and not addon.R.busy)

with patch('blend_workbench.providers.list_models', return_value=[{'id': 'old', 'name': 'Old profile'}]):
    bpy.ops.bw.models()
    p.provider = 'CODEX'
    wait_job()
    check('stale model list discarded after provider switch', addon.R.models == [])
with patch('blend_workbench.providers.check_cli', return_value={'status': 'fixture authenticated'}) as detect:
    bpy.ops.bw.detect()
    wait_job()
    check('connection detection only tests selected provider', detect.call_count == 1 and detect.call_args.args[0] == 'codex')

# Native panel draw branches are checked against Blender RNA and icon enums.
icons = {i.identifier for i in bpy.types.UILayout.bl_rna.functions['label'].parameters['icon'].enum_items}
class Layout:
    def label(self, **kw):
        if 'icon' in kw:
            assert kw['icon'] in icons, kw['icon']
    def prop(self, obj, name, **kw):
        getattr(obj, name)
    def row(self, **kw):
        return Layout()
    def box(self):
        return Layout()
    def separator(self):
        pass
    def operator(self, name, **kw):
        if 'icon' in kw:
            assert kw['icon'] in icons, kw['icon']
        assert hasattr(getattr(bpy.ops, name.split('.')[0]), name.split('.')[1]), name
        return SimpleNamespace()
proposal('print("panel fixture")')
for provider in [v[0] for v in addon.PROVIDERS]:
    p.provider = provider
    for tab in ('CHAT', 'WORKFLOW', 'TASKS', 'TRIPO', 'SKILLS', 'SETTINGS'):
        state.tab = tab
        addon.BW_PT_panel.draw(SimpleNamespace(layout=Layout()), bpy.context)
check('all panels and provider branches use valid RNA/icons', True)

class FakeConnection:
    def __init__(self):
        import threading
        self.downloads = []
        self.download_lock = threading.Lock()
    def workbench_html(self):
        return '<html><head></head><body>Local test</body></html>'
    def call(self, *args, **kwargs):
        return {}

with tempfile.TemporaryDirectory(prefix='bw-v02-smoke-') as temp:
    library = Path(temp) / 'library.blend'
    bpy.data.libraries.write(str(library), {scene_b})
    with bpy.data.libraries.load(str(library), link=True) as (source, target):
        target.scenes = [scene_b.name]
    linked = target.scenes[0]
    original_id = linked.get(addon.SCENE_ID)
    addon.ensure_scenes()
    check('linked scene identity without library mutation', bool(addon.scene_uid(linked)) and linked.get(addon.SCENE_ID) == original_id)
    bpy.data.scenes.remove(linked)
    path = Path(temp) / 'fixture.glb'
    bpy.ops.object.select_all(action='DESELECT')
    obj = bpy.data.objects['BW_Smoke']
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(filepath=str(path), export_format='GLB', use_selection=True)
    target = addon.scene_key(bpy.context)
    connection = FakeConnection()
    connection.downloads.append(str(path))
    def on_import(path, rid):
        addon.R.queue.put((0, 'IMPORT', path, {'host': host, 'receipt': rid, 'scene': target, 'label': 'BW Scene A'}, None))
    host = WorkbenchHost(connection, on_import, target_label='BW Scene A')
    try:
        n = len(original_scene.objects)
        receipt = host.request_import(str(path))
        addon.tick()
        check('Tripo actual import receipt succeeds', host.imports[receipt['id']]['state'] == 'succeeded')
        check('glb adds objects', len(original_scene.objects) > n)
        check('import creates collection', any(c.name.startswith('Tripo · fixture') for c in bpy.data.collections))
        n = len(original_scene.objects)
        host.request_import(str(path))
        addon.tick()
        check('duplicate import does not create objects', len(original_scene.objects) == n)
        bpy.ops.bw.import_download(filepath=str(path), receipt_id=receipt['id'])
        check('operator receipt prevents repeated import', len(original_scene.objects) == n)
        another = Path(temp) / 'second.glb'
        another.write_bytes(path.read_bytes())
        bpy.context.window.scene = scene_b
        receipt = host.request_import(str(another))
        addon.tick()
        check('import refuses wrong scene without side effects', host.imports[receipt['id']]['state'] == 'blocked' and len(scene_b.objects) == 0)
        bpy.context.window.scene = original_scene
        receipt = host.request_import(str(another))
        addon.tick()
        check('scene-blocked import can retry on original scene', host.imports[receipt['id']]['state'] == 'succeeded')
    finally:
        host.close()

    p.backup = True
    proposal('print("backup smoke")')
    previous_filepath = bpy.data.filepath
    bpy.ops.bw.apply(confirmed=True)
    check('execution backup exists', bool(addon.R.last_backup) and Path(addon.R.last_backup).is_file())
    check('backup does not redirect project path', bpy.data.filepath == previous_filepath)
    check('backup recorded in receipt', a['receipts'][-1]['backup'] == addon.R.last_backup)
    proposal('bpy.data.objects.new("SHOULD_NOT_RUN_ON_LOAD", None)')
    session_id, document = a['id'], addon.R.store.document
    state.api_key = 'test-session-only-value'
    file = Path(temp) / 'check.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(file))
    bpy.ops.wm.open_mainfile(filepath=str(file))
    check('temporary key not persisted', bpy.context.window_manager.bw_state.api_key == '')
    check('session restored on file load', addon.current_session(bpy.context)['id'] == session_id)
    check('document identity persists', addon.R.store.document == document)
    check('history and execution receipts persist', len(addon.current_session(bpy.context)['receipts']) >= 4)
    check('file load never restores executable proposal', not addon.R.proposals and 'SHOULD_NOT_RUN_ON_LOAD' not in bpy.data.objects)
    check('keys absent from saved sessions', 'test-session-only-value' not in bpy.data.texts[addon.STORE_TEXT].as_string())

# Corrupt data is preserved instead of being overwritten or executed.
old_record_count = len(addon.R.store.sessions)
addon.put_text(addon.STORE_TEXT, '{corrupt fixture')
addon.load_store()
check('malformed store archived for recovery', any(t.name.startswith('.BW Sessions.recovery.') for t in bpy.data.texts))
check('malformed store produces empty data store', len(addon.R.store.sessions) == 0)
addon_utils.disable('blend_workbench', default_set=True)
check('unregister', not hasattr(bpy.types.WindowManager, 'bw_state'))
assert addon_utils.enable('blend_workbench', default_set=True)
addon.tick()
check('reenable', addon.R.initialized)
check('single load and save handler', bpy.app.handlers.load_post.count(addon.on_load) == 1 and bpy.app.handlers.save_pre.count(addon.on_save) == 1)
check('single undo handler', bpy.app.handlers.undo_post.count(addon.on_undo) == 1)
p = addon.prefs()
p.provider = 'CHAT'
p.migrated = False
p.base_url, p.api_model, p.key_env = 'https://legacy.example/v1', 'legacy-model', 'LEGACY_ENV'
addon_utils.disable('blend_workbench', default_set=False)
assert addon_utils.enable('blend_workbench', default_set=False)
addon.tick()
p = addon.prefs()
check('legacy API configuration migrates', p.chat_url == 'https://legacy.example/v1' and p.chat_model == 'legacy-model' and p.chat_key_env == 'LEGACY_ENV')
check('API migration does not overwrite other providers', p.responses_url == 'https://api.openai.com/v1')
report = {'version': '0.4.0', 'blender': bpy.app.version_string, 'passed': len(checks), 'checks': checks}
out = ROOT / 'test-results'
out.mkdir(exist_ok=True)
(out / 'blender-v0.4.0.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
print('BLEND_WORKBENCH_SMOKE', json.dumps(report))
addon_utils.disable('blend_workbench', default_set=True)
