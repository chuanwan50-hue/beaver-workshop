"""Numbered text work. The host owns material and permissions. Tools reference IDs only."""
import contextvars
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import step_graph as graph
import task_text
from chat_link import require

BRIEF = ('本轮要求独做、项目禁发或范围不清时不交接。需要协作先查 team_guide 和本窗计划，只用允许分享的材料。'
         '核对原答后再验收交付。改序或失联查原单，不重发、不转派、不替用户确认。')


def scope(raw):
    fields = {'other','mode','sort','review','only','parts','parallel','calls','repair','extend'}
    require(isinstance(raw, dict) and set(raw) == fields, '请完整确认材料、分工、份数及总次数。')
    require(all(type(raw[k]) is bool for k in ('other','repair','extend')) and
            all(type(raw[k]) is int for k in ('parts','parallel','calls')) and
            1 <= raw['parallel'] <= raw['parts'] <= 6 and raw['parts'] <= raw['calls'] <= 12,
            '每件事的份数、并发或总发送上限无效。')
    require(raw['mode'] in ('split','fill','only') and all(raw[k] in ('local','workshop') for k in ('sort','review','only')), '请核准每类工作的归属。')
    return dict(raw)


def route(s, category, external):
    if category == 'merge': return 'lead'
    if category not in ('sort','review'): return 'unknown'
    if external=='sent': return 'local'
    if external=='pending': return 'unknown'
    if not s['other']: return 'workshop'
    if s['mode'] == 'only': return s['only']
    if s['mode'] == 'split': return s[category]
    return 'workshop' if external in ('declined','unsent') else 'unknown'


def enable(L,d,raw):
    s = scope(raw)
    m = L.by(d,'members',d['prefer']); src = L.by(d,'sources',m['source'])
    require(L.fixed_route(m,src) and s['parallel'] <= src['limit'], '请核对固定套餐来源及可用并发，未放宽原授权。')
    link = d['globalLink']
    if src.get('destination') is not None:link['destination']=dict(src['destination'])
    link.update(coord=s, routeSig=L.setup_flow.fingerprint(src['kind'],src['endpoint']), scopeVersion=L.uid())
    d.pop('extensionScope',None)
    if s['extend']: d['extensionScope'] = L.extension_scope(d,m,src)


def check_project(d,project):
    policy=d.get('projectPolicy',{}).get(project,{})
    if d.get('isolatedOpenCode',{}).get('destination') is not None:
        require(policy.get('send') is True and policy.get('isolated') is True,'本项目未明确允许隔离交接。')
    require(policy.get('send',True) is True,'本项目不允许协作外发。')
    require(policy.get('isolated',True) is True,'接收方不能隔离历史与工作区。')
    if policy.get('costUnknown'):
        require(policy.get('allowUnknown') is True,'该来源费用未知，尚未获准。')
        require(not policy.get('hardLimit'),'无法保证本次费用限制。')


def register(L,d,owner,model,project,event,records,specs,*,external=None,deadline=None,capability=None):
    """Trusted adapter only, never an MCP argument. Do not store the private rows."""
    check_project(d,L.digest(project))
    link = d['globalLink']; s = scope(link.get('coord'))
    require(link['on'] and project and event and owner and model == L.by(d,'members',d['lead'])['model'], '须核对当前项目和原聊天主导。')
    require(capability and capability.get('isolated') is True and capability.get('tools') is True
            and capability.get('brief') is True and capability.get('version'), '未验证提前说明、必要工具或材料隔离，只能在本窗处理。')
    require(deadline is None or type(deadline) in (int,float) and time.time() < deadline < 1e12, '总期限无效或已到期。')
    require(isinstance(records,list) and 0 < len(records) <= 99 and len({r['id'] for r in records}) == len(records), '材料编号必须唯一。')
    rows = {r['id']:L.check_text(r['text'],'编号文字',2000) for r in records if r.get('share') is True}
    require(all(re.fullmatch('[0-9]{2}',i) for i in rows), '编号无效。')
    steps = graph.build(specs,set(rows))
    require(sum(x['category'] != 'merge' for x in steps.values()) <= s['parts'], '超出本件允许拆分的份数。')
    key = L.digest(json.dumps([owner,project,event]))
    require(key not in d.get('clearedFlows',{}),'原件已清，无法复核。')
    plans = d.setdefault('flows',{})
    if key in plans:
        old = plans[key]
        require(old['grant']==link['grant'] and old['rows']==rows and old['steps']==steps and old['model']==model, '同一任务已有记录，请查原件或修订受影响部分。')
        if old['cap']['version']!=capability['version']:
            old['cap'].update(tools=False,brief=False,wake=False)
        if external is not None:old['ext']=dict(external)
        if deadline:old['deadline']=min(old.get('deadline') or deadline,deadline)
        return key
    cap = dict(version=capability['version'],brief=True,tools=True,isolated=True,checked=time.time(),wake=capability.get('wake') is True)
    plans[key]=dict(id=key, owner=owner, model=model, project=L.digest(project),grant=link['grant'],epoch=d['leadEpoch'],
                    scopeVersion=link['scopeVersion'],limit=s['calls'],cap=cap,rows=rows,steps=steps,quoteSteps=task_text.quote_steps(steps,rows),ext=external or {},deadline=deadline,
                    attempts=[],current={},accepted={},versions={k:1 for k in steps},history=[],revision=1,stopped=False,withdrawn=False,
                    format='detail',notified=[],seen=[],criteria={},created=time.time())
    return key


