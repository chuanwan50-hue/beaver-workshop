"""Build the isolated Win-x64 app and two .NET Framework helpers offline on macOS."""
from pathlib import Path
from zipfile import ZipFile
import base64, hashlib, json, os, shutil, subprocess, sys

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def run(src, out, sdk, packages, dep, package):
    assert __debug__ and sys.platform=='darwin' and not out.exists()
    out.mkdir()
    dotnet=sdk/'dotnet'
    csc=sdk/'sdk/10.0.405/Roslyn/bincore/csc.dll'
    assert csc.is_file() and dotnet.is_file()
    expected='XWKgyeNadNcTQaIVvQB8BrdCNrEar6fo/de1OdQRZ9HFy0jcBSaM8IV5q64ZampsSnC8AlTsACaGZUuoFw41RA=='
    assert base64.b64encode(hashlib.sha512(package.read_bytes()).digest()).decode()==expected,'NuGet catalog SHA-512 mismatch'
    # Reference assemblies are read by Roslyn as metadata. No package scripts, targets or executable code are loaded.
    refs=out/'refs'; refs.mkdir()
    with ZipFile(package) as z:
        for name in ('mscorlib','System','System.Core','UIAutomationClient','UIAutomationTypes','WindowsBase'):
            (refs/(name+'.dll')).write_bytes(z.read('build/.NETFramework/v4.8/'+name+'.dll'))
    for sub in ('home','tmp','obj','src'):(out/sub).mkdir()
    # Local APFS clone, so NuGet housekeeping cannot touch a different build.
    subprocess.run(['/bin/cp','-cR',packages,out/'cache'],check=True)
    env=dict(HOME=str(out/'home'),TMPDIR=str(out/'tmp'),DOTNET_ROOT=str(sdk),
        PATH=str(sdk)+':/usr/bin:/bin',DOTNET_CLI_HOME=str(out/'home'),
        DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1',DOTNET_NOLOGO='1',NUGET_PACKAGES=str(out/'cache'),
        DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_GENERATE_ASPNET_CERTIFICATE='false',
        DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE='1', DOTNET_CLI_USE_MSBUILD_SERVER='0', LANG='en_US.UTF-8')
    def invoke(*args):
        subprocess.run(['/usr/bin/sandbox-exec','-p','(version 1)(allow default)(deny network*)',dotnet,*args],cwd=out/'src',env=env,check=True)
    for name in ('AppIcon.ico','BeaverArrow.png','Program.cs','WindowsProbe.cs','QuietFrame.cs'):
        shutil.copyfile(src/'src/源码/Windows'/name,out/'src'/name)
    shutil.copyfile(src/'win/Beaver.csproj',out/'src/Beaver.csproj')
    invoke('restore','Beaver.csproj','--source',out/'cache','-p:NuGetAudit=false','-p:UseSharedCompilation=false')
    invoke('publish','Beaver.csproj','--no-restore','-o',out/'publish','-c','Release','-r','win-x64','--self-contained','true','-p:UseSharedCompilation=false','-p:DebugType=None','-p:DebugSymbols=false','-p:ContinuousIntegrationBuild=true','-p:PathMap='+str(out)+'=.')
    app=out/'BeaverWorkshop'
    checked={k:h for h,k in (line.split('  ',1) for line in (src/'src/Windows依赖.sha256').read_text().splitlines())}
    for name,h in checked.items():
        f=dep/name
        assert f.resolve()==f and f.is_file() and sha(f)==h,name
        path=app/name
        path.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(f,path)
    runtime=0
    for f in (out/'publish').rglob('*'):
        if not f.is_file():continue
        k=f.relative_to(out/'publish').as_posix()
        if k in checked:
            assert sha(f)==checked[k],k
            runtime+=1
        else:
            assert k in {'BeaverWorkshop'+ext for ext in ('.dll','.exe','.deps.json','.runtimeconfig.json')},k
            shutil.copyfile(f,app/k)
    assert runtime and 'BeaverWorkshop/0.2.0-dev.9' in (app/'BeaverWorkshop.deps.json').read_text()
    assert '0.2.0-dev.9'.encode('utf-16-le') in (app/'BeaverWorkshop.exe').read_bytes()
    shutil.copyfile(out/'src/AppIcon.ico',app/'AppIcon.ico')
    (app/'v3').mkdir()
    for file,name in [('Window','beaver-quit'),('Bridge','beaver-host')]:
        exe=app/'v3'/(name+'.exe')
        invoke(csc,'/nologo','/noconfig','/nostdlib+','/target:exe','/deterministic+','/optimize+','/codepage:65001',
               '/out:'+str(exe),*['/r:'+str(s) for s in sorted(refs.glob('*.dll'))],src/'src/v3/Windows'/(file+'.cs'))
        assert exe.read_bytes().startswith(b'MZ')
    shutil.copyfile(src/'src/v3/Windows/chat.py',app/'v3/chat.py')
    for name in ('panel.html','bot-quick.html'):
        shutil.copyfile(src/'src/源码'/name,app/name)
    for p,k in [('源码/core','core'),('v3/shared','v3/shared')]:
        shutil.copytree(src/'src'/p,app/k)
    for name,h in checked.items():
        assert sha(app/name)==h,name
    print('Windows pinned dependencies',len(checked),'matched SDK publish',runtime,'source',sha(app/'BeaverWorkshop.dll'),flush=True)
if __name__=='__main__':
    run(Path.cwd(),*[Path(s).resolve(strict=False) for s in sys.argv[1:]])
