"""Derive the OpenCode registration from the active desktop team and a bounded grant."""
from pathlib import Path
import os,re,time,json,hashlib,copy,secrets,ipaddress
from beaver_register import register,revoke,identity,validated,L,check,intact
from beaver_wire import _parse_url
from detector import (
    _Reject,
    _detect_from_bytes,
    _effective_model_auth,
    _is_valid_key_env,
    _read_config_bytes,
)
LABELS={'codex':'Codex','agy':'反重力','claude':'Claude Code','codebuddy':'CodeBuddy'}
LEVELS=['default','low','medium','high','xhigh','max']
ACTIONS=['自动拆单','自动派活','原人补一次','智能额度调度','跨模型交接','自动验收']
def family(m):
    parts=m.lower().split('/') if isinstance(m,str) else []
    if not parts or any(not part or part in ('group','auto') for part in parts):return ''
    model=parts[-1]
    if re.fullmatch(r'(?:codex|o[134])(?:[-._][a-z0-9][a-z0-9._+@-]*)?',model):return 'gpt'
    families=('gpt','gemini','claude','deepseek','glm','qwen','kimi','grok','minimax')
    if len(parts)==1 and model in families:return model
    for name in families:
        if re.fullmatch(name+r'(?:[-._][a-z0-9]|[0-9])[a-z0-9._+@-]*',model):return name
    return ''
def slots(t,i):
    import model_posts as posts
    out={}
    for n,row in enumerate(t['model'][i]):
        if not t['roles'][i][2 if n==3 else 1]:continue
        level=row[2] if len(row)>2 and row[2] else LEVELS[row[1]]
        name=t['catalog'][i][row[0]]
        if posts.self_target(t,i,name) or not posts.allows(t,i,name,2 if n==3 else 1):continue
        options=out.setdefault(name,[])
        if level not in options:options.append(level)
    if 'modelRoles' in t:
        for m in t['catalog'][i]:
            if posts.self_target(t,i,m):continue
            if posts.allows(t,i,m,posts.BOT) or posts.allows(t,i,m,posts.WORK) or posts.allows(t,i,m,posts.REVIEW):
                slots_for_model=[]
                if posts.allows(t,i,m,posts.BOT) or posts.allows(t,i,m,posts.WORK):slots_for_model+=t['model'][i][:3]
                if posts.allows(t,i,m,posts.REVIEW):slots_for_model+=t['model'][i][3:]
                for row in slots_for_model:
                    level=row[2] if len(row)>2 else LEVELS[row[1]]
                    if level not in out.setdefault(m,[]):out[m].append(level)
    return out
