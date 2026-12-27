from pathlib import Path
import zipfile,hashlib,json,subprocess,sys,os
root=Path(sys.argv[1]).resolve()
app=root/'河狸工坊.app'
res=app/'Contents/Resources'
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def inv(folder):
    assert not any(x.is_symlink() for x in folder.rglob('*'))
    return {f.relative_to(folder).as_posix():digest(f) for f in sorted(folder.rglob('*')) if f.is_file()}
items=inv(app);deps=dict((f,h) for h,f in (line.split('  ',1) for line in Path('src/Mac依赖.sha256').read_text().splitlines()))
sources=inv(Path('src/源码/core'))
for f in ['panel.html','bot-quick.html']:deps[f]=digest(Path('src/源码')/f)
for k,v in sources.items():deps['core/'+k]=v
for k in ['Mac','shared']:
    for f,h in inv(Path('src/v3')/k).items():deps['v3/'+k+'/'+f]=h
diff=[k for k in deps if inv_res.get(k)!=deps[k]] if (inv_res:=inv(res)) else ['empty']
print('resources',len(inv_res),len(deps),'differences',diff,'extra',set(inv_res)-set(deps))
assert not diff and set(inv_res)==set(deps)
assert set(k for k in items if not k.startswith('Contents/Resources/'))=={'Contents/MacOS/BeaverWorkshop','Contents/Info.plist','Contents/_CodeSignature/CodeResources'}
out=root/'Mac.zip'
assert not out.exists()
def run(*args):subprocess.run(args,check=True)
run('codesign','--verify','--deep','--strict',app)
with zipfile.ZipFile(out,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for name in items:
        k=app/name
        assert str(Path.home()).encode() not in k.read_bytes(),name
        z.write(k,app.name+'/'+name)
with zipfile.ZipFile(out) as z:assert z.testzip() is None
new=root/'解压 复验'
new.mkdir()
run('/usr/bin/ditto','-x','-k',out,new)
copy=new/app.name
assert inv(copy)==items
run('codesign','--verify','--deep','--strict',copy)
(root/'files.json').write_text(json.dumps(items,ensure_ascii=False,indent=2))
print('Mac',len(items),out.stat().st_size,digest(out))
