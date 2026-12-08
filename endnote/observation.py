"""Observer transport health is separate from experiment events and progress."""
import json
from .service import APIError,TERMINAL,number,text
STATES={'reachable','unreachable','blocked','waiting'}
SCHEDULER={'RUNNING','PENDING','CONFIGURING','COMPLETING','COMPLETED','FAILED','TIMEOUT','CANCELLED','NODE_FAIL','OUT_OF_MEMORY'}
LABELS={'ok':'采集正常','source_unreachable':'采集不可达','source_stale':'采集数据过期','reporter_lost':'监控器失联','access_blocked':'接入受阻','events_stale':'实验事件未更新'}
class Observations:
 def __init__(self,store):
  self.store=store
  with store.db() as c:c.execute('CREATE TABLE IF NOT EXISTS task_observations(task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,received REAL NOT NULL,reported REAL NOT NULL,sampled REAL,state TEXT NOT NULL,scheduler TEXT,reason TEXT NOT NULL,event_id TEXT NOT NULL)')
 def record(self,key,task_id,data):
  if not isinstance(data,dict) or set(data)-{'event_id','reported_at','sampled_at','source_state','scheduler_state','reason'}:raise APIError(400,'invalid observation fields')
  event=text(data.get('event_id'),100,'event_id');now=self.store.clock();reported=number(data.get('reported_at'),now-300,now+60,'reported_at');state=data.get('source_state')
  if state not in STATES:raise APIError(400,'invalid source state')
  sampled=data.get('sampled_at')
  if sampled is not None:sampled=number(sampled,0,min(now+60,reported+60),'sampled_at')
  scheduler=data.get('scheduler_state')
  if scheduler is not None and scheduler not in SCHEDULER:raise APIError(400,'invalid scheduler state')
  if state=='reachable' and (sampled is None or scheduler is None):raise APIError(400,'reachable observation needs an actual sample and scheduler state')
  reason=text(data.get('reason',''),120,'reason',empty=True)
  with self.store.db() as c:
   _,task=self.store.auth(c,key,task_id)
   if task['status'] in TERMINAL:raise APIError(409,'task has already ended')
   old=c.execute('SELECT * FROM task_observations WHERE task=?',(task_id,)).fetchone()
   if old and old['event_id']==event:return dict(ok=True,duplicate=True)
   if old and (reported<=old['reported'] or (sampled is not None and old['sampled'] is not None and sampled<old['sampled'])):return dict(ok=True,ignored=True)
   c.execute('INSERT INTO task_observations VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(task) DO UPDATE SET received=excluded.received,reported=excluded.reported,sampled=excluded.sampled,state=excluded.state,scheduler=excluded.scheduler,reason=excluded.reason,event_id=excluded.event_id',(task_id,now,reported,sampled,state,scheduler,reason,event))
   return dict(ok=True,duplicate=False)
 def view(self,c,task):
  v=c.execute('SELECT * FROM task_observations WHERE task=?',(task['id'],)).fetchone()
  if v is None:return None
  now=self.store.clock();timeout=json.loads(task['config'])['heartbeat_timeout'];online=now-v['received']<timeout;age=None if v['sampled'] is None else max(0,now-v['sampled'])
  state='ended' if task['status'] in TERMINAL else 'reporter_lost' if not online else 'access_blocked' if v['state']=='blocked' else 'source_unreachable' if v['state'] in {'unreachable','waiting'} else 'source_stale' if age is None or age>=timeout else 'events_stale' if now-task['heartbeat']>=timeout else 'ok'
  return dict(state=state,label='监控已结束' if state=='ended' else LABELS[state],reporter_online=online,received_at=v['received'],reported_at=v['reported'],sampled_at=v['sampled'],source_age_seconds=age,source_state=v['state'],reason=v['reason'],last_scheduler_state=v['scheduler'],experiment_state=v['scheduler'] if online and v['state']=='reachable' and age is not None and age<timeout else 'unknown')
 def explanation(self,observation):
  v=observation;sample='尚无成功采集' if v['sampled_at'] is None else __import__('time').strftime('%Y-%m-%d %H:%M:%S UTC',__import__('time').gmtime(v['sampled_at']))
  return v['label']+'；最后成功采集：'+sample+'。'+('监控器仍在上报，但计算状态未知；这不证明作业停止。' if v['experiment_state']=='unknown' and v['reporter_online'] else '监控器未及时上报，计算状态未知；需恢复采集后核验。' if not v['reporter_online'] else '采集通道有响应，但实验事件未及时更新，需核验进展。')
