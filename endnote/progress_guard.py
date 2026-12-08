"""Independent progress assessment. Reporter events are claims, never attestations.

Enrollment is a trusted LOCAL administrative operation; no public enrollment API.
The independent adapter owns the per-task attestation key, not the experiment.
Audit rows deliberately have no FK to the 30-day task retention table.
"""
import hashlib
import hmac
import json
import math
import secrets
from .service import APIError


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise APIError(400, message)


def integer(v):
    return type(v) is int and v >= 0


class ProgressGuard:
    def __init__(self, store):
        self.store = store
        with store.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS guard_contracts(task TEXT PRIMARY KEY, owner TEXT NOT NULL, contract TEXT NOT NULL, digest TEXT NOT NULL, key_hash TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS guard_evidence(task TEXT NOT NULL,event_id TEXT NOT NULL,sequence INTEGER NOT NULL,sampled REAL NOT NULL,received REAL NOT NULL,body TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(task,event_id),UNIQUE(task,sequence));
            CREATE TABLE IF NOT EXISTS guard_audit(id INTEGER PRIMARY KEY,task TEXT NOT NULL,created REAL NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,digest TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS guard_audit_task ON guard_audit(task,id);
            ''')

    def audit(self, c, task, kind, body):
        encoded = canonical(body)
        c.execute('INSERT INTO guard_audit(task,created,kind,body,digest) VALUES(?,?,?,?,?)',
                  (task, self.store.clock(), kind, encoded, sha(encoded)))

    def enroll(self, task, contract):
        """Local operator only. Returns secret once; never log this result."""
        fields = {'version','attempt','source_id','kind','unit','total','code_sha256','config_sha256','rules_sha256','freshness_seconds'}
        require(isinstance(contract, dict) and set(contract) == fields, 'exact immutable contract required')
        require(contract['version'] == 1 and contract['kind'] in {'experiment','archive'}, 'unsupported contract')
        for field in ('attempt','source_id','unit'):
            require(isinstance(contract[field], str) and 0 < len(contract[field]) <= 160, 'invalid contract identity')
        require(integer(contract['total']) and contract['total'] > 0, 'positive fixed total required')
        require(type(contract['freshness_seconds']) is int and 30 <= contract['freshness_seconds'] <= 86400, 'invalid freshness')
        for field in ('code_sha256','config_sha256','rules_sha256'):
            v = contract[field]
            require(isinstance(v,str) and len(v)==64 and all(x in '0123456789abcdef' for x in v), 'SHA256 required')
        body = canonical(contract)
        token = 'en_verify_' + secrets.token_urlsafe(32)
        with self.store.db() as c:
            row = c.execute('SELECT owner FROM tasks WHERE id=?',(task,)).fetchone()
            if row is None: raise APIError(404,'task not found')
            if c.execute('SELECT 1 FROM guard_contracts WHERE task=?',(task,)).fetchone():
                raise APIError(409,'contract immutable; new attempt requires a new task')
            c.execute('INSERT INTO guard_contracts VALUES(?,?,?,?,?,?)',(task,row['owner'],body,sha(body),sha(token),self.store.clock()))
            self.audit(c,task,'enrolled',{'contract':contract,'contract_sha256':sha(body)})
        return {'verification_key':token,'contract_sha256':sha(body)}

    def claim(self,c,task,data):
        # Heartbeats are transport liveness, not experimental evidence.
        if data.get('type') != 'heartbeat' or data.get('metrics'):
            self.audit(c,task,'claim',data)

    def record(self,key,task,data):
        with self.store.db() as c:
            reg=c.execute('SELECT * FROM guard_contracts WHERE task=?',(task,)).fetchone()
            if not reg or not hmac.compare_digest(reg['key_hash'],sha(key)):
                raise APIError(403,'independent verification credential required')
            cfg=json.loads(reg['contract']); now=self.store.clock()
            fields={'event_id','sequence','sampled_at','contract_sha256','attempt','source_id','execution','completed','accepted','acceptance','evidence_sha256','cleanup_verified'}
            require(isinstance(data,dict) and set(data)==fields,'invalid attestation fields')
            require(isinstance(data['event_id'],str) and 0<len(data['event_id'])<=100,'invalid event id')
            require(integer(data['sequence']),'invalid sequence')
            require(type(data['sampled_at']) in (int,float) and math.isfinite(data['sampled_at']) and 0<=data['sampled_at']<=now+30,'invalid source timestamp')
            require(data['contract_sha256']==reg['digest'] and data['attempt']==cfg['attempt'] and data['source_id']==cfg['source_id'],'evidence identity mismatch')
            require(data['execution'] in {'queued','running','finished','failed','cancelled','unknown'},'invalid execution')
            require(data['acceptance'] in {'pending','passed','not_met','unknown'},'invalid acceptance')
            require(integer(data['completed']) and integer(data['accepted']) and data['accepted']<=data['completed']<=cfg['total'],'invalid count')
            require(type(data['cleanup_verified']) is bool,'invalid cleanup evidence')
            proof=data['evidence_sha256']
            require(isinstance(proof,str) and len(proof)==64 and all(x in '0123456789abcdef' for x in proof),'source evidence digest required')
            require(data['acceptance']!='passed' or (data['execution']=='finished' and data['completed']==cfg['total'] and data['accepted']==cfg['total']),'completion contract not satisfied')
            require(not data['cleanup_verified'] or (cfg['kind']=='archive' and data['acceptance']=='passed'),'cleanup requires verified archive')
            body=canonical(data)
            old=c.execute('SELECT * FROM guard_evidence WHERE task=? AND event_id=?',(task,data['event_id'])).fetchone()
            if old:
                if old['digest']!=sha(body):raise APIError(409,'event id reused with different evidence')
                return {'ok':True,'duplicate':True}
            last=c.execute('SELECT * FROM guard_evidence WHERE task=? ORDER BY sequence DESC LIMIT 1',(task,)).fetchone()
            if last and (data['sequence']<=last['sequence'] or data['sampled_at']<last['sampled']):
                raise APIError(409,'stale evidence')
            if last:
                prev=json.loads(last['body'])
                require(data['completed']>=prev['completed'] and data['accepted']>=prev['accepted'],'count regression requires audited new attempt')
                if prev['execution'] in {'finished','failed','cancelled'}:
                    require(data['execution']==prev['execution'],'terminal execution is immutable')
            c.execute('INSERT INTO guard_evidence VALUES(?,?,?,?,?,?,?)',(task,data['event_id'],data['sequence'],data['sampled_at'],now,body,sha(body)))
            self.audit(c,task,'attestation',data)
            row=c.execute('SELECT * FROM tasks WHERE id=?',(task,)).fetchone()
            if row:
                verdict=self.view(c,row)
                if verdict['state']=='conflict':
                    # Existing incident outbox; one contradiction incident per task/attempt.
                    self.store.trigger(c,row,'guard:conflict','progress_conflict')
                elif verdict['state']=='succeeded':
                    c.execute("UPDATE notices SET state='pending' WHERE task=? AND kind='succeeded' AND state='guard_held'",(task,))
                    config=json.loads(row['config'])
                    if 'succeeded' in config['notify_on']:
                        self.store.trigger(c,row,'succeeded','succeeded')
            return {'ok':True,'duplicate':False}

    def view(self,c,task):
        reg=c.execute('SELECT * FROM guard_contracts WHERE task=?',(task['id'],)).fetchone()
        result={'version':1,'reported_status':task['status'],'state':'unverified','label':'上报未核验','execution':'unknown','verification':'unverified','progress':None,'checked_at':None,'cleanup_allowed':False}
        if not reg:return result
        cfg=json.loads(reg['contract'])
        result.update(contract_sha256=reg['digest'],attempt=cfg['attempt'])
        ev=c.execute('SELECT * FROM guard_evidence WHERE task=? ORDER BY sequence DESC LIMIT 1',(task['id'],)).fetchone()
        if not ev:return result
        d=json.loads(ev['body']); age=max(0,self.store.clock()-ev['sampled'])
        terminal=d['execution'] in {'finished','failed','cancelled'}
        fresh=age<cfg['freshness_seconds']
        result.update(checked_at=ev['sampled'],received_at=ev['received'],evidence_sha256=d['evidence_sha256'],source_id=cfg['source_id'],source_age_seconds=age)
        result['progress']={'current':d['completed'],'accepted':d['accepted'],'total':cfg['total'],'unit':cfg['unit'],'sampled_at':ev['sampled'],'historical':not fresh and not terminal}
        if not fresh and not terminal:
            result.update(state='unknown',label='证据过期，状态未知',verification='stale');return result
        execution=d['execution'];state=execution
        label={'queued':'已核实排队','running':'已核实运行','finished':'计算已结束，待验收','failed':'已核实执行失败','cancelled':'已核实取消','unknown':'计算状态未知'}[execution]
        verification='pending'
        if execution=='finished':
            state='awaiting_verification'
            if d['acceptance']=='passed':state='succeeded';label='已核验完成';verification='passed'
            elif d['acceptance']=='not_met':label='已结束，验收未通过';verification='not_met'
        claimed=task['status']
        if (claimed=='running' and execution in {'failed','cancelled'}) or (claimed=='succeeded' and (execution!='finished' or d['completed']<cfg['total'] or d['acceptance']=='not_met')) or (claimed in {'failed','cancelled'} and execution in {'queued','running','finished'}):
            state='conflict';label='上报与证据不一致';verification='conflict'
        # Historical terminal events may precede enrollment. Keep raw records, expose verdict separately.
        result.update(state=state,label=label,execution=execution,verification=verification,
                      cleanup_allowed=bool(d['cleanup_verified'] and fresh and state=='succeeded'))
        return result

    def get(self,key,task):
        with self.store.db() as c:
            _,row=self.store.auth(c,key,task)
            result=self.view(c,row)
            result['audit']=[{'kind':v['kind'],'created_at':v['created'],'sha256':v['digest'],'data':json.loads(v['body'])} for v in c.execute('SELECT kind,created,digest,body FROM guard_audit WHERE task=? ORDER BY id DESC LIMIT 50',(task,))]
            return result
