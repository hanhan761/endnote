"""Durable incident, MCP subscription and simulation-only recovery control.

Recovery has no shell/process adapter and cannot execute real experiments.
"""
import hashlib
import hmac
import json
import re
import secrets
from .service import APIError, digest, number, text
from .events import canonical, iso, headers, destination, signing_key, challenge, public_post

VERSION = 'endnote-control/1'
EVENT = 'experiment.incident'

def redact(value, limit=4000):
    value = str(value)
    value = re.sub(r'(?i)(["\']?(?:authorization|api[_-]?key|token|secret|password)["\']?\s*[:=]\s*["\']?(?:bearer\s+)?)[^\s,;"\']+', r'\1[redacted]', value)
    value = re.sub(r'(?i)\bbearer\s+[^\s,;"\']+', 'Bearer [redacted]', value)
    value = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', '[private key]', value, flags=re.S)
    value = re.sub(r'en_(?:task|account)_[A-Za-z0-9_-]+|whsec_[A-Za-z0-9+/=]+', '[redacted]', value)
    value = re.sub(r'[A-Za-z0-9.!#$%&*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '[email]', value)
    value = re.sub(r'https?://\S+|[A-Za-z]:[\\/][^\s]+|/(?:home|Users|etc|var)/[^\s]+', '[private location]', value)
    return value[:limit]

class Control:
    def __init__(self, store, transport=public_post):
        self.store, self.transport = store, transport
        with store.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS registry(task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,project TEXT NOT NULL,generation INTEGER NOT NULL DEFAULT 1,manifest TEXT NOT NULL DEFAULT '{}',version INTEGER NOT NULL DEFAULT 1,paused INTEGER NOT NULL DEFAULT 0,budget INTEGER NOT NULL DEFAULT 0,spent INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS project_controls(owner TEXT NOT NULL,project TEXT NOT NULL,paused INTEGER NOT NULL DEFAULT 0,version INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(owner,project));
            CREATE TABLE IF NOT EXISTS incidents(id TEXT PRIMARY KEY,task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,generation INTEGER NOT NULL,reason TEXT NOT NULL,created REAL NOT NULL,mail_id TEXT NOT NULL,processing TEXT NOT NULL DEFAULT 'awaiting_review');
            CREATE TABLE IF NOT EXISTS subscriptions(id TEXT PRIMARY KEY,owner TEXT NOT NULL,credential TEXT NOT NULL,task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,url TEXT NOT NULL,secret TEXT NOT NULL,old_secret TEXT,rotate_until REAL,expires REAL NOT NULL,verified REAL NOT NULL,active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS machine_outbox(id TEXT PRIMARY KEY,incident TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,subscription TEXT NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,body TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,next_at REAL NOT NULL,lease REAL NOT NULL DEFAULT 0,error TEXT,accepted REAL,UNIQUE(incident,subscription));
            CREATE TABLE IF NOT EXISTS run_logs(task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,seq INTEGER NOT NULL,body TEXT NOT NULL,PRIMARY KEY(task,seq));
            CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,incident TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,kind TEXT NOT NULL,version INTEGER NOT NULL,manifest_hash TEXT NOT NULL,cost INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'planned',result TEXT NOT NULL DEFAULT '',created REAL NOT NULL,lease REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS run_cursors(task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,sequence INTEGER NOT NULL DEFAULT -1);
            ''')
            if 'auth_kind' not in {x[1] for x in c.execute('PRAGMA table_info(subscriptions)')}:
                c.execute("ALTER TABLE subscriptions ADD COLUMN auth_kind TEXT NOT NULL DEFAULT 'account'")
            if 'project_version' not in {x[1] for x in c.execute('PRAGMA table_info(actions)')}:
                c.execute('ALTER TABLE actions ADD COLUMN project_version INTEGER NOT NULL DEFAULT 0')

    def principal(self, c, key, task=None,scope='endnote:read'):
        if task is not None and (not isinstance(task,str) or not re.fullmatch(r'[0-9a-f]{32}',task)):
            raise APIError(400,'invalid registered run ID')
        from .oauth import OAuthPrincipal, authorized
        if isinstance(key,OAuthPrincipal):account,run,_,_=authorized(c,key,self.store.clock(),task,scope)
        else:account, run = self.store.auth(c, key, task)
        if not account: raise APIError(403, 'account credential required')
        if task and not c.execute('SELECT 1 FROM registry WHERE task=?', (task,)).fetchone():
            raise APIError(404, 'run is not registered')
        return account, run

    def credential(self,key):
        from .oauth import OAuthPrincipal
        return key.grant if isinstance(key,OAuthPrincipal) else digest(key)

    def subscription_access(self,c,row,now):
        if row['auth_kind']=='oauth':
            from .oauth import OAuthPrincipal,authorized
            try:
                if self.store.mcp_oauth is None:return False
                if hasattr(self.store.mcp_oauth,'active') and not self.store.mcp_oauth.active(c,row['credential']):return False
                self.principal(c,OAuthPrincipal(row['credential']),row['task'],'endnote:events')
                return True
            except APIError:return False
        return bool(c.execute('SELECT 1 FROM accounts a JOIN tasks t ON t.owner=a.id JOIN registry r ON r.task=t.id WHERE a.id=? AND a.key_hash=? AND t.id=?',(row['owner'],row['credential'],row['task'])).fetchone())

    def register(self, key, task, project, manifest=None, budget=0):
        if not isinstance(task,str) or not re.fullmatch(r'[0-9a-f]{32}',task):raise APIError(400,'invalid run ID')
        project=text(project,60,'project')
        manifest={} if manifest is None else manifest
        if not isinstance(manifest,dict) or len(canonical(manifest))>8000: raise APIError(400,'invalid manifest')
        allowed={'version','code_hash','config_hash','checkpoint_hash','checkpoint_complete','process_state','generation'}
        if set(manifest)-allowed: raise APIError(400,'unknown manifest field')
        for field in ('code_hash','config_hash','checkpoint_hash'):
            if field in manifest and (not isinstance(manifest[field],str) or not re.fullmatch(r'[0-9a-f]{64}',manifest[field])):
                raise APIError(400,'manifest hashes must be SHA-256 hex digests')
        if 'checkpoint_complete' in manifest and not isinstance(manifest['checkpoint_complete'],bool):raise APIError(400,'invalid checkpoint completeness')
        if 'process_state' in manifest and manifest['process_state'] not in {'absent','running','unknown'}:raise APIError(400,'invalid process state')
        generation=manifest.get('generation',1)
        number(generation,1,1000000,'generation');number(budget,0,1000,'budget')
        if not isinstance(generation,int) or not isinstance(budget,int):raise APIError(400,'integer required')
        with self.store.db() as c:
            account,run=self.store.auth(c,key,task)
            if not account:raise APIError(403,'account credential required')
            if c.execute('SELECT 1 FROM registry WHERE task=?',(task,)).fetchone():raise APIError(409,'already registered; immutable manifest')
            c.execute('INSERT INTO registry(task,project,generation,manifest,budget) VALUES(?,?,?,?,?)',(task,project,generation,canonical(manifest),budget))
            c.execute('INSERT INTO project_controls(owner,project) VALUES(?,?) ON CONFLICT DO NOTHING',(account['id'],project))
        return {'registered':True,'real_recovery_enabled':False}

    def incident(self,c,task,reason,mail_id):
        registry=c.execute('SELECT * FROM registry WHERE task=?',(task['id'],)).fetchone()
        generation=registry['generation'] if registry else 1
        c.execute('INSERT INTO incidents(id,task,generation,reason,created,mail_id) VALUES(?,?,?,?,?,?)',
                  (mail_id,task['id'],generation,redact(reason,200),self.store.clock(),mail_id))
        if not registry:return
        body=canonical({'eventId':mail_id,'name':EVENT,'timestamp':iso(self.store.clock()),'cursor':None,
                        'data':{'incident_id':mail_id,'run_id':task['id'],'generation':generation,'project':registry['project'],'reason':redact(reason,200)}})
        for sub in c.execute('SELECT id FROM subscriptions WHERE task=? AND active=1 AND expires>?',(task['id'],self.store.clock())):
            c.execute('INSERT INTO machine_outbox(id,incident,subscription,body,next_at) VALUES(?,?,?,?,?)',
                      (digest(mail_id+sub['id']),mail_id,sub['id'],body,self.store.clock()))
        self.store.wakeup.set()

    def subscribe(self,key,params):
        if set(params)-{'name','arguments','delivery','cursor','ttlMs'}:raise APIError(400,'unknown subscription field')
        if params.get('name')!=EVENT or params.get('cursor') is not None:raise APIError(400,'unsupported event or cursor')
        arguments=params.get('arguments',{})
        if not isinstance(arguments,dict) or set(arguments)!={'run_id'}:raise APIError(400,'run_id filter required')
        delivery=params.get('delivery',{})
        if not isinstance(delivery,dict) or set(delivery)!={'mode','url','secret'} or delivery['mode']!='webhook':raise APIError(400,'webhook delivery required')
        url=delivery['url'];secret=delivery['secret'];destination(url);signing_key(secret)
        ttl=params.get('ttlMs',3600000)
        ttl=3600000 if ttl is None else number(ttl,60000,86400000,'ttlMs')
        with self.store.db() as c:
            account,_=self.principal(c,key,arguments['run_id'],'endnote:events');owner=account['id']
            sub_id='sub_'+digest(canonical([owner,url,EVENT,arguments]))
            existing=c.execute('SELECT * FROM subscriptions WHERE id=?',(sub_id,)).fetchone()
            cached=existing and existing['verified']>self.store.clock()-300 and existing['secret']==secret
        # Callback validation/verification is outside database transactions.
        if not cached:challenge(self.transport,url,secret,sub_id,self.store.clock())
        with self.store.db() as c:
            self.principal(c,key,arguments['run_id'],'endnote:events')
            expires=self.store.clock()+ttl/1000
            from .oauth import OAuthPrincipal, authorized
            oauth=isinstance(key,OAuthPrincipal)
            if oauth:expires=min(expires,authorized(c,key,self.store.clock(),arguments['run_id'],'endnote:events')[2]['expires'])
            old=existing['secret'] if existing and existing['secret']!=secret else (existing['old_secret'] if existing else None)
            rotation=self.store.clock()+300 if existing and existing['secret']!=secret else (existing['rotate_until'] if existing else 0)
            c.execute('INSERT INTO subscriptions(id,owner,credential,task,url,secret,old_secret,rotate_until,expires,verified,active) VALUES(?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET credential=excluded.credential,secret=excluded.secret,old_secret=excluded.old_secret,rotate_until=excluded.rotate_until,expires=excluded.expires,verified=excluded.verified,active=1',
                      (sub_id,owner,self.credential(key),arguments['run_id'],url,secret,old,rotation,expires,self.store.clock()))
            c.execute('UPDATE subscriptions SET auth_kind=? WHERE id=?',('oauth' if oauth else 'account',sub_id))
        return {'id':sub_id,'refreshBefore':iso(expires),'cursor':None,'truncated':False}

    def unsubscribe(self,key,params):
        args=params.get('arguments',{});delivery=params.get('delivery',{})
        if params.get('name')!=EVENT or not isinstance(args,dict) or set(args)!={'run_id'} or not isinstance(delivery,dict) or set(delivery)-{'mode','url','secret'} or delivery.get('mode')!='webhook':raise APIError(400,'invalid subscription')
        destination(delivery.get('url'))
        with self.store.db() as c:
            account,_=self.principal(c,key,args['run_id'],'endnote:events')
            sub_id='sub_'+digest(canonical([account['id'],delivery.get('url'),EVENT,args]))
            c.execute('UPDATE subscriptions SET active=0 WHERE id=? AND owner=?',(sub_id,account['id']))
            c.execute("UPDATE machine_outbox SET state='cancelled' WHERE subscription=? AND state IN ('pending','sending')",(sub_id,))
        return {}

    def deliver_one(self):
        now=self.store.clock()
        with self.store.db() as c:
            row=c.execute("SELECT o.*,s.url,s.secret,s.old_secret,s.rotate_until,s.owner,s.credential,s.task,s.active,s.expires,s.auth_kind FROM machine_outbox o JOIN subscriptions s ON s.id=o.subscription WHERE (o.state='pending' AND o.next_at<=?) OR (o.state='sending' AND o.lease<=?) ORDER BY o.next_at LIMIT 1",(now,now)).fetchone()
            if not row:return False
            access=self.subscription_access(c,row,now)
            if not access or not row['active'] or row['expires']<=now:
                c.execute("UPDATE machine_outbox SET state='cancelled',error='access_or_subscription_expired' WHERE id=?",(row['id'],));return True
            if row['attempts']>=8:
                c.execute("UPDATE machine_outbox SET state='dead',error='retry_exhausted' WHERE id=?",(row['id'],));return True
            attempt=row['attempts']+1
            c.execute("UPDATE machine_outbox SET state='sending',lease=?,attempts=? WHERE id=?",(now+30,attempt,row['id']))
        body=row['body'].encode();event_id=json.loads(body)['eventId']
        error=None
        try:
            old=row['old_secret'] if row['rotate_until'] and now<row['rotate_until'] else None
            status,_=self.transport(row['url'],body,headers(row['secret'],row['subscription'],event_id,now,body,old))
            state='accepted' if 200<=status<300 else 'dead' if status in {410,413} or 400<=status<500 and status not in {408,429} or attempt>=8 else 'pending'
            if state!='accepted':error='http_'+str(status)
        except Exception as exc:
            state='dead' if attempt>=8 else 'pending';error=type(exc).__name__
        with self.store.db() as c:
            c.execute("UPDATE machine_outbox SET state=?,next_at=?,lease=0,error=?,accepted=? WHERE id=? AND state='sending' AND attempts=?",
                      (state,now+min(3600,15*2**attempt),error,now if state=='accepted' else None,row['id'],attempt))
        return True

    def status(self,key,task=None):
        with self.store.db() as c:
            account,_=self.principal(c,key,task)
            from .oauth import OAuthPrincipal,authorized
            scope_clause='';scope_args=[]
            if isinstance(key,OAuthPrincipal):
                allowed=authorized(c,key,self.store.clock())[3]
                scope_clause=' AND t.id IN ('+','.join('?' for _ in allowed)+')';scope_args=allowed
            rows=c.execute('SELECT t.id,t.name,t.status,t.heartbeat,t.heartbeat_seq,t.config,r.*,p.paused AS project_paused,p.version AS project_version FROM tasks t JOIN registry r ON r.task=t.id JOIN project_controls p ON p.owner=t.owner AND p.project=r.project WHERE t.owner=?'+(' AND t.id=?' if task else '')+scope_clause+' ORDER BY t.created DESC LIMIT 200', [account['id']]+([task] if task else [])+scope_args).fetchall()
            result=[]
            for row in rows:
                item={k:row[k] for k in ['id','name','status','heartbeat','heartbeat_seq','project','generation','version','paused','budget','spent','project_paused','project_version']}
                item['assessment']=self.store.progress_guard.view(c,row)
                item['name']=redact(item['name'],100)
                item['heartbeat_timeout']=json.loads(row['config'])['heartbeat_timeout']
                item['incidents']=[]
                for event in c.execute('SELECT * FROM incidents WHERE task=? ORDER BY created DESC LIMIT 40',(row['id'],)):
                    incident=dict(event)
                    mail=c.execute('SELECT state,attempts,error FROM notices WHERE id=?',(event['mail_id'],)).fetchone()
                    deferred=c.execute('SELECT 1 FROM deferred WHERE id=?',(event['mail_id'],)).fetchone()
                    incident['mail']=dict(mail) if mail else {'state':'deferred' if deferred else 'unavailable'}
                    deliveries=[dict(x) for x in c.execute('SELECT state,attempts,error,accepted FROM machine_outbox WHERE incident=?',(event['id'],))]
                    incident['dot']=deliveries or [{'state':'not_connected'}]
                    incident['actions']=[dict(x) for x in c.execute('SELECT id,kind,state,result,cost FROM actions WHERE incident=?',(event['id'],))]
                    item['incidents'].append(incident)
                item['dot_connected']=any(self.subscription_access(c,sub,self.store.clock()) for sub in c.execute('SELECT * FROM subscriptions WHERE task=? AND active=1 AND expires>?',(row['id'],self.store.clock())).fetchall())
                result.append(item)
            return {'runs':result,'now':self.store.clock(),'version':VERSION,'real_recovery_enabled':False,
                    'csrf':None if isinstance(key,OAuthPrincipal) else self.csrf(key),'processing_note':'Receipt is independent of dot processing; processing remains unconfirmed.'}

    def csrf(self,key):
        # Bound to credential and a bounded time bucket, distinct from unsubscribe tokens.
        return hmac.new(key.encode(), ('pause:'+str(int(self.store.clock()//1800))).encode(),hashlib.sha256).hexdigest()

    def pause(self,key,task,paused,expected,csrf,project=False):
        if not isinstance(paused,bool) or not isinstance(expected,int):raise APIError(400,'invalid pause state/version')
        if not isinstance(csrf,str) or not hmac.compare_digest(csrf,self.csrf(key)):raise APIError(403,'invalid CSRF token')
        with self.store.db() as c:
            account,_=self.principal(c,key,task)
            row=c.execute('SELECT * FROM registry WHERE task=?',(task,)).fetchone()
            if project:
                result=c.execute('UPDATE project_controls SET paused=?,version=version+1 WHERE owner=? AND project=? AND version=?',(paused,account['id'],row['project'],expected))
            else:result=c.execute('UPDATE registry SET paused=?,version=version+1 WHERE task=? AND version=?',(paused,task,expected))
            if result.rowcount!=1:raise APIError(409,'control changed; refresh before retry')
        return {'paused':paused,'version':expected+1,'scope':'project' if project else 'run'}

    def append_log(self,key,task,seq,body):
        number(seq,0,1000000000,'sequence');text(body,4000,'log',empty=True)
        if not isinstance(seq,int):raise APIError(400,'integer sequence required')
        with self.store.db() as c:
            self.principal(c,key,task)
            c.execute('INSERT INTO run_logs VALUES(?,?,?) ON CONFLICT DO NOTHING',(task,seq,redact(body)))
            c.execute('DELETE FROM run_logs WHERE task=? AND seq NOT IN (SELECT seq FROM run_logs WHERE task=? ORDER BY seq DESC LIMIT 100)',(task,task))
        return {'ok':True}

    def logs(self,key,task,limit=2000):
        number(limit,1,4000,'log limit')
        if not isinstance(limit,int):raise APIError(400,'integer limit required')
        with self.store.db() as c:
            self.principal(c,key,task)
            rows=list(reversed(c.execute('SELECT body FROM run_logs WHERE task=? ORDER BY seq DESC LIMIT 100',(task,)).fetchall()))
            value='\n'.join(x[0] for x in rows)
            return {'run_id':task,'text':redact(value[-limit:],limit),'truncated':len(value)>limit,'source':'registered log snapshots'}

    def plan(self,key,incident,kind,cost=1):
        if kind not in {'checkpoint_resume','temporary_api_retry','scientific_change'}:raise APIError(400,'unknown recovery kind')
        number(cost,1,100,'cost')
        if not isinstance(cost,int):raise APIError(400,'integer cost required')
        with self.store.db() as c:
            event=c.execute('SELECT * FROM incidents WHERE id=?',(incident,)).fetchone()
            if not event:raise APIError(404,'incident not found')
            self.principal(c,key,event['task'])
            run=c.execute('SELECT * FROM registry WHERE task=?',(event['task'],)).fetchone()
            project_version=c.execute('SELECT version FROM project_controls WHERE owner=? AND project=?',(c.execute('SELECT owner FROM tasks WHERE id=?',(event['task'],)).fetchone()[0],run['project'])).fetchone()[0]
            uncertain=c.execute("SELECT id FROM actions WHERE incident=? AND kind=? AND state IN ('submitted','submission_unknown')",(incident,kind)).fetchone()
            if uncertain:return {'id':uncertain[0],'real_recovery_enabled':False,'blocked':'submission reconciliation required'}
            aid=digest(canonical([incident,kind,run['version'],project_version,digest(run['manifest'])]))
            c.execute('INSERT INTO actions(id,incident,kind,version,manifest_hash,cost,state,created,project_version) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING',
                      (aid,incident,kind,run['version'],digest(run['manifest']),cost,'approval_required' if kind=='scientific_change' else 'planned',self.store.clock(),project_version))
        return {'id':aid,'real_recovery_enabled':False}

    def simulate(self,key,action,proof):
        if not isinstance(proof,dict):raise APIError(400,'proof required')
        number(proof.get('lease_until',0),0,1e12,'lease expiration')
        if proof.get('outcome','success') not in {'success','unknown','failure'}:raise APIError(400,'invalid simulation outcome')
        with self.store.db() as c:
            a=c.execute('SELECT a.*,i.task,i.generation,i.mail_id FROM actions a JOIN incidents i ON i.id=a.incident WHERE a.id=?',(action,)).fetchone()
            if not a:raise APIError(404,'action not found')
            account,task=self.principal(c,key,a['task'])
            if a['state'] in {'simulated','simulation_failed','submission_unknown','submitted'}:return {'state':a['state'],'duplicate':True}
            r=c.execute('SELECT * FROM registry WHERE task=?',(a['task'],)).fetchone()
            p=c.execute('SELECT * FROM project_controls WHERE owner=? AND project=?',(account['id'],r['project'])).fetchone()
            manifest=json.loads(r['manifest'])
            reason=None
            if a['kind']=='scientific_change':reason='human_approval_required'
            elif r['paused'] or p['paused']:reason='paused'
            elif a['version']!=r['version'] or a['project_version']!=p['version'] or a['manifest_hash']!=digest(r['manifest']) or a['generation']!=r['generation']:reason='stale_plan'
            elif proof.get('version')!=VERSION or proof.get('manifest_hash')!=a['manifest_hash']:reason='version_or_manifest'
            elif proof.get('lease_until',0)<=self.store.clock() or proof.get('lock_owner')!=a['id']:reason='lease_or_lock'
            elif proof.get('process_state')!='absent' or manifest.get('process_state')!='absent':reason='process_not_confirmed_absent'
            elif manifest.get('version')!=VERSION or not manifest.get('code_hash') or not manifest.get('config_hash'):reason='manifest_incomplete'
            elif a['kind']=='checkpoint_resume' and (manifest.get('checkpoint_complete') is not True or not manifest.get('checkpoint_hash') or proof.get('checkpoint_hash')!=manifest['checkpoint_hash']):reason='checkpoint_incomplete'
            elif r['spent']+a['cost']>r['budget']:reason='budget_exhausted'
            else:
                mail=c.execute('SELECT state FROM notices WHERE id=?',(a['mail_id'],)).fetchone()
                deliveries=c.execute('SELECT state FROM machine_outbox WHERE incident=?',(a['incident'],)).fetchall()
                if not mail or mail[0]!='sent' or not deliveries or any(x[0]!='accepted' for x in deliveries):reason='notification_unconfirmed'
            if reason:
                c.execute("UPDATE actions SET state='blocked',result=? WHERE id=?",(reason,action))
                return {'state':'blocked','reason':reason}
            # Pause and submission decision serialize in the same BEGIN IMMEDIATE.
            # Only simulation is implemented: proof is a fixture, never actual server evidence.
            state='submission_unknown' if proof.get('outcome')=='unknown' else 'simulation_failed' if proof.get('outcome')=='failure' else 'simulated'
            c.execute('UPDATE registry SET spent=spent+? WHERE task=?',(a['cost'],a['task']))
            c.execute('UPDATE actions SET state=?,result=?,lease=? WHERE id=?',(state,'simulation only; no experiment submitted',proof['lease_until'],action))
            return {'state':state,'real_recovery_enabled':False}
