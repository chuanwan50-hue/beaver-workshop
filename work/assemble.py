"""Use from a fresh copy of the source tree. Builds release ZIPs offline without installing or launching any client."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import hashlib,json,os,subprocess,sys,tempfile
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parent))
from win_cross import run as windows

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def inventory(root):
    assert root.is_dir() and root.resolve()==root
    result={}
    for f in sorted(root.rglob('*')):
        assert not f.is_symlink()
        if f.is_file():
            key=f.relative_to(root).as_posix()
            assert key.casefold() not in {k.casefold() for k in result}
            result[key]=sha(f)
    return result
def package(root,platform,src,out):
    ismac=platform=='Mac'
    app=root/('河狸工坊.app' if ismac else 'BeaverWorkshop')
    payload=inventory(app)
    if ismac:assert payload==json.loads((root/'files.json').read_text())
    target=out/('河狸工坊-'+platform+'-0.2.0-dev.9-隔离验收.zip')
    ext='.command' if ismac else '.cmd'
    names={'安装'+ext:'安装.command' if ismac else 'install.cmd','回退'+ext:'回退.command' if ismac else 'rollback.cmd'}
    for k in ('诊断'+ext,'恢复切换'+ext,'旧版偏好'+ext,'接入原聊天'+ext,'client_link.py','setup_wizard.py','legacy_prefs.py','先读我.txt','install.py','diagnose.py'):names[k]=k
    members={app.name+'/'+k:app/k for k in payload}
    members.update({name:src/'kit'/f for name,f in names.items()})
    with ZipFile(target,'x',ZIP_DEFLATED,compresslevel=5) as z:
        z.writestr('files.json',json.dumps(payload,ensure_ascii=False,indent=2))
        for k,p in members.items():z.write(p,k)
    with ZipFile(target) as z:
        assert len(z.namelist())==len(members)+1 and set(z.namelist())==set(members)|{'files.json'}
        assert json.loads(z.read('files.json'))==payload
        for k,p in members.items():
            b=z.read(k)
            assert hashlib.sha256(b).hexdigest()==sha(p),k
            assert not any(s in b for s in (str(Path.home()).encode()+b'/',b'/Volumes/' + b'sata')),k
            if k.endswith('.command'):assert (z.getinfo(k).external_attr>>16)&0o100
    return payload
def main(out,macdeps,windeps,sdk,packages,net48):
    assert __debug__ and not out.exists()
    out.mkdir(parents=True)
    src=Path.cwd()
    assert '0.2.0-dev.9' in (src/'src/v3/shared/workbench.py').read_text()
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        q=Path(tmp)
        mac=q/'mac';win=q/'win'
        def buildmac():
            for file,args in [('buildmac.py',[mac,macdeps]),('packmac.py',[mac])]:
                subprocess.run([sys.executable,'-IB',src/'work'/file,*args],check=True)
        with ThreadPoolExecutor(max_workers=2) as ex:
            m=ex.submit(buildmac)
            w=ex.submit(windows,src,win,sdk,packages,windeps,net48)
            m.result();w.result()
        a=package(mac,'Mac',src,out)
        b=package(win,'Windows',src,out)
        shared={k:h for k,h in b.items() if k.startswith(('core/','v3/shared/')) or k in ('panel.html','bot-quick.html')}
        expected={'core/'+k:h for k,h in inventory(src/'src/源码/core').items()}
        expected.update({'v3/shared/'+k:h for k,h in inventory(src/'src/v3/shared').items()})
        expected.update({k:sha(src/'src/源码'/k) for k in ('panel.html','bot-quick.html')})
        assert shared==expected and all(a['Contents/Resources/'+k]==h for k,h in shared.items())
        print('同版共用',len(shared),'Mac',len(a),'Windows',len(b),flush=True)
        (out/'双端程序清单.json').write_text(json.dumps({'Mac':a,'Windows':b,'shared':shared},ensure_ascii=False,indent=2))
if __name__=='__main__':
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
