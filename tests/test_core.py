import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib import request, error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_workbench import core, providers, skills, tripo
from blend_workbench.host import WorkbenchHost


class CoreTests(unittest.TestCase):
    def test_reply_json(self):
        self.assertEqual(core.parse_reply('```json\n{"reply":"好","code":"print(1)"}\n```')['code'], 'print(1)')

    def test_reply_python(self):
        self.assertEqual(core.parse_reply('提案\n```python\nprint(2)\n```')['code'], 'print(2)')

    def test_plain_chat_is_not_executed(self):
        self.assertEqual(core.parse_reply('Hello')['code'], '')

    def test_reply_invalid_types(self):
        with self.assertRaises(core.WorkbenchError):
            core.parse_reply({'reply': {}, 'code': ''})

    def test_syntax_rejected(self):
        with self.assertRaises(core.WorkbenchError):
            core.parse_reply({'reply': 'bad', 'code': 'if:'})

    def test_redaction(self):
        self.assertNotIn('SECRET', core.redact('Bearer SECRET header SECRET', ['SECRET']))

    def test_cancellable_process(self):
        cancel = threading.Event()
        timer = threading.Timer(0.3, cancel.set)
        timer.start()
        start = time.monotonic()
        with self.assertRaises(core.WorkbenchError):
            core.run_process([sys.executable, '-c', 'import time;time.sleep(30)'], cancel=cancel)
        self.assertLess(time.monotonic() - start, 6)

    def test_process_utf8_stdin(self):
        rc, out, _ = core.run_process([sys.executable, '-X', 'utf8', '-c', 'import sys; print(sys.stdin.read())'], stdin='中文 $ & | 测试')
        self.assertEqual(rc, 0)
        self.assertIn('中文 $ & | 测试', out)

    def test_skills_provenance(self):
        found = skills.scan_skills()
        self.assertEqual(len(found), 5)
        text, names = skills.choose_skill('检查场景层级')
        self.assertIn('scene-inspection', names)
        self.assertIn('GPL-3.0', text)
        self.assertEqual(skills.choose_skill('material', 'NONE'), ('', []))

    def test_custom_skill(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'custom'
            root.mkdir()
            (root / 'SKILL.md').write_text('---\nname: custom\ndescription: test\n---\nHello', encoding='utf-8')
            found = skills.scan_skills(temp)
            self.assertEqual(len(found), 6)
            self.assertIn('Hello', skills.choose_skill('', str((root / 'SKILL.md').resolve()), temp)[0])

    def test_rpc_read_and_exit(self):
        source = "import sys,json\nfor l in sys.stdin:\n m=json.loads(l)\n if 'id' in m: print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':m.get('params',{})}),flush=True)"
        rpc = core.JsonRpcProcess([sys.executable, '-u', '-c', source])
        try:
            self.assertEqual(rpc.call('test', {'ok': 7}), {'ok': 7})
        finally:
            rpc.close()
        with self.assertRaises(core.WorkbenchError):
            rpc.call('test', timeout=1)

    def test_rpc_timeout(self):
        rpc = core.JsonRpcProcess([sys.executable, '-u', '-c', 'import time;time.sleep(5)'])
        try:
            with self.assertRaises(core.WorkbenchError):
                rpc.call('test', timeout=.1)
        finally:
            rpc.close()


class ProviderTests(unittest.TestCase):
    @patch('blend_workbench.providers.http_json')
    def test_responses_payload(self, http):
        http.return_value = {'output':[{'content':[{'type':'output_text','text':'{"reply":"ok","code":""}'}]}]}
        result = providers.api_generate({'provider':'RESPONSES','model':'test-model','base_url':'https://example.test/v1','key':'secret'}, 'prompt')
        self.assertEqual(result['reply'], 'ok')
        self.assertFalse(http.call_args.kwargs['body']['store'])
        self.assertEqual(http.call_args.args[0], 'https://example.test/v1/responses')

    @patch('blend_workbench.providers.http_json')
    def test_anthropic_payload(self, http):
        http.return_value = {'content':[{'type':'text','text':'{"reply":"ok","code":""}'}]}
        providers.api_generate({'provider':'ANTHROPIC','model':'m','base_url':'https://example.test/v1','key':'secret'}, 'p')
        self.assertEqual(http.call_args.kwargs['headers']['x-api-key'], 'secret')
        self.assertNotIn('key', http.call_args.kwargs)

    @patch('blend_workbench.providers.http_json')
    def test_chat_payload(self, http):
        http.return_value = {'choices':[{'message':{'content':'{"reply":"ok","code":""}'}}]}
        providers.api_generate({'provider':'CHAT','model':'m','base_url':'http://127.0.0.1:11434/v1'}, 'p')
        self.assertEqual(http.call_args.args[0], 'http://127.0.0.1:11434/v1/chat/completions')

    def test_api_requires_model(self):
        with self.assertRaises(core.WorkbenchError):
            providers.api_generate({'provider':'CHAT'}, 'test')

    def test_http_rejects_remote_plaintext_and_credentials(self):
        for url in ['http://example.org/v1','https://u:p@example.org/v1','file:///etc/passwd','https://example.org?key=secret']:
            with self.assertRaises(core.WorkbenchError):
                providers.http_json(url)

    @patch('blend_workbench.providers.cli_prefix', return_value=['test-codex'])
    @patch('blend_workbench.providers.run_process')
    def test_codex_proposal_contract(self, run, prefix):
        def fake(argv, **kw):
            Path(argv[argv.index('--output-last-message')+1]).write_text('{"reply":"ok","code":"print(1)"}',encoding='utf-8')
            self.assertEqual(kw['stdin'], 'prompt 中文 &')
            self.assertEqual(argv[argv.index('--sandbox')+1], 'read-only')
            self.assertIn('--ignore-user-config', argv)
            self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', argv)
            return 0, '', ''
        run.side_effect = fake
        result = providers.generate({'provider':'CODEX','model':'explicit'}, 'prompt 中文 &')
        self.assertEqual(result['code'],'print(1)')

    @patch('blend_workbench.providers.cli_prefix', return_value=['test-claude'])
    @patch('blend_workbench.providers.run_process')
    def test_claude_proposal_contract(self, run, prefix):
        run.return_value = (0, json.dumps({'structured_output': {'reply':'ok','code':''}}), '')
        providers.generate({'provider':'CLAUDE','model':'explicit'}, 'prompt')
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index('--tools')+1], '')
        self.assertIn('--strict-mcp-config', argv)
        self.assertNotIn('--dangerously-skip-permissions',argv)

    @patch('blend_workbench.providers.http_json')
    def test_truncation_is_error(self, http):
        http.return_value = {'status':'incomplete','output':[]}
        with self.assertRaises(core.WorkbenchError):
            providers.api_generate({'provider':'RESPONSES','model':'m','base_url':'https://example.org/v1'}, 'p')