def owned(L,d,link,owner,model,key):
    p=d.get('flows',{}).get(key)
    require(link.get('coord') and p and not p['withdrawn'] and (p['owner'],p['grant'],p['epoch'],p['model']) == (owner,link['grant'],d['leadEpoch'],model), '仅原聊天和原授权可核对本件。')
    return p


def job_for(d,jid):
    return next((j for j in d['jobs'] if j['id']==jid),None)


def check_capacity(d,src):
    pool=src.get('remainingCalls')
    if pool is not None:
        held=sum(a['state']=='reserved' and a['source']==src['id'] for f in d['flows'].values() for a in f['attempts'])
        require(type(pool) is int and pool>held, '共享额度不足。')


def can_send(L,d,p):
    # A saved plan alone does not mean there is a dispatchable step.
    s=d['globalLink']['coord']
    if sum(a['state']!='unsent' for a in p['attempts'])>=p['limit']:return False
    for k in graph.ready(p['steps'],set(p['accepted'])):
        if p['steps'][k]['category']=='merge':continue
        if k in p['current']:
            j=job_for(d,p['current'][k])
            if not j or not s['repair'] or j.get('retryOf') or L.workshop.phase(j)!='待返工':continue
        try:
            _,src=check_send(L,d,p,k)
            check_capacity(d,src)
        except ValueError:continue
        return True
    return False


def check_send(L,d,p,k):
    check_project(d,p['project'])
    require(not p.get('blockedRepeat'),'原材料已交出，重新授权不自动重发。')
    link=d['globalLink']; s=scope(link.get('coord')); cap=p['cap']
    require(not p['stopped'] and not p['withdrawn'] and not d['paused'] and link.get('on') and not link.get('limit') and
            link['grant']==p['grant'] and link['scopeVersion']==p['scopeVersion'] and p['epoch']==d['leadEpoch'], '已暂停、撤权或分工变化，未发送。')
    require(cap.get('version') and all(cap.get(i) is True for i in ('brief','tools','isolated')) and p['model']==L.by(d,'members',d['lead'])['model'], '原窗能力或主导已变化，未发送。')
    require(not p['deadline'] or time.time() < p['deadline'], '整件事已到总期限。')
    L.setup_flow.check_numbered_rules(d)
    step=p['steps'][k]
    require(sum(x['category']!='merge' for x in p['steps'].values())<=s['parts'], '拆分份数超出当前范围，未发新单。')
    require(route(s,step['category'],p['ext'].get(k))=='workshop','该步骤归原工具或尚未确认未派，工坊不重复派。')
    require(all(p['accepted'].get(dep,{}).get('rule')==d['rev'] for dep in step['needs']), '请先按当前规则复核前置步骤。')
    require(k in graph.ready(p['steps'],set(p['accepted'])), '前置步骤尚未通过或本步已验收。')
    m=L.by(d,'members',d['prefer']); src=L.by(d,'sources',m['source'])
    require(src.get('destination') == link.get('destination'), '已采用的连接或型号变化。')
    require(not m.get('fault'), '执行者有待核查工单，未再发送。')
    require(L.fixed_route(m,src) and link['routeSig']==L.setup_flow.fingerprint(src['kind'],src['endpoint']), '来源、费用或成员已变化，未发送。')
    return m,src


