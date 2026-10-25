import copy
import json
import threading
import unittest
from urllib import request, error
from blend_workbench import agent_data as ad, agent_exec as ae, sessions, workflow_data as wd
from blend_workbench.chat_host import ChatHost
from blend_workbench.core import WorkbenchError


class AgentDataTests(unittest.TestCase):
    def test_strict_action_contract(self):
        for action in ('capture', 'finish', 'ask'):
            self.assertEqual(ad.result({'reply':'说明', 'action':action, 'title':'步骤', 'code':''})['action'], action)
        for raw in ({'reply':'x','action':'execute','title':'x','code':''},
                    {'reply':'x','action':'finish','title':'x','code':'print(1)'},
                    {'reply':'x','action':'import','title':'x','code':''}):
            with self.assertRaises(WorkbenchError): ad.result(raw)

    def test_loaded_agent_is_not_authorized(self):
        store=sessions.SessionStore(); rec=store.new('scene'); run=ad.new('布丁'); rec['agent_runs']=[run]
        run['events']=[{'id':wd.uid(),'at':sessions.now(),'kind':'executing','text':'操作中'}]
        loaded=sessions.SessionStore.loads(store.dumps()).sessions[rec['id']]['agent_runs'][0]
        self.assertEqual(loaded['state'],'paused'); self.assertEqual(loaded['phase'],'paused')
        self.assertNotIn('grant',loaded); self.assertFalse(loaded['visual_checked'])
        self.assertEqual(loaded['events'][0]['text'],'操作中')

    def test_persistent_bounds(self):
        run=ad.new('x');run['rounds']=100
        with self.assertRaises(WorkbenchError):ad.restore(run)
        run=ad.new('x');run['events']=[{}]*161
        with self.assertRaises(WorkbenchError):ad.restore(run)

    def test_normal_modeling_preflight(self):
        ae.preflight("import bpy, math\nfrom mathutils import Vector\nverts=[(math.cos(t),math.sin(t),0) for t in range(32)]\nmesh=bpy.data.meshes.new('Pudding')\nmesh.from_pydata(verts,[],[])\n")
        ae.preflight("node=next(n for n in mat.node_tree.nodes if n.type=='BSDF_PRINCIPLED')\ngetattr(node, 'inputs')\n")

    def test_system_and_persistence_operations_rejected(self):
        for code in ("import os", "open('x','w')", "exec('x')", "bpy.app.handlers.load_post.append(f)",
                     "bpy.ops.wm.save_as_mainfile(filepath='x')", "bpy.data.libraries.load('x')",
                     "getattr(bpy, name)", "x.__class__", "'{0.__class__}'.format(x)",
                     "while True: pass", "class X: pass"):
            with self.subTest(code=code), self.assertRaises(WorkbenchError):ae.preflight(code)

    def test_output_bounded(self):
        out=ae.Output();out.write('a'*100000);self.assertEqual(len(out.value),16000)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.cancel=threading.Event();self.host=ChatHost(self.cancel.set)
        self.binding=['epoch','scene','session'];self.host.publish({'ready':True,'binding':self.binding,'busy':True})
        self.base=self.host.url.split('/#')[0]
    def tearDown(self):self.host.close()
    def post(self,route,data,token=True,origin=None):
        headers={'Content-Type':'application/json'}
        if token:headers['X-BW-Token']=self.host.token
        if origin:headers['Origin']=origin
        req=request.Request(self.base+route,data=json.dumps(data).encode(),headers=headers)
        with request.urlopen(req,timeout=3) as res:return json.loads(res.read())
    def test_token_and_origin(self):
        for token,origin in ((False,None),(True,'https://evil.example')):
            with self.assertRaises(error.HTTPError) as err:self.post('/state',{},token,origin)
            self.assertEqual(err.exception.code,403)
        self.assertTrue(self.post('/state',{})['ready'])
    def test_duplicate_command_once(self):
        cmd={'id':'a'*32,'action':'send','text':'布丁','binding':self.binding}
        a=self.post('/command',cmd);b=self.post('/command',cmd)
        self.assertEqual(a,b);self.assertEqual(self.host.commands.qsize(),1)
    def test_stop_signal_thread_safe_and_scene_bound(self):
        self.post('/command',{'id':'b'*32,'action':'stop','binding':['old']})
        self.assertFalse(self.cancel.is_set())
        self.post('/command',{'id':'c'*32,'action':'stop','binding':self.binding})
        self.assertTrue(self.cancel.is_set())
    def test_no_python_rpc(self):
        with self.assertRaises(error.HTTPError):self.post('/command',{'id':'d'*32,'action':'exec','code':'x'})


if __name__=='__main__':unittest.main()
