"""Registry-only installation. No team, account secrets, model calls, grants or ticket issuance."""
from pathlib import Path
from contextlib import closing
import os
import json
import sys
import beaver_assignment as policy
from beaver_register import check, identity
from dispatch_guard import system_user
from protected_store import Store, SERVICE, APPROVAL, _unique
from trusted_install import code_id, file_id, registry_account, CORE

PURPOSE='registry-only'


def _dir(p):
    result=identity(p)
    if os.name!='nt':
        check(p.stat().st_uid==os.getuid() and not p.stat().st_mode&0o077,'资料目录不归当前用户独占')
    return result


def _paths(home):
    data=home.parent
    check(home.is_absolute() and home.name=='工坊数据' and data.name=='河狸工坊'
          and not any(p.name.casefold().endswith('.app') for p in home.parents)
          and not data.is_relative_to(CORE) and not CORE.is_relative_to(data)
          and data.resolve()==data and not data.is_symlink(),'受管安装位置不符')
    state=data/'受管安装'
    return data,state,state/'本机批准',state/'委托登记',state/'安装.json'


def _source(home,host,project,offline):
    data,_,_,_,_=_paths(home)
    check(host in ('codex','claude') and project.is_absolute() and project.resolve(strict=True)==project
          and not data.is_relative_to(project) and not project.is_relative_to(data),'须由原项目核对')
    if offline:
        # Local record can test cross-entry lookup only. It cannot serve a native issuer.
        check((data.parent/'离线联验').is_file(),'缺隔离联验标记')
        marker=data.parent/'离线联验'
        file_id(marker)
        check(marker.read_bytes()==b'local-only','隔离边界不符')
        ref=policy._digest(['offline',str(marker),file_id(marker)])
        return dict(app=identity(CORE),adopted=ref,source=ref)
    # Optional installer integration. The public workshop never contains an Ultra profile.
    raise ValueError('此公开包不含企业或个人应用的独立登记连接器')


def _anchor(home,host,project,offline):
    source=_source(home,host,project,offline)
    data,state,_,ledger,_=_paths(home)
    return dict(schema=1,purpose=PURPOSE,host=host,project=str(project),project_id=identity(project),
                user=system_user(),home=str(home),root=str(CORE),installer=identity(CORE),
                code=code_id(),mode='offline' if offline else 'native',account=source['source'],
                application=source['app'],adopted=source['adopted'],data=_dir(data),
                locator=_dir(home),state=_dir(state),ledger=_dir(ledger))


def preview(home,host,project,offline):
    data,state,_,ledger,_=_paths(home)
    source=_source(home,host,project,offline)
    _dir(data.parent)
    if data.exists():
        _dir(data)
    check(not any(os.path.lexists(p) for p in (home,state,data/'.registry-started',ledger)),
          '已有登记、残留或缺失原件，只可复核，不得重新初装')
    return dict(schema=1,purpose=PURPOSE,user=system_user(),host=host,project=str(project),
                project_id=identity(project),mode='offline' if offline else 'native',
                source_ref=source['source'],application=source['app'],adopted=source['adopted'],
                root=str(CORE),service=SERVICE,code=code_id(),send_approved=False)


def approve(home,host,project,offline,confirm):
    before=preview(home,host,project,offline)
    check(confirm(before) is True,'未批准共用登记，未创建')
    check(before==preview(home,host,project,offline),'批准期间安装或采用记录变化')
    data,state,vault,ledger,marker=_paths(home)
    data.mkdir(mode=0o700,exist_ok=True)
    _dir(data)
    # A failed first install deliberately leaves a stop marker. Neither verify nor retry
    # can silently open a fresh ledger. Native storage uses a create-only service record.
    with (data/'.registry-started').open('x',encoding='utf8') as f:
        f.write(policy._digest(before));f.flush();os.fsync(f.fileno())
    for p in (home,state,vault):p.mkdir(mode=0o700)
    store=Store(vault,offline=offline)
    guard=policy._digest(['Beaver.registry-started.v1',system_user(),str(ledger)])
    store.add('Beaver.registry-started.v1',guard,dict(scope=policy._digest(before)))
    with closing(policy.open_registry(ledger,create=True)):
        pass
    ids=policy.registry_identity(ledger)
    pin=dict(user=system_user(),path=str(ledger),volume=ids[0],file=ids[1])
    store.add(SERVICE,registry_account(ledger),pin)
    a=_anchor(home,host,project,offline)
    binding=policy._digest((policy._digest(a),ids))
    store.add(APPROVAL,policy._digest(a),dict(binding=binding,start=policy._digest(before),
              marker=file_id(data/'.registry-started'),vault=_dir(vault)))
    with marker.open('x',encoding='utf8') as f:
        json.dump(dict(anchor=a,binding=binding),f,ensure_ascii=False)
        f.flush();os.fsync(f.fileno())
    if os.name!='nt':marker.chmod(0o600)
    return verify(home,host,project)


def verify(home,host,project):
    data,state,vault,ledger,marker=_paths(home)
    for folder in (data,state,home,vault,ledger):_dir(folder)
    file_id(marker)
    check(not os.path.lexists(home/'legion.sqlite3'),'无发单登记不得混入工坊授权库')
    old=json.loads(marker.read_text(encoding='utf8'),object_pairs_hook=_unique)
    a=old['anchor']
    check(a['purpose']==PURPOSE and a['mode'] in ('native','offline'),'非独立登记')
    offline=a['mode']=='offline'
    check(a==_anchor(home,host,project,offline),'初装应用、项目、来源或采用记录变化')
    store=Store(vault,offline=offline)
    start=data/'.registry-started'
    mark=file_id(start)
    original=start.read_text(encoding='utf8')
    guard=policy._digest(['Beaver.registry-started.v1',system_user(),str(ledger)])
    check(store.read('Beaver.registry-started.v1',guard)==dict(scope=original),'初始安装记录缺失或变化')
    pin=store.read(SERVICE,registry_account(ledger))
    ids=(pin['volume'],pin['file'])
    check(pin==dict(path=str(ledger),user=system_user(),volume=ids[0],file=ids[1])
          and all(type(n) is int and n>0 for n in ids),'登记所属账户不符')
    binding=policy._digest((policy._digest(a),ids))
    check(old['binding']==binding and store.read(APPROVAL,policy._digest(a))==
          dict(binding=binding,start=original,marker=mark,vault=_dir(vault)),'原批准与登记库不符')
    with closing(policy.open_registry(ledger,registered_id=ids)):
        pass
    return dict(schema=1,purpose=PURPOSE,service=SERVICE,mode=a['mode'],pin=pin,project_id=a['project_id'],
                binding=binding,source_ref=a['account'],send_approved=False)


def command(a):
    check(not a.account,'共用登记不能指定账户、成员或凭据')
    if a.command=='registry-preview':
        return preview(a.home,a.host,a.project,a.offline)
    if a.command=='registry-approve':
        def consent(info):
            check(sys.stdin.isatty() and sys.stdout.isatty(),'只在本机安装终端由使用者确认')
            print('只注册本机共用登记库，不创建团队、委托或发送权。')
            print('原项目',info['project'],'应用指纹',str(info['application'])[:16],'范围',info['mode'])
            return input('输入“仅建立登记”继续，其他输入取消。').strip()=='仅建立登记'
        return approve(a.home,a.host,a.project,a.offline,consent)
    check(not a.offline,'核验不能指定安装模式')
    return verify(a.home,a.host,a.project)
