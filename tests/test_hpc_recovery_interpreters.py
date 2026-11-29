import unittest
from unittest.mock import Mock,patch
from endnote.web import hpc_agent as b
class RecoveryInterpreters(unittest.TestCase):
 def test_only_enabled_registered_allowlisted_other_runtime(self):
  records=[dict(enabled=True,scope='read_only_observer',python='one'),dict(enabled=True,scope='read_only_observer',python='two'),dict(enabled=True,scope='read_only_observer',python='two'),dict(enabled=True,scope='read_only_observer',python='untrusted'),dict(enabled=False,scope='read_only_observer',python='three'),dict(enabled=True,scope='other',python='three')]
  self.assertEqual(b._observer_interpreters(records,'one',['one','two','three']),['two'])
 def test_empty_or_unknown_records_do_not_execute(self):
  runner=Mock();r=b._wake_other_interpreters([dict(enabled=True,scope='read_only_observer',python='unknown')],'one',['one','two'],runner);self.assertEqual(r,[]);runner.assert_not_called()
 def test_failure_is_visible_and_other_interpreter_continues(self):
  records=[dict(enabled=True,scope='read_only_observer',python='two'),dict(enabled=True,scope='read_only_observer',python='three')]
  def run(p):
   if p=='two':raise OSError('private exception text')
   return [dict(job_id='42',state='launch_requested')]
  result=b._wake_other_interpreters(records,'one',['one','two','three'],run);self.assertEqual(result,[dict(state='interpreter_wakeup_failed',error_type='OSError'),dict(job_id='42',state='launch_requested')])
 def test_subprocess_is_bounded_and_uses_fixed_arguments(self):
  result=Mock(returncode=0,stdout='[{"job_id":"42","state":"launch_requested"}]')
  with patch.object(b.subprocess,'run',return_value=result) as run:
   self.assertEqual(b._wake_with_interpreter('trusted')[0]['job_id'],'42');args,kw=run.call_args;self.assertEqual(args[0][:4],['trusted','-X','utf8','-u']);self.assertEqual(kw['timeout'],30);self.assertNotIn('private',args[0])
 def test_mismatch_from_other_python_does_not_hide_actual_state(self):
  values=[dict(job_id='1',state='interpreter_mismatch'),dict(job_id='1',state='observer_running_signal_available'),dict(job_id='2',state='terminal_already_reported'),dict(job_id='2',state='interpreter_mismatch')]
  self.assertEqual([x['state'] for x in b._effective_recovery_results(values)],['observer_running_signal_available','terminal_already_reported'])
 def test_bad_child_result_is_rejected(self):
  with patch.object(b.subprocess,'run',return_value=Mock(returncode=0,stdout='{}')):
   with self.assertRaises(ValueError):b._wake_with_interpreter('trusted')
if __name__=='__main__':unittest.main()
