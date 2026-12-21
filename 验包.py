"""Verify byte-for-byte manifests, platform resources and identity without installing."""
import hashlib,json,plistlib,re,stat,struct,subprocess,sys,zipfile
from pathlib import Path
from 构建 import BASE,SRC,VERSION,BUNDLE,NUMBER,BUILD,files,require,sha,seal
from 打包 import DIST,layout,names

def manifest(text):
    rows=[line.split('  ',1) for line in text.splitlines()]
    out={n:h for h,n in rows}
    require(len(rows)==len(out)==len({n.casefold() for n in out}),'清单重复')
    return out

def certificate(p):
    b=p.read_bytes()
    require(b[:2]==b'MZ',p)
    off=struct.unpack_from('<I',b,60)[0]
    require(b[off:off+4]==b'PE\0\0' and struct.unpack_from('<H',b,off+4)[0]==0x8664 and
            struct.unpack_from('<H',b,off+24)[0]==0x20b,'不是 x64 PE')
    table,size=struct.unpack_from('<II',b,off+24+112+4*8)
    require(not table and not size,'Windows 证书状态有变化，需单独核签')
    require((VERSION+'\0').encode('utf-16-le') in b,'Windows 原生版本资源不符')
    return '无 Authenticode 签名'

def verify():
    summaries=json.loads((DIST/'双端摘要.json').read_text())+[json.loads((DIST/'源码摘要.json').read_text())]
    require(len(summaries)==3,'缺包摘要')
    report={}
    for (tag,root,prefix,count),meta in zip(layout(),summaries):
        zpath,mf=names(tag)
        require(meta['path']==zpath.name and meta['manifest']==mf.name and meta['bytes']==zpath.stat().st_size and
                sha(zpath)==meta['sha256'] and hashlib.md5(zpath.read_bytes()).hexdigest()==meta['md5']
                and sha(mf)==meta['manifest_sha256'],tag+' 整包摘要')
        expected=manifest(mf.read_text())
        require(expected=={prefix+'/'+n:v for n,v in files(root).items()} and len(expected)==meta['files']
                and (count is None or count==len(expected)),tag+' 实物')
        with zipfile.ZipFile(zpath) as z:
            require(len(z.namelist())==len(expected) and set(z.namelist())==expected.keys(),'压缩清单不匹配')
            for item in z.infolist():
                name=item.filename
                raw=z.read(item)
                require(hashlib.sha256(raw).hexdigest()==expected[name] and stat.S_ISREG(item.external_attr>>16),name)
                require(not re.search(rb'/Users/[^/\s\x00]+/(?:Desktop|Documents|Library)/',raw) and
                        not re.search(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----(?!\\\\nXXXX\\\\nXXXX\\\\n-----END PRIVATE KEY-----)|sk-(?:ant-|proj-)[A-Za-z0-9_-]{24,}',raw),name)
                if tag=='Mac':
                    executable=bool((root/name.split('/',1)[1]).stat().st_mode&0o111)
                    require(bool((item.external_attr>>16)&0o111)==executable,name+' 权限异常')
                if tag=='Source' and name.endswith('.py'):
                    compile(raw,name,'exec',dont_inherit=True)
        report[tag]=len(expected)
    require(manifest((DIST/'SHA256SUMS').read_text())=={p.name:sha(p) for p in DIST.iterdir() if p.name!='SHA256SUMS'},'摘要表不符')
    app=BUILD/'Mac/河狸工坊.app'
    mac=app/'Contents/Resources'
    win=BUILD/'Windows/BeaverWorkshop'
    core=files(SRC/'core')
    require(len(core)==63 and all(files(c)==core for c in [mac/'core',mac/'原窗套件/源码/core',win/'core']),'核心不一致')
    book=(SRC/'core/handbook.md').read_text().strip()
    link=json.loads((mac/'原窗套件/接入/联动.json').read_text())
    require(link['versions']==['1.1.5'] and link['body']==hashlib.sha256(book.encode()).hexdigest()
            and '分享版 1.1.5' in (SRC/'core/panel.py').read_text(),'手册版本或摘要不符')
    rules=json.loads((SRC/'core/rules.json').read_text())['groups']
    require(len(rules)==len(link['groups'])==7 and all(
        hashlib.sha256((r['default']+r['guard']).encode()).hexdigest()==link['groups'][r['id']]['digest']
        for r in rules),'七组默认规则摘要发生变化')
    for tag,root in [('Mac',mac),('Windows',win)]:
        require(not (root/'产品').exists() and not (root/'core/diary_view.py').exists(),'公开包出现非公开组件')
        require(all(sha(root/k)==v for k,v in manifest((BASE/(tag+'依赖.sha256')).read_text()).items()),tag+' 依赖')
        require(all(sha(root/n)==sha(SRC/n) for n in ['panel.html','bot-quick.html']) and VERSION+'</small>' in (root/'panel.html').read_text(),tag+' 首页')
    info=plistlib.loads((app/'Contents/Info.plist').read_bytes())
    require((info['CFBundleIdentifier'],info['CFBundleVersion'],info['CFBundleShortVersionString'])==
            (BUNDLE,NUMBER,VERSION),'Mac 标识或版本')
    binary=app/'Contents/MacOS/BeaverWorkshop'
    require(seal(mac).encode() in binary.read_bytes(),'Mac 未绑定本版资源')
    for item in [app,mac/'原窗套件/构建/OCPanel']:
        subprocess.run(['codesign','--verify','--strict','--deep',item],check=True)
    sig=subprocess.run(['codesign','-dvvv',app],capture_output=True,text=True,check=True).stderr
    require('Signature=adhoc' in sig and 'Identifier='+BUNDLE in sig,'Mac 签名方式有变化')
    table=files(win)
    require(table.pop('package-files.json')==summaries[1]['package_manifest'] and
            table==json.loads((win/'package-files.json').read_text()) and
            table['安装河狸工坊.exe']==table['BeaverWorkshop.exe'],'Windows 内置清单')
    dll=(win/'BeaverWorkshop.dll').read_bytes()
    require(dll.count((SRC/'Windows/BeaverArrow.png').read_bytes())==1 and b'Beaver.WarmArrow.png' in dll and
            ('BeaverWorkshop/'+VERSION) in json.loads((win/'BeaverWorkshop.deps.json').read_text())['libraries'],'暖黄资源或版本')
    for k in ['BeaverWorkshop.exe','安装河狸工坊.exe','BeaverWorkshop.dll']:sign=certificate(win/k)
    report.update(core=len(core),rule_digests=len(rules),version=VERSION,handbook='1.1.5',handbook_body=link['body'],
                  mac_resources=seal(mac),mac_signature='ad hoc',windows_signature=sign,
                  windows_internal_files=len(table),public_only=True)
    print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=='__main__':verify()
