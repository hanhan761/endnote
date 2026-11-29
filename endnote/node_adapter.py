"""Durable adapter contract exercised against an in-memory node ONLY.

There is no production node transport, shell or enable flag. The final commit
gate executes atomically with the fake node operation and local DB transaction;
a real implementation must provide an equivalent remote fencing protocol.
"""
import json
import threading
from .service import APIError,digest
from .control import VERSION
from .events import canonical

NODE_VERSION='endnote-node/1'

class FixtureNode:
    fixture_only=True
    def __init__(self,node_id,code,config,checkpoint,clock,generation=2):
        self.node_id,self.code,self.config,self.checkpoint,self.clock=node_id,code,config,checkpoint,clock
        self.generation=generation;self.version=NODE_VERSION;self.process_state='absent'
        self.checkpoint_complete=True;self.lease=None;self.submissions={};self.calls=0
        self.lock=threading.RLock();self.before_submit=None;self.lose_response=False
    def acquire(self,action):
        with self.lock:
            if self.lease and self.lease['expires']>self.clock() and self.lease['owner']!=action:raise APIError(409,'node lease held')
            self.lease={'owner':action,'expires':self.clock()+60}
            return self.snapshot()
    def snapshot(self):
        with self.lock:
            import hashlib
            return {'node_id':self.node_id,'version':self.version,'generation':self.generation,
                    'code_hash':hashlib.sha256(self.code).hexdigest(),'config_hash':hashlib.sha256(self.config).hexdigest(),
                    'checkpoint_hash':hashlib.sha256(self.checkpoint).hexdigest(),'checkpoint_complete':self.checkpoint_complete,
                    'process_state':self.process_state,'lease':self.lease.copy() if self.lease else None}
    def submit_once(self,submission,spec,gate):
        with self.lock:
            if submission in self.submissions:return self.submissions[submission]
            gate(self.snapshot())
            self.calls+=1;result={'state':'fixture_accepted','submission_id':submission,'actual_execution':False}
            self.submissions[submission]=result;self.process_state='running'
            if self.lose_response:raise TimeoutError('fixture accepted; response lost')
            return result
    def query(self,submission):
        with self.lock:return self.submissions.get(submission,{'state':'fixture_unknown','actual_execution':False})

