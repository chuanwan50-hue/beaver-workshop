"""Join desktop selections to the approved chat routes without creating local binaries."""
import time

import legion as L
from legion import require


def channel_list(home):
    import channel_book
    home=channel_book._validate_home(home,create=False)
    with channel_book._open_ro(home) as db:
        return channel_book._read_channels(db,time.time())


def desktop_discovery():
    import os, re
    version=os.environ.get('BEAVER_WORKBUDDY_DISCOVERY','')
    if os.name!='nt' or not re.fullmatch(r'(?:[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}|unknown|ambiguous)',version):
        return None
    return dict(name='WorkBuddy',version=version,detected=version!='ambiguous',connected=False,
                models_verified=False,can_send=False)


def summary(home):
    import video_jobs
    items=channel_list(home)
    video=video_jobs.panel(home,{'cmd':'list'})
    return dict(desktop=desktop_discovery(),online=sorted({c['kind'] for c in items if c['enabled']}),
                alerts=sorted({str(c['name'])+' · '+str(c['warning']) for c in items if c.get('warning') and c['enabled']}),
                videoName=next((c['name'] for c in video['channels'] if c['id']==video['default'] and c['enabled']),'未选择'),
                waiting=sum(j['status']=='pending' for j in video['jobs']))


def endpoint(c):
    return c['base'].rstrip('/')+'/chat/completions'


def assigned(home,team,ids):
    import onboarding
    rows={c['id']:c for c in channel_list(home)}
    require(type(ids) is list and 0<len(ids)<=4 and all(isinstance(i,str) for i in ids),'请勾选已启用的来源')
    connections={}
    for cid in ids:
        c=rows.get(cid)
        require(c and c['enabled'],'渠道已关闭或不存在')
        k=c['kind']
        i=team['kinds'].index(k)
        scoped='modelRoles' in team
        require((scoped or i!=team['r'][0]) and team['enabled'][i] and k not in connections,'同一工具本次只绑定一个明确来源')
        if scoped:
            require(team['modelRoles']['sources'][i]==cid,'分工与渠道登记不符，请从渠道重新采用')
        levels=onboarding.slots(team,i)
        require(levels and set(levels)<=set(c['models']),'请先将这位帮手各任务的型号设置为该渠道已选型号并采用分工')
        families={onboarding.family(m) for m in levels}
        require(scoped or len(families)==1,'请先逐型号分配岗位')
        family=(families.pop() or 'unknown') if len(families)==1 else 'unknown'
        if team['roles'][i][2] and family=='unknown':
            require(scoped and all(onboarding.family(m) for m in levels),'未知家族不能承担独立评审')
        url=endpoint(c)
        key=onboarding._canon_url(onboarding._parse_url(url))[:3]
        entry=dict(url=url,source=onboarding.digest(key),family=family,models=levels,
                   remaining=c['remaining'],allow_unknown=True,limit=1)
        if c['key_env']:entry['key_env']=c['key_env']
        connections[k]=entry
    return connections


def web_commit(d,team,local):
    """Keep web-only roles out of the old local CLI registry."""
    import board,setup_flow
    remote={c['kind'] for c in channel_list(L.home()) if c['enabled']}
    missing={k for i,k in enumerate(team['kinds']) if team['enabled'][i] and k not in local}
    if not missing:
        return board.commit(d,team,local)
    require(missing <= remote,'有岗位既无本机程序也未启用网站渠道')
    board._guard_active_bindings(d,require)
    require(not d.get('batch') and not d.get('unresolved'),'请先处理验证记录')
    board._validate_team(team,set(local)|remote,setup_flow.ROLES,require)
    require(team['kinds'][team['r'][0]] in local,'主导需能在本机原聊天接收结果，请选择已识别的主导')
    require(not d.get('beaverGrant') and not d.get('nativeGrants'),'请先撤销原聊天登记，避免旧来源仍获授权')
    d['until']=time.time()+board.TERM_DAYS[team['term']]*86400 if team['term'] else 0
    setup_flow.invalidate(d)


def handle(home,request):
    section=request.get('section')
    a={k:v for k,v in request.items() if k not in ('id','op','section')}
    if section=='summary':return summary(home)
    if section=='channels':
        import channel_book
        return channel_book.panel(home,a)
    if section=='video':
        import video_jobs
        return video_jobs.panel(home,a)
    require(section=='hosts','未知接入类型')
    import native_hosts
    if a['cmd'] in ('preview','connect'):
        a['manual']=True
        # Bind the selected channel IDs and their routes in the grant transaction.
        a.setdefault('channel_ids',[])
    return native_hosts.panel(home,a)

def commit_models(d,preferred,team,local):
    """Never flatten model-specific roles into a legacy whole-source permission."""
    import board,setup_flow
    board._guard_active_bindings(d,require)
    require(not d.get('batch') and not d.get('unresolved'),'请先处理验证记录')
    require(not d.get('beaverGrant') and not d.get('nativeGrants'),'先撤销旧登记，再采用新分工')
    sources=team['modelRoles']['sources']
    channels={c['id']:c for c in channel_list(L.home()) if c['enabled']}
    active=set(local)
    for i,cid in enumerate(sources):
        if not cid or not team['enabled'][i]:continue
        selected=channels.get(cid)
        require(selected and selected['kind']==team['kinds'][i] and
                set(team['catalog'][i])<=set(selected['models']),'渠道或型号清单已变化，请重检')
        active.add(selected['kind'])
    lead=team['r'][0]
    require(team['kinds'][lead] in local,'原聊天主导须有本机宿主')
    if preferred['r'][1]==lead:preferred['r'][1]=-1
    if preferred['review']==lead:
        import model_posts
        require(model_posts.independent_candidate(team,lead),'缺同软件内独立的评审型号')
        # The old whole-source validator cannot represent two roles on different models.
        # Keep the actual model selection on panelActive, never grant the legacy source.
        preferred['r'][2]=preferred['review']=-1
    board._validate_team(preferred,active,setup_flow.ROLES,require)
    d['until']=time.time()+board.TERM_DAYS[team['term']]*86400 if team['term'] else 0
    setup_flow.invalidate(d)