def validate(L,d,t):
    p=d['flows'][t['flow']]; k=t['step']; check_send(L,d,p,k)
    require(p['current'].get(k)==t['id'] and p['versions'][k]==t['stepVersion'] and t['sourceRev']==d['rev'] and t['scopeVersion']==p['scopeVersion'], '该步骤或规则已变化。')
    require(d.get('globalReads',{}).get(t['readStamp'])==[d['rev'],p['grant'],p['model']], '本轮授权或主导已变化。')


def release(L,d,t):
    validate(L,d,t)
    p=d['flows'][t['flow']]; a=next(a for a in p['attempts'] if a['job']==t['id'])
    require(a['state']=='reserved', '本步骤已发送。')
    if t.get('destination') is not None:
        a['destination']=dict(t['destination'])
        L.check_native_release(d['isolatedOpenCode']['root'],p,a,t)
    a.update(state='sent',sent=time.time(),body=L.outgoing(d,t['kind'],t['prompt'],numbered=True))


def unreserve(d,jid):
    for p in d.get('flows',{}).values():
        for a in p['attempts']:
            if a['job']==jid and a['state']=='reserved':
                a['state']='unsent'; k=a['step']
                if p['current'].get(k)==jid:
                    if a['retry']: p['current'][k]=a['retry']
                    else: p['current'].pop(k)


def reserve(L,d,p,k,stamp,call):
    m,src=check_send(L,d,p,k); link=d['globalLink']; s=link['coord']
    prior=job_for(d,p['current'].get(k)); retry=''; ids=p['steps'][k]['ids']; keep=[]
    if k in p['current']:
        require(prior and L.workshop.phase(prior)=='待返工' and not prior.get('retryOf') and s['repair'], '本步已有尝试或不允许再补做。')
        require((prior['member'],prior['model'],prior['source'])==(m['id'],m['model'],src['id']), '只能由原执行者补做。')
        retry=prior['id']; keep=prior.get('preserved',[])
        ids=[i for i in ids if i not in {r['id'] for r in keep}]
    count=sum(a['state']!='unsent' for a in p['attempts'])
    require(count<min(p['limit'],s['calls']), '已到总发送上限，补做也占一次。')
    check_capacity(d,src)
    prompt=task_text.prompt(p['steps'][k]['category'],p['criteria'].get(k,'topic'),retry,
                            [dict(id=i,text=p['rows'][i]) for i in ids],quote=k in p.get('quoteSteps',[k]))
    a=dict(kind='work',prompt=prompt,member=m['id'],author=p['model'],retryOf=retry)
    info=L.preview(d,a,retry=bool(retry),numbered=True); t=L.by(d,'tickets',info['ticket'])
    require(info['configured'] and t['member']==m['id'], '当前接收人没有直接执行许可。')
    token=L.digest(json.dumps([p['id'],k,p['versions'][k],bool(retry)]))
    t.update(toolMode='plan',toolName='team_steps',globalOwner=p['owner'],globalGrant=link['grant'],globalKey=link['key'],globalLimit='',globalTurn=token,
             globalRequest=L.digest(prompt),quick=True,requestModel=p['model'],flow=p['id'],step=k,stepVersion=p['versions'][k],readStamp=stamp,sourceRev=d['rev'],scopeVersion=p['scopeVersion'])
    t['binding']=L.approval_digest(d,t,m,src,L.outgoing(d,'work',prompt,numbered=True))
    p['current'][k]=t['id'];p['attempts'].append(dict(job=t['id'],step=k,version=p['versions'][k],retry=retry,state='reserved',source=src['id'],call=call,ids=ids,turn=p.get('stampTurns',{}).get(stamp,'')))
    return t['id']


def inspect(L,d,p,k):
    j=job_for(d,p['current'].get(k)); require(j and j['status'] in L.workshop.RETURNED and j.get('receipt')==L.digest(j['answer']), '原回执还未就绪或已改变。')
    require(L.workshop.rule_basis(L,j)['state']=='verified', '原单依据不全。')
    try: rows=json.loads(j['answer'])
    except ValueError: rows=None
    if j.get('retryOf') and isinstance(rows,list): rows=L.by(d,'jobs',j['retryOf']).get('preserved',[])+rows
    check=graph.check_rows(p['steps'][k]['ids'],rows if isinstance(rows,list) else [])
    return j,rows,check


