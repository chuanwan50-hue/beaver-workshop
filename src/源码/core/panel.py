"""Local-only desktop operations. Only an explicit quota request may launch the local usage command."""
import os,sys,json,time,datetime,hashlib,copy,re,math,sqlite3,errno
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import desktop_link, beaver_view, extension_bridge
import legion as L, clients, setup_flow as flow, rule_view, board, job_view
KINDS=['codex','agy','claude','codebuddy']
_MODEL_RE=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._:/+@-]{0,159}\Z',re.ASCII)
_EFFORT_RE=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}\Z',re.ASCII)
_MAX_UNTIL_MS=253402300800000
def require(test,message='分工数据不完整，请刷新后重试'):
    if not test: raise ValueError(message)
PREVIEW=os.environ.get('BEAVER_V3')=='1'
def shared_path():
    here=HERE.parent/'v3'/'shared'
    if not here.is_dir():here=HERE.parents[1]/'v3'/'shared'
    if str(here) not in sys.path:sys.path.insert(0,str(here))
def preview(root,req):
    shared_path()
    from roster import panel
    return panel(root/'协作',req)
def scan():
    if PREVIEW:return {}
    out={}
    for k in KINDS:
        p=clients.search(k)
        if k=='codex' and not p and os.name!='nt':
            p='/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
        try:
            if p: out[k]=clients.executable(k,p)
        except (ValueError,OSError): pass
    return out
def checked(t):
    require(type(t)==dict and t.get('kinds')==KINDS)
    sizes={'r':3,'enabled':4,'roles':4,'catalog':4,'model':4,'audits':4,'flags':6}
    for key,n in sizes.items(): require(type(t.get(key))==list and len(t[key])==n)
    for arr in [t['flags'],t['enabled'],*t['roles']]:
        require(type(arr)==list and all(type(x)==bool for x in arr))
    require(all(len(row)==3 for row in t['roles']))
    def rng(i,n,start=0):return type(i)==int and start<=i<n
    require(all(rng(i,4,-1) for i in [*t['r'],t.get('review')]))
    require(all(rng(i,3) for i in t['audits']) and rng(t.get('old'),4) and rng(t.get('term'),4))
    order=t.get('order')
    require(type(order)==list and all(rng(v,4) for v in order) and len(order)==len(set(order)))
    previous=t.get('previous',[])
    require(type(previous)==list and all(rng(v,4) for v in previous) and len(previous)==len(set(previous)))
    until=t.get('until',0)
    require(type(until) in (int,float) and math.isfinite(until) and 0<=until<=_MAX_UNTIL_MS)
    clean_models=[]
    for i,models in enumerate(t['catalog']):
        require(type(models)==list and 0<len(models)<=96 and all(isinstance(m,str) and _MODEL_RE.fullmatch(m) is not None for m in models),'型号请使用英文原名，不含空格、地址参数或密钥')
        require(type(t['model'][i])==list and len(t['model'][i])==4)
        slots=[]
        for row in t['model'][i]:
            require(type(row)==list and len(row) in (2,3) and rng(row[0],len(models)) and rng(row[1],6))
            if len(row)==3:
                require(isinstance(row[2],str) and _EFFORT_RE.fullmatch(row[2]) is not None,'自定义思考档请使用英文、数字、点或横线，不超过 40 字，不含空格或特殊符号')
                slots.append([row[0],row[1],row[2]])
            else:
                slots.append([row[0],row[1]])
        clean_models.append(slots)
    out={k:copy.deepcopy(t[k]) for k in (*sizes,'order','review','old','term','kinds')}
    if 'modelRoles' in t:
        import model_posts
        out['modelRoles']=model_posts.checked(t)
    out['model']=clean_models
    out['previous']=list(previous)
    out['until']=int(round(until)) if (until and out['order'] and out['term']) else 0
    return out
