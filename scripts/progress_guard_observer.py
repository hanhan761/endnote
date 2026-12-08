"""Read-only observer runner for an operator-installed profile (not a public API).
Enrollment and keys must be installed separately by the service operator.
"""
import argparse,hashlib,json,os,time
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler
from urllib.parse import urlsplit
from endnote.guard_sources import inspect_experiment,inspect_hq,inspect_archive


def save(path,value):
 path=Path(path);temporary=path.with_suffix(path.suffix+'.tmp')
 fd=os.open(temporary,os.O_CREAT|os.O_WRONLY|os.O_TRUNC,0o600)
 with os.fdopen(fd,'w') as stream:
  json.dump(value,stream);stream.flush();os.fsync(stream.fileno())
 os.replace(temporary,path)


def once(profile):
 cfg=json.loads(Path(profile).read_text())
 endpoint=urlsplit(cfg['endpoint'])
 if endpoint.scheme!='https' and not (endpoint.scheme=='http' and endpoint.hostname in {'127.0.0.1','localhost','::1'}):raise ValueError('HTTPS or loopback required')
 if endpoint.username or endpoint.password:raise ValueError('userinfo forbidden')
 state_path=Path(cfg['state_file'])
 if state_path.exists():
  last=json.loads(state_path.read_text())
  if last.get('execution') in {'finished','failed','cancelled'}:return last['execution']
 for name in ('code','config','rules'):
  path=Path(cfg['version_files'][name]);hasher=hashlib.sha256()
  with path.open('rb') as stream:
   for chunk in iter(lambda:stream.read(1024*1024),b''):hasher.update(chunk)
  if hasher.hexdigest()!=cfg['version_sha256'][name]:raise ValueError('frozen source version changed')
 sampled=time.time()
 if cfg.get('kind')=='archive':
  # Operator installs the existing managed physical-only client, never a public import path.
  from managed_drive_api import API
  from urllib.parse import quote
  api=API()
  def metadata(identifier):
   if not identifier or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in identifier):raise ValueError('invalid object id')
   return api.request('GET','/drive/v3/files/'+quote(identifier,safe='')+'?fields=id,size,trashed,md5Checksum,sha256Checksum')['data']
  evidence=inspect_archive(json.loads(Path(cfg['manifest_file']).read_text()),metadata)
 else:
  evidence=inspect_experiment(cfg['root'],cfg['cases'])
 if cfg.get('hq'):
  state,proof=inspect_hq(**cfg['hq'])
  if state!='unknown':
   if evidence['execution'] in {'finished','failed'} and state in {'running','queued'}:evidence['execution']='unknown'
   elif state in {'running','queued'} or evidence['execution']=='unknown':evidence['execution']=state if state!='finished' else 'unknown'
  evidence['evidence_sha256']=hashlib.sha256((evidence['evidence_sha256']+proof).encode()).hexdigest()
 # Preserve a retry's exact identity and timestamp across network failures.
 state_path=Path(cfg['state_file']);pending=state_path.with_suffix('.pending.json')
 previous=json.loads(state_path.read_text()) if state_path.exists() else {'sequence':0}
 if pending.exists():payload=json.loads(pending.read_text())
 else:
  sequence=previous['sequence']+1
  payload=dict(evidence,event_id='guard-'+str(sequence),sequence=sequence,sampled_at=sampled,contract_sha256=cfg['contract_sha256'],attempt=cfg['attempt'],source_id=cfg['source_id'])
  save(pending,payload)
 key=Path(cfg['credential_file']).read_text().strip()
 request=Request(cfg['endpoint'],json.dumps(payload).encode(),{'Content-Type':'application/json','Authorization':'Bearer '+key})
 # No proxy fallback. This is the Endnote endpoint, never a Drive upload route.
 with build_opener(ProxyHandler({})).open(request,timeout=15) as response:
  if response.status!=200:raise RuntimeError('attestation rejected')
 save(state_path,{'sequence':payload['sequence'],'sampled_at':payload['sampled_at'],'execution':payload['execution']})
 pending.unlink()
 return payload['execution']


def main():
 parser=argparse.ArgumentParser();parser.add_argument('profile');parser.add_argument('--loop',action='store_true');args=parser.parse_args()
 cfg=json.loads(Path(args.profile).read_text())
 lock_path=Path(cfg['state_file']).with_suffix('.lock')
 fd=os.open(lock_path,os.O_CREAT|os.O_RDWR,0o600)
 lock=os.fdopen(fd,'r+b')
 if os.name=='nt':
  import msvcrt
  if lock.seek(0,2)==0:lock.write(b'0');lock.flush()
  lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
 else:
  import fcntl
  fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
 while True:
  try:
   state=once(args.profile)
   if not args.loop or state in {'finished','failed','cancelled'}:break
  except Exception as e:
   print('observer unavailable: '+type(e).__name__,flush=True)
   if not args.loop:raise
  time.sleep(60)
if __name__=='__main__':main()
