import tempfile,unittest
from pathlib import Path
from endnote.service import Store,Settings,APIError,digest
from scripts.enroll_owner import enroll_owner
class ObservationTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.now=1700000000.
  self.store=Store(Settings(str(Path(self.tmp.name)/'state.db')),clock=lambda:self.now);self.key='observation-owner';enroll_owner(self.store,'observer@example.com',digest(self.key));self.task=self.store.create_task(self.key,dict(name='HPC real job',heartbeat_timeout=900,notify_start=False))
  self.store.event(self.task['task_key'],self.task['id'],dict(type='metric',event_id='actual',metrics=dict(step=20)))
 def observe(self,event='obs',**kw):
  data=dict(event_id=event,reported_at=self.now,source_state='unreachable',sampled_at=1700000000.,reason='network_backoff');data.update(kw);return self.store.observation(self.task['task_key'],self.task['id'],data)
 def test_reporter_liveness_does_not_refresh_experiment_or_steps(self):
  self.now+=1200;self.observe();v=self.store.task_detail(self.key,self.task['id']);self.assertEqual(v['heartbeat'],1700000000.);self.assertEqual(v['metrics']['step'],20);self.assertEqual(v['observation']['state'],'source_unreachable');self.assertEqual(v['observation']['experiment_state'],'unknown');self.assertTrue(v['observation']['reporter_online'])
 def test_silent_reporter_is_distinct(self):
  self.observe();self.now+=901;v=self.store.task_detail(self.key,self.task['id'])['observation'];self.assertEqual(v['state'],'reporter_lost');self.assertFalse(v['reporter_online'])
 def test_old_retry_and_duplicate_do_not_renew_reporter(self):
  self.observe();self.now+=20;self.assertTrue(self.observe()['duplicate']);v=self.store.task_detail(self.key,self.task['id'])['observation'];self.assertEqual(v['received_at'],1700000000.);self.assertTrue(self.observe('old',reported_at=self.now-25)['ignored'])
 def test_future_sample_and_metrics_rejected(self):
  with self.assertRaises(APIError):self.observe(sampled_at=self.now+100)
  with self.assertRaises(APIError):self.observe(metrics=dict(step=999))
 def test_terminal_task_cannot_be_reopened(self):
  self.store.event(self.task['task_key'],self.task['id'],dict(type='succeeded',event_id='end'))
  with self.assertRaises(APIError):self.observe()
 def test_task_key_cannot_modify_another_task(self):
  other=self.store.create_task(self.key,dict(name='other'))
  with self.assertRaises(APIError):self.store.observation(other['task_key'],self.task['id'],dict(event_id='x',reported_at=self.now,source_state='unreachable'))
 def test_fresh_reachable_source_and_blocked_access(self):
  self.observe(source_state='reachable',scheduler_state='RUNNING');self.assertEqual(self.store.task_detail(self.key,self.task['id'])['observation']['state'],'ok');self.now+=1;self.observe('blocked',source_state='blocked');self.assertEqual(self.store.task_detail(self.key,self.task['id'])['observation']['state'],'access_blocked')
 def test_timeout_mail_describes_collection_not_computation_failure(self):
  self.now+=901;self.observe();self.store.tick()
  with self.store.db() as c:v=c.execute('SELECT subject,body FROM notices WHERE task=?',(self.task['id'],)).fetchone()
  self.assertIn('采集不可达',v['subject']);self.assertIn('计算状态未知',v['body']);self.assertIn('最后成功采集',v['body'])
 def test_http_observation_endpoint_is_scoped_and_keeps_experiment_heartbeat(self):
  import json,threading
  from urllib.request import Request,urlopen,build_opener,ProxyHandler
  from endnote.server import Server
  server=Server(('127.0.0.1',0),self.store);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
  try:
   self.now+=1000;body=json.dumps(dict(event_id='http',reported_at=self.now,source_state='unreachable',sampled_at=1700000000.)).encode();req=Request('http://127.0.0.1:'+str(server.server_address[1])+'/endnote/v1/tasks/'+self.task['id']+'/observation',body,{'Content-Type':'application/json','Authorization':'Bearer '+self.task['task_key']})
   with build_opener(ProxyHandler({})).open(req,timeout=5) as r:self.assertEqual(r.status,200)
   self.assertEqual(self.store.task_detail(self.key,self.task['id'])['heartbeat'],1700000000.)
  finally:server.shutdown();server.server_close();thread.join(2)
if __name__=='__main__':unittest.main()
