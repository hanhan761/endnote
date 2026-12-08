"""Bounded progress-integrity cutover on 4090; no build, unit or ingress edits."""
import fcntl,hashlib,io,json,os,pathlib,shutil,socket,sqlite3,subprocess,sys,tarfile,time
from urllib.request import Request,build_opener,ProxyHandler
ROOT=pathlib.Path('/opt/endnote')
BASE='95558d0fed9a2af535caf44e50a529fbb180a04b7bf320173e2430ccddae5c6d'
def run(*args):return subprocess.check_output(args,text=True,stderr=subprocess.PIPE,timeout=30)
def health(public=False):
 base='https://am.matterswarm.com' if public else 'http://127.0.0.1:8380'
 with build_opener(ProxyHandler({})).open(Request(base+'/endnote/health',headers={'User-Agent':'Mozilla/5.0 endnote-check'}),timeout=12) as r:
  if r.status!=200 or not json.load(r).get('ok'):raise RuntimeError('health check failed')
def ready():
 for _ in range(20):
  try:health();return
  except OSError:time.sleep(1)
 raise RuntimeError('origin unavailable')
def switch(path):
 link=ROOT/'current.progress-integrity-next'
 if link.is_symlink():link.unlink()
 link.symlink_to(path);os.replace(link,ROOT/'current')
def main():
 if os.geteuid()!=0 or socket.gethostname()!='ps':raise RuntimeError('authorized workstation root required')
 lease=open('/var/lock/endnote-deploy.lock','a');fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
 old=(ROOT/'current').resolve()
 if old.name!=BASE:raise RuntimeError('production moved; rebase first')
 raw=pathlib.Path(sys.argv[1]).read_bytes();digest=hashlib.sha256(raw).hexdigest()
 if digest!=sys.argv[2] or len(raw)>2_000_000:raise RuntimeError('artifact checksum or size mismatch')
 data={}
 with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as t:
  members=t.getmembers()
  if len(members)>128 or sum(m.size for m in members)>2_000_000:raise RuntimeError('artifact bounds')
  for m in members:
   name=m.name;p=pathlib.PurePosixPath(name)
   if not m.isfile() or p.is_absolute() or '..' in p.parts or name in data:raise RuntimeError('unsafe artifact')
   if name!='MANIFEST.json' and not name.startswith('endnote/'):raise RuntimeError('unexpected member')
   data[name]=t.extractfile(m).read()
 manifest=json.loads(data.pop('MANIFEST.json'))
 if manifest['files']!={n:hashlib.sha256(b).hexdigest() for n,b in sorted(data.items())}:raise RuntimeError('manifest differs')
 before={str(p.relative_to(old)):p.read_bytes() for p in old.rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.name!='MANIFEST.json'}
 allowed={'endnote/service.py','endnote/server.py','endnote/observation.py','endnote/control.py','endnote/client.py','endnote/web/dashboard.js','endnote/web/dashboard.css','endnote/web/console.js'}
 added={'endnote/progress_guard.py','endnote/guard_sources.py'}
 if set(data)!=set(before)|added or {n for n in before if before[n]!=data[n]}!=allowed:raise RuntimeError('release scope changed')
 if manifest['base_files']!={n:hashlib.sha256(b).hexdigest() for n,b in sorted(before.items())}:raise RuntimeError('live base bytes changed')
 usage=shutil.disk_usage(ROOT);peak=len(raw)*2+sum(map(len,data.values()))*3+100_000_000
 # Explicit one-release capacity exception authorized by user on 2026-12-08.
 # No global limits are disabled; retain physical headroom and pressure checks.
 if usage.free-peak<2*1024**3:raise RuntimeError('physical headroom exhausted')
 mem=int(pathlib.Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0])*1024
 if mem<1024**3:raise RuntimeError('physical memory exhausted')
 for field in ['io','memory']:
  if float(pathlib.Path('/proc/pressure/'+field).read_text().split('full avg10=')[1].split()[0])>10:raise RuntimeError('host pressure')
 health();health(True)
 unchanged=run('systemctl','show','cloudflared','ppt-web','endnote-machine','-p','MainPID')
 unit_hash=hashlib.sha256(pathlib.Path('/etc/systemd/system/endnote.service').read_bytes()).hexdigest()
 ops=ROOT/'ops'/('progress-integrity-20261208-'+digest[:12]);ops.mkdir(mode=0o700)
 source=sqlite3.connect('file:/var/lib/endnote/endnote.db?mode=ro',uri=True)
 backup=sqlite3.connect(str(ops/'before.db'));source.backup(backup,pages=256,sleep=.01);backup.close();source.close();(ops/'before.db').chmod(0o600)
 release=ROOT/'releases'/digest;release.mkdir()
 for name,blob in data.items():
  p=release/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(blob);p.chmod(0o644)
 (release/'MANIFEST.json').write_text(json.dumps(manifest,sort_keys=True))
 record={'release':digest,'previous':str(old),'capacity_exception':'explicit user instruction 2026-12-08; this release only','free_bytes':usage.free,'estimated_peak_bytes':peak,'database_backup':str(ops/'before.db'),'status':'prepared'}
 def save(): (ops/'release.json').write_text(json.dumps(record,indent=2))
 save();activated=False
 try:
  if (ROOT/'current').resolve()!=old:raise RuntimeError('base moved')
  switch(release);activated=True;run('systemctl','restart','endnote');ready()
  start=time.monotonic();checks=0
  while True:
   health();health(True)
   if run('systemctl','show','cloudflared','ppt-web','endnote-machine','-p','MainPID')!=unchanged:raise RuntimeError('unrelated service changed')
   if hashlib.sha256(pathlib.Path('/etc/systemd/system/endnote.service').read_bytes()).hexdigest()!=unit_hash:raise RuntimeError('unit changed')
   if run('systemctl','show','endnote','-p','NRestarts','--value').strip()!='0':raise RuntimeError('service restarted unexpectedly')
   checks+=1
   if time.monotonic()-start>=60:break
   time.sleep(20)
  record.update(status='verified',checks=checks,observation_seconds=round(time.monotonic()-start));save();print(json.dumps(record))
 except BaseException:
  if activated:switch(old);run('systemctl','restart','endnote');ready()
  record.update(status='rolled_back');save();raise
if __name__=='__main__':main()
