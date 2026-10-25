"""Small account-transport checks. No online generation and no account credits."""
import base64,json,sys,tempfile,unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from blend_workbench.web_bridge import BrowserBridge,site_url
from blend_workbench.canvas_providers import image_item,downloaded_paths,authenticated
from blend_workbench.core import WorkbenchError
from blend_workbench.chat_layout import geometry

PNG=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAAGklEQVR4nGN48OLDf0oww6gBowaMGjBcDAAA+rW3LuPej24AAAAASUVORK5CYII=')

class Contract(unittest.TestCase):
    def test_studio_nested_auth_status(self):
        self.assertTrue(authenticated({'session':{'authenticated':True}}))
        self.assertFalse(authenticated({'session':{'authenticated':False},'account_fingerprint':'ignored'}))
        self.assertFalse(authenticated({'account_fingerprint':'not-a-session'}))

    def test_codex_actual_image_event(self):
        with tempfile.TemporaryDirectory() as d:
            p=image_item({'id':'image_1','type':'imageGeneration','result':base64.b64encode(PNG).decode()},d)
            self.assertEqual(Path(p).read_bytes(),PNG)
            self.assertEqual(downloaded_paths({'download':{'path':p}}),[str(Path(p).resolve())])
            with self.assertRaises(WorkbenchError):image_item({'id':'claim','text':'I generated an image','fileId':'id'},d)

    def test_web_job_exactly_once_and_real_asset(self):
        with tempfile.TemporaryDirectory() as d:
            events=[];b=BrowserBridge(d,lambda *event:events.append(event))
            def http(path,value,token=None,origin='chrome-extension://'+'a'*32):
                req=Request(f'http://127.0.0.1:{b.port}'+path,data=json.dumps(value).encode(),headers={'Origin':origin,'Authorization':'Bearer '+(token or b.token),'Content-Type':'application/json'})
                with urlopen(req,timeout=3) as r:return json.loads(r.read())
            try:
                with self.assertRaises(HTTPError):http('/hello',{},token='wrong')
                with self.assertRaises(HTTPError):http('/hello',{},origin='https://hostile.example')
                http('/hello',{})
                poll={'tab':'fixture','service':'RUNNINGHUB','url':'https://www.runninghub.ai/workflow/test','kinds':['IMAGE']}
                http('/poll',poll)
                ident=b.enqueue('RUNNINGHUB','IMAGE','fixture prompt',[])
                first=http('/poll',poll)['job'];self.assertEqual(first['id'],ident)
                self.assertNotIn('job',http('/poll',poll))
                scope={'tab':'fixture','id':ident,'lease':first['lease']}
                http('/event',{**scope,'status':'FILLED'})
                http('/event',{**scope,'status':'SUBMITTING'})
                http('/event',{**scope,'status':'NEEDS_ACTION'})
                self.assertTrue(http('/state',scope)['submit_attempted'])
                with self.assertRaises(HTTPError):http('/event',{**scope,'status':'SUBMITTING'})
                with self.assertRaises(HTTPError):http('/text',{**scope,'text':'not an actual image'})
                http('/asset/start',{**scope,'name':'result.png','size':len(PNG)})
                with self.assertRaises(HTTPError):http('/asset/chunk',{**scope,'offset':2,'data':base64.b64encode(PNG).decode()})
                http('/asset/chunk',{**scope,'offset':0,'data':base64.b64encode(PNG).decode()})
                http('/asset/finish',scope)
                record=b.jobs[ident];self.assertEqual(record['status'],'COMPLETE');self.assertEqual(Path(record['files'][0]).read_bytes(),PNG)
                saved=(Path(d)/ident/'job.json').read_text(encoding='utf-8')
                self.assertNotIn(first['lease'],saved);self.assertNotIn(b.token,saved)
                with self.assertRaises(HTTPError):http('/event',{**scope,'status':'RUNNING'})
            finally:b.close()

    def test_site_identity_and_stop(self):
        with self.assertRaises(WorkbenchError):site_url('RUNNINGHUB','https://runninghub.ai.evil.test/')
        with self.assertRaises(WorkbenchError):site_url('TRIPO_WEB','https://chatgpt.com/')
        with tempfile.TemporaryDirectory() as d:
            b=BrowserBridge(d,lambda *_:None)
            try:
                b.dispatch('/poll',{'tab':'owned','service':'TRIPO_WEB','url':'https://studio.tripo3d.ai/','kinds':['MESH']})
                ident=b.enqueue('TRIPO_WEB','MESH','fixture',[]);b.stop(ident)
                self.assertNotIn('job',b.dispatch('/poll',{'tab':'owned','service':'TRIPO_WEB','url':'https://studio.tripo3d.ai/','kinds':['MESH']}))
            finally:b.close()

    def test_chat_layout_narrow_and_collapsed(self):
        for width in (320,400,540,780,1200):
            for count in (0,1,3):
                for expanded in (False,True):
                    g=geometry(width,850,14,0,{'x':None,'y':38,'expanded':expanded},count)
                    self.assertFalse(g['tiny'])
                    x,y,w,h=g['input']
                    self.assertGreater(w,100)
                    self.assertLessEqual(x+w,g['x']+g['w']-14)
                    self.assertLess(g['status_y']+12,g['header_y'])
                    if count and g['compact']:self.assertGreaterEqual(g['thumb_y']-22,y+h)
        self.assertTrue(geometry(180,600,14,0,{},3)['tiny'])
        self.assertTrue(geometry(900,180,14,0,{},3)['tiny'])

    def test_transfer_abort_retry_and_disconnect(self):
        with tempfile.TemporaryDirectory() as d:
            b=BrowserBridge(d,lambda *_:None)
            try:
                poll={'tab':'fixture','service':'RUNNINGHUB','url':'https://www.runninghub.ai/workflow/test','kinds':['IMAGE']}
                b.dispatch('/poll',poll);ident=b.enqueue('RUNNINGHUB','IMAGE','fixture',[])
                job=b.dispatch('/poll',poll)['job'];scope={'tab':'fixture','id':ident,'lease':job['lease']}
                b.dispatch('/event',{**scope,'status':'FILLED'})
                b.dispatch('/event',{**scope,'status':'SUBMITTING'})
                b.dispatch('/asset/start',{**scope,'name':'result.png','size':len(PNG)})
                b.dispatch('/asset/chunk',{**scope,'offset':0,'data':base64.b64encode(PNG[:20]).decode()})
                b.dispatch('/asset/abort',scope)
                self.assertFalse((Path(d)/ident/'transfer.part').exists())
                self.assertTrue(b.dispatch('/state',scope)['submit_attempted'])
                b.dispatch('/asset/start',{**scope,'name':'result.png','size':len(PNG)})
                b.dispatch('/asset/chunk',{**scope,'offset':0,'data':base64.b64encode(PNG).decode()})
                b.dispatch('/asset/finish',scope)
                self.assertEqual(b.jobs[ident]['status'],'COMPLETE')
                self.assertEqual(Path(b.jobs[ident]['files'][0]).read_bytes(),PNG)
                next_id=b.enqueue('RUNNINGHUB','IMAGE','next fixture',[])
                b.dispatch('/poll',poll)
                b.dispatch('/disconnect',{'tab':'fixture'})
                self.assertFalse(b.live_tabs())
                self.assertEqual(b.jobs[next_id]['status'],'NEEDS_ACTION')
                with self.assertRaises(WorkbenchError):b.enqueue('RUNNINGHUB','IMAGE','no page',[])
            finally:b.close()

    def test_page_error_does_not_enable_repeated_generation(self):
        with tempfile.TemporaryDirectory() as d:
            b=BrowserBridge(d,lambda *_:None)
            try:
                poll={'tab':'fixture','service':'TRIPO_WEB','url':'https://studio.tripo3d.ai/','kinds':['MESH']}
                b.dispatch('/poll',poll);ident=b.enqueue('TRIPO_WEB','MESH','fixture',[])
                job=b.dispatch('/poll',poll)['job'];scope={'tab':'fixture','id':ident,'lease':job['lease']}
                b.dispatch('/event',{**scope,'status':'FILLED'})
                b.dispatch('/event',{**scope,'status':'SUBMITTING'})
                b.dispatch('/event',{**scope,'status':'FAILED','message':'page error'})
                self.assertEqual(b.jobs[ident]['status'],'NEEDS_ACTION')
                with self.assertRaises(WorkbenchError):b.dispatch('/event',{**scope,'status':'SUBMITTING'})
                self.assertNotIn('job',b.dispatch('/poll',poll))
            finally:b.close()

if __name__=='__main__':unittest.main()