def assess(L,d,p,k,receipt,decision,evidence):
    j,rows,c=inspect(L,d,p,k)
    require(receipt==j['receipt'] and decision in ('accept','rework'), '请核对当前回执和结论。')
    require(decision!='accept' or (c['ok'] and task_text.valid(p,k,rows)), '编号、逐字原文或内容格式不符，不能验收。')
    if decision=='accept' and L.workshop.phase(j)=='已验收':
        existing=p['accepted'].get(k)
        require(existing and existing['job']==j['id'] and existing['rule']!=d['rev'] and evidence.strip(), '请只复核规则已变化的原单。')
        for name in graph.affected(p['steps'],{k}):
            if p['steps'][name]['category']=='merge':p['accepted'].pop(name,None)
        p.setdefault('rechecks',[]).append(dict(step=k,previous=existing,rule=d['rev'],evidence=evidence[:4000]))
    else:
        L.workshop.action(L,d,dict(op='assess',id=j['id'],receipt=receipt,decision=decision,evidence=evidence))
    if decision=='accept': p['accepted'][k]=dict(job=j['id'],receipt=receipt,version=p['versions'][k],rule=d['rev'])
    elif not c['ok'] and not c['invalid'] and not c['extra'] and rows:
        j['preserved']=[r for r in rows if r['id'] not in c['duplicate'] and task_text.valid(p,k,[r],partial=True)]
    p.pop('delivered',None)


def revise(p,k,change):
    require(change in ('summary','detail','urgency','topic'), '未知修订类型。')
    if change in ('summary','detail'):
        if p['format']==change: return
        p['format']=change; affected=[]
    else:
        require(k in p['steps'] and p['steps'][k]['category']=='sort','请指定要重新分类的步骤。')
        if p['criteria'].get(k,'topic')==change: return
        require(k in p['accepted'], '先核对原单，改需求不能替代错误补做。')
        affected=graph.affected(p['steps'],{k}); p['criteria'][k]=change
        require(all(name not in p['current'] or name in p['accepted'] for name in affected), '有下游原单尚未核完，请先核查，不能以改需求重复发送。')
        for name in affected:
            p['versions'][name]+=1;p['accepted'].pop(name,None);p['current'].pop(name,None)
    if change in ('summary','detail'):
        for name,step in p['steps'].items():
            if step['category']=='merge':p['accepted'].pop(name,None)
    p['history'].append(dict(change=change,affected=affected,previous=p.pop('delivered',None)));p['revision']+=1


def stop(d,p,cancel):
    p['stopped']=True
    if cancel:
        for a in p['attempts']:
            j=job_for(d,a['job'])
            if j and j['status']=='运行中': j['status']='取消中'


def snapshot(L,d,p):
    items=[];pending=[]; accepted=set(p['accepted']);ready=graph.ready(p['steps'],accepted)
    stale={k for k,a in p['accepted'].items() if p['steps'][k]['category']!='merge' and a['rule']!=d['rev']}
    for k,step in p['steps'].items():
        j=job_for(d,p['current'].get(k)); route_to=route(d['globalLink']['coord'],step['category'],p['ext'].get(k))
        phase='等待前置验收' if k not in ready else {'lead':'可汇总','local':'原工具安排','unknown':'原工具状态待核','workshop':'待发送'}[route_to]
        row=dict(step=k,phase=phase,route=route_to,ids=step['ids'],version=p['versions'][k])
        if j:
            row.update(phase=L.workshop.phase(j),job=j['id'],route='workshop')
            if k in stale:row['phase']='规则已变，待复核'
            if j['status'] in L.workshop.RETURNED:
                _,rows,check=inspect(L,d,p,k);row.update(receipt=j['receipt'],rows=rows,check=check)
                if row['phase']=='待验收':pending.append(j['id'])
        elif k in p['current']: row['phase']='等待交接'
        elif p['stopped']: row['phase']='已暂停'
        elif k in accepted: row['phase']='已汇总'
        items.append(row)
    collecting=any(r['phase'] in ('已请求','已接单','等待交接','取消中') for r in items)
    batch=L.digest('|'.join(sorted(pending))) if pending and not collecting else ''
    return dict(id=p['id'],steps=items,revision=p['revision'],format=p['format'],stopped=p['stopped'],
                sent=sum(a['state']=='sent' for a in p['attempts']),limit=p['limit'],
                batch=batch,remind=bool(batch and not p['stopped'] and not p['cap']['wake'] and batch not in p['seen']),
                delivered=None if stale else p.get('delivered'),errors=p.get('errors',{}))


