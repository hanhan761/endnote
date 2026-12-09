"""Operational presentation is separate from independent acceptance.

Reported running/success remains a claim. Missing enrollment is not a new job
state and must not erase a reported failure, queue position or transport outage.
"""
import json

def task_display(task,assessment,now):
 if assessment and assessment['state']!='unverified':
  return dict(state=assessment['state'],label=assessment['label'],basis='independent')
 config=json.loads(task['config']);metrics=json.loads(task['metrics']);state=task['status']
 if state=='running':
  if 'heartbeat_timeout' in config['notify_on'] and now-task['heartbeat']>=config['heartbeat_timeout']:state='outage'
  elif metrics.get('endnote_queued')==1:state='queued'
  elif task['heartbeat_seq']==0:state='waiting'
 labels={'running':'上报运行','queued':'上报排队','waiting':'等待上报','outage':'上报失联','succeeded':'上报结束','failed':'上报失败','cancelled':'上报取消'}
 return dict(state=state,label=labels.get(state,'状态未知'),basis='reported')
