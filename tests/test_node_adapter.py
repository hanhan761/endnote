import unittest
import test_control
from endnote.service import APIError
from endnote.node_adapter import FixtureNode,FixtureRecovery

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.case=test_control.ControlTests();self.case.setUp();self.aid=self.case.ready_action()
        self.node=FixtureNode('fixture-node',b'code-fixture',b'config-fixture',b'checkpoint-fixture',lambda:self.case.now)
        self.adapter=FixtureRecovery(self.case.control,self.node,'fixture-node')
    def tearDown(self):self.case.tearDown()
    def test_fixture_submit_once_and_durable_intent(self):
        self.node.before_submit=lambda:self.assertEqual(self.case.control.status(self.case.key)['runs'][0]['incidents'][0]['actions'][0]['state'],'submission_unknown')
        result=self.adapter.exercise(self.case.key,self.aid)
        self.assertEqual(result['state'],'fixture_accepted');self.assertFalse(result['actual_execution'])
        self.assertTrue(self.adapter.exercise(self.case.key,self.aid)['duplicate']);self.assertEqual(self.node.calls,1)
        self.assertEqual(self.case.control.status(self.case.key)['runs'][0]['spent'],1)
    def test_response_lost_restart_reconcile_never_resubmit(self):
        self.node.lose_response=True
        self.assertEqual(self.adapter.exercise(self.case.key,self.aid)['state'],'submission_unknown')
        restarted=FixtureRecovery(self.case.control,self.node,'fixture-node')
        self.assertTrue(restarted.exercise(self.case.key,self.aid)['duplicate'])
        self.assertEqual(restarted.reconcile(self.case.key,self.aid)['state'],'fixture_accepted');self.assertEqual(self.node.calls,1)
    def test_pause_between_intent_and_final_commit(self):
        self.node.before_submit=lambda:self.case.control.pause(self.case.key,self.case.task['id'],True,1,self.case.control.csrf(self.case.key))
        self.assertEqual(self.adapter.exercise(self.case.key,self.aid)['state'],'blocked_before_commit');self.assertEqual(self.node.calls,0)
    def test_unknown_query_after_node_state_loss_remains_blocked(self):
        self.node.lose_response=True;self.adapter.exercise(self.case.key,self.aid)
        replacement=FixtureNode('fixture-node',b'code-fixture',b'config-fixture',b'checkpoint-fixture',lambda:self.case.now)
        restarted=FixtureRecovery(self.case.control,replacement,'fixture-node')
        self.assertEqual(restarted.reconcile(self.case.key,self.aid)['state'],'submission_unknown')
        self.assertTrue(restarted.exercise(self.case.key,self.aid)['duplicate']);self.assertEqual(replacement.calls,0)
    def test_project_pause_resume_stales_fencing_version(self):
        def hook():
            self.case.control.pause(self.case.key,self.case.task['id'],True,1,self.case.control.csrf(self.case.key),project=True)
            self.case.control.pause(self.case.key,self.case.task['id'],False,2,self.case.control.csrf(self.case.key),project=True)
        self.node.before_submit=hook
        self.assertEqual(self.adapter.exercise(self.case.key,self.aid)['state'],'blocked_before_commit');self.assertEqual(self.node.calls,0)
    def test_actual_fixture_bytes_process_version_identity_and_generation(self):
        for field,value in [('code',b'changed'),('config',b'changed'),('checkpoint',b'corrupt'),('checkpoint_complete',False),('process_state','running'),('version','old'),('node_id','foreign'),('generation',1)]:
            original=getattr(self.node,field);setattr(self.node,field,value)
            with self.assertRaises(APIError):self.adapter.exercise(self.case.key,self.aid)
            setattr(self.node,field,original)
        self.assertEqual(self.node.calls,0)
    def test_observation_change_or_notification_failure_before_final_commit(self):
        self.node.before_submit=lambda:setattr(self.node,'checkpoint',b'changed-after-inspection')
        self.assertEqual(self.adapter.exercise(self.case.key,self.aid)['state'],'blocked_before_commit');self.assertEqual(self.node.calls,0)
    def test_production_node_adapters_are_refused(self):
        with self.assertRaises(APIError):FixtureRecovery(self.case.control,object(),'fixture-node')
    def test_concurrent_fixture_submission_consumes_budget_once(self):
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(3) as pool:list(pool.map(lambda _:self.adapter.exercise(self.case.key,self.aid),range(3)))
        self.assertEqual(self.node.calls,1);self.assertEqual(self.case.control.status(self.case.key)['runs'][0]['spent'],1)

if __name__=='__main__':unittest.main()
