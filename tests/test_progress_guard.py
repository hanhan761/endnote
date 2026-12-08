import hashlib,json,tempfile,unittest
from pathlib import Path
from endnote.service import Store,Settings,APIError,digest
from scripts.enroll_owner import enroll_owner

class GuardTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.now=1700000000.
  self.s=Store(Settings(str(Path(self.tmp.name)/'db')),clock=lambda:self.now)
  self.key='guard-owner';enroll_owner(self.s,'fixture@example.com',digest(self.key))
  self.task=self.s.create_task(self.key,dict(name='guard fixture',notify_start=False))
  self.cfg=dict(version=1,attempt='batch-1',source_id='host/job/1',kind='experiment',unit='cases',total=3,code_sha256='a'*64,config_sha256='b'*64,rules_sha256='c'*64,freshness_seconds=180)
  self.enrollment=self.s.progress_guard.enroll(self.task['id'],self.cfg)
 def post(self,**kw):
  d=dict(event_id='proof',sequence=1,sampled_at=self.now,contract_sha256=self.enrollment['contract_sha256'],attempt='batch-1',source_id='host/job/1',execution='running',completed=1,accepted=0,acceptance='pending',evidence_sha256='d'*64,cleanup_verified=False);d.update(kw)
  return self.s.progress_guard.record(self.enrollment['verification_key'],self.task['id'],d)
 def view(self):return self.s.progress_guard.get(self.key,self.task['id'])
 def claim(self,kind):return self.s.event(self.task['task_key'],self.task['id'],dict(type=kind,event_id=kind))
 def test_reporter_cannot_attest(self):
  with self.assertRaises(APIError):self.s.progress_guard.record(self.task['task_key'],self.task['id'],{})
 def test_contract_cannot_change(self):
  with self.assertRaises(APIError):self.s.progress_guard.enroll(self.task['id'],self.cfg)
 def test_dead_job_fresh_heartbeat_is_conflict(self):
  self.claim('heartbeat');self.post(execution='failed');v=self.view();self.assertEqual(v['state'],'conflict');self.assertEqual(v['execution'],'failed')
 def test_steps_full_does_not_accept(self):
  self.post(completed=3);self.assertEqual(self.view()['verification'],'pending')
 def test_zero_exit_without_acceptance(self):
  self.claim('succeeded');self.post(execution='finished',completed=3);self.assertEqual(self.view()['state'],'awaiting_verification')
 def test_legitimate_negative_completed_protocol(self):
  self.claim('succeeded');self.post(execution='finished',completed=3,accepted=3,acceptance='passed');self.assertEqual(self.view()['state'],'succeeded')
 def test_awaiting_acceptance_not_failed(self):
  self.claim('succeeded');self.post(execution='finished',completed=3);self.assertEqual(self.view()['state'],'awaiting_verification')
 def test_stale_source_not_refreshed_by_heartbeat(self):
  self.post();self.now+=181;self.claim('heartbeat');self.assertEqual(self.view()['state'],'unknown');self.assertTrue(self.view()['progress']['historical'])
 def test_terminal_receipt_survives_monitor_exit(self):
  self.claim('failed');self.post(execution='failed');self.now+=99999;self.assertEqual(self.view()['state'],'failed')
 def test_wrong_attempt_rejected(self):
  with self.assertRaises(APIError):self.post(attempt='old')
 def test_replay_collision_rejected(self):
  self.post();self.assertTrue(self.post()['duplicate'])
  with self.assertRaises(APIError):self.post(completed=2)
 def test_out_of_order_rejected(self):
  self.post(sequence=2)
  with self.assertRaises(APIError):self.post(event_id='older',sequence=1)
 def test_forged_completion_rejected(self):
  with self.assertRaises(APIError):self.post(execution='finished',completed=3,acceptance='passed')
 def test_cannot_lower_progress(self):
  self.post(completed=2)
  with self.assertRaises(APIError):self.post(event_id='second',sequence=2,completed=1)
 def test_success_mail_blocked_without_proof(self):
  self.claim('succeeded');self.s.tick()
  with self.s.db() as c:self.assertEqual(c.execute("SELECT count(*) FROM notices WHERE kind='succeeded'").fetchone()[0],0)
 def test_verified_success_sends_once(self):
  self.claim('succeeded');self.post(execution='finished',completed=3,accepted=3,acceptance='passed');self.s.tick()
  with self.s.db() as c:self.assertEqual(c.execute("SELECT count(*) FROM notices WHERE kind='succeeded'").fetchone()[0],1)
 def test_audit_survives_task_delete(self):
  self.claim('failed');self.s.delete_task(self.key,self.task['id'])
  with self.s.db() as c:self.assertGreater(c.execute('SELECT count(*) FROM guard_audit').fetchone()[0],1)
 def test_cleanup_requires_verified_archive(self):
  with self.assertRaises(APIError):self.post(cleanup_verified=True)
 def test_original_incident_replay(self):
  for name,current,total,old in [('JAB',2,3,(2,3)),('CT',2,3,(37,114)),('Y',3,4,(1284,1284))]:
   task=self.s.create_task(self.key,dict(name='replay '+name,notify_start=False))
   contract=dict(self.cfg,total=total,attempt=name,source_id='fixture/'+name)
   registration=self.s.progress_guard.enroll(task['id'],contract)
   self.s.event(task['task_key'],task['id'],dict(type='metric',event_id=name,metrics={'current':old[0],'total':old[1]}))
   self.s.progress_guard.record(registration['verification_key'],task['id'],dict(event_id='source',sequence=1,sampled_at=self.now,contract_sha256=registration['contract_sha256'],attempt=name,source_id='fixture/'+name,execution='failed',completed=current,accepted=0,acceptance='pending',evidence_sha256='f'*64,cleanup_verified=False))
   v=self.s.progress_guard.get(self.key,task['id']);self.assertEqual(v['state'],'conflict');self.assertEqual(v['execution'],'failed');self.assertEqual(v['progress']['current'],current);self.assertEqual(v['progress']['total'],total)
 def test_verified_filter_and_summary_agree(self):
  self.post(execution='failed')
  with self.s.db() as c:token=c.execute('SELECT token FROM dashboards').fetchone()
  # Dashboard creation follows normal notification creation; use its existing local API.
  if token is None:
   with self.s.db() as c:c.execute('INSERT INTO dashboards VALUES(?,?,?)',(digest('fixture@example.com'),'x'*43,self.now))
   token=('x'*43,)
  all_tasks=self.s.dashboard(token[0],verified=True)
  self.assertEqual(all_tasks['assessment_summary']['conflict'],1)
  self.assertEqual(self.s.dashboard(token[0],status='active',verified=True)['total'],0)
  self.assertEqual(self.s.dashboard(token[0],status='outage',verified=True)['total'],1)
 def test_http_credential_boundary_and_assessment(self):
  import threading,json
  from urllib.request import Request,build_opener,ProxyHandler
  from urllib.error import HTTPError
  from endnote.server import Server
  server=Server(('127.0.0.1',0),self.s);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
  try:
   base='http://127.0.0.1:'+str(server.server_address[1])+'/endnote/v1/tasks/'+self.task['id'];opener=build_opener(ProxyHandler({}))
   with opener.open(Request(base+'/assessment',headers={'Authorization':'Bearer '+self.task['task_key']})) as r:self.assertEqual(json.load(r)['state'],'unverified')
   with self.assertRaises(HTTPError) as e:opener.open(Request(base+'/verification',b'{}',{'Authorization':'Bearer '+self.task['task_key'],'Content-Type':'application/json'}))
   self.assertEqual(e.exception.code,403)
  finally:server.shutdown();server.server_close();thread.join(2)
if __name__=='__main__':unittest.main()
