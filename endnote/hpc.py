"""Manual snapshots: dashboard asks, fixed local bridge collects once. No server SSH."""
import json,math,re,secrets
from .service import APIError,digest

ERRORS={'none','connection_timeout','authentication_failed','host_identity_changed','controller_unavailable','query_failed'}
class HPC:
 def __init__(self,store,machines):
  self.store,self.machines=store,machines
  with store.db() as c:
   c.execute('CREATE TABLE IF NOT EXISTS hpc_machines(machine_id TEXT PRIMARY KEY REFERENCES machines(id),bridge_seen REAL)')
   c.execute('CREATE TABLE IF NOT EXISTS hpc_queries(machine_id TEXT PRIMARY KEY REFERENCES hpc_machines(machine_id),id TEXT UNIQUE NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,claimed REAL,finished REAL,result TEXT)')
 def add(self,c,ident):c.execute('INSERT INTO hpc_machines(machine_id) VALUES(?)',(ident,))
 def auth(self,c,key,ident):
  if not isinstance(key,str) or not key.startswith('en_machine_'):raise APIError(401,'machine credential required')
  row=c.execute('SELECT m.enabled FROM machines m JOIN hpc_machines h ON h.machine_id=m.id WHERE m.id=? AND m.key_hash=?',(ident,digest(key))).fetchone()
  if not row:raise APIError(401,'invalid HPC credential')
  if not row[0]:raise APIError(403,'machine disabled')
 def expire(self,c,ident):
  now=self.store.clock()
  c.execute("UPDATE hpc_queries SET state='timeout',finished=? WHERE machine_id=? AND state IN ('pending','querying') AND (created<? OR (claimed IS NOT NULL AND claimed<?))",(now,ident,now-240,now-180))
 def request(self,token,ident,data):
  if data!={}:raise APIError(400,'query accepts no commands or parameters')
  with self.store.db() as c:
   owner=self.machines.access(c,token)
   row=c.execute('SELECT m.enabled FROM machines m JOIN hpc_machines h ON h.machine_id=m.id WHERE m.id=? AND m.recipient_hash=?',(ident,owner)).fetchone()
   if not row:raise APIError(404,'HPC machine not found')
   if not row[0]:raise APIError(403,'machine disabled')
   self.expire(c,ident);old=c.execute('SELECT id,state FROM hpc_queries WHERE machine_id=?',(ident,)).fetchone()
   if old and old['state'] in ['pending','querying']:return dict(id=old['id'],state=old['state'])
   self.store.limit(c,'hpc-query:'+ident,4,60)
   request=secrets.token_hex(16)
   c.execute("INSERT INTO hpc_queries(machine_id,id,state,created) VALUES(?,?,'pending',?) ON CONFLICT(machine_id) DO UPDATE SET id=excluded.id,state='pending',created=excluded.created,claimed=NULL,finished=NULL,result=NULL",(ident,request,self.store.clock()))
  return dict(id=request,state='pending')
 def poll(self,key,ident,data):
  if data!={}:raise APIError(400,'poll accepts no parameters')
  with self.store.db() as c:
   self.auth(c,key,ident);self.store.limit(c,'hpc-poll:'+ident,40,60);self.expire(c,ident)
   c.execute('UPDATE hpc_machines SET bridge_seen=? WHERE machine_id=?',(self.store.clock(),ident))
   row=c.execute("SELECT id FROM hpc_queries WHERE machine_id=? AND state='pending'",(ident,)).fetchone()
   if not row:return dict(request=None)
   c.execute("UPDATE hpc_queries SET state='querying',claimed=? WHERE machine_id=? AND id=? AND state='pending'",(self.store.clock(),ident,row['id']))
  return dict(request=dict(id=row['id'],operation='tianhe_snapshot'))
 @staticmethod
 def validate(data):
  if not isinstance(data,dict) or set(data)!={'connected','error_code','collected_at','partition','account','jobs','truncated'}:raise APIError(400,'invalid HPC snapshot')
  if not isinstance(data['connected'],bool) or not isinstance(data['truncated'],bool) or data['error_code'] not in ERRORS:raise APIError(400,'invalid HPC state')
  if data['connected']!=(data['error_code']=='none'):raise APIError(400,'inconsistent HPC state')
  stamp=data['collected_at']
  if isinstance(stamp,bool) or not isinstance(stamp,(int,float)) or not math.isfinite(stamp) or not 0<stamp<10**11:raise APIError(400,'invalid collection time')
  def counts(d,fields):
   if not isinstance(d,dict) or set(d)!=set(fields):raise APIError(400,'invalid resource fields')
   for v in d.values():
    if v is not None and (isinstance(v,bool) or not isinstance(v,int) or not 0<=v<=10**7):raise APIError(400,'invalid resource count')
  counts(data['partition'],['idle','allocated','mixed','unavailable'])
  counts(data['account'],['running_nodes','running_cpus','pending_jobs','node_limit'])
  if not isinstance(data['jobs'],list) or len(data['jobs'])>40:raise APIError(400,'at most forty job rows')
  for job in data['jobs']:
   if not isinstance(job,dict) or set(job)!={'id','name','state','nodes','cpus','elapsed','reason'}:raise APIError(400,'invalid job row')
   for field,limit in [('id',24),('name',60),('state',32),('elapsed',32),('reason',80)]:
    value=job[field]
    if not isinstance(value,str) or len(value)>limit or any(ord(ch)<32 for ch in value):raise APIError(400,'invalid job text')
   if not re.fullmatch(r'[0-9_+.-]+',job['id']) or not re.fullmatch('[A-Z_+]+',job['state']):raise APIError(400,'invalid job identity/state')
   counts({k:job[k] for k in ['nodes','cpus']},['nodes','cpus'])
  if not data['connected'] and (data['jobs'] or any(v is not None for v in [*data['partition'].values(),*data['account'].values()])):raise APIError(400,'failed query must not invent current data')
  return data
 def finish(self,key,ident,data):
  if not isinstance(data,dict) or set(data)!={'request_id','snapshot'}:raise APIError(400,'invalid result')
  payload=self.validate(data['snapshot'])
  with self.store.db() as c:
   self.auth(c,key,ident);self.expire(c,ident)
   row=c.execute('SELECT id,state FROM hpc_queries WHERE machine_id=?',(ident,)).fetchone()
   if not row or row['id']!=data['request_id'] or row['state']!='querying':raise APIError(409,'query expired or superseded; click again')
   state='done' if payload['connected'] else 'failed'
   c.execute('UPDATE hpc_queries SET state=?,finished=?,result=? WHERE machine_id=?',(state,self.store.clock(),json.dumps(payload,allow_nan=False),ident))
   if payload['connected']:c.execute('UPDATE machines SET received=?,payload=? WHERE id=?',(self.store.clock(),json.dumps({'hpc':payload},allow_nan=False),ident))
  return dict(ok=True,state=state)
 def decorate(self,c,item,now):
  h=c.execute('SELECT bridge_seen FROM hpc_machines WHERE machine_id=?',(item['id'],)).fetchone()
  if not h:return item
  # Snapshot age is not connection health; reading this never requests a new query.
  q=c.execute('SELECT id,state,created,claimed,finished,result FROM hpc_queries WHERE machine_id=?',(item['id'],)).fetchone()
  query=dict(q) if q else None
  if query:
   query['result']=json.loads(query['result']) if query['result'] else None
   if query['state'] in ['pending','querying'] and (now-query['created']>240 or query['claimed'] is not None and now-query['claimed']>180):query['state']='timeout'
  item.update(kind='hpc',state='disabled' if item['state']=='disabled' else 'snapshot' if item['received'] else 'waiting',bridge_online=h['bridge_seen'] is not None and now-h['bridge_seen']<30,query=query)
  return item
