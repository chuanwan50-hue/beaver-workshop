"""V3 panel operations. Only a verified native turn can create a conversation."""
import secrets,time,re
from pathlib import Path
from ledger import need,digest,encode
from sessions import level,binding
import collab

LABEL={'default':'服务商默认','low':'低','medium':'中','high':'高','xhigh':'极高','max':'最高'}
BUILTIN={
    'audit':('逐项核算','按原顺序核对数字和条目'),
    'check':('逆序复查','从末项复查合计和遗漏'),
    'source':('原文校对','核对原文、行数和重复项'),
    'layout':('表格整理','整理条目，核对表格列数'),
}

def default_selection():
    return dict(members=[],mode='demand',target=None,common='daily',exceptions={})

def notice_chat(w,actor,effort):
    with w.change('原聊天已核对',actor[0]) as s:
        c=w.chat(s,actor,'read')
        c['touched']=time.time_ns()
        c['effort']=effort if effort in LABEL else None
        if 'code' not in c:
            codes={v.get('code') for v in s['chats'].values()}
            while True:
                token=''.join(secrets.choice('23456789ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(6))
                if token not in codes:break
            c['code']=token

def identify(s,code):
    if not code or code=='default':return None,s.get('preferences',{})
    rows=[(k,c) for k,c in s['chats'].items() if c.get('code')==code and 'read' in c['rights']]
    need(len(rows)==1,'聊天已变更或无权读取，未保存')
    return rows[0]

def identity(s,cid,c):
    fields=[cid,c.get('room'),c.get('version'),c.get('revision'),c.get('auth'),c.get('rights'),
            c.get('active'),s['settings'],s.get('defaultRev'),s.get('exited'),s['catalog'],s.get('cloudDaily'),s.get('_live',[])]
    fields.extend([c.get('origin'),s.get('switch',{}).get('epoch'),
                   s.get('hostPrincipals',{}).get(cid),c.get('hostInstance')])
    if c.get('hostLead'):fields.extend([c['hostLead'],s['auto'],s['suspended']])
    return digest(fields)

def members(s):
    # Local historical tools can still be decoded when reading an old result.
    # They are never model candidates or a fallback for an empty inventory.
    return collab.people(s,s.get('_live',[]))


def unique_members(ids):
    """Preserve the explicitly chosen source. Never select two accounts by default."""
    one={}
    for k in ids:
        one.setdefault(collab.IDS.get(k,k).casefold(),k)
    return list(one.values())


def selection(s,c):
    source=c.get('saved') if c.get('active') else None
    if source is None:source=s.get('preferences',{}).get('saved')
    if source is None:
        ids=[m['id'] for m in members(s) if m['enabled']]
        return dict(default_selection(),members=unique_members(ids))
    ids=[k for k in source['members'] if k not in BUILTIN]
    mode=source['mode']
    if not ids or mode=='named' and source['target'] not in ids or mode=='all' and len(ids)<2:
        mode='demand'
    return dict(members=ids,mode=mode,target=source['target'] if mode=='named' else None,
                common=source['common'],exceptions={k:v for k,v in source['exceptions'].items() if k in ids})


def check(s,p):
    need(type(p) is dict and set(p)==set(default_selection()),'名单字段不完整')
    ids=p['members']; mode=p['mode']; target=p['target']; single=p['exceptions']
    need(type(ids) is list and all(type(i) is str for i in ids) and len(set(ids))==len(ids),'搭档重复或身份不明')
    need(mode in ('demand','named','all') and (target in ids if mode=='named' else target is None),'请核对点名对象')
    need(type(single) is dict and set(single)<=set(ids) and type(p['common']) is str and
         all(type(v) is str and v for v in single.values()),'档位字段不符')
    need(mode!='all' or len(ids)>=2,'全员讨论请至少选两位模型，单人请用点名')
    need(p['common'] in ('daily',*LABEL) or any(p['common'] in collab.LEVELS.get(k,[]) for k in ids),
         '未识别的统一档位')
    for key in ids:
        saved=s.get('panelModelNames',{}).get(key)
        if key not in s.get('_live',[]) or key in s['suspended']:
            # Keeping a previously known preference never makes an offline member eligible to send.
            need(saved or key in collab.LEGACY,'无法确认原搭档身份，请重新检测')
            choice=single.get(key,p['common'])
            need(choice=='daily' or choice in (saved or {}).get('supports',collab.LEVELS.get(key,[])),
                 '原型号没有此档位记录，请先重新检测')
            continue
        need(key in collab.IDS,'无法核对型号')
        level(collab.entry(s,key),single.get(key,p['common']))


def _permission(s,cid,c):
    """Read source and limits for this chat. A visible route never grants send authority."""
    if not c.get('hostLead') or not c.get('hostTurn'):return None
    from switchboard import _bound_grant
    origin=c['origin']
    ctx=dict(origin=origin,thread=origin['session'],project=origin['project'],turn=c['hostTurn'])
    try:
        _,g=_bound_grant(s,ctx,c['hostTurn'],s.get('hostSubjects',{}).get(cid))
    except (OSError,ValueError):return None
    if not g:return None
    pool=s.get('nativePools',{}).get(g['source'],{})
    used=pool.get('used',0)
    left=None if g['calls']=='unlimited' else max(0,g['calls']-used)
    return dict(members=list(g['models']),scope=g['scope'],used=used,left=left,
                revision=g['revision'],forward=g['forward'])


def save(w,a):
    code=a.get('code'); op=a.get('operation'); payload=a.get('choice')
    need(isinstance(code,str) and code and re.fullmatch('[a-z0-9-]{12,80}',op or ''),'保存编号无效')
    live=collab.available(w.folder.parent)
    signature=digest([code,a['cmd'],payload,a.get('stamp'),a.get('binding')])
    with w.change('保存搭档选择',op) as s:
        s['_live']=live
        cid,c=identify(s,code)
        ops=s.setdefault('panelOps',{})
        if op in ops:
            need(ops[op]['sig']==signature,'同一操作号对应不同内容')
            s.pop('_live')
            return ops[op]['after']
        need(a.get('stamp')==identity(s,cid,c) and not s['exited'] and c.get('synced',True),'聊天、成员或许可有变化，请对照后重选')
        if cid is not None:
            need('send' in c['rights'],'本窗已停止新发')
        if a['cmd']=='save':
            check(s,payload)
            if c.get('clientRegistration'):
                permission=_permission(s,cid,c)
                need(permission and set(payload['members'])<=set(permission['members']),
                     '该账号不在本聊天的授权名单里，请重新选择')
                need(len(unique_members(payload['members']))==len(payload['members']),
                     '同一型号请选择一个账号，切换来源不会增加搭档人数')
            if c.get('hostLead'):
                need(set(payload['members'])<=set(collab.IDS)|set(s.get('panelModelNames',{})),'原聊天请选已接入的模型')
        if (a['cmd']=='save' and c.get('saved')==payload and (cid is None or c['active'])) or (
                a['cmd']=='off' and cid is not None and not c['active']):
            after=identity(s,cid,c)
            s.pop('_live')
            ops[op]=dict(sig=signature,after=after,code=code)
            return after
        if payload:
            for key in payload['members']:
                if key not in live:continue
                row=collab.entry(s,key)
                s.setdefault('panelModelNames',{})[key]={k:row[k] for k in ('name','model','source','supports','daily')}
            s['schema']=max(s['schema'],3)
        if cid is None:
            need(a['cmd']=='save','默认名单不能关闭 Bot')
            c=s.setdefault('preferences',{})
            s['defaultRev']=s.get('defaultRev',0)+1
        else:
            want=a['cmd']=='save'
            if c.get('hostLead') and not want:
                from bot_actions import invalidate
                invalidate(c)
            if c['active']!=want:c['room']+=1
            c.update(active=want,previews={},draft=None)
            if not c.get('hostLead'):w.cancel(s,cid,bot=True)
            for t in s['tasks'].values():
                if t['cid']==cid and t.get('native',{}).get('state')=='waiting' and t.get('bot',{}).get('mode')!='off':
                    t['problem']='该聊天的临时搭档已更改，旧任务暂停'
        c['version']=c.get('version',0)+1
        c['saved']=payload if a['cmd']=='save' else None
        after=identity(s,cid,c)
        s.pop('_live')
        ops[op]=dict(sig=signature,after=after,code=code)
        return after

def view(w,code='',operation=None):
    from workbench import status
    try:
        from flow import ONCE_RECIPIENTS
    except ImportError:  # The dev.4 preview does not carry the multi-step engine.
        ONCE_RECIPIENTS=False
    live=collab.available(w.folder.parent)
    with w.change(None) as s:
        s['_live']=live
        rooms=[dict(code=c['code'],title=Path(c['origin']['project']).name+' · '+c['code'],active=c['active'])
            for c in sorted(s['chats'].values(),key=lambda c:-c.get('touched',0)) if c.get('code') and 'read' in c['rights']]
        if not code:code='default'
        cid,c=identify(s,code)
        stamp=identity(s,cid,c)
        receipt=s.get('panelOps',{}).get(operation) if operation else None
        if receipt:need(receipt['code']==code,'回执归属不符')
        scope=dict(project=digest(c.get('origin',{}).get('project')),chat=digest([cid,c.get('origin')]),
                   instance=digest([s.get('switch',{}).get('epoch'),c.get('auth'),c.get('revision'),
                                    s.get('hostPrincipals',{}).get(cid),c.get('hostInstance')]))
        v=dict(code=code,rooms=rooms,stamp=stamp,scope=scope,onceRecipients=ONCE_RECIPIENTS,enabled=c.get('active',False),version=c.get('version',0),
               choice=selection(s,c),defaults=selection(s,{}),members=members(s),paused=not s['auto'],
               lead=LABEL.get(c.get('effort'),'档位未知'),receipt=receipt and receipt['after'],
               savedDefault=bool(s.get('preferences')),synced=c.get('synced',True))
        allowed={k:s['chats'][t['cid']].get('code') for k,t in s['tasks'].items()
            if ('read' in t['rights'] or t.get('stopped')) and 'read' in s['chats'][t['cid']]['rights']}
        from bot_actions import tasks
        extra=tasks(s)
        if c.get('hostLead'):
            v.update(hostLead=True,leadName='原聊天主导 · '+c['hostLead'],permission=_permission(s,cid,c),
                     ruleTrace=c.get('ruleTrace'))
        if c.get('clientRegistration'):
            permitted=(v.get('permission') or {}).get('members',[])
            v['catalogue']=v['members']
            v['members']=[m for m in v['members'] if m['id'] in permitted]
            for name in ('choice','defaults'):
                target=v[name]
                ids=unique_members([k for k in target['members'] if k in permitted])
                if not (c.get('active') and name=='choice') and not s.get('preferences',{}).get('saved'):
                    ids=unique_members([k for k in permitted if k in live and k not in s['suspended']])
                target['members']=ids
                target['exceptions']={k:e for k,e in target['exceptions'].items() if k in ids}
                if target['target'] not in ids or target['mode']!='named':target['target']=None
                if (target['mode']=='named' and not target['target']) or (target['mode']=='all' and len(ids)<2):
                    target['mode']='demand'
        # An offline real preference remains removable. Never silently substitute an account.
        shown={m['id'] for m in v['members']}
        for key in dict.fromkeys(v['choice']['members']+v['defaults']['members']):
            if key in shown:continue
            meta=s.get('panelModelNames',{}).get(key,{})
            v['members'].append(dict(id=key,name=meta.get('name') or collab.TITLES.get(collab.IDS.get(key)) or '原搭档 '+key[-8:],
                model=meta.get('model','待重连'),source=meta.get('source','原账号'),role='暂不可用，可取消选择',
                cloud=True,enabled=False,daily=s.get('cloudDaily',{}).get(key,meta.get('daily')),supports=meta.get('supports',[])))
    result=status(w)
    v['tasks']=[dict(t,code=allowed[t['id']],legacy=True) for t in result['tasks'] if t['id'] in allowed]
    for row in v['tasks']:
        if row.get('writing') and row['state']=='waiting' and row['detail']=='待确认接收方':
            row.update(detail='旧入口未发，回原聊天核对，原记录保留')
    if extra:
        v['tasks']=sorted(extra+v['tasks'], key=lambda t:t.get('created',0), reverse=True)
    return v

def panel(root,a):
    from workbench import opened,content
    if a.get('cmd')=='new-project':
        from projects import create
        with opened(root):return create(root/'原聊天',a.get('name'))
    if a.get('cmd') in ('text-send','text-models'):
        need(False,'旧文字入口仅供查收，请回原聊天核对原单，不在旧入口新增外发')
    if a.get('cmd') in ('text-view','text-accept','text-stop','text-recover','text-query'):
        from writing import handler
        return handler(root,a)
    with opened(root) as w:
        cmd=a.get('cmd')
        if cmd=='focus':
            from live_discussion import take
            return take(w)
        if cmd in ('bot-preview','bot-confirm','bot-cancel','bot-receipt','bot-withdraw'):
            from bot_actions import panel as bot_panel
            return bot_panel(w,a)
        need(cmd in ('view','save','off','receipt','read','pause','daily'),'未知操作')
        if cmd=='read':
            k=a.get('task')
            with w.change(None) as s:
                cid,c=identify(s,a['code'])
                if 'binding' in a:
                    live=collab.available(w.folder.parent)
                    need(a['binding']['stamp']==identity(dict(s,_live=live),cid,c),'所选聊天或版本已变')
                if cid and c.get('hostLead') and k in c.get('hostResults',{}):
                    from bot_actions import read
                    return read(c,k,s)
                if cid and c.get('hostLead') and k in s.get('workOrders',{}).get('orders',{}):
                    from bot_actions import progress
                    return progress(s,cid,c,k)
                need(cid and k in c['turns'].values(),'请从原聊天查收')
                text=content(w,s,k)
                t=s['tasks'][k]
                details=[]
                if 'writing' in t:
                    d=t['writing']
                    return dict(body=text,basis=d['basis'],originals=[dict(name=d['model'],action='execute',text=d['raw'],effort=dict(requested=d['requested'],adopted=None),checked=True)])
                if t.get('collab'):
                    steps=t['team']['steps']
                    plan=t['event']['team']
                    if plan.get('flow'):
                        mode=plan['mode']
                        if mode=='all':
                            count=sum(p['role']=='独立发言' for p in steps)
                            basis=f'{count} 份独立发言。主持整理和分歧追问另列，讨论不代替独立评审。'
                        elif mode=='named':
                            basis='只收点名对象的原答，未经另一位验收。'
                        else:
                            basis='按需分工，核对与返工见下方各步原件。'
                    else:
                        basis='点名原答，未经第二位验收' if len(steps)==1 else steps[1]['parsed']['reason']
                    return dict(body=text,basis=basis,flow=bool(plan.get('flow')),
                        canQuote=bool(plan.get('flow') and 'forward' in c['rights'] and 'forward' in t['rights']),
                        originals=[dict(name=p['model']+' · '+p['role'],member=p.get('member'),
                            action=p['role'],text=p['raw'],effort=p['effort'],checked=True) for p in steps])
                for spec in t['event']['groups']:
                    keys=t['groups'][spec['id']]
                    for key in keys:
                        row=s['attempts'][key]
                        details.append(dict(action=spec['action'],name=BUILTIN[row['member']][0],text=row['original']['text'],effort=row['effort'],checked=row['checked']))
                if t.get('team'):
                    for part in t['team']['steps']:
                        need(part.get('raw') and part['state']=='verified','原件待核')
                        details.append(dict(name=part['model'],action='independent',text=part['raw'],effort=dict(requested='high',wire='high',adopted=None),checked=part['state']=='verified'))
                if t.get('peer'):
                    peer=t['peer']
                    details.append(dict(name=peer['actual'],action='independent',text=peer['raw'],effort=dict(requested=peer['effort'],wire=peer['effort'],adopted=None),checked=peer['state']=='verified'))
                return dict(body=text,originals=details)
        if cmd=='pause':
            with w.change('自动协作') as s:
                need(type(a.get('value')) is bool,'请选择暂停或恢复')
                if s.get('switch') or a.get('quit'):
                    from switchboard import control_locked
                    control_locked(w,s,'exit' if a.get('quit') else 'pause' if a['value'] else 'resume')
                else:
                    s['auto']=not a['value']
                    if not s['auto']:
                        from teamwork import freeze
                        freeze(s)
                        w.cancel(s)
        if cmd=='daily':
            live=collab.available(w.folder.parent)
            with w.change('更新搭档日常档位') as s:
                s['_live']=live
                cid,c=identify(s,a['code'])
                need(identity(s,cid,c)==a.get('stamp'),'设置有变，请重新选择')
                k=a['member'];value=a['value']
                s.pop('_live')
                if k in collab.IDS:
                    need(k in live and k not in s['suspended'] and value in collab.LEVELS[k],'真实型号或档位不可用')
                    if collab.entry(s,k)['daily']!=value:
                        s.setdefault('cloudDaily',{})[k]=value
                        s['schema']=max(s['schema'],3)
                        s['settings']+=1
                else:need(False,'请选择本机已接入的真实型号')
        if cmd in ('save','off'):save(w,a)
        return view(w,a.get('code',''),a.get('operation'))
