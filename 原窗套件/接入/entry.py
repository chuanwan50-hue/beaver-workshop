"""离线实操。只向主导提供宿主本轮实际加载、已采用的手册原文选段。"""
from pathlib import Path
from native import digest, require, parse
import coordination as C
HERE=Path(__file__).resolve().parent
def excerpt():
    path=HERE.parent/'源码/core/handbook.md'
    if not path.is_file():path=HERE.parents[1]/'源码/core/handbook.md'
    body=path.read_text(encoding='utf-8').strip()
    require(digest(body)==parse((HERE/'联动.json').read_text())['body'],'手册来源与已核版本不符')
    parts=body.split('\n\n## ')
    return '\n'.join([parts[0].splitlines()[1],parts[1].splitlines()[-1],parts[3].splitlines()[1],parts[4].splitlines()[1]])
def files(r):
    directory=r/'user/.config/opencode'
    return directory/'opencode.json', directory/'workshop.md',directory/'manual.md'
def loaded(r,system):
    cfg,work,manual=files(r)
    obj=parse(cfg.read_bytes())
    paths=obj.get('instructions',[])
    personal=parse((r/'before.json').read_bytes()).get('instructions',[])
    extra=str(cfg.parent/'书架格式.md')
    regular=[p for p in paths if p!=extra]
    require(paths.count(extra)<=1 and regular in (personal+[str(work)],personal+[str(work),str(manual)]),'入口未采用或已变化')
    has_manual=str(manual) in paths
    suffix=''
    for name in paths:
        p=Path(name)
        require(p.parent==cfg.parent and p.resolve()==p and p.stat().st_nlink==1,'来源不符')
        text=p.read_bytes().decode()
        if p in (work,manual):require(text==(C.BRIEF if p==work else excerpt()),'已采用文件变化')
        else:require('\nInstructions from:' not in text and C.BRIEF not in text and excerpt() not in text,'来源不明确')
        suffix+='\nInstructions from: '+name+'\n'+text
    require(system.endswith(suffix),'宿主来源或已采用正文不符')
    return system[:-len(suffix)],excerpt() if has_manual else ''