def read_book(d):
    b=d.get('panelBook',2)
    if b==2:return dict(index=b,text='',origin='仅工坊规则' if 'panelBook' in d else '旧库沿用工坊独用，可在此选择手册')
    if b!=0:return dict(index=2,text='',origin='原手册选项已停用，请重新选择协作方式')
    src=L.home()/'分享版.md'
    if src.is_symlink():return dict(index=b,text='',origin='未加载手册，文件不能是链接')
    custom=src.exists()
    if not custom:src=HERE/'handbook.md'
    try: valid=src.is_file() and src.stat().st_size<=64000 and src.stat().st_nlink==1
    except OSError:valid=False
    if not valid:
        return dict(index=b,text='',origin='手册不可读，请核对文件大小和格式')
    try: text=src.read_text(encoding='utf-8-sig').strip()
    except (UnicodeError,OSError):text=''
    origin='独立文件 · '+src.name if custom else '分享版 1.1.5 · 通用八节'
    return dict(index=b,text=text,origin=origin if text else '无可读正文')
def connection(d):
    from onboarding import status_line
    return status_line(d)
def active_team(d):
    active=copy.deepcopy(d.get('panelActive'))
    until_sec=d.get('until',0) or 0
    if active:
        active.setdefault('previous',[])
        if active['term'] and not until_sec:
            active['term']=0
            active['until']=0
            previous=active.pop('previous',[])
            active['previous']=[]
            prior=next((m for m in d['members'] if m['id']==d.get('prefer')),None)
            k=next((r['kind'] for r in d['sources'] if prior and r['id']==prior['source']),None)
            prior_order=previous or ([KINDS.index(k)] if k in KINDS else [])
            import model_posts
            eligible=[i for i in range(len(KINDS)) if active['enabled'][i] and active['roles'][i][1]
                      and (i!=active['r'][0] or 'modelRoles' in active and any(
                          model_posts.allows(active,i,m,model_posts.WORK) and not model_posts.self_target(active,i,m)
                          for m in active['catalog'][i]))]
            active['order']=[i for i in prior_order if i in eligible]
            active['r'][1]=(active['order'] or eligible or [-1])[0]
        else:
            active['until']=int(round(until_sec*1000)) if (active['term'] and until_sec) else 0
    return active
def quota_view(d):
    q=d.get('panelQuota',{})
    now=time.time()
    at=q.get('at',0)
    stamp=time.strftime('%m-%d %H:%M',time.localtime(at)) if at else ''
    stale=not 0<=now-at<14400
    values={}
    for key in ('five','week'):
        n=q.get(key)
        if type(n) in (float,int) and 0<=n<=100 and not stale and (q.get(key+'_reset') or now+1)>now:
            values[key]=n
    status=('未查询' if not at else '未提供' if not any(q.get(k)!=None for k in ('five','week')) else
            '已过期' if not values else '已耗尽' if min(values.values())==0 else '已读取')
    g=d.get('beaverGrant') or {}
    limits={}
    for k,c in g.get('connections',{}).items():
        obs=g.get('observed',{}).get(c['source'])
        if not obs:limits[k]='接口未提供余量'
        else:
            clock=time.strftime('%m-%d %H:%M',time.localtime(obs['at']))
            left=obs['left']
            limits[k]=('共享接口 · '+('已耗尽，暂停新单' if left==0 else '记录已过期' if now-obs['at']>=14400 else '至多余 '+str(left)+' 次')+
                       ' · 周期未提供 · '+clock)
    return dict(status=status,stamp=stamp,limits=limits,**values)
def state(d,found):
    cfg=flow.settings(d);view=rule_view.snapshot(d,flow.RULES['groups'])
    for g,v in zip(cfg['groups'],view['groups']):g.update(revision=v['revision'],origin=v['origin'])
    active=active_team(d)
    draft=copy.deepcopy(d.get('panelDraft'))
    if draft:
        draft.setdefault('previous',[])
        draft.setdefault('until',0)
    extras=extension_bridge.summary(L.home())
    return dict(modelRoleVersion=1,coverage=bool(d.get("coverageHints")),extras=extras,quota=quota_view(d),connection=connection(d),rev=d['rev'],seq=d.get('panelSeq',0),paused=d['paused'],available=list(found),groups=cfg['groups'],
                active=active,draft=draft,book=read_book(d),digest=view['sha256'],expiry=d.get('panelExpiry',''),
                jobs=beaver_view.project(L.home())+desktop_link.jobs(L.home(),extras['alerts'])+job_view.project(d),until=d.get('until',0),updated=datetime.datetime.now().strftime('%H:%M:%S'))