class FixtureRecovery:
    def __init__(self,control,node,expected_node_id):
        if type(node) is not FixtureNode:raise APIError(403,'production recovery adapters are disabled')
        self.control,self.node,self.expected_node_id=control,node,expected_node_id
        with control.store.db() as c:
            c.execute('CREATE TABLE IF NOT EXISTS recovery_node_journal(action TEXT PRIMARY KEY REFERENCES actions(id) ON DELETE CASCADE,node TEXT NOT NULL,submission TEXT UNIQUE NOT NULL,state TEXT NOT NULL,evidence TEXT NOT NULL DEFAULT \'\')')
    def _plan(self,key,action):
        with self.control.store.db() as c:
            a=c.execute('SELECT a.*,i.task,i.generation FROM actions a JOIN incidents i ON i.id=a.incident WHERE a.id=?',(action,)).fetchone()
            if not a:raise APIError(404,'action not found')
            self.control.principal(c,key,a['task']);run=c.execute('SELECT * FROM registry WHERE task=?',(a['task'],)).fetchone()
            return dict(a),dict(run)
    def _observed(self,a,manifest,snapshot):
        if snapshot['node_id']!=self.expected_node_id or snapshot['version']!=NODE_VERSION:raise APIError(409,'node identity or version mismatch')
        if snapshot['generation']!=a['generation']:raise APIError(409,'node generation mismatch')
        if snapshot['code_hash']!=manifest.get('code_hash') or snapshot['config_hash']!=manifest.get('config_hash'):raise APIError(409,'node code/config changed')
        if snapshot['process_state']!='absent':raise APIError(409,'node process is not absent')
        lease=snapshot['lease']
        if not lease or lease['owner']!=a['id'] or lease['expires']<=self.control.store.clock():raise APIError(409,'node lease expired or lost')
        if a['kind']=='checkpoint_resume' and (not snapshot['checkpoint_complete'] or snapshot['checkpoint_hash']!=manifest.get('checkpoint_hash')):raise APIError(409,'node checkpoint incomplete or corrupt')
    def exercise(self,key,action):
        a,r=self._plan(key,action);manifest=json.loads(r['manifest'])
        submission='fixture_'+digest(canonical([self.expected_node_id,action]))
        with self.control.store.db() as c:
            prior=c.execute('SELECT * FROM recovery_node_journal WHERE action=?',(action,)).fetchone()
            if prior:return {'state':prior['state'],'submission_id':prior['submission'],'duplicate':True,'actual_execution':False}
        snapshot=self.node.acquire(action);self._observed(a,manifest,snapshot)
        proof={'version':VERSION,'manifest_hash':a['manifest_hash'],'process_state':snapshot['process_state'],
               'lease_until':snapshot['lease']['expires'],'lock_owner':action,'checkpoint_hash':snapshot['checkpoint_hash'],'outcome':'unknown'}
        decision=self.control.simulate(key,action,proof)
        if decision['state']!='submission_unknown' or decision.get('duplicate'):
            return {**decision,'actual_execution':False}
        # simulate persisted a submission intent + reserved budget before any adapter submit.
        with self.control.store.db() as c:
            c.execute("INSERT INTO recovery_node_journal VALUES(?,?,?,'intent',?) ON CONFLICT DO NOTHING",(action,self.expected_node_id,submission,canonical(snapshot)))
        if self.node.before_submit:self.node.before_submit()
        try:
            with self.control.store.db() as c:
                def gate(fresh):
                    self.control.principal(c,key,a['task']);current=c.execute('SELECT * FROM registry WHERE task=?',(a['task'],)).fetchone()
                    project=c.execute('SELECT p.* FROM project_controls p JOIN tasks t ON t.owner=p.owner WHERE t.id=? AND p.project=?',(a['task'],current['project'])).fetchone()
                    if current['paused'] or project['paused']:raise APIError(409,'paused before node commit')
                    if current['version']!=a['version'] or project['version']!=a['project_version'] or digest(current['manifest'])!=a['manifest_hash']:raise APIError(409,'stale fencing versions')
                    self._observed(a,manifest,fresh)
                    mail=c.execute('SELECT n.state FROM notices n JOIN incidents i ON i.mail_id=n.id WHERE i.id=?',(a['incident'],)).fetchone()
                    delivery=c.execute('SELECT state FROM machine_outbox WHERE incident=?',(a['incident'],)).fetchall()
                    if not mail or mail[0]!='sent' or not delivery or any(x[0]!='accepted' for x in delivery):raise APIError(409,'notification confirmation lost')
                    if current['spent']>current['budget']:raise APIError(409,'budget reduced before commit')
                result=self.node.submit_once(submission,{'kind':a['kind'],'run_id':a['task'],'generation':a['generation']},gate)
                c.execute("UPDATE recovery_node_journal SET state='fixture_accepted' WHERE action=?",(action,))
                c.execute("UPDATE actions SET state='simulated',result='fixture node accepted; no actual execution' WHERE id=?",(action,))
            return result
        except APIError as exc:
            with self.control.store.db() as c:
                c.execute("UPDATE recovery_node_journal SET state='blocked_before_commit',evidence=? WHERE action=?",(str(exc),action))
                c.execute("UPDATE actions SET state='simulation_failed',result=? WHERE id=?",(str(exc),action))
            return {'state':'blocked_before_commit','actual_execution':False}
        except Exception:
            # Node may have accepted. Never submit again; query the same id instead.
            with self.control.store.db() as c:c.execute("UPDATE recovery_node_journal SET state='submission_unknown' WHERE action=?",(action,))
            return {'state':'submission_unknown','submission_id':submission,'actual_execution':False}
    def reconcile(self,key,action):
        self._plan(key,action)
        with self.control.store.db() as c:
            journal=c.execute('SELECT * FROM recovery_node_journal WHERE action=?',(action,)).fetchone()
            if not journal:raise APIError(404,'no node journal')
        result=self.node.query(journal['submission'])
        snapshot=self.node.snapshot()
        if snapshot['node_id']!=self.expected_node_id or snapshot['version']!=NODE_VERSION or journal['node']!=self.expected_node_id:
            raise APIError(409,'node identity/version mismatch during reconciliation')
        if result['state']!='fixture_accepted' or result.get('submission_id')!=journal['submission']:
            return {'state':'submission_unknown','submission_id':journal['submission'],'actual_execution':False}
        with self.control.store.db() as c:
            c.execute('UPDATE recovery_node_journal SET state=? WHERE action=?',(result['state'],action))
            c.execute('UPDATE actions SET state=?,result=? WHERE id=?',('simulated' if result['state']=='fixture_accepted' else 'simulation_failed','fixture reconciliation only; no actual execution',action))
        return result
