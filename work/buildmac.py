import os,sys,shutil,subprocess,plistlib,hashlib
from pathlib import Path
base=Path('src').resolve()
source=base/'源码'
out=Path(sys.argv[1]).resolve()
deps=Path(sys.argv[2]).resolve()
app=out/'河狸工坊.app'
c=app/'Contents';r=c/'Resources'
cache=Path('work/swift').resolve()
for name in ('tmp','cache','home'):(cache/name).mkdir(exist_ok=True,parents=True)
env=dict(PATH='/usr/bin:/bin',HOME=str(cache/'home'),TMPDIR=str(cache/'tmp'),CLANG_MODULE_CACHE_PATH=str(cache/'cache'),LANG='en_US.UTF-8',COPYFILE_DISABLE='1')
def run(*args):subprocess.run(args,env=env,check=True)
def copy(orig,dest):
    dest.parent.mkdir(parents=True,exist_ok=True)
    run('/bin/cp','-cR',orig,dest)
if not r.exists():
    for l in (base/'Mac依赖.sha256').read_text().splitlines():
        h,k=l.split('  ')
        assert hashlib.sha256((deps/k).read_bytes()).hexdigest()==h,k
    for name in ('runtime','AppIcon.icns','Bot.png','Brand.png','Lead.png','Work.png','Review.png','Crew.png'):
        copy(deps/name,r/name)
    (c/'MacOS').mkdir()
info=dict(CFBundleIconFile='AppIcon',CFBundleName='河狸工坊',CFBundleDisplayName='河狸工坊',CFBundleIdentifier='org.legionopen.beaver.workshop.v3preview9',CFBundleShortVersionString='0.2.0',CFBundleVersion='2026122709',CFBundleExecutable='BeaverWorkshop',CFBundlePackageType='APPL',NSHighResolutionCapable=True,LSMinimumSystemVersion='14.0',LSUIElement=True)
(c/'Info.plist').write_bytes(plistlib.dumps(info))
for a,b in [(source/'core',r/'core'),(base/'v3/Mac',r/'v3/Mac'),(base/'v3/shared',r/'v3/shared')]:
    shutil.copytree(a,b,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
for name in ('panel.html','bot-quick.html'):shutil.copy2(source/name,r/name)
exe=c/'MacOS/BeaverWorkshop'
if not exe.exists() or (source/'Mac/Main.swift').stat().st_mtime>exe.stat().st_mtime:
    shutil.copyfile(source/'Mac/Main.swift',cache/'main.swift')
    subprocess.run(['/usr/bin/swiftc','-disallow-use-new-driver','-swift-version','5','-target','arm64-apple-macosx14.0','-module-cache-path',env['CLANG_MODULE_CACHE_PATH'],'-file-prefix-map',str(cache)+'=.','-framework','WebKit','-framework','AppKit','-framework','Security','main.swift','-o',exe],cwd=cache,env=env,check=True)
run('/usr/bin/codesign','--force','--sign','-',app)
run('/usr/bin/codesign','--verify','--strict','--deep',app)
