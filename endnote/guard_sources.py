"""Fixed read-only evidence adapters. No producer metric or passed flag is trusted."""
import hashlib,json,subprocess,os
from pathlib import Path


def read_json(root,relative):
 root=Path(root).resolve(); path=(root/relative).resolve()
 if not path.is_relative_to(root):raise ValueError('source escapes approved root')
 if not path.exists():return None,None
 if path.stat().st_size>4_000_000:raise ValueError('receipt too large')
 raw=path.read_bytes();return json.loads(raw),hashlib.sha256(raw).hexdigest()


def inspect_experiment(root,cases):
 """Cases are fixed operator-installed paths, never a public request.
 Numerical receipt predicates establish computation only, NOT science acceptance.
 """
 states=[];completed=0;proof=[]
 for case in cases:
  execution,eh=read_json(root,case['execution'])
  numerical,nh=read_json(root,case['numerical'])
  proof.append([case['execution'],eh,case['numerical'],nh])
  if execution and execution.get('state')=='exited' and type(execution.get('exit_code')) is int:
   states.append('finished' if execution['exit_code']==0 else 'failed')
  else:states.append('unknown')
  predicate=case['predicate']
  if not isinstance(predicate,dict) or not predicate:raise ValueError('nonempty numerical predicate required')
  # Exact typed equality prevents True==1 and accidental summary existence checks.
  valid=numerical is not None and all(type(numerical.get(k)) is type(v) and numerical.get(k)==v for k,v in predicate.items())
  if valid:completed+=1
 state='failed' if 'failed' in states and 'unknown' not in states else 'finished' if states and all(s=='finished' for s in states) else 'unknown'
 return dict(execution=state,completed=completed,accepted=0,acceptance='pending',cleanup_verified=False,
             evidence_sha256=hashlib.sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest())


def inspect_hq(binary,server,jobs):
 rows=[]
 for job in jobs:
  if type(job) is not int or job<0:raise ValueError('invalid fixed job')
  p=subprocess.run([binary,'--server-dir='+server,'--output-mode=json','task','list',str(job)],capture_output=True,text=True,timeout=20,check=True,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
  batch=json.loads(p.stdout)[str(job)]
  if not batch:raise ValueError('missing job identity')
  rows.extend(batch)
 states=[r['state'] for r in rows]
 if any('lost worker' in r.get('error','').lower() for r in rows):state='unknown'
 elif 'running' in states:state='running'
 elif 'waiting' in states:state='queued'
 elif 'failed' in states:state='failed'
 elif 'canceled' in states:state='cancelled'
 elif states and all(s=='finished' for s in states):state='finished'
 else:state='unknown'
 return state,hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()


def inspect_archive(manifest,fetch_metadata):
 """fetch_metadata MUST be the existing physically-bound Drive client.
 No transfer client or proxy fallback is created here. Re-read each object, not
 the uploader's success summary. This never grants source deletion permission.
 """
 items=manifest['files'];seen=set();completed=0;proof=[]
 if not items:raise ValueError('empty archive')
 for f in items:
  file_id=f['file_id']
  if file_id in seen:raise ValueError('duplicate cloud object')
  seen.add(file_id);m=fetch_metadata(file_id)
  valid=bool(m and m.get('id')==file_id and not m.get('trashed') and int(m.get('size',-1))==int(f['size']) and f.get('md5') and m.get('md5Checksum')==f['md5'])
  completed+=int(valid);proof.append([file_id,m])
 # Publishing and downloading the sealed catalog is checked independently too.
 catalog=fetch_metadata(manifest['catalog_file_id'])
 catalog_ok=bool(catalog and not catalog.get('trashed') and catalog.get('md5Checksum')==manifest['catalog_md5'])
 passed=completed==len(items) and catalog_ok
 return dict(execution='finished' if passed else 'unknown',completed=completed,accepted=completed if catalog_ok else 0,
             acceptance='passed' if passed else 'pending',cleanup_verified=False,
             evidence_sha256=hashlib.sha256(json.dumps([proof,catalog],sort_keys=True).encode()).hexdigest())
