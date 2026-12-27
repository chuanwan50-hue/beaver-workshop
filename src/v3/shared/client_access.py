"""Opt-in local Codex discovery. Keep grants separate from user-level tool registration."""
import json,os,secrets,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import codex_project as project
from ledger import need,digest,encode,Blocked
from workbench import canonical


def _paths(home,root):
    return project.directory(home)/'config.toml',project.directory(root)/'codex-client.json'


def _spec(home,root,exe,python,script):
    return dict(home=str(home),root=str(root),data=str(root/'协作'),codex=str(exe),python=str(python),
                script=str(script),origin=project.project_origin(home,home),scope='client')


def get(home,root,token=None):
    cfg,p=_paths(home,root)
    raw=project._read(p)
    need(raw,'尚未启用此客户端')
    rec=json.loads(raw)
    need(rec['scope']=='client' and (token is None or rec['registration']==token)
         and rec['root']==str(root) and rec['home']==str(home) and rec['data']==str(root/'协作')
         and rec['origin']==project.project_origin(home,home),'客户端或接入位置已变化')
    project._remaining(project._read(cfg),rec)
    return rec


def change(home,root,enable,exe,python,script,*,consent=None):
    cfg,p=_paths(home,root)
    spec=_spec(home,root,exe,python,script)
    before=project._read(cfg)
    record=project._read(p)
    if record:
        rec=get(home,root)
        if enable:
            need(all(rec[k]==v for k,v in spec.items()),'已有接入位置不同，请先从原位置断开')
            if consent is not None:
                need(False,'请先断开已有登记，再重新选择授权范围')
            return '已接入，未改其他配置'
        rest=project._remaining(before,rec)
        if rec.get('collaboration'):
            from workbench import opened
            from client_collaboration import purge
            with opened(root/'协作') as w:
                purge(w,rec['registration'])
                project._write(cfg,before,rest)
                project._write(p,record,None)
        else:
            project._write(cfg,before,rest)
            project._write(p,record,None)
        return '已断开，保留其他配置和历史资料'
    need(project._table(before) is None,'已有同名工具，已保留原配置')
    if not enable:return '当前未接入'
    need(project.directory(root/'协作')==root/'协作','请先启动一次工坊')
    rec=dict(spec,registration=secrets.token_hex(16),existed=before is not None)
    if consent is not None:
        from client_collaboration import configure
        rec['collaboration']=configure(root/'协作',rec['registration'],**consent)
    raw=encode(rec).encode()
    after=(before or b'')+project._block(rec)
    need(project._remaining(after,rec)==before,'现有配置不能无损往返，已保留')
    project._write(p,None,raw)
    try:project._write(cfg,before,after)
    except BaseException:
        if project._read(cfg)==before:project._write(p,raw,None)
        raise
    get(home,root,rec['registration'])
    return '已登记本机工具。由客户端重新加载后，在原聊天说“打开河狸工坊”。'


def interactive():
    from native_setup import installed_codex
    from workbench import FORMAT
    here=Path(__file__).resolve().parent
    app=here.parents[1] if os.name=='nt' else here.parents[3]
    base=app.parent.parent
    need(app.parent.name=='程序' and (base/'.beaver-isolated').read_bytes()==b'BeaverWorkshop-isolated-v1',
         '请在已安装的隔离目录使用')
    root=canonical(base/'资料'/'工坊数据')
    need((root/'协作'/'workshop.format').is_file() and (root/'协作'/'workshop.format').read_bytes()==FORMAT.encode(),'请先打开本版工坊一次')
    home=canonical(Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').absolute())
    print('接入本机当前用户的 Codex 配置，保留默认模型、信任设置和其他工具。')
    print('配置位置',home/'config.toml')
    print('1 仅本机快选　2 断开并撤销　3 开启免费文字协作　其他键取消')
    mode=input('请选择  ').strip()
    if mode not in ('1','2','3'):return
    exe=installed_codex() if mode!='2' else None
    if exe:project.signed(exe)
    consent=None
    if mode=='3':
        import client_collaboration as team
        roster=team.directory(root/'协作')
        need(roster,'未找到已登录且关闭付费回退的免费来源，请先核对本机喜鹊。')
        for model in dict.fromkeys(r['model'] for r in roster):
            print('\n'+model)
            for i,r in enumerate(roster,1):
                if r['model']==model:print('  ',i,r['source'])
        print('同一型号优先选择一个账号。若批准多个账号，快选只显示一位，完整名单可换来源。')
        order=input('输入批准的搭档编号，以空格分开  ').strip().split()
        need(order and all(k.isdecimal() and 1<=int(k)<=len(roster) for k in order),'未选择有效搭档')
        members=[roster[int(k)-1]['id'] for k in order]
        print('只有获准的文字片段会交给选定的 WorkBuddy 免费账号。模型原答会回到发起任务的 Codex 聊天。')
        print('1 每次需明确说可公开　2 此 Codex 配置专用于公开文字，允许各聊天按需自动协作')
        scope=input('选择材料范围，其他键取消  ').strip()
        need(scope in ('1','2'),'已取消')
        revise=input('允许原人退改？输入 y 同意  ').strip().lower()=='y'
        forward=input('允许已确认的选段转交给获准搭档？输入 y 同意  ').strip().lower()=='y'
        direct=input('同时允许本人控制的本机应用服务直接提交纯文字？仅专用配置可选，输入 y 同意  ').strip().lower()=='y' if scope=='2' else False
        amount=input('所有聊天共用的调用次数上限，留空不限次数，始终禁付费回退  ').strip()
        need(not amount or amount.isdecimal() and int(amount)>0,'次数需为正整数')
        consent=dict(members=members,scope='public' if scope=='2' else 'designated',revision=revise,
                     forward=forward,app_input=direct,limit=int(amount) if amount else None)
        print('仅为工坊的协作工具启用免逐次确认。原客户端的全局审批和其他工具不变。')
        print('范围覆盖该配置下的聊天，直到从这里断开。不要在专用配置里输入私料。已经交出的内容可能无法收回。')
        if input('确认以上范围并启用？输入 y 同意  ').strip().lower()!='y':return
    print(change(home,root,mode!='2',exe,canonical(Path(sys.executable)),here/'codex_native.py',consent=consent))


if __name__=='__main__':
    try:interactive()
    except (OSError,ValueError,KeyError) as exc:
        print(str(exc) if isinstance(exc,Blocked) else '未能核对安装位置或客户端配置，请保留原件并运行诊断。')
        sys.exit(1)
