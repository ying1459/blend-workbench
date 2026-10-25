"""Local receipt and browser recovery contracts. Never uses account generation."""
import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from blend_workbench import generation_records as records
from blend_workbench.web_bridge import BrowserBridge
from blend_workbench.core import WorkbenchError


class Recovery(unittest.TestCase):
    def test_bounded_owned_record_paths(self):
        with tempfile.TemporaryDirectory() as root:
            for ident in ('../outside','C:\\outside','part/name','..','CON','lpt1',''):
                with self.assertRaises(WorkbenchError):records.folder(root,ident,True)
            self.assertEqual(records.folder(root,'job-1',True).parent,Path(root).resolve())

    def test_record_shape_and_session(self):
        for value in ([],None,{'status':[]},{'status':'COMPLETE','files':'wrong'},{'status':'COMPLETE','text':{}},{'status':'fake'}):
            with self.assertRaises(WorkbenchError):records.decode(json.dumps(value))
        with tempfile.TemporaryDirectory() as root:
            path=records.folder(root,'job-1',True)/'record.json'
            path.write_text(json.dumps({'id':'job-1','session':'session-1','status':'COMPLETE','files':[]}),encoding='utf-8')
            self.assertEqual(records.read(root,'job-1','session-1')['status'],'COMPLETE')
            with self.assertRaises(WorkbenchError):records.read(root,'job-1','other-session')

    def test_detached_records_do_not_look_running(self):
        original={'status':'RUNNING','task_id':'retained-id','message':'waiting'}
        result=records.detached(original)
        self.assertEqual(result['status'],'NEEDS_ACTION');self.assertEqual(result['task_id'],'retained-id')
        self.assertEqual(original['status'],'RUNNING')
        self.assertEqual(records.detached(result)['message'],result['message'])
        self.assertEqual(records.detached({'status':'COMPLETE'})['status'],'COMPLETE')

    def test_explicit_refill_reuses_only_unsubmitted_job(self):
        with tempfile.TemporaryDirectory() as root:
            b=BrowserBridge(root,lambda *_:None)
            try:
                page={'tab':'test','service':'RUNNINGHUB','url':'https://www.runninghub.ai/workflow/test','kinds':['IMAGE']}
                b.dispatch('/bind',page)
                ident=b.enqueue('RUNNINGHUB','IMAGE','original prompt',[{'mime':'image/png','data':b'test-reference'}])
                job=b.dispatch('/poll',page)['job'];scope={'tab':'test','id':ident,'lease':job['lease']}
                refilled=b.dispatch('/refill',scope)['job']
                self.assertEqual(refilled['id'],ident);self.assertEqual(refilled['references'],job['references'])
                self.assertFalse(b.dispatch('/state',scope)['submit_attempted'])
                with self.assertRaises(WorkbenchError):b.dispatch('/event',{**scope,'status':'SUBMITTING'})
                b.dispatch('/event',{**scope,'status':'FILLED'});b.dispatch('/event',{**scope,'status':'SUBMITTING'})
                with self.assertRaises(WorkbenchError):b.dispatch('/refill',scope)
                b.stop(ident);self.assertEqual(b.jobs[ident]['references'],[])
            finally:b.close()

    def test_disconnect_revokes_delayed_poll_until_explicit_bind(self):
        with tempfile.TemporaryDirectory() as root:
            b=BrowserBridge(root,lambda *_:None)
            try:
                page={'tab':'test','service':'RUNNINGHUB','url':'https://www.runninghub.ai/workflow/test','kinds':['TEXT']}
                b.dispatch('/bind',page);ident=b.enqueue('RUNNINGHUB','TEXT','original',[])
                b.dispatch('/disconnect',{'tab':'test'})
                with self.assertRaises(WorkbenchError):b.dispatch('/poll',page)
                self.assertEqual(b.jobs[ident]['status'],'QUEUED')
                b.dispatch('/bind',page);job=b.dispatch('/poll',page)['job']
                self.assertEqual(job['id'],ident)
                scope={'tab':'test','id':ident,'lease':job['lease']}
                b.dispatch('/event',{**scope,'status':'FILLED'});b.dispatch('/event',{**scope,'status':'SUBMITTING'})
                b.dispatch('/disconnect',{'tab':'test'})
                with self.assertRaises(WorkbenchError):b.dispatch('/event',{**scope,'status':'RUNNING'})
            finally:b.close()

    def test_failed_local_write_never_publishes_claimable_job(self):
        with tempfile.TemporaryDirectory() as root:
            b=BrowserBridge(root,lambda *_:None)
            try:
                page={'tab':'test','service':'RUNNINGHUB','url':'https://www.runninghub.ai/workflow/test','kinds':['TEXT']}
                b.dispatch('/bind',page)
                with patch.object(b,'change',side_effect=OSError('fixture disk full')):
                    with self.assertRaises(OSError):b.enqueue('RUNNINGHUB','TEXT','fixture',[])
                self.assertEqual(b.jobs,{})
                self.assertTrue(b.dispatch('/poll',page)['idle'])
            finally:b.close()


if __name__=='__main__':unittest.main()
