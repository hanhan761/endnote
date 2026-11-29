"""Windows bridge: no SSH until a dashboard click requests one fixed Tianhe snapshot."""
import argparse,json,os,subprocess,sys,time
from pathlib import Path
from urllib.request import Request,urlopen,build_opener,ProxyHandler
from urllib.error import HTTPError
CONFIG = None  # Filled only in the private downloaded copy.
REMOTE = r'''
import getpass,json,os,re,subprocess,time
account_user=getpass.getuser()
partition_name=os.environ.get('ENDNOTE_HPC_PARTITION')

def run(args):return subprocess.check_output(args,universal_newlines=True,timeout=15,stderr=subprocess.DEVNULL)
raw=run(['squeue','-h','-u',account_user,'-o','%i|%T|%D|%C|%M|%r|%j']);jobs=[]
for line in raw.splitlines():
 v=line.split('|',6)
 if len(v)!=7:raise ValueError('Unexpected scheduler format')
 jobs.append(dict(id=v[0].strip(),state=v[1].strip(),nodes=int(v[2]),cpus=int(v[3]),elapsed=v[4].strip(),reason=v[5].strip()[:80],name=v[6].strip()[:60]))
partition=dict(idle=0,allocated=0,mixed=0,unavailable=0)
for line in run(['sinfo',*(['-p',partition_name] if partition_name else []),'-h','-o','%D|%t']).splitlines():
 n,s=line.split('|');s=s.rstrip('*~#$@!%');k='idle' if s=='idle' else 'allocated' if s in ['alloc','allocated'] else 'mixed' if s in ['mix','mixed'] else 'unavailable';partition[k]+=int(n)
assoc=run(['sacctmgr','-n','-P','show','assoc','where','user='+account_user,'format=GrpTRES']);limit=re.search(r'(?:^|,)node=(\d+)',assoc.strip())
active=[j for j in jobs if j['state'] in ['RUNNING','COMPLETING','CONFIGURING']]
account=dict(running_nodes=sum(j['nodes'] for j in active),running_cpus=sum(j['cpus'] for j in active),pending_jobs=sum(j['state']=='PENDING' for j in jobs),node_limit=int(limit.group(1)) if limit else None)
print(json.dumps(dict(connected=True,error_code='none',collected_at=time.time(),partition=partition,account=account,jobs=jobs[:40],truncated=len(jobs)>40)))
'''

def local_appdata():
 value=os.environ.get('LOCALAPPDATA')
 if value:return Path(value)
 if os.name=='nt':
  import ctypes
  buffer=ctypes.create_unicode_buffer(32768)
  if ctypes.windll.shell32.SHGetFolderPathW(None,0x001C,None,0,buffer)!=0:raise OSError('LocalAppData unavailable')
  return Path(buffer.value)
 return Path.home()/'.local/share'
def failed(code):return dict(connected=False,error_code=code,collected_at=time.time(),partition=dict.fromkeys(['idle','allocated','mixed','unavailable']),account=dict.fromkeys(['running_nodes','running_cpus','pending_jobs','node_limit']),jobs=[],truncated=False)
def _observer_interpreters(records,current,allowed):
 # Only previously registered read-only records and these explicit local runtimes.
 norm=lambda p:os.path.normcase(os.path.normpath(str(p)))
 approved={norm(p):str(p) for p in allowed};here=norm(current);selected={}
 for item in records:
  if not item.get('enabled') or item.get('scope')!='read_only_observer':continue
  name=item.get('python')
  if not isinstance(name,str):continue
  key=norm(name)
  if key in approved and key!=here:selected[key]=approved[key]
 return list(selected.values())

_WAKE_OTHER = r'''import json,sys
from pathlib import Path
sys.path.insert(0,str(Path.home()/'.codex/skills/yun/scripts'))
from yun_tianhe_password import load_profile,local_appdata
from yun_tianhe_observer_wakeup import wake_registered_observers
items=wake_registered_observers(load_profile(local_appdata()/'yun/tianhe-ln5-password.json'))
print(json.dumps([dict(job_id=x.get('job_id'),state=x.get('state'),error_type=x.get('error_type')) for x in items]))
'''