def digest(x):
    return hashlib.sha256(json.dumps(x,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
def status_line(d):
    g=d.get('beaverGrant');t=d.get('panelActive')
    if not g:
        if t and t['old']:return '未登记 · 已有工具分工，无法确认唯一发送方'
        return '原聊天未登记'
    notes=[]
    if not intact(g):notes.append('登记文件已变化，请撤销核对')
    if d['paused']:notes.append('已暂停')
    if g['expires']<=time.time():notes.append('已到期')
    if g['used']>=g['calls']:notes.append('次数已用完')
    if not t or (g.get('teamHash') and digest(t)!=g['teamHash']):notes.append('分工已变，请核对原登记范围')
    if t and t['old'] and g['old']=='none':notes.append('原工具分工未排除，不能新发')
    return '已登记 · '+(' · '.join(notes) if notes else '重开 OpenCode 后加载，实际调用以工单为准')
def describe(d,config):
    t=d.get('panelActive');g=d.get('beaverGrant')
    base=dict(installed=bool(g),available=False,rev=d['rev'],config=config,provider='',lead='',members=[],flags=[False]*6,used=0,calls=0,expires=0,token='',notice='请先采用包含主导和帮手的分工。')
    if g:
        f=Path(g['installed']);status=status_line(d)
        flags=[a and b for a,b in zip(g['flags'],t['flags'] if t else [False]*6)]
        if g['manual']:flags[5]=False
        status+='。当前开关与登记交集：'+('、'.join(k for k,v in zip(ACTIONS,flags) if v) or '全部关闭')
        status+='。仍须核对暂停、项目、岗位、时限、次数和每单权限。'
        if g['manual']:status+=' 本次须本人最终确认。'
        env_notes=[LABELS[k]+'：'+c['key_env'] for k,c in g['connections'].items() if c.get('key_env')]
        if env_notes:status+=' 凭据方式：仅保存环境变量名（'+'、'.join(env_notes)+'），不读取或保存密钥值。'
        else:status+=' 凭据方式：无需密钥。'
        base.update(available=True,config=str(f.parent.parent),provider=g['lead']['provider'],lead=g['lead']['model'],
           members=[dict(kind=k,label=LABELS[k],models=list(c['models']),family=c['family'],url=c['url'],
                         key_env=c.get('key_env',''),auth='env' if c.get('key_env') else 'none',
                         auth_label=('环境变量引用 '+c['key_env']+'（仅存变量名）') if c.get('key_env') else '无密钥')
                    for k,c in g['connections'].items()],
           flags=g['flags'],notice=status+' 已登记项目：'+'、'.join(g['projects']),used=g['used'],calls=g['calls'],expires=int(g['expires']),token=g['id'])
    elif t and t['old']:
        base['notice']='已采用其他派活方式。当前接入页仅支持只用工坊，不能核实旧工具是否已发，未登记。'
    elif d['paused']:
        base['notice']='已暂停新单，恢复后才可登记。'
    elif t and t['r'][0]>=0:
        import model_posts
        lead=t['r'][0];name=model_posts.lead_model(t,lead)
        for i,k in enumerate(t['kinds']):
            if i==lead or not t['enabled'][i]:continue
            choices=slots(t,i)
            if not choices:continue
            fam={family(m) for m in choices}
            base['members'].append(dict(kind=k,label=LABELS[k],models=list(choices),slots=choices,family=next(iter(fam)) if len(fam)==1 else '',url='',provider='',auth='none',key_env=''))
        base.update(lead=name,flags=t['flags'],available=bool(base['members']))
        if not base['available']:base['notice']='已采用主导独做，暂无可登记的帮手。'
        if base['available']:base['notice']='识别只读所选目录的 opencode.json。登记不会启动模型，不读取或保存密钥明文。支持无需密钥的兼容文字接口，或配置中 options.apiKey 明确为 {env:BEAVER_KEY_...} 的具名环境变量引用。'
    return base
def _canon_url(parsed):
    scheme,host,port,path=parsed
    if ':' in host:
        host=ipaddress.IPv6Address(host).compressed
    return (scheme,host,port,path)
def _check_not_unspecified(host):
    try:
        addr=ipaddress.ip_address(host)
    except ValueError:
        return
    check(not addr.is_unspecified,'接口地址不能为未指定 IP')
def _format_origin(origin):
    scheme,host,port=origin
    host_fmt=f'[{host}]' if ':' in host else host
    default_port=443 if scheme=='https' else 80
    return f'{scheme}://{host_fmt}' if port==default_port else f'{scheme}://{host_fmt}:{port}'
def _read_and_detect(folder,models):
    try:
        raw,fs_special_perm=_read_config_bytes(folder)
        found,analysis=_detect_from_bytes(raw,fs_special_perm,models)
        return raw,found,analysis
    except _Reject as exc:
        raise ValueError(exc.args[0]) from None
def _apply_detect(base,r):
    base.update(provider=r['provider'],notice=r['notice'])
    sources=r.get('sources') or {}
    extra=[]
    for c in base['members']:
        srcs=[sources.get(m) for m in c['models']]
        if all(s is not None for s in srcs):
            keys={(s['provider'],s['url'],s['auth'],s['key_env']) for s in srcs}
            if len(keys)==1:
                s0=srcs[0]
                c.update(url=s0['url'],provider=s0['provider'],auth=s0['auth'],key_env=s0['key_env'])
                if s0['auth']=='env':
                    extra.append(f"已为 {c['label']} 识别到来源 {s0['provider']}（凭据引用环境变量 {s0['key_env']}，仅存变量名、不读取值；提交预览时须显式确认该变量名）。")
            else:
                extra.append(f"{c['label']} 的已采用型号分散在不同来源或凭据方式，未自动填入。")
        elif any(s is not None for s in srcs):
            extra.append(f"{c['label']} 仅有部分已采用型号完成识别，未自动填入。")
    if r['model']!=base['lead']:extra.append('当前 OpenCode 默认型号与已采用主导不符，请先核对。')
    if extra:base['notice']+=' '+' '.join(extra)
def _resolve_member_binding(analysis,models,url,canon,req_key_env):
    entries=analysis['entries']
    active=[e for e in entries if not e['disabled']]
    active_compat=[e for e in active if e['supported_npm']]
    unsupported_urls=analysis['unsupported_npm_url_keys']
    unsupported_cred_urls=analysis['unsupported_npm_cred_url_keys']
    if req_key_env:
        chosen=None
        has_custom_headers=False
        for m in models:
            cands=[e for e in active_compat if e['models_valid'] and m in e['models'] and type(e['models'][m]) is dict]
            check(cands,'所选配置中未找到包含该成员全部型号的启用兼容来源，不能绑定环境变量凭据')
            check(len(cands)==1,'所选配置中存在多个同名歧义来源，禁止绑定或转发环境变量凭据')
            entry=cands[0]
            check(not any(e is not entry and e['models_valid'] and m in e['models'] for e in active_compat),'所选配置中存在格式异常的同名模型歧义来源，禁止绑定环境变量凭据')
            check(entry['pid_valid'] and not entry['is_dup_lower'],'所选配置中来源标识异常或存在忽略大小写同名歧义，禁止绑定环境变量凭据')
            if chosen is None:chosen=entry
            else:check(chosen is entry,'该成员的已采用型号分散在多个来源，不能共用同一环境变量凭据')
            auth,bound_env,hdr=_effective_model_auth(entry,m)
            has_custom_headers=has_custom_headers or hdr
            check(auth!='plaintext','所选配置包含明文凭据，不能当作已取得授权')
            check(auth!='unsupported','所选配置的凭据方式不受支持，仅支持 options.apiKey 使用 {env:BEAVER_KEY_...}')
            check(auth=='env','所选配置中的该来源未声明环境变量凭据，禁止附加凭据引用')
            check(bound_env==req_key_env,'提交的环境变量名与所选配置不匹配，禁止转发或替换凭据引用')
        check(chosen is not None and chosen['endpoint'] is not None,'所选配置中对应来源缺少合规 baseURL，不能绑定环境变量凭据')
        check(chosen['url_key']==canon,'提交地址与所选配置中声明该环境变量的唯一地址不一致，禁止转发凭据引用')
        check(canon not in unsupported_urls,'该地址在所选配置中同时存在不支持协议的启用来源，禁止绑定环境变量凭据')
        return chosen['endpoint'],chosen['pid'],req_key_env,has_custom_headers
    same_url=[e for e in active if e['url_key']==canon]
    same_compat=[e for e in same_url if e['supported_npm'] and e['models_valid']]
    matched=[e for e in same_compat if any(m in e['models'] and type(e['models'][m]) is dict for m in models)]
    if matched:
        env_refs=set()
        for e in matched:
            check(e['pid_valid'] and not e['is_dup_lower'],'所选配置中来源标识异常或存在忽略大小写同名歧义，请先核对')
            for m in models:
                if m in e['models'] and type(e['models'][m]) is dict:
                    auth,bound_env,_=_effective_model_auth(e,m)
                    check(auth!='plaintext','该地址在所选配置中包含明文凭据，不能当作已取得授权或无密钥接入')
                    check(auth!='unsupported','该地址在所选配置中包含不受支持的凭据，不能当作已取得授权或无密钥接入')
                    if auth=='env':env_refs.add(bound_env)
        if env_refs:
            if len(env_refs)==1:
                only=next(iter(env_refs))
                check(False,f'该地址在所选配置中声明了环境变量凭据 {only}，请显式确认并提交该变量名，不能隐式绑定或当作无密钥接入')
            check(False,'该地址在所选配置中存在多个不同的环境变量凭据，存在同名歧义，不能接入')
        check(canon not in unsupported_cred_urls,'该地址在所选配置中同时存在含凭据的不支持协议来源，不能当作无密钥接入')
        covered={}
        for m in models:
            owners=[e for e in matched if m in e['models'] and type(e['models'][m]) is dict]
            check(len(owners)<=1,'该地址在所选配置中存在多个同名歧义来源，请先核对')
            if owners:covered[m]=owners[0]
        if len(covered)==len(models):
            uniq=list({id(e):e for e in covered.values()}.values())
            if len(uniq)==1:
                entry=uniq[0]
                hdr=any(_effective_model_auth(entry,m)[2] for m in models)
                return entry['endpoint'],entry['pid'],'',hdr
    for e in same_url:
        check(e['base_auth']=='none','该地址在所选配置中已声明凭据，请按对应型号和 {env:BEAVER_KEY_...} 核对，不能当作无密钥接入')
        if e['models_valid']:
            for m in models:
                if m in e['models'] and type(e['models'][m]) is dict:
                    check(_effective_model_auth(e,m)[0]=='none','该地址在所选配置中已声明凭据，不能当作无密钥接入')
    return url,'','',False
def scan(d,folder):
    base=describe(d,str(folder))
    check(base['available'] and not base['installed'],'请先采用分工或核对已有登记')
    _,r,_=_read_and_detect(folder,[m for c in base['members'] for m in c['models']])
    _apply_detect(base,r)
    import extension_bridge
    channels=extension_bridge.channel_list(L.home())
    for item in base['members']:
        matches=[c for c in channels if c['enabled'] and c['kind']==item['kind'] and set(item['models'])<=set(c['models']) and not c['key_env']]
        if not item['url'] and len(matches)==1:
            item.update(url=extension_bridge.endpoint(matches[0]),provider='本机渠道 · '+matches[0]['name'])
            base['notice']+=' 已带入匹配的免密渠道，请核对后勾选。'
    return base,r
def prepare(d,form):
    check(type(form) is dict and set(form)=={'rev','config','projects','provider','members','calls','hours','scope','permission','manual'},'接入表单不完整')
    check(d['rev']==form['rev'] and not d.get('beaverGrant') and not d['paused'],'分工已变、已登记或已暂停，请刷新')
    check(d.get('panelActive'),'请先采用分工')
    check(type(form['config']) is str and form['config'].strip(),'请提供 OpenCode 配置目录')
    check(type(form['provider']) is str,'请核对主导提供方标识')
    check(type(form['members']) is list,'成员列表无效')
    t=d['panelActive'];lead=t['r'][0];folder=Path(form['config'])
    base=describe(d,str(folder))
    check(base['available'] and not base['installed'],'请先采用分工或核对已有登记')
    raw,found,analysis=_read_and_detect(folder,[m for c in base['members'] for m in c['models']])
    _apply_detect(base,found)
    check(base['provider'] and base['provider']==form['provider'] and found['model']==base['lead'],'请先核对 OpenCode 默认提供方、型号与主导分工')
    check(not any(x in base['notice'] for x in ('同名入口冲突','已禁用','已被禁用')),'请核对已有同名配置或禁用设置，未改动')
    file=folder/'plugins/beaver-workshop.js'
    check(not file.exists() and not file.is_symlink() and file.resolve()==file,'插件同名或路径有链接，不覆盖')
    check(t['old']==0,'已有工具分工时无法自动确认发送权，请先核对分工')
    check(type(form['projects']) is list and form['projects'] and all(type(x) is str and x for x in form['projects']) and len(set(form['projects']))==len(form['projects']),'请列出不同的项目目录')
    check(type(form['hours']) is int and 0<form['hours']<=8760 and type(form['calls']) is int and 0<form['calls']<=1000000,'请核对授权期限与次数')
    projects={k:dict(scope=form['scope'],handoff=t['flags'][4]) for k in form['projects']}
    conns={};labels=[];origin_groups={};origin_texts={};env_origins={};header_providers=[]
    for item in form['members']:
        check(type(item) is dict and {'kind','url','family'}<=set(item)<={'kind','url','family','key_env'},'成员字段不符，不得包含密钥')
        k=item['kind'];url=item['url'];fam=item['family'];req_key_env=item.get('key_env','')
        check(type(k) is str and type(url) is str and type(fam) is str,'成员字段类型无效')
        check(type(req_key_env) is str,'凭据环境变量名格式无效')
        if req_key_env!='':
            check(_is_valid_key_env(req_key_env),'只可引用 BEAVER_KEY_ 开头的专用环境变量名，不得填写密钥明文或占位符')
        fam=fam.lower()
        check(k in [v['kind'] for v in base['members']] and k not in conns,'成员未采用或重复')
        check(re.fullmatch(r'[a-z]{1,48}',fam,re.ASCII),'请核对家族名')
        check(url.startswith(('http://127.0.0.1:','https://')),'仅支持本机 127.0.0.1 或 HTTPS 标准文字地址')
        parsed=_parse_url(url)
        check(parsed[-1] in ('/v1/chat/completions','/chat/completions'),'仅支持标准文字地址，不得包含密钥')
        canon=_canon_url(parsed)
        _check_not_unspecified(canon[1])
        models=slots(t,t['kinds'].index(k))
        check(all(not family(m) or family(m)==fam for m in models),'型号与家族不符，请先核对')
        final_url,src_provider,bound_env,has_hdr=_resolve_member_binding(analysis,models,url,canon,req_key_env)
        final_canon=_canon_url(_parse_url(final_url))
        origin=final_canon[:3]
        src_id=digest(origin)
        conn=dict(url=final_url,source=src_id,family=fam,models=models,remaining=None,allow_unknown=True,limit=1)
        if bound_env:conn['key_env']=bound_env
        conns[k]=conn
        origin_groups.setdefault(src_id,[]).append(k)
        origin_texts[src_id]=_format_origin(origin)
        if bound_env:env_origins.setdefault(bound_env,set()).add(src_id)
        if has_hdr and src_provider and src_provider not in header_providers:header_providers.append(src_provider)
        origin_label=('配置来源 '+src_provider) if src_provider else '手动填写地址（未在所选配置中匹配）'
        if origin[0]=='http':origin_label+='（本机回环 HTTP）'
        auth_desc=f'环境变量引用 {bound_env}（仅保存变量名，发送时从 OpenCode 进程读取凭据）' if bound_env else '无需密钥（不发送 Authorization 头）'
        labels.append(LABELS[k]+' · 家族 '+fam+' · '+origin_label+' · '+final_url+
            '\n  型号与档位：'+'，'.join(m+'（'+', '.join(v)+'）' for m,v in models.items())+
            '\n  凭据方式：'+auth_desc)
    check(conns,'至少选一名帮手')
    lf=family(base['lead'])
    check(lf or not any(t['roles'][t['kinds'].index(k)][2] for k in conns),'主导家族未知，不能授权正式评审')
    g=dict(projects=projects,permission=form['permission'],expires=int(time.time())+3600*form['hours'],calls=form['calls'],manual=form['manual'],flags=t['flags'],old='none',allow_rules=True,
        lead=dict(kind=t['kinds'][lead],provider=base['provider'],model=base['lead'],family=lf or 'unknown'),connections=conns)
    if 'modelRoles' in t:
        import extension_bridge
        for kind,conn in conns.items():
            cid=t['modelRoles']['sources'][t['kinds'].index(kind)]
            if cid:
                assigned=extension_bridge.assigned(L.home(),t,[cid])[kind]
                check(all(assigned.get(k)==conn.get(k) for k in ('url','source','key_env','models')),
                      '填写的渠道与已采用的分工不一致，请先核对接收方')
                conn['remaining']=assigned['remaining']
    checked=validated(copy.deepcopy(g));checked.pop('expires')
    import panel
    book=panel.read_book(d)
    extra_lines=[]
    for src_id,group in origin_groups.items():
        if len(group)>=2:
            envs={conns[x].get('key_env','') for x in group}
            if len(envs)==1:
                only=next(iter(envs))
                env_note=f'共用环境变量引用 {only}' if only else '均无需密钥'
            else:
                env_note='凭据引用不同，因不读取密钥值，保守按同源共享并发与耗尽限制'
            extra_lines.append('同源共享（共享每源同时 1 单与耗尽拦截）：'+'、'.join(LABELS[x] for x in group)+'（'+origin_texts[src_id]+'；'+env_note+'）')
    if len(conns)>=2 and not any(len(group)>=2 for group in origin_groups.values()):
        extra_lines.append('同源共享：无（各帮手来源地址相互独立，均各自同时最多 1 单）。')
    for env_name,sids in env_origins.items():
        if len(sids)>=2:
            addrs='、'.join(sorted(origin_texts[s] for s in sids))
            extra_lines.append(f'注意：环境变量 {env_name} 同时被多个不同来源地址（{addrs}）引用；工坊仅按所选配置各自声明绑定，不会转发给其他地址。')
    if header_providers:
        extra_lines.append('注意：来源 '+'、'.join(header_providers)+' 在配置中包含非鉴权自定义请求头，工坊派发时不会附带。')
    if any(c.get('key_env') for c in conns.values()):
        extra_lines.append('凭据说明：登记仅保存 BEAVER_KEY_... 变量名，绝不读取、校验或保存密钥值；实际发送时需在 OpenCode 运行环境中提前提供该变量，否则派发将失败。')
    else:
        extra_lines.append('凭据说明：本次所有帮手均为无需密钥接入，不读取或保存任何密钥。')
    extra_lines.append('变更说明：预览后若修改 opencode.json、凭据引用、目录或分工，本次确认将自动失效须重新预览；登记后若修改 opencode.json 或凭据变量名，请撤销后重新登记。')
    summary='\n'.join(['OpenCode 配置目录：'+str(folder),'登记项目：'+'、'.join(projects),
        '主导：'+base['provider']+'/'+base['lead']+'（由 OpenCode 原生运行，工坊不读取其凭据）','接收方、来源、型号档位和凭据方式：',*labels,*extra_lines,
        '原聊天主导将收到工坊七组规则。手册来源：'+book['origin']+'。请先核对没有私人资料。',
        '仅可发送“可发：”开头的行。' if form['scope']=='marked' else '允许从所列公开项目的本轮整段消息选择材料。',
        '本次自动化：'+('、'.join(s for s,v in zip(ACTIONS,t['flags']) if v and not (form['manual'] and s=='自动验收')) or '全部关闭'),
        '原生询问（可按宿主选择始终允许）' if form['permission']=='ask' else '登记范围内允许自动调用。',
        '需本人最终确认。' if form['manual'] else '按已采用的验收权限处理。',
        f"有效 {form['hours']} 小时，帮手最多 {form['calls']} 次，每个来源同时 1 单。主导请求另计。",
        '只用工坊派单。请先确认原工具不会重复派发。接口可能转云，费用、余额未知。确认表示接受该范围内的未知扣减，不设金额硬上限。',
        '只新增工坊插件，不改原有配置。配置文件变化后须重新登记。撤销后停止新派单，不清除历史。'])
    stamp=digest([digest(book),d['rev'],d.get('onboardEpoch',0),form,checked,summary,identity(folder),hashlib.sha256(raw).hexdigest(),digest(t)])
    return g,stamp,summary
def handle(a):
    home=L.home();op=a['op']
    if op=='disconnect':
        check(type(a.get('token')) is str and a['token'],'撤销凭据无效')
        return dict(message=revoke(home,a['token']))
    with L.store() as d:
        if op=='onboard':return describe(d,os.getenv('BEAVER_OC_CONFIG',''))
        if op=='detect':
            check(type(a.get('config')) is str and a['config'].strip(),'请提供 OpenCode 配置目录')
            return scan(d,Path(a['config']))[0]
        form=a['form'];g,stamp,summary=prepare(d,form)
        if op=='preview':return dict(token=stamp,summary=summary)
        check(op=='connect' and stamp==a.get('token'),'确认后设置有变化，请重新预览')
    def confirm(current):
        check(prepare(current,form)[1]==stamp,'设置发生变化，请重新预览')
        current['onboardEpoch']=current.get('onboardEpoch',0)+1
    register(home,Path(form['config']),g,before=confirm)
    return dict(message='已登记。重开 OpenCode 后在所选项目的原聊天使用。')