def deliver(L,d,p,evidence):
    require(evidence.strip() and len(evidence)<=4000,'请记录主导核对依据。')
    merged={}
    for k,step in p['steps'].items():
        if step['category']=='merge':continue
        j,rows,c=inspect(L,d,p,k); a=p['accepted'].get(k)
        require(a and a['rule']==d['rev'] and a['job']==j['id'] and a['receipt']==j['receipt'] and a['version']==p['versions'][k] and c['ok'] and task_text.valid(p,k,rows) and L.workshop.phase(j)=='已验收','请先逐项验收当前版本。')
        merged[k]=sorted(rows,key=lambda x:x['id'])
    for k,step in p['steps'].items():
        if step['category']=='merge': p['accepted'][k]=dict(version=p['versions'][k],rule=d['rev'])
    p['delivered']=dict(rows=merged,version=p['revision'],format=p['format'],evidence=evidence,at=time.time(),sources=dict(p['accepted']))
    return p['delivered']


def run_ready(L,key,owner,model,plan,stamp,call,rev):
    import global_link as G
    def execute(jid):
        try: L.run(jid)
        except Exception as err:
            with L.store() as d:
                j=job_for(d,jid)
                if j is None or j['status']=='已终止' and not j.get('releasedAt'):
                    unreserve(d,jid); d['tickets']=[t for t in d['tickets'] if t['id']!=jid]
                return str(err)[:140] if type(err)==ValueError else '交接中断，请核对原单。'
    attempted=set()
    while True:
        jobs={}
        with L.store() as d:
            link=G.gate(L,d,key,collecting=True);p=owned(L,d,link,owner,model,plan)
            if not G.tools_ready(link):
                d.get('globalReads',{}).pop(stamp,None)
                result=snapshot(L,d,p)
                result['errors']={'tools':G.NOT_READY}
                return result
            current=G.direct_work(link) and str(d['rev'])==rev and d.get('globalReads',{}).get(stamp)==[d['rev'],p['grant'],model]
            if attempted and not current:return snapshot(L,d,p)
            require(current, '请先读取本轮授权与分工。')
            if not attempted:
                if call in p.setdefault('events',[]) or p['stopped']:return snapshot(L,d,p)
                p['events'].append(call);p['errors']={}
            running=sum(1 for a in p['attempts'] if a['state']=='reserved' or (job_for(d,a['job']) or {}).get('status') in ('运行中','取消中','待核查'))
            free=link['coord']['parallel']-running
            candidates=graph.ready(p['steps'],set(p['accepted']))
            candidates.sort(key=lambda k: -sum(k in x['needs'] for x in p['steps'].values()))
            for k in candidates:
                if len(jobs)>=free:break
                if k in attempted or p['steps'][k]['category']=='merge': continue
                if k in p['current'] and L.workshop.phase(job_for(d,p['current'][k]) or {'status':'等待交接'})!='待返工': continue
                attempted.add(k)
                try: jobs[k]=reserve(L,d,p,k,stamp,call)
                except ValueError as err:p['errors'][k]=str(err)
            if not jobs:return snapshot(L,d,p)
        ctx=contextvars.copy_context()
        with ThreadPoolExecutor(max_workers=len(jobs)) as executor:
            futures=[executor.submit(ctx.copy().run,execute,jid) for jid in jobs.values()]
            errors=dict(zip(jobs,(f.result() for f in futures)))
        with L.store() as d:
            p=d['flows'][plan];p['errors'].update({k:e for k,e in errors.items() if e})


def handle(L,key,owner,turn,model,call_id,args):
    import global_link as G
    stamp=L.digest(owner+turn); call=L.digest(json.dumps([stamp,call_id])); op=args['action']; plan=args['plan']
    if op=='run':return run_ready(L,key,owner,model,plan,stamp,call,args['rev'])
    with L.store() as d:
        link=G.gate(L,d,key,collecting=True); p=owned(L,d,link,owner,model,plan)
        if op in ('stop','pause'):stop(d,p,op=='stop')
        elif op=='read':pass
        else:
            require(str(d['rev'])==args['rev'] and d.get('globalReads',{}).get(stamp)==[d['rev'],p['grant'],model], '请先重新读取本轮分工。')
            if call in p.setdefault('events',[]):return snapshot(L,d,p)
            p['events'].append(call)
            if op in ('accept','rework'):assess(L,d,p,args['step'],args['receipt'],op,args['evidence'])
            elif op in ('summary','detail','urgency','topic'):revise(p,args['step'],op)
            elif op=='deliver':deliver(L,d,p,args['evidence'])
            elif op=='later':p['seen'].append(snapshot(L,d,p)['batch'])
            else:raise ValueError('未知计划动作。')
        return snapshot(L,d,p)