def _wake_other_interpreters(records,current,allowed,runner):
 results=[]
 for executable in _observer_interpreters(records,current,allowed):
  try:results.extend(runner(executable))
  except Exception as exc:results.append(dict(state='interpreter_wakeup_failed',error_type=type(exc).__name__))
 return results

def _wake_with_interpreter(executable):
 result=subprocess.run([executable,'-X','utf8','-u','-c',_WAKE_OTHER],stdin=subprocess.DEVNULL,capture_output=True,encoding='utf8',timeout=30,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
 if result.returncode:raise RuntimeError('observer_wakeup_process_failed')
 items=json.loads(result.stdout)
 if not isinstance(items,list) or not all(isinstance(x,dict) for x in items):raise ValueError('invalid_observer_wakeup_result')
 return items

def _effective_recovery_results(results):
 # Each interpreter reports mismatches for the other's records; retain the actual result.
 by_job={};other=[]
 for item in results:
  job=item.get('job_id')
  if not job:other.append(item);continue
  old=by_job.get(job)
  if old is None or (old.get('state')=='interpreter_mismatch' and item.get('state')!='interpreter_mismatch'):by_job[job]=item
 return list(by_job.values())+other

def recover_observers():
 # A successful, pinned machine query is still required by each wake-up helper.
 results=[];error=None
 try:
  sys.path.insert(0,str(Path.home()/'.codex/skills/yun/scripts'))
  from yun_tianhe_password import load_profile
  from yun_tianhe_observer_wakeup import wake_registered_observers,registry_path
  profile=load_profile(local_appdata()/'yun/tianhe-ln5-password.json')
  results.extend(wake_registered_observers(profile))
  registry=json.loads(registry_path().read_text(encoding='utf8'));assert registry.get('schema_version')==1
  local=local_appdata();allowed=[local/'Programs/Python/Python311/python.exe',local/'Microsoft/WindowsApps/PythonSoftwareFoundation.Python.3.11_qbz5n2kfra8p0/python.exe']
  results.extend(_wake_other_interpreters(registry.get('observers',[]),sys.executable,allowed,_wake_with_interpreter))
 except Exception as exc:error=type(exc).__name__
 try:
  # No connection credentials, file paths or private dashboard links are logged.
  directory=local_appdata()/'yun/hpc-machine';directory.mkdir(parents=True,exist_ok=True)
  counts={}
  for item in _effective_recovery_results(results):
   state=item.get('state','unknown');counts[state]=counts.get(state,0)+1
  p=directory/'observer-recovery-health.json';tmp=p.with_name(p.name+'.tmp');tmp.write_text(json.dumps(dict(time=time.time(),states=counts,error_type=error)),encoding='utf8');os.replace(tmp,p)
 except OSError:pass
 return results

def collect_once():
 # All executable code and the profile are local and fixed, never dashboard input.
 skills=Path.home()/'.codex/skills/yun/scripts';profile=local_appdata()/'yun/tianhe-ln5-password.json'
 if not (skills/'yun_tianhe_password.py').is_file() or not profile.is_file():return failed('controller_unavailable')
 source='''import sys,json,shlex
sys.path.insert(0,SCRIPTS)
import yun_tianhe_password as y
def inspect(c,a):
 if a!='preflight':raise ValueError('Snapshot only')
 _,o,e=c.exec_command('bash -lc '+shlex.quote('/usr/bin/python3 -c '+shlex.quote(REMOTE)),timeout=60)
 raw=o.read(50000).decode('utf8','replace');error=e.read(2000);code=o.channel.recv_exit_status()
 if code:raise RuntimeError('Scheduler snapshot failed')
 return {'exit_code':0,'snapshot':json.loads(next(l for l in raw.splitlines() if l.startswith('{')))}
y.run_read_only=inspect
raise SystemExit(y.main(['--profile',PROFILE,'--credentials-dpapi','--auth-timeout','60','--recovery-source','endnote-manual-query']))
'''.replace('SCRIPTS',repr(str(skills))).replace('PROFILE',repr(str(profile))).replace('REMOTE',repr(REMOTE))
 try:
  result=subprocess.run([sys.executable,'-X','utf8','-u','-c',source],input=json.dumps({'action':'close'})+chr(10),capture_output=True,encoding='utf8',timeout=180,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
  events=[]
  for line in result.stdout.splitlines():
   try:events.append(json.loads(line))
   except ValueError:pass
  if result.returncode==0:
   hit=next((e['snapshot'] for e in events if 'snapshot' in e),None)
   if hit:
    if hit.get('connected') is True:recover_observers()
    return hit
  stopped=next((e for e in reversed(events) if e.get('state')=='stopped'),{})
  phase=stopped.get('phase','')
  code='authentication_failed' if phase=='password_authentication' else 'host_identity_changed' if phase=='host_pin_check' else 'connection_timeout' if phase in ['ssh_handshake','fresh_ssh_handshake'] else 'query_failed'
  return failed(code)
 except subprocess.TimeoutExpired:return failed('connection_timeout')
 except OSError:return failed('controller_unavailable')

def request(config,path,data):
 req=Request(config['url']+'/v1/machines/'+config['id']+'/query/'+path,json.dumps(data).encode(),{'Content-Type':'application/json','User-Agent':'endnote/0.1 (+https://github.com/hanhan761/endnote)','Authorization':'Bearer '+config['machine_key']})
 with build_opener(ProxyHandler({})).open(req,timeout=12) as response:return json.load(response)
def cycle(config,collector=collect_once,api=request):
 message=api(config,'poll',{})
 if message.get('request') is None:return False
 job=message['request']
 if set(job)!={'id','operation'} or job['operation']!='tianhe_snapshot' or not isinstance(job['id'],str) or len(job['id'])!=32:raise ValueError('Unsupported query request')
 snapshot=collector()  # Exactly once per claimed manual request, including failure.
 # No result retry can repeat SSH. Expired results are rejected by the server.
 api(config,'result',dict(request_id=job['id'],snapshot=snapshot));return True

def main():
 parser=argparse.ArgumentParser();parser.add_argument('--config');parser.add_argument('--once',action='store_true');args=parser.parse_args()
 config=json.loads(Path(args.config).read_text()) if args.config else CONFIG
 if not isinstance(config,dict) or config.get('url')!='https://am.matterswarm.com/endnote':raise ValueError('Use the private downloaded or configured bridge')
 if os.name!='nt':raise ValueError('Run on the Windows computer with aTrust and its authorized DPAPI credential')
 import msvcrt
 directory=local_appdata()/'yun/hpc-machine';directory.mkdir(exist_ok=True,parents=True)
 lock=open(directory/(config['id']+'.lock'),'a+b')
 if os.fstat(lock.fileno()).st_size==0:lock.write(b'0');lock.flush()
 lock.seek(0)
 try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
 except OSError:return 3
 health_path=directory/'bridge-health.json'
 def health(state,**fields):
  # Persist only operational fields: never request URLs, credentials or exception text.
  value=dict(pid=os.getpid(),time=time.time(),state=state,**fields)
  temporary=health_path.with_suffix('.tmp');temporary.write_text(json.dumps(value),encoding='utf8');temporary.replace(health_path)
 delay=3;last_api_success=None;last_query_success=None
 health('started')
 while True:
  try:
   performed=cycle(config);delay=3;last_api_success=time.time()
   if performed:last_query_success=time.time()
   health('online',last_api_success=last_api_success,last_request_finished=last_query_success)
  except HTTPError as error:
   if error.code in [401,403,404]:
    health('stopped',reason='api_access_rejected',http_status=error.code);return 2
   delay=min(60,delay*2);health('retrying',error_type=type(error).__name__,http_status=error.code,retry_seconds=delay,last_api_success=last_api_success)
  except Exception as error:
   delay=min(60,delay*2);health('retrying',error_type=type(error).__name__,retry_seconds=delay,last_api_success=last_api_success)
  if args.once:return 0
  time.sleep(delay)
if __name__=='__main__':raise SystemExit(main())