def process(a):
    op=a.get('op')
    if PREVIEW:
        summary_only=op=='extras' and a.get('section')=='summary' and a.get('cmd')=='list'
        library=op=='extras' and a.get('cmd') in {
            'channels':('list','save','enable'),'video':('list','save','enable','default','deny'),
            'hosts':('list',)}.get(a.get('section'),())
        require(summary_only or library or op in {'state','jobs','guide','v3','coverage','rule','book','draft',
                'apply','expiry','pause','quit'}, '本隔离版未开放此项实发或日用接入。请在任务记录中核对现有原件。')
        if summary_only or library or op in {'apply','draft','expiry','coverage','book','rule'}:
            shared_path()
            from workbench import canonical,FORMAT
            from delivery import file_data
            marker=canonical(L.home()/'协作'/'workshop.format')
            require(marker.is_file() and file_data(marker)==FORMAT.encode(),'请从本候选的独立资料目录操作')
        if summary_only:return extension_bridge.summary(L.home())
        if library:return extension_bridge.handle(L.home(),a)
        if op=='v3':
            require(a.get('cmd')!='pause','请从主窗暂停或恢复')
            import v3_native
            return v3_native.attach(L.home(),a,preview)
    if op=='bot':
        import bot_session
        with L.store(with_db=True) as (d,db):
            return bot_session.panel(d,db,a)
    if op=='coverage':
        require(type(a.get('enabled')) is bool,'请确认提醒开关')
        with L.store() as d:
            d['coverageHints']=a['enabled']
            if not a['enabled']:d.pop('coveragePlans',None)
            return dict(enabled=d['coverageHints'])
    if op=='extras':return extension_bridge.handle(L.home(),a)
    if op in {'onboard','detect','preview','connect','disconnect'}:
        import onboarding
        return onboarding.handle(a)
    if op=='quota':
        require(a.get('confirm') is True,'仅在本人确认后查询一次')
        found=scan()
        require('agy' in found,'未找到反重力入口，未查询')
        import agy_quota
        q=agy_quota.agy(found['agy'],raise_on_denied=True)
        require(q,'没有可核实的额度回执，未更新，请核对本机登录状态')
        with L.store() as d:
            d['panelQuota']={k:q.get(k) for k in ('at','five','week','five_reset','week_reset')}
            return state(d,found)
    require(op in {'state','guide','draft','apply','rule','book','pause','cancel','expiry','jobs','quit'},'不支持的面板操作')
    if op=='guide':
        data=L.action(dict(v=1,op='guidance'))
        with L.store() as d:
            require(d['rev']==data['rev'],'分工发生变化，请重新读取')
            data['handbook']=read_book(d)
            data['snapshot']=rule_view.snapshot(d,flow.RULES['groups'])
        return data
    if op=='jobs':
        with L.store() as d:return dict(quota=quota_view(d),connection=connection(d),paused=d['paused'],rev=d['rev'],jobs=beaver_view.project(L.home())+desktop_link.jobs(L.home())+job_view.project(d))
    found=scan()
    if op=='rule':
        require(a.get('key') in {g['id'] for g in flow.RULES['groups']})
        L.action(dict(v=1,op='rule',id=a['key'],text=a.get('text'),rev=a.get('rev')))
    elif op in ('pause','quit'):
        value=True if op=='quit' else a.get('paused')
        require(type(value)==bool)
        L.action(dict(v=1,op='pause',paused=value))
    elif op=='cancel':
        jid=a.get('job')
        with L.store() as d:
            require(any(j['id']==jid and j['canCancel'] for j in job_view.project(d)),'当前工单已不能叫停')
        L.action(dict(v=1,op='cancel',id=jid))
    elif op!='state':
        with L.store() as d:
            require((a.get('rev'),a.get('seq'))==(d['rev'],d.get('panelSeq',0)),'配置已在别处更新。请先刷新，未覆盖原数据。')
            if op=='book':
                b=a.get('index');require(type(b)==int and b in (0,2))
                if b!=d.get('panelBook'):
                    d['panelBook']=b;flow.invalidate(d,rules_only=True)
            elif op=='expiry':
                v=a.get('date');require(type(v)==str)
                if v:require(datetime.date.fromisoformat(v).isoformat()==v,'日期无效')
                d['panelExpiry']=v
            else:
                t=checked(a.get('team'))
                for old in ('panelActive','panelDraft'):
                    if 'modelRoles' in (d.get(old) or {}):
                        require('modelRoles' in t,'旧版不能覆盖按型号分工，请更新客户端')
                if op=='draft':d['panelDraft']=t
                else:
                    frozen=copy.deepcopy(t)
                    preferred={k:frozen[k] for k in ('kinds','enabled','roles','catalog','model','r','term','review','order')}
                    preferred['model']=[[[row[0],row[1]] for row in slots] for slots in frozen['model']]
                    preferred['r'][2]=t['review']
                    import model_posts
                    require(t['review']==-1 or model_posts.independent_candidate(t,t['review'])
                            and t['audits'][t['review']]!=1,'须有独立家族的正式评审型号')
                    if t['old'] in (1,2,3) or not t['order']:preferred['r'][1]=-1
                    if t['old']==3:preferred['r'][2]=preferred['review']=-1
                    keep_draft=checked(a['draft']) if a.get('draft') is not None else None
                    rev0=d['rev']
                    if t['term'] and t['until']:
                        require(t['until']>time.time()*1000,'草稿中的优先期限已到，请重新选择期限或恢复原偏好')
                    if 'modelRoles' in t:
                        require(t['r'][0]>=0,'请指定主导')
                        model_posts.lead_model(t,t['r'][0])
                        extension_bridge.commit_models(d,preferred,t,found)
                    else:extension_bridge.web_commit(d,preferred,found)
                    if d.get('until') and t['term'] and t['until']:
                        d['until']=min(t['until']/1000,time.time()+board.TERM_DAYS[t['term']]*86400)
                    until_sec=d.get('until',0) or 0
                    t['until']=int(round(until_sec*1000)) if until_sec else 0
                    if not until_sec:t['term']=0
                    if rev0==d['rev'] and d.get('panelActive')!=t:flow.invalidate(d)
                    d['panelActive']=t
                    if keep_draft is not None:d['panelDraft']=keep_draft
                    else:d.pop('panelDraft',None)
            d['panelSeq']=d.get('panelSeq',0)+1
    with L.store() as d:return state(d,found)
