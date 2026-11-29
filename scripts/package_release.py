"""Create a bounded immutable release on the development machine."""
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
import importlib.metadata

root=Path(__file__).resolve().parents[1]
files={str(p.relative_to(root)).replace("\\","/"):p.read_bytes()
       for p in (root/"endnote").rglob("*") if p.is_file() and p.suffix in {".py",".html",".js",".css",".svg"}}
# Vendor the pinned protocol dependency during the authorized local build, not on
# production. Preserve its license; every byte is included in the release manifest.
distribution=importlib.metadata.distribution('oauthlib')
if distribution.version!='3.3.1':raise RuntimeError('OAuthlib 3.3.1 required for release')
for relative in distribution.files:
    name=str(relative).replace('\\','/')
    if (name.startswith('oauthlib/') and name.endswith('.py')) or ('.dist-info/' in name and Path(name).name in {'LICENSE','METADATA'}):
        files['endnote/_vendor/'+name]=distribution.locate_file(relative).read_bytes()
manifest={"format":1,"files":{name:hashlib.sha256(data).hexdigest() for name,data in sorted(files.items())}}
files["MANIFEST.json"]=json.dumps(manifest,sort_keys=True).encode()
out=root/"dist"/"endnote-release.tar.gz";out.parent.mkdir(exist_ok=True)
with out.open("wb") as dest,gzip.GzipFile(fileobj=dest,mode="wb",mtime=0) as gz,tarfile.open(fileobj=gz,mode="w") as archive:
    for name,data in sorted(files.items()):
        item=tarfile.TarInfo(name);item.size=len(data);item.mode=0o644;item.mtime=0
        archive.addfile(item,io.BytesIO(data))
print(json.dumps({"archive":str(out),"sha256":hashlib.sha256(out.read_bytes()).hexdigest(),"expanded_bytes":sum(map(len,files.values()))}))
