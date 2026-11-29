import tempfile, unittest
from pathlib import Path
from endnote.service import APIError, Settings, Store, digest

class OwnerCredentialsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sent = []
        self.settings = Settings(str(Path(self.tmp.name)/'db'), mail_enabled=True, signup_enabled=True, mail_per_day=1, mail_per_user_day=1)
        self.store = Store(self.settings, lambda *a:self.sent.append(a), lambda:1700000000.)
        self.address = 'owner@example.com'
        self.original = 'original-key'
        self.new = 'independent-key'
        self.owner = 'owner-id'
        with self.store.db() as c:
            c.execute('INSERT INTO accounts VALUES(?,?,?,?)',(self.owner,self.address,digest(self.original),1700000000.))
            c.execute('INSERT INTO account_credentials VALUES(?,?,?)',(digest(self.new),self.owner,1700000000.))
        self.settings.elevated_account_hashes=frozenset([digest(self.owner)])
        self.settings.unlimited_mail_recipient_hashes=frozenset([digest(self.address)])
    def tearDown(self): self.tmp.cleanup()
    def test_independent_key_and_owner_creation(self):
        with self.store.db() as c:
            c.execute('INSERT INTO limits VALUES(?,?,?)',('create:'+self.owner+':19675',10000,9999999999))
        for i in range(22): self.store.create_task(self.new,{'name':'owner task','notify_start':False})
        self.assertEqual(len(self.store.list_tasks(self.original)['tasks']),22)
        with self.assertRaises(APIError): self.store.create_task('wrong',{'name':'wrong'})
        with self.store.db() as c:
            c.execute('DELETE FROM account_credentials WHERE key_hash=?',(digest(self.new),))
        with self.assertRaises(APIError): self.store.list_tasks(self.new)
        self.assertEqual(len(self.store.list_tasks(self.original)['tasks']),22)
    def test_anonymous_matching_email_keeps_quotas(self):
        for i in range(3): self.store.quick_task({'email':self.address,'name':'public','notify_start':False},str(i))
        with self.assertRaises(APIError) as ctx:self.store.quick_task({'email':self.address,'name':'public','notify_start':False},'fourth')
        self.assertEqual(ctx.exception.status,429)
        with self.store.db() as c:
            guest=c.execute('SELECT id FROM guest_accounts LIMIT 1').fetchone()[0]
            c.execute('INSERT INTO limits VALUES(?,?,?)',('guest-mail-recipient:'+digest(self.address)+':19675',3,9999999999))
            self.store.queue(c,guest,None,self.address,'subject','body','test')
        self.store.deliver_one()
        self.assertEqual(len(self.sent),0)
    def test_owner_send_bypasses_small_mail_budget_but_blocklist_applies(self):
        with self.store.db() as c:
            c.execute('INSERT INTO limits VALUES(?,?,?)',('mail-global:19675',1,9999999999))
            self.store.queue(c,self.owner,None,self.address,'subject','body','test')
        self.store.deliver_one(); self.assertEqual(len(self.sent),1)
        with self.store.db() as c: token=c.execute('SELECT token FROM mail_preferences').fetchone()[0]
        self.store.unsubscribe(token)
        with self.assertRaises(APIError):self.store.create_task(self.new,{'name':'blocked'})
    def test_trusted_existing_task_is_narrowly_exempt(self):
        task=self.store.quick_task({'email':self.address,'name':'existing','notify_start':False},'1')
        with self.store.db() as c:
            c.execute("DELETE FROM notices WHERE kind='binding'")
            owner=c.execute('SELECT owner FROM tasks WHERE id=?',(task['id'],)).fetchone()[0]
            c.execute('INSERT INTO trusted_guest_tasks VALUES(?)',(task['id'],))
            c.execute('INSERT INTO limits VALUES(?,?,?)',('mail-global:19675',1,9999999999))
            self.store.queue(c,owner,task['id'],self.address,'subject','body','test')
        self.store.deliver_one();self.assertEqual(len(self.sent),1)