def main():
    rid=0
    try:
        raw=sys.stdin.buffer.read(524289);require(len(raw)<=524288,'输入过大')
        a=json.loads(raw.decode('utf-8-sig'));rid=a.get('id',0);require(type(rid)==int)
        op=a.get('op')
        require(op in ('v3','state','jobs','guide','draft','rule','book','pause','quit','bot','coverage',
                       'apply','onboard','detect','preview','connect','disconnect','extras','expiry','cancel','quota'),
                '不支持的面板操作')
        if op=='extras':
            require(a.get('section') in ('summary','channels','hosts','video'),'不支持的扩展操作')
        root=Path(os.environ['BEAVER_DATA'])
        if PREVIEW and os.name=='nt':root=root/'工坊数据'
        require(root.is_absolute() and root.name in ('工坊数据','自测数据'),'未指定工坊数据目录')
        require(not root.is_symlink() and not root.parent.is_symlink(),'工坊数据路径包含符号链接，请使用原始文件夹')
        if PREVIEW:
            shared_path()
            from workbench import canonical, FORMAT
            from delivery import file_data
            from legacy_history import LEGACY, inventory
            folder=canonical(root/'协作')
            marker=canonical(folder/'workshop.format')
            if not marker.exists() and folder.exists():
                files=list(folder.iterdir())
                require(not files or (os.name=='nt' and len(files)==1 and files[0].name=='.vhkv-win-candidate'
                        and files[0].is_file() and not files[0].is_symlink()),'协作资料缺少格式标记，请保留原件并核对安装目录')
            if marker.exists() and file_data(marker)!=FORMAT.encode():
                require(file_data(marker)==LEGACY,'资料版本无法确认，未执行升级或写入。')
                require(op in ('state','jobs','quit'), '历史资料只读，请用独立目录运行新版本。')
                history=inventory(folder)
                answer=dict(id=rid,ok=True,data=dict(legacy=history,paused=True,jobs=[]))
                sys.stdout.buffer.write(json.dumps(answer,ensure_ascii=False,separators=(',',':')).encode('utf8'))
                return
        try:
            if sys.platform=='darwin' and root.parent.name=='河狸工坊':
                root.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            root.mkdir(mode=0o700,parents=True,exist_ok=True)
        except (FileExistsError,NotADirectoryError):
            raise ValueError('工坊数据目录被同名文件占用，请保留原文件并检查安装位置')
        if sys.platform=='darwin':
            require(root.stat().st_uid==os.getuid(),'工坊数据属于其他用户，请使用自己的数据目录')
        for suffix in ('','-journal','-wal','-shm'):
            p=root/('legion.sqlite3'+suffix)
            require(not p.is_symlink() and (not p.exists() or (p.is_file() and p.stat().st_nlink==1)),'数据库路径异常，请检查工坊数据目录并保留原文件')
        if (sys.platform=='darwin' or os.name=='nt') and a.get('op')=='state':
            # An unchanged SQLite row can be read successfully even in a read-only store.
            db=root/'legion.sqlite3'
            require(os.access(root,os.W_OK) and (not db.exists() or os.access(db,os.W_OK)),
                    '工坊数据目录或数据库只读，请检查原数据的写入权限后重新读取')
        if op=='state' and root.name=='工坊数据':
            import upgrade_v4
            upgrade_v4.upgrade_public(root)
        with L.use_home(root):
            if PREVIEW and (op=='quit' or op=='pause' and a.get('paused') is True):
                shared_path()
                import switchboard
                switchboard.control(root/'协作','exit' if op=='quit' else 'pause',pid=os.getppid())
                if os.name=='nt' and op=='quit':
                    from workbench import canonical
                    from delivery import file_data
                    window=canonical(root/'协作'/'原聊天')
                    key=canonical(window/'owner.id')
                    if key.exists():
                        owner=file_data(key).decode()
                        require(re.fullmatch('[0-9a-f]{32}',owner),'独立窗口归属有变化')
                        with canonical(window/(owner+'.quit')).open('ab'):pass
            if PREVIEW and op in ('rule','book','apply'):
                # Serialize changes to adopted rules with the final dispatch boundary.
                shared_path()
                from workbench import opened
                with opened(root/'协作'):data=process(a)
            else:data=process(a)
            if PREVIEW and op=='pause' and a.get('paused') is False:
                shared_path()
                import switchboard
                switchboard.control(root/'协作','resume',pid=os.getppid())
            if PREVIEW and op=='state' and a.get('startup') is True:
                shared_path()
                import switchboard
                lifecycle=switchboard.control(root/'协作','open',pid=os.getppid(),panel=True,paused=data['paused'])
                if lifecycle['paused']!=data['paused']:
                    # Quit temporarily stops the legacy dispatcher. Preserve an explicit pause.
                    L.action(dict(v=1,op='pause',paused=lifecycle['paused']))
                    data=process(a)
        answer=dict(id=rid,ok=True,data=data)
    except json.JSONDecodeError:
        answer=dict(id=rid,ok=False,error='请求或本地记录格式异常，请保留原数据并检查备份')
    except ValueError as e:answer=dict(id=rid,ok=False,error=str(e)[:250])
    except sqlite3.OperationalError as e:
        code=getattr(e,'sqlite_errorcode',0) & 255
        message={sqlite3.SQLITE_READONLY:'工坊数据库只读，请检查原数据目录的写入权限',
                 sqlite3.SQLITE_CANTOPEN:'无法打开工坊数据库，请检查原数据目录的读写权限',
                 sqlite3.SQLITE_FULL:'存储空间不足，请腾出空间后重新读取',
                 sqlite3.SQLITE_BUSY:'工坊数据库正被占用，请稍后重新读取'}.get(code,'数据库操作未完成，请保留原数据并检查目录')
        answer=dict(id=rid,ok=False,error=message)
    except sqlite3.DatabaseError:
        answer=dict(id=rid,ok=False,error='工坊数据库异常，请保留原文件并检查备份，不要删除数据或重复安装')
    except OSError as e:
        message='本地读写未完成 · '+type(e).__name__
        if e.errno in (errno.EROFS,errno.EACCES,errno.EPERM):
            message='无法写入工坊数据，请检查数据目录的读写权限后重新读取'
        elif e.errno==errno.ENOSPC:message='存储空间不足，请腾出空间后重新读取'
        answer=dict(id=rid,ok=False,error=message)
    except Exception as e:answer=dict(id=rid,ok=False,error='本地读写未完成 · '+type(e).__name__)
    sys.stdout.buffer.write(json.dumps(answer,ensure_ascii=False,separators=(',',':')).encode('utf8'))
if __name__=='__main__':main()
