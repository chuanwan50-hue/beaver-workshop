"""Only folders created inside this candidate's own workspace may join a desktop profile."""
import os,json,re,time,secrets
from delivery import file_data,staged,exclusive_move
from ledger import digest,need
from workbench import canonical,new_folder

def create(root,name):
    need(type(name) is str and name==name.strip() and re.fullmatch(r'[\w\- ]{1,36}',name)
        and not re.fullmatch('(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])',name),'项目名限 1 到 36 个字，请去掉路径和特殊字符')
    folder=new_folder(new_folder(root)/'项目')/name
    canonical(folder)
    need(not os.path.lexists(folder),'已有同名项目，请从原聊天进入')
    temp=folder.with_name('.new-'+secrets.token_hex(16))
    temp.mkdir(mode=0o700)
    marker=temp/'.beaver-workspace'
    exclusive_move(staged(marker,digest([str(root),name]).encode()),marker)
    exclusive_move(temp,folder)
    need(authorized(root,folder),'新项目归属未能确认')
    return dict(created=name)

def authorized(root,folder):
    try:
        folder=canonical(folder)
        if not folder.is_dir():return False
        if folder.parent==root:return folder.name in ('甲','乙')
        return (folder.parent==root/'项目' and not folder.name.startswith('.') and
                file_data(folder/'.beaver-workspace')==digest([str(root),folder.name]).encode())
    except (OSError,ValueError,TypeError):return False

def prepare(root,call):
    state=canonical(root/'codex/.codex-global-state.json')
    marker=canonical(root/'initialized')
    custom=canonical(root/'项目')
    dirs=[root/'甲',root/'乙']
    if custom.is_dir():dirs.extend(sorted(x for x in custom.iterdir() if authorized(root,x)))
    old=json.loads(file_data(state)) if state.exists() else {}
    projects=old.setdefault('local-projects',{})
    order=old.setdefault('project-order',list(projects))
    paths={str(root/k) for k in ('甲','乙')} if marker.exists() else set()
    for pr in projects.values():
        paths.update(pr.get('rootPaths',[]))
    changed=False
    for i,folder in enumerate(dirs,3):
        if str(folder) in paths:continue
        need(authorized(root,folder),'项目位置发生变化')
        ident=str(i) if i<5 else digest(str(folder))[:24]
        title=folder.name+('项目 · 本机' if i<5 else ' · 本机')
        rec=call(i,'project/create',name=title,roots=[dict(path=str(folder))],idempotencyKey='beaver-'+ident)['project']
        need(rec['roots']==[dict(path=str(folder))] and rec['id'] not in projects,'项目记录冲突')
        now=int(time.time()*1000)
        projects[rec['id']]=dict(id=rec['id'],name=title,rootPaths=[str(folder)],createdAt=now,updatedAt=now)
        order.append(rec['id']);changed=True
    if changed:
        tmp=staged(state,json.dumps(old,ensure_ascii=False).encode())
        os.replace(tmp,state)
    if not marker.exists():marker.touch(exist_ok=False)
