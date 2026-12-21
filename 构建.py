"""Build the two native desktop packages from pinned offline resources."""
from pathlib import Path
import argparse,hashlib,json,os,plistlib,shutil,subprocess,sys
from collections import defaultdict

BASE=Path(__file__).resolve().parent
SRC=BASE/'源码'
OUT=Path(os.environ.get('BEAVER_OUT',BASE.parent)).resolve()
BUILD=OUT/'构建'
WORK=OUT/'过程'/'编译'
VERSION='0.1.18'
BUNDLE='org.legionopen.beaver.workshop'
NUMBER='2026122118'

def require(ok,message):
    if not ok:raise ValueError(str(message))

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def files(root):
    result={}
    for p in sorted(root.rglob('*')):
        require(not p.is_symlink(),p)
        if not p.is_dir():
            require(p.is_file() and p.stat().st_nlink==1,p)
            result[p.relative_to(root).as_posix()]=sha(p)
    return result

def copy_files(pairs):
    groups=defaultdict(list)
    for orig,dest in pairs:
        require(orig.is_file() and orig.resolve()==orig and not dest.is_symlink(),orig)
        dest.parent.mkdir(parents=True,exist_ok=True)
        if orig.name==dest.name and sys.platform=='darwin':
            groups[dest.parent].append(orig)
        else:
            shutil.copyfile(orig,dest)
            shutil.copymode(orig,dest)
    for dest,paths in groups.items():
        subprocess.run(['cp','-c',*paths,dest],check=True)

def copy_tree(src,dest):
    copy_files((src/k,dest/k) for k in files(src))

def prepare(platform,root):
    key='BEAVER_MAC_DEPS' if platform=='Mac' else 'BEAVER_WIN_DEPS'
    deps=Path(os.environ[key]).resolve(strict=True)
    require(not root.exists() and not root.is_symlink(),'构建目标已有文件，请改用新输出目录')
    require(not root.is_relative_to(deps) and not deps.is_relative_to(root),'依赖与输出目录须分开')
    expected={n:h for h,n in (x.split('  ',1) for x in (BASE/(platform+'依赖.sha256')).read_text().splitlines())}
    for name,digest in expected.items():
        f=deps/name
        require(f.resolve(strict=True)==f and f.is_relative_to(deps) and f.is_file() and sha(f)==digest,name)
    copy_files((deps/k,root/k) for k in expected)
    require(files(root)==expected,'依赖复核失败')
    require(len(files(SRC/'core'))==63,'核心文件数异常')
    copy_tree(SRC/'core',root/'core')
    copy_files((SRC/f,root/f) for f in ('panel.html','bot-quick.html'))

def environment(name):
    path=WORK/name
    path.mkdir(parents=True,exist_ok=True)
    env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'LANG':'en_US.UTF-8','COPYFILE_DISABLE':'1',
         'HOME':str(path/'home'),'TMPDIR':str(path/'tmp'),'CLANG_MODULE_CACHE_PATH':str(path/'modules')}
    for k in ('HOME','TMPDIR','CLANG_MODULE_CACHE_PATH'):Path(env[k]).mkdir(exist_ok=True)
    return path,env

def seal(root):
    h=hashlib.sha256()
    for name,digest in sorted(files(root).items()):
        h.update(('Resources/'+name+'\0').encode()+bytes.fromhex(digest))
    return h.hexdigest()

