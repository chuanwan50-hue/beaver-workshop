import hashlib,json,sys,zipfile,shutil
from pathlib import Path
base=Path(sys.argv[1]).resolve()
app=base/'BeaverWorkshop'
def dig(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def inventory(d):
    assert not any(p.is_symlink() for p in d.rglob('*'))
    return {p.relative_to(d).as_posix():dig(p) for p in sorted(d.rglob('*')) if p.is_file()}
records=inventory(app)
deps=dict((f,h) for h,f in (line.split('  ',1) for line in (base/'deps.sha256').read_text().splitlines()))
src=inventory(base/'files')
assert all(records[k]==v for k,v in deps.items())
assert all(records[k]==v for k,v in src.items())
additional=set(records)-set(deps)-set(src)
print('additional',sorted(additional),flush=True)
assert additional=={'BeaverWorkshop.exe','BeaverWorkshop.deps.json','BeaverWorkshop.runtimeconfig.json','AppIcon.ico','BeaverWorkshop.dll','v3/beaver-host.exe','v3/beaver-quit.exe'}
assert 'BeaverWorkshop/0.2.0-dev.9' in (app/'BeaverWorkshop.deps.json').read_text(encoding='utf-8-sig')
import subprocess
subprocess.run([sys.executable,'-IB','-X','utf8',base/'Windows/host_version.py','verify',base],check=True)
for k in ('BeaverWorkshop.runtimeconfig.json','AppIcon.ico'):assert records[k]==dig(base.parent/'base/BeaverWorkshop'/k)
out=base/'Windows.zip'
with zipfile.ZipFile(out,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for k in records:z.write(app/k,'BeaverWorkshop/'+k)
with zipfile.ZipFile(out) as z:
    assert z.testzip() is None
    check=base/'解压 复验'
    assert not check.exists()
    z.extractall(check)
assert inventory(check/'BeaverWorkshop')==records
shutil.copytree(base/'tests',check/'tests')
(base/'files.json').write_text(json.dumps(records,indent=2),encoding='utf8')
print(len(records),len(deps),len(src),out.stat().st_size,dig(out),flush=True)
