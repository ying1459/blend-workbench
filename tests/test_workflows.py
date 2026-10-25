"""No external accounts, provider calls, or generation credits are used."""
import json
from pathlib import Path
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_workbench import providers, sessions
from blend_workbench.core import WorkbenchError
from blend_workbench.host import WorkbenchHost
from test_core import FakeConnection


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.store = sessions.SessionStore()
        self.record = self.store.new('scene-a')
        self.sid = self.record['id']

    def test_round_trip_and_scene_isolation(self):
        self.store.append(self.sid, 'user', '制作玻璃材质')
        self.store.new('scene-b')
        restored = sessions.SessionStore.loads(self.store.dumps())
        self.assertEqual(restored.current('scene-a')['title'], '制作玻璃材质')
        self.assertEqual(restored.current('scene-b')['messages'], [])

    def test_switch_rejects_wrong_scene(self):
        with self.assertRaises(WorkbenchError):
            self.store.select('scene-b', self.sid)

    def test_new_session_retains_history(self):
        self.store.append(self.sid, 'user', 'first')
        second = self.store.new('scene-a')
        self.assertEqual(self.store.sessions[self.sid]['messages'][0]['content'], 'first')
        self.assertNotEqual(self.store.current('scene-a')['id'], self.sid)
        self.store.select('scene-a', self.sid)
        self.assertEqual(self.store.current('scene-a')['id'], self.sid)

    def test_load_is_data_only_and_no_proposal(self):
        self.store.append(self.sid, 'assistant', 'import os; os.remove("not-executed")')
        restored = sessions.SessionStore.loads(self.store.dumps())
        self.assertNotIn('proposal', restored.sessions[self.sid])
        self.assertIn('os.remove', restored.sessions[self.sid]['messages'][0]['content'])

    def test_receipt_update_is_idempotent(self):
        self.store.receipt(self.sid, {'id': 'op', 'state': 'running'})
        self.store.receipt(self.sid, {'id': 'op', 'state': 'applied', 'output': 'ok'})
        self.assertEqual(len(self.record['receipts']), 1)
        self.assertEqual(self.record['receipts'][0]['state'], 'applied')

    def test_crashed_receipt_becomes_unknown(self):
        self.store.receipt(self.sid, {'id': 'op', 'state': 'running'})
        restored = sessions.SessionStore.loads(self.store.dumps())
        self.assertEqual(restored.current('scene-a')['receipts'][0]['state'], 'unknown')

    def test_known_secret_redaction_and_config_allowlist(self):
        secret = 'session-value-"sensitive"'
        self.store.append(self.sid, 'user', 'key=' + secret, [secret])
        self.store.receipt(self.sid, {'id': 'op', 'state': 'failed', 'output': secret, 'key': secret}, [secret])
        raw = self.store.dumps()
        self.assertNotIn('sensitive', raw)
        self.assertNotIn('"key":', raw)

    def test_malformed_data_rejected(self):
        for raw in ['{}', '[]', '{"version":9}', 'not json']:
            with self.assertRaises(WorkbenchError):
                sessions.SessionStore.loads(raw)

    def test_malformed_receipt_rejected(self):
        data = json.loads(self.store.dumps())
        data['sessions'][self.sid]['receipts'] = [{'id': 'x', 'state': 'failed', 'error': ['bad']}]
        with self.assertRaises(WorkbenchError):
            sessions.SessionStore.loads(json.dumps(data))

    def test_bounded_messages(self):
        for i in range(140):
            self.store.append(self.sid, 'user', str(i))
        self.assertEqual(len(self.record['messages']), 120)
        self.assertEqual(self.record['messages'][0]['content'], '20')

    def test_structural_diff(self):
        before = {'object_count': 2, 'objects': [{'name': 'A', 'x': 1}, {'name': 'B'}]}
        after = {'object_count': 2, 'objects': [{'name': 'A', 'x': 2}, {'name': 'C'}]}
        delta = sessions.scene_diff(before, after)
        self.assertEqual((delta['added'], delta['removed'], delta['changed']), (['C'], ['B'], ['A']))

    def test_hash_independent_of_mapping_order(self):
        self.assertEqual(sessions.digest({'a': 1, 'b': 2}), sessions.digest({'b': 2, 'a': 1}))

    def test_prompt_history_budget(self):
        history = [{'role': 'user', 'content': 'x' * 64000} for _ in range(12)]
        history.append({'role': 'system', 'content': 'latest observed receipt'})
        text = providers.prompt_text('request', {}, history)
        self.assertLess(len(text), 51000)
        self.assertIn('latest observed receipt', text)

    @patch('blend_workbench.providers.http_json')
    def test_api_timeout_matches_setting(self, http):
        http.return_value = {'choices': [{'message': {'content': '{"reply":"ok","code":""}'}}]}
        providers.api_generate({'provider': 'CHAT', 'model': 'm', 'base_url': 'http://localhost/v1', 'timeout': 77}, 'p')
        self.assertEqual(http.call_args.kwargs['timeout'], 77)


class ImportReceiptTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.host = WorkbenchHost(FakeConnection(), lambda path, rid: self.calls.append((path, rid)), target_label='Scene A')
    def tearDown(self):
        self.host.close()

    def test_duplicate_requests_share_receipt(self):
        a = self.host.request_import('fixture.glb')
        b = self.host.request_import('fixture.glb')
        self.assertEqual(a['id'], b['id'])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(a['state'], 'queued')

    def test_concurrent_double_click(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            receipts = list(executor.map(lambda _: self.host.request_import('fixture.glb'), range(16)))
        self.assertEqual(len({r['id'] for r in receipts}), 1)
        self.assertEqual(len(self.calls), 1)

    def test_success_requires_blender_receipt(self):
        a = self.host.request_import('fixture.glb')
        self.host.finish_import(a['id'], 'running', 'importing')
        self.host.finish_import(a['id'], 'succeeded', 'Imported 3 objects')
        b = self.host.request_import('fixture.glb')
        self.assertEqual(b['message'], 'Imported 3 objects')
        self.assertEqual(b['state'], 'succeeded')
        self.assertEqual(len(self.calls), 1)

    def test_failed_partial_import_not_repeated(self):
        a = self.host.request_import('fixture.glb')
        self.host.finish_import(a['id'], 'failed', 'Partial effect; inspect scene')
        self.assertEqual(self.host.request_import('fixture.glb')['id'], a['id'])

    def test_scene_block_can_retry(self):
        a = self.host.request_import('fixture.glb')
        self.host.finish_import(a['id'], 'blocked', 'Switch scene')
        b = self.host.request_import('fixture.glb')
        self.assertNotEqual(a['id'], b['id'])
        self.assertEqual(len(self.calls), 2)

    def test_terminal_receipt_immutable(self):
        a = self.host.request_import('fixture.glb')
        self.host.finish_import(a['id'], 'succeeded', 'done')
        self.host.finish_import(a['id'], 'running', 'late event')
        self.assertEqual(self.host.imports[a['id']]['state'], 'succeeded')


if __name__ == '__main__':
    unittest.main(verbosity=2)
