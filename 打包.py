"""Package only the reviewed trees. Preserve Unix modes and UTF-8 filenames."""
import hashlib,json,os,stat,zipfile
from pathlib import Path
from 构建 import BASE,BUILD,OUT,VERSION,files,require,sha

DIST=OUT/'两端包'
def layout():
    return [
        ('Mac', BUILD/'Mac/河狸工坊.app','河狸工坊.app',730),
        ('Windows-x64',BUILD/'Windows/BeaverWorkshop','BeaverWorkshop',390),
        ('Source',BASE,'Beaver-Workshop-'+VERSION,None)]
def names(tag):
    return DIST/('Beaver-Workshop-'+VERSION+'-'+tag+'.zip'), DIST/(tag.split('-')[0]+'-manifest.sha256')
def package(tag,root,prefix,count):
    raw=files(root)
    require(count is None or len(raw)==count,tag+' 件数不符')
    require(raw and all((tag=='Mac' and n=='Contents/Resources/runtime/lib/python3.12/lib-dynload/.empty') or not any(part.startswith('.') or part in ('__pycache__','bin-cache','obj') for part in Path(n).parts)
                and not n.lower().endswith(('.pyc','.sqlite','.sqlite3','.pfx','.pem','.key','.pdb','.bak','.log'))
                for n in raw),'不能收录临时文件、隐私资料或隐藏文件')
    if tag=='Source':
        require(all((root/k).stat().st_size<2_000_000 and Path(k).suffix in
                {'.py','.swift','.cs','.csproj','.html','.json','.js','.mjs','.txt','.md','.sha256','.png','.ico'} for k in raw),
                '源码含未核文件')
    zip_path,mf=names(tag)
    table={prefix+'/'+k:v for k,v in raw.items()}
    with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for key in raw:
            f=root/key
            mode=0o755 if tag!='Source' and f.stat().st_mode & 0o111 else 0o644
            item=zipfile.ZipInfo(prefix+'/'+key,date_time=(2026,12,21,0,0,0))
            item.create_system=3
            item.external_attr=(stat.S_IFREG|mode)<<16
            z.writestr(item,f.read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=5)
    mf.write_text(''.join(v+'  '+n+'\n' for n,v in sorted(table.items())),encoding='utf-8')
    info=dict(path=zip_path.name,files=len(table),bytes=zip_path.stat().st_size,sha256=sha(zip_path),
              md5=hashlib.md5(zip_path.read_bytes()).hexdigest(),manifest=mf.name,manifest_sha256=sha(mf))
    if tag=='Windows-x64':info['package_manifest']=sha(root/'package-files.json')
    print(info,flush=True)
    return info

if __name__=='__main__':
    DIST.mkdir(parents=True,exist_ok=True)
    results=[package(*row) for row in layout()]
    (DIST/'双端摘要.json').write_text(json.dumps(results[:2],ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (DIST/'源码摘要.json').write_text(json.dumps(results[2],ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (DIST/'SHA256SUMS').write_text(''.join(sha(p)+'  '+p.name+'\n' for p in sorted(DIST.iterdir())
                                           if p.name!='SHA256SUMS'),encoding='utf-8')
