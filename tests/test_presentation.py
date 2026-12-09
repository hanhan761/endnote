import tempfile,unittest,json
from pathlib import Path
from endnote.service import Store,Settings,digest
from endnote.presentation import task_display
from scripts.enroll_owner import enroll_owner
class PresentationTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.now=1700000000.
  self.s=Store(Settings(str(Path(self.tmp.name)/'db')),clock=lambda:self.now);self.key='presentation-owner';enroll_owner(self.s,'display@example.com',digest(self.key))
 def task(self,kind):
  task=self.s.create_task(self.key,dict(name='fixture '+kind,notify_start=False))
  self.s.event(task['task_key'],task['id'],dict(event_id=kind,type=kind));return task
 def token(self):
  with self.s.db() as c:return c.execute('SELECT token FROM dashboards').fetchone()[0]
 def test_thirteen_unenrolled_records_keep_operational_categories(self):
  for _ in range(2):self.task('started')
  self.now+=301
  for kind,n in [('started',5),('queued',2),('failed',3),('succeeded',1)]:
   for _ in range(n):self.task(kind)
  data=self.s.dashboard(self.token(),display=True)
  self.assertEqual(data['assessment_summary'],{'unverified':13})
  self.assertEqual(data['display_summary'],{'outage':2,'running':5,'queued':2,'failed':3,'succeeded':1})
  for status,total in [('active',7),('queued',2),('outage',5),('ended',4)]:self.assertEqual(self.s.dashboard(self.token(),status=status,display=True)['total'],total)
  self.assertEqual(self.s.dashboard(self.token(),status='active',verified=True)['total'],0)
  self.assertTrue(all(t['display']['basis']=='reported' for t in data['tasks']))
 def test_independent_conflict_is_not_replaced_with_reported_running(self):
  task=self.task('started')
  with self.s.db() as c:
   row=c.execute('SELECT * FROM tasks WHERE id=?',(task['id'],)).fetchone()
   v=task_display(row,dict(state='conflict',label='上报与证据不一致'),self.now)
  self.assertEqual(v['state'],'conflict');self.assertEqual(v['basis'],'independent')
 def test_reported_success_is_not_scientific_acceptance(self):
  task=self.task('succeeded');v=self.s.dashboard(self.token(),display=True)['tasks'][0]
  self.assertEqual(v['display']['label'],'上报结束');self.assertEqual(v['assessment']['state'],'unverified');self.assertFalse(v['assessment']['cleanup_allowed'])