class FakeConnection:
    def __init__(self):
        self.downloads=[]
        self.download_lock=threading.Lock()
    def workbench_html(self):
        return '<html><head></head><body>Fixture workbench</body></html>'
    def call(self,name,args=None,**kwargs):
        return {'structuredContent': {'name':name,'args':args}}


class HostTests(unittest.TestCase):
    def setUp(self):
        self.host=WorkbenchHost(FakeConnection(), lambda path, rid: None)
        self.base=self.host.url.split('#')[0].rstrip('/')
    def tearDown(self):
        self.host.close()
    def post(self, route, body, token=None, origin=None):
        headers={'Content-Type':'application/json','X-Workbench-Token':token or self.host.token}
        if origin:headers['Origin']=origin
        return request.urlopen(request.Request(self.base+route, data=json.dumps(body).encode(),headers=headers),timeout=2)
    def test_bootstrap_auth(self):
        with self.post('/bootstrap',{}) as response:
            self.assertIn('Fixture workbench',json.load(response)['html'])
    def test_invalid_token(self):
        with self.assertRaises(error.HTTPError) as cm:
            self.post('/bootstrap',{},token='bad')
        self.assertEqual(cm.exception.code,403)
    def test_cross_origin(self):
        with self.assertRaises(error.HTTPError) as cm:
            self.post('/bootstrap',{},origin='https://evil.example')
        self.assertEqual(cm.exception.code,403)
    def test_host_rebinding(self):
        req=request.Request(self.base+'/bootstrap',data=b'{}',headers={'X-Workbench-Token':self.host.token,'Host':'untrusted.example'})
        with self.assertRaises(error.HTTPError) as cm:
            request.urlopen(req,timeout=2)
        self.assertEqual(cm.exception.code,403)
    def test_no_arbitrary_file_import(self):
        with self.assertRaises(error.HTTPError):
            self.post('/import',{'index':100,'path':'C:/Windows/test.glb'})
    def test_rpc_allowlist(self):
        with self.assertRaises(error.HTTPError):
            self.post('/rpc',{'method':'execute_python','params':{'code':'bad'}})
    def test_get_contains_no_capability(self):
        page=request.urlopen(self.base,timeout=2).read().decode()
        self.assertNotIn(self.host.token,page)
    def test_import_and_receipt_http_routes(self):
        self.host.connection.downloads.append('fixture.glb')
        with self.post('/import',{'index':0}) as response:
            first=json.load(response)
        self.assertEqual(first['state'],'queued')
        self.host.finish_import(first['id'],'succeeded','Imported fixture')
        with self.post('/imports',{}) as response:
            self.assertEqual(json.load(response)['receipts'][0]['state'],'succeeded')
        with self.post('/import',{'index':0}) as response:
            self.assertEqual(json.load(response)['id'],first['id'])
    def test_import_receipts_need_capability(self):
        with self.assertRaises(error.HTTPError) as cm:
            self.post('/imports',{},token='bad')
        self.assertEqual(cm.exception.code,403)
    def test_boolean_is_not_download_index(self):
        self.host.connection.downloads.append('fixture.glb')
        with self.assertRaises(error.HTTPError):
            self.post('/import',{'index':False})


if __name__=='__main__':
    unittest.main(verbosity=2)
