"""An explicit workshop install, pinned to this bundle, private DB and project."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from contextlib import closing

CORE=Path(__file__).resolve().parent
sys.path.insert(0,str(CORE))
import beaver_assignment as policy
import native_hosts as nh
import legion as L
from beaver_register import identity, digest, check
from dispatch_guard import system_user
from protected_store import Store, SERVICE, APPROVAL
from registry_host import _unique

# No mutable data in an app or program tree. The installer owns a separate, private scope.
ROOT=CORE


def locations(home):
    home=nh.verify_home(home,require_db=True)
    bundle=next((p for p in CORE.parents if p.suffix.lower()=='.app'),CORE.parent)
    check(home.name=='工坊数据' and home.parent.name=='河狸工坊'
          and not any(p.suffix.lower()=='.app' for p in home.parents)
          and not home.is_relative_to(bundle) and not CORE.is_relative_to(home.parent),
          '请使用安装目录外的工坊资料区')
    for folder in (home.parent,home):
        if os.name!='nt':
            check(folder.stat().st_uid==os.getuid() and not folder.stat().st_mode&0o077,'请使用本机当前用户独占目录')
    state=home.parent/'受管安装'
    if state.exists() or state.is_symlink():
        check(state.resolve(strict=True)==state and state.is_dir() and not state.is_symlink(),
              '受管资料目录不唯一')
    return state,state/'委托登记',state/'本机批准',state/'安装.json'



def file_id(path):
    st=path.lstat()
    check(path.resolve(strict=True)==path and path.is_file() and st.st_nlink==1 and st.st_ino,'文件身份不唯一')
    return [st.st_dev,st.st_ino]


def code_id():
    return policy._digest([(p.name,digest(p.read_bytes())) for p in sorted(CORE.glob('*.py'))
                           if file_id(p)])


def registry_account(ledger):
    return policy._digest(['family-registry-v1',system_user(),str(ledger)])


def _grant(home,host,grant,project):
    with closing(sqlite3.connect((home/'legion.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        data=json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0],object_pairs_hook=_unique)
    g=(data.get('nativeGrants') or {}).get(host)
    check(g and g['id']==grant and not data.get('paused') and not g.get('revoked')
          and g.get('host')==host and g['expires']>time.time() and g['rev']==data['rev']
          and g['projects'].get(str(project),{}).get('identity')==identity(project),'当前宿主、项目或授权无效')
    return g


def describe(home,host,grant,project,account,offline):
    home=nh.verify_home(home,require_db=True)
    project=Path(project)
    check(host in nh.CHAT_LEADS and nh._GRANT_ID_RE.fullmatch(grant)
          and policy._id(account) and len(account)<=128,'仅接受已登记的原聊天与账户引用')
    state,_,_,_=locations(home)
    check(project!=home and not project.is_relative_to(state) and not home.is_relative_to(project)
          and not project.is_relative_to(home) and not project.is_relative_to(CORE),'项目和资料必须独立')
    g=_grant(home,host,grant,project)
    with closing(sqlite3.connect((home/'legion.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        data=json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0],object_pairs_hook=_unique)
    lead=g['lead']
    model=lead['provider']+'/'+lead['model']
    with L.use_home(home):
        _,_,active=nh.authorized(data,dict(host=host,project=str(project),grant=grant,model=model,guide=True))
    check(g.get('old')=='none' and active['flags'][1] and g['flags'][1] and not data.get('unresolved')
          and not data.get('batch'),'当前入口或已采用分工没有受管权限')
    check(g['used']<=g['calls'] and g['projects'][str(project)]['scope'] in ('marked','all'),'来源权限不完整')
    # native_hosts.authorized has just rechecked the installed code, policy and active grant.
    original=g['adoption']
    if offline:
        check(all(c['url'].startswith('http://127.0.0.1:') and not c.get('key_env')
                  for c in g['connections'].values()), '隔离安装只准无密钥的本机回环')
    check(len(g['connections'])==1,'此最小入口只接受唯一可核的已选连接')
    kind,conn=next(iter(g['connections'].items()))
    endpoint=conn['url']
    i=active['kinds'].index(kind)
    import model_posts
    check(active['enabled'][i] and any(model_posts.allows(active,i,m,model_posts.REVIEW)
          and not model_posts.self_target(active,i,m) for m in conn['models'])
          and active['audits'][i]!=1,'尚未采用该来源的正式评审岗位')
    if not offline:
        check(account==policy._digest(['source-ref-v1',conn['source'],g.get('channel_ids',[])]),
              '账户引用不符，不能通过参数另选账户')
    check('familyPort' not in g or g.get('familyPort'),'受管安装记录不可为空')
    return dict(schema=1,user=system_user(),endpoint=endpoint,root=str(ROOT),installation=identity(ROOT),code=code_id(),
                project=str(project),project_id=identity(project),home=str(home),home_id=identity(home),
                database=file_id(home/'legion.sqlite3'),host=host,grant=grant,expires=g['expires'],
                account=account,mode='offline' if offline else 'native',authority=original)


def approve(home,host,grant,project,account,*,offline,confirm):
    """Only called from the local installer, never as a model tool."""
    STATE,LEDGER,VAULT,MARKER=locations(home)
    anchor=describe(home,host,grant,project,account,offline)
    g=_grant(home,host,grant,project)
    check('familyPort' not in g and g['used']==0 and not STATE.exists() and not STATE.is_symlink(),
          '已有登记或使用记录，不自动初始化、补建或迁移')
    summary=dict(project=str(project),host=host,account=account,expires=g['expires'],calls=g['calls'],
                 mode=anchor['mode'],scope=g['projects'][str(project)]['scope'],model=g['lead']['model'])
    check(confirm(summary) is True,'本次未批准，未建立登记')
    check(describe(home,host,grant,project,account,offline)==anchor,'批准期间设置或安装已变')
    STATE.mkdir(mode=0o700)
    VAULT.mkdir(mode=0o700)
    store=Store(VAULT,offline=offline)
    with closing(policy.open_registry(LEDGER,create=True)):
        pass
    registered=policy.registry_identity(LEDGER)
    pin=dict(path=str(LEDGER),user=system_user(),volume=registered[0],file=registered[1])
    store.add(SERVICE,registry_account(LEDGER),pin)
    installation=policy._digest(anchor)
    binding=policy._digest((installation,registered))
    record=dict(anchor=anchor,pin=pin,binding=binding,installation=installation,store=identity(VAULT),
                ledger=identity(LEDGER),scope=identity(STATE))
    store.add(APPROVAL,installation,record)
    with MARKER.open('x',encoding='utf8') as f:
        json.dump(dict(anchor=anchor,binding=binding),f,ensure_ascii=False)
        f.flush();os.fsync(f.fileno())
    with L.use_home(home),L.store() as data:
        current=data['nativeGrants'][host]
        check(current==g and 'familyPort' not in current,'批准期间授权已变，停止接入')
        current['familyPort']=binding
    return verify(home,host,grant,project)


def verified_pin(home):
    state,ledger,vault,marker=locations(home)
    file_id(marker)
    anchor=json.loads(marker.read_text(encoding='utf8'),object_pairs_hook=_unique)['anchor']
    return verify(home,anchor['host'],anchor['grant'],Path(anchor['project']))['pin']


def verify(home,host,grant,project):
    STATE,LEDGER,VAULT,MARKER=locations(home)
    file_id(MARKER)
    data=json.loads(MARKER.read_text(encoding='utf8'),object_pairs_hook=_unique)
    anchor=data['anchor']
    offline=anchor['mode']=='offline'
    check(anchor==describe(home,host,grant,project,anchor['account'],offline),'安装、项目或旧批准记录不匹配')
    installed=policy._digest(anchor)
    store=Store(VAULT,offline=offline)
    record=store.read(APPROVAL,installed)
    pin=store.read(SERVICE,registry_account(LEDGER))
    rid=(pin['volume'],pin['file'])
    check(record==dict(anchor=anchor,pin=pin,binding=data['binding'],installation=installed,store=identity(VAULT),
                        ledger=identity(LEDGER),scope=identity(STATE))
          and pin==dict(path=str(LEDGER),user=system_user(),volume=rid[0],file=rid[1])
          and all(type(v) is int and v>0 for v in rid)
          and data['binding']==policy._digest((installed,rid))
          and _grant(home,host,grant,project).get('familyPort')==data['binding'],'保护记录或登记库锚点已变')
    with closing(policy.open_registry(LEDGER,registered_id=rid)):
        pass
    return record


def check_existing(home,host,project):
    """Inspect only the requested independent home. No creation, enrollment or settings import."""
    result=dict(ready=False,adopted=False,scope='workshop',send_approved=False)
    if not home.is_absolute() or home.parent.name!='河狸工坊' or home.name!='工坊数据':
        return dict(result,reason='不是河狸工坊资料位置')
    if not (home/'legion.sqlite3').is_file():
        return dict(result,reason='未找到独立工坊资料，不能沿用其他软件或日用授权')
    try:
        locations(home)
        with closing(sqlite3.connect((home/'legion.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
            d=json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0],object_pairs_hook=_unique)
        result['adopted']=bool(d.get('panelActive'))
        g=(d.get('nativeGrants') or {}).get(host)
        if not g:
            return dict(result,reason='本项目尚无当前宿主登记')
        conns=g['connections']
        check(len(conns)==1,'缺唯一已核来源')
        con=next(iter(conns.values()))
        ref=policy._digest(['source-ref-v1',con['source'],g.get('channel_ids',[])])
        describe(home,host,g['id'],project,ref,False)
        if 'familyPort' in g or os.path.lexists(home.parent/'受管安装'):
            rec=verify(home,host,g['id'],project)
            return dict(result,ready=True,installed=True,mode=rec['anchor']['mode'],source_ref=rec['anchor']['account'])
        check(g['used']==0,'已有工单，不能改绑')
        return dict(result,ready=True,installed=False,source_ref=ref)
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
        return dict(result,reason='现有项目、岗位、授权或已登记来源无法核准')


def main():
    os.umask(0o077)
    p=argparse.ArgumentParser(description='为独立工坊安装绑定当前项目，原授权不增加次数或范围')
    p.add_argument('command',choices=('check','preview','approve','verify','authorize','registry-preview','registry-approve'))
    p.add_argument('--home',type=Path,required=True)
    p.add_argument('--host',choices=sorted(nh.CHAT_LEADS),required=True)
    p.add_argument('--project',type=Path,required=True)
    p.add_argument('--offline',action='store_true')
    p.add_argument('--account',help='仅离线诊断的公开别名，不能指定真实账号')
    p.add_argument('--json',action='store_true')
    a=p.parse_args()
    if a.command in ('registry-preview','registry-approve') or (a.command=='verify' and
            not os.path.lexists(a.home/'legion.sqlite3')):
        import registry_only
        result=registry_only.command(a)
        print(json.dumps(result,ensure_ascii=False))
        return
    if a.command=='check':
        report=check_existing(a.home,a.host,a.project)
        print(json.dumps(report,ensure_ascii=False))
        return 0 if report['ready'] else 2
    home=nh.verify_home(a.home,require_db=True)
    with closing(sqlite3.connect((home/'legion.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        grant=json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0])['nativeGrants'][a.host]['id']
    args=(home,a.host,grant,a.project)
    if a.command=='authorize':
        import managed_request
        check(not a.account and not a.offline,'不得为本单指定安装记录或更换账号')
        def confirm(order):
            check(sys.stdin.isatty() and sys.stdout.isatty(),'请由本机使用者在批准终端核准')
            print(json.dumps(order,ensure_ascii=False))
            raw=input('请核对稿件的实际作者家族，多个家族用英文逗号分开。无法确认请直接回车。').strip()
            if not raw or input('仅批准这一分项，输入“仅此一次”继续。').strip()!='仅此一次':
                return []
            return [x.strip() for x in raw.split(',')]
        port=load_port(*args)
        check(port is not None,'缺受管安装')
        managed_request.authorize(port,home,a.host,grant,a.project,confirm)
        print('本次办理已结束。请在原聊天核对原单状态，不要重复提交。')
        return
    if a.command in ('approve','preview'):
        grant_record=_grant(home,a.host,grant,a.project)
        check(len(grant_record['connections'])==1,'须已有唯一核准来源')
        con=next(iter(grant_record['connections'].values()))
        if not a.offline:
            check(not a.account,'系统保护模式只用原登记来源，不能传入账号')
            a.account=policy._digest(['source-ref-v1',con['source'],grant_record.get('channel_ids',[])])
        elif not a.account:
            a.account='offline-local'
    if a.command=='preview':
        anchor=describe(*args,a.account,a.offline)
        print(json.dumps(dict(project=anchor['project'],host=a.host,mode=anchor['mode'],
                              source_ref=anchor['account'],calls=grant_record['calls'],used=grant_record['used'],
                              expires=grant_record['expires'],send_approved=False),ensure_ascii=False))
        return
    def consent(view):
        print('仅为下列项目启用受管核验，原授权次数、费用和时限不变。')
        print(json.dumps(view,ensure_ascii=False))
        check(sys.stdin.isatty() and sys.stdout.isatty(),'须在安装终端由本人明确批准')
        return input('输入“批准此安装”继续，其余输入取消。').strip()=='批准此安装'
    result=verify(*args) if a.command=='verify' else approve(*args,a.account,offline=a.offline,confirm=consent)
    if a.command=='verify' and a.json:
        check(not a.offline and not a.account,'核查不能指定模式或账户')
        print(json.dumps(dict(schema=1,mode=result['anchor']['mode'],pin=result['pin'],binding=result['binding'],
                              project_id=result['anchor']['project_id'],service=SERVICE,source_ref=result['anchor']['account'],send_approved=False),ensure_ascii=False))
    else:
        print('已核实安装绑定，模式',result['anchor']['mode'],'本次没有发单')



def load_port(home,host,grant,project):
    from family_host import FamilyPort
    from trusted_services import Services
    try:
        with closing(sqlite3.connect((home/'legion.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
            d=json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0])
        managed='familyPort' in (d.get('nativeGrants') or {}).get(host,{})
        if not managed:
            check(not os.path.lexists(home.parent/'受管安装'),
                  '绑定已失效，禁止改走普通发送')
            return None
        check(managed,'安装记录与原授权不符，拒绝降级')
        def verify_current():
            return verify(home,host,grant,Path(project))
        record=verify_current()
        services=Services(record)
        return FamilyPort(record['installation'],services.resolve,services.lookup,services.quota,
                          installation_check=verify_current)
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
        raise ValueError('受管安装、项目或登记有变化，未改走普通入口') from None


def request_account(record,context):
    return policy._digest(['workshop-request-v1',record['installation'],context['host'],
                           context['project'],context['sid'],context['turn']])


def read_approval(record,context):
    a=record['anchor']
    store=Store(locations(Path(a['home']))[2],offline=a['mode']=='offline')
    key=request_account(record,context)
    with closing(sqlite3.connect((Path(a['home'])/'legion.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        registered=db.execute('SELECT state FROM managed_draft_v1 WHERE id=?',(key,)).fetchone()
        check(registered==('approved',),'缺对应原单的批准记录，未发单')
    data=store.read('Beaver.workshop-request.v1',key)
    check(data['context']==context and data['installation']==record['installation']
          and data['expires']>time.time(), '原聊天或本单授权已变化')
    return data


if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,KeyError,TypeError,OSError,sqlite3.Error,ImportError,RuntimeError) as e:
        sys.exit(str(e) if type(e) is ValueError else '安装或登记不完整，未自动恢复')
