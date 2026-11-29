"""Independent local fixtures. No actual host, scientific run, SMTP or callback."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from endnote.service import Store, Settings, APIError, digest
from endnote.events import canonical
from endnote.oauth import OAuthPrincipal
from endnote.mcp import rpc
from endnote.read_tools import call
from scripts.enroll_owner import enroll_owner


class ReadToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = 1800000000.
        self.store = Store(Settings(str(Path(self.tmp.name) / 'fixture.db'), mail_enabled=False),
                           clock=lambda: self.now)
        self.key = 'en_account_read_fixture'
        enroll_owner(self.store, 'read@example.invalid', digest(self.key))
        self.control = self.store.control
        self.run = self.make_run('one', 'project-one')
        self.other = self.make_run('two', 'project-two')

    def tearDown(self):
        self.tmp.cleanup()

    def make_run(self, name, project):
        run = self.store.create_task(self.key, {'name': name, 'notify_start': False})
        self.control.register(self.key, run['id'], project, budget=1)
        return run

    def read(self, name, **args):
        return call(self.control, self.key, name, args)

    def failure(self):
        self.store.event(self.run['task_key'], self.run['id'],
                         {'event_id': 'fixture-fail', 'type': 'failed', 'generation': 1, 'sequence': 1})
        with self.store.db() as c:
            return c.execute('SELECT id FROM incidents WHERE task=?', (self.run['id'],)).fetchone()[0]

    def oauth(self):
        # Minimal persisted scoped grant, not a fake assertion of real OAuth login.
        with self.store.db() as c:
            c.executescript('''
                CREATE TABLE oauth_grants(id TEXT PRIMARY KEY,issuer TEXT,subject TEXT,owner TEXT,account_hash TEXT,scopes TEXT,expires REAL,active INTEGER);
                CREATE TABLE oauth_bindings(issuer TEXT,subject TEXT,owner TEXT,account_hash TEXT,task TEXT);
            ''')
            owner = c.execute('SELECT * FROM accounts WHERE key_hash=?', (digest(self.key),)).fetchone()
            c.execute('INSERT INTO oauth_grants VALUES(?,?,?,?,?,?,?,1)',
                      ('fixture-grant', 'https://issuer.invalid', 'fixture-sub', owner['id'], owner['key_hash'], canonical(['endnote:read']), self.now + 60))
            c.execute('INSERT INTO oauth_bindings VALUES(?,?,?,?,?)',
                      ('https://issuer.invalid', 'fixture-sub', owner['id'], owner['key_hash'], self.run['id']))
        return OAuthPrincipal('fixture-grant')

    def test_catalog_and_legacy_compatibility(self):
        catalog = rpc(self.control, self.key, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})['result']['tools']
        names = {t['name'] for t in catalog}
        self.assertTrue({'list_runs', 'get_run', 'get_incident', 'get_logs', 'plan_recovery', 'get_action', 'experiment_status', 'experiment_logs'} <= names)
        self.assertNotIn('execute_recovery', names)
        self.assertTrue(all(t['annotations']['readOnlyHint'] for t in catalog))
        result = rpc(self.control, self.key, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'get_run', 'arguments': {'run_id': self.run['id']}}})
        self.assertFalse(result['result']['isError'])
        self.assertNotIn('csrf', result['result']['structuredContent'])

    def test_pagination_only_registered_and_bounded(self):
        self.store.create_task(self.key, {'name': 'unregistered', 'notify_start': False})
        first = self.read('list_runs', limit=1)
        second = self.read('list_runs', limit=1, cursor=first['next_cursor'])
        self.assertIsNone(second['next_cursor'])
        self.assertEqual({first['runs'][0]['run_id'], second['runs'][0]['run_id']}, {self.run['id'], self.other['id']})
        for args in ({'limit': True}, {'limit': 51}, {'cursor': '../secret'}, {'path': '/etc/passwd'}):
            with self.assertRaises(APIError):
                call(self.control, self.key, 'list_runs', args)

    def test_reported_state_not_process_observation(self):
        result = self.read('get_run', run_id=self.run['id'])
        self.assertEqual(result['process_state']['kind'], 'unknown')
        self.assertIsNone(result['last_heartbeat']['value'])
        self.assertIsNone(result['freshness']['heartbeat_overdue'])
        self.assertFalse(result['checkpoint']['integrity_verified'])
        self.store.event(self.run['task_key'], self.run['id'], {'event_id': 'hb', 'type': 'heartbeat', 'generation': 1, 'sequence': 1})
        self.now += 400
        result = self.read('get_run', run_id=self.run['id'])
        self.assertTrue(result['freshness']['heartbeat_overdue'])
        self.assertIsNone(result['process_state']['value'])
        self.assertEqual(result['reported_status']['value'], 'running')

    def test_logs_chunks_no_skip_and_retention_gap(self):
        self.control.append_log(self.key, self.run['id'], 1, 'abcdefghij')
        self.control.append_log(self.key, self.run['id'], 2, 'klmnop')
        args, chunks = {'run_id': self.run['id'], 'max_chars': 3, 'limit': 1}, []
        for _ in range(10):
            page = call(self.control, self.key, 'get_logs', args)
            chunks.extend(r['text'] for r in page['records'])
            if page['next_cursor'] is None:
                break
            args['cursor'] = page['next_cursor']
        self.assertEqual(''.join(chunks), 'abcdefghijklmnop')
        with self.store.db() as c:
            c.execute('DELETE FROM run_logs WHERE seq=1')
        page = self.read('get_logs', run_id=self.run['id'], cursor='1:3')
        self.assertTrue(page['retention_gap'])
        self.assertEqual(page['records'][0]['text'], 'klmnop')

    def test_redaction_and_strict_cursor(self):
        self.control.append_log(self.key, self.run['id'], 1, 'token=secretvalue user@example.invalid https://private.invalid/secret')
        result = canonical(self.read('get_logs', run_id=self.run['id']))
        for sensitive in ('secretvalue', 'user@example.invalid', 'private.invalid'):
            self.assertNotIn(sensitive, result)
        for cursor in ('1:-1', '1:4001', '1000000001:0', '1:3999'):
            with self.assertRaises(APIError):
                self.read('get_logs', run_id=self.run['id'], cursor=cursor)

    def test_incident_and_plan_no_writes_or_network(self):
        iid = self.failure()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), patch('subprocess.Popen', side_effect=AssertionError('execution forbidden')):
            detail = self.read('get_incident', incident_id=iid)
            plan = self.read('plan_recovery', incident_id=iid)
        self.assertEqual(detail['event_id'], iid)
        self.assertIsNone(detail['occurred_at'])
        self.assertFalse(detail['dot_processing_verified'])
        self.assertFalse(plan['executable'])
        self.assertIn('notification_unconfirmed', plan['blockers'])
        self.assertIn('production_adapter_not_installed', plan['blockers'])
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM actions').fetchone()[0], 0)
        self.control.pause(self.key, self.run['id'], True, 1, self.control.csrf(self.key))
        self.assertIn('paused', self.read('plan_recovery', incident_id=iid)['blockers'])

    def test_oauth_same_owner_project_isolation_and_revocation(self):
        principal = self.oauth()
        result = call(self.control, principal, 'list_runs', {})
        self.assertEqual([r['run_id'] for r in result['runs']], [self.run['id']])
        with self.assertRaises(APIError):
            call(self.control, principal, 'get_run', {'run_id': self.other['id']})
        with self.store.db() as c:
            c.execute('UPDATE oauth_grants SET active=0')
        with self.assertRaises(APIError):
            call(self.control, principal, 'list_runs', {})

    def test_action_isolation_unknown_and_fixture_label(self):
        iid = self.failure()
        aid = self.control.plan(self.key, iid, 'checkpoint_resume')['id']
        with self.store.db() as c:
            c.execute("UPDATE actions SET state='submission_unknown',result='token=sensitive' WHERE id=?", (aid,))
        result = self.read('get_action', action_id=aid)
        self.assertFalse(result['actual_execution'])
        self.assertNotIn('sensitive', result['result'])
        self.assertIn('submission_reconciliation_required', self.read('plan_recovery', incident_id=iid)['blockers'])
        foreign = 'en_account_foreign'
        enroll_owner(self.store, 'foreign@example.invalid', digest(foreign))
        with self.assertRaises(APIError):
            call(self.control, foreign, 'get_action', {'action_id': aid})


if __name__ == '__main__':
    unittest.main()