def mac():
    app=BUILD/'Mac/河狸工坊.app'
    c=app/'Contents'
    root=c/'Resources'
    prepare('Mac',root)
    w,env=environment('Mac')
    kit=root/'原窗套件'
    copy_tree(BASE/'原窗套件',kit)
    copy_tree(SRC/'core',kit/'源码/core')
    exe=c/'MacOS/BeaverWorkshop'
    exe.parent.mkdir()
    (kit/'构建').mkdir()
    info=dict(CFBundleIconFile='AppIcon',CFBundleName='河狸工坊',CFBundleDisplayName='河狸工坊',
              CFBundleIdentifier=BUNDLE,CFBundleShortVersionString=VERSION,CFBundleVersion=NUMBER,
              CFBundleExecutable=exe.name,CFBundlePackageType='APPL',NSHighResolutionCapable=True,
              LSMinimumSystemVersion='14.0',LSUIElement=True)
    (c/'Info.plist').write_bytes(plistlib.dumps(info))
    swift=['swiftc','-disallow-use-new-driver','-swift-version','5','-target','arm64-apple-macosx14.0',
           '-module-cache-path',env['CLANG_MODULE_CACHE_PATH'],'-file-prefix-map',str(OUT)+'=.',
           '-file-prefix-map',str(BASE)+'=.']
    def run(cmd):
        subprocess.run(cmd,check=True,env=env,cwd=w)
    run([*swift,'-parse-as-library',SRC/'Mac/ScopePicker.swift',SRC/'Mac/OCPanel.swift','-o',kit/'构建/OCPanel'])
    run(['codesign','--force','--sign','-',kit/'构建/OCPanel'])
    digest=seal(root)
    print('Mac 资源摘要',digest,flush=True)
    src=(SRC/'Mac/Install.swift').read_text()
    require(src.count('__RESOURCES_SHA256__')==1,'资源摘要标记异常')
    (w/'Install.swift').write_text(src.replace('__RESOURCES_SHA256__',digest))
    shutil.copyfile(SRC/'Mac/Main.swift',w/'main.swift')
    run([*swift,'-framework','WebKit','-framework','AppKit','-framework','Security','main.swift','Install.swift','-o',exe])
    run(['codesign','--force','--sign','-',app])
    run(['codesign','--verify','--strict','--deep',app])
    require(seal(root)==digest,'签名后载荷变化')

def dotnet_env():
    w,env=environment('Windows')
    sdk=Path(os.environ['DOTNET_ROOT']).resolve()
    packages=Path(os.environ['BEAVER_PACKAGES']).resolve()
    env.update(DOTNET_ROOT=str(sdk),DOTNET_CLI_HOME=env['HOME'],DOTNET_NOLOGO='1',DOTNET_CLI_TELEMETRY_OPTOUT='1',
        DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1',DOTNET_GENERATE_ASPNET_CERTIFICATE='false',
        DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE='1',DOTNET_CLI_USE_MSBUILD_SERVER='0',
        NUGET_PACKAGES=str(packages),NUGET_HTTP_CACHE_PATH=str(w/'http-cache'),NUGET_SCRATCH=str(w/'scratch'),
        PATH=str(sdk)+os.pathsep+env['PATH'])
    return w,env

def windows():
    root=BUILD/'Windows/BeaverWorkshop'
    prepare('Windows',root)
    w,env=dotnet_env()
    copy_tree(SRC/'Windows',w/'src')
    def run(*args):
        subprocess.run([Path(env['DOTNET_ROOT'])/'dotnet',*args],env=env,cwd=w/'src',check=True)
    run('restore','Beaver.csproj','--source',env['NUGET_PACKAGES'],'-p:NuGetAudit=false')
    run('publish','Beaver.csproj','--no-restore','-c','Release','-r','win-x64','--self-contained','true',
        '-o',w/'publish','-p:UseSharedCompilation=false','-p:DebugType=None','-p:DebugSymbols=false',
        '-p:ContinuousIntegrationBuild=true','-p:PathMap='+str(w)+'=.')
    copy_files((w/'publish'/('BeaverWorkshop.'+ext),root/('BeaverWorkshop.'+ext))
               for ext in ('dll','exe','deps.json','runtimeconfig.json'))
    copy_files([(SRC/'Windows/AppIcon.ico',root/'AppIcon.ico'),(root/'BeaverWorkshop.exe',root/'安装河狸工坊.exe')])
    (root/'package-files.json').write_text(json.dumps(files(root),sort_keys=True,ensure_ascii=False))
    print('Windows 清单',sha(root/'package-files.json'))

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('platform',choices=['Mac','Windows','all'])
    a=p.parse_args()
    if a.platform in ('Windows','all'):windows()
    if a.platform in ('Mac','all'):mac()
