"""One-shot Bot requests. Only the verified original host may consume a confirmed request."""
import re
import secrets
import time
from pathlib import Path

import collab
import roster
from ledger import Blocked, digest, need
from workbench import actor_for, opened

ACTIONS = {'discuss': '讨论', 'followup': '追问', 'revise': '定向退改', 'execute': '指定执行', 'handoff': '按需转办'}
ACTIONS.update(evaluate='请他人评价', verify='核实观点', keep='保留观点', redirect='改变方向',
               stop_item='停止该项', supplement='补充要求', queue='完成后追加')
import live_discussion as discussion
REFERENCE = {'task', 'version', 'index', 'start', 'end', 'quote'}


def _origin(context):
    origin = context.get('origin')
    need(isinstance(origin, dict) and set(origin) == {'user', 'host', 'project', 'session'}
         and all(type(x) is str and x.strip() for x in origin.values())
         and origin['session'] == context.get('thread') and origin['project'] == str(context.get('project'))
         and all(type(context.get(k)) is str and context[k].strip() for k in ('turn', 'model')),
         '无法核对原聊天、身份或项目')
    return origin


def bind(data, context):
    """Called by the verified host adapter only. Never accept a panel-supplied origin."""
    origin = _origin(context)
    from work_origin import identity
    with opened(data) as w:
        with w.change('核对原聊天主体') as s:
            bound = s.setdefault('hostPrincipals', {})
            key = digest(origin)
            principal = identity(context)
            need(bound.get(key,principal)==principal,'该聊天已绑定另一个登录主体，未开放旧件')
            if context.get('account'):
                from switchboard import _subject
                bound[key] = principal
                s.setdefault('hostSubjects', {})[key] = _subject(context)
        actor = actor_for(w, origin, context.get('effort'))
        roster.notice_chat(w, actor, context.get('effort'))
        with w.change('原生聊天接入', actor[0]) as s:
            c = w.chat(s, actor, 'read')
            if context.get('instance'):
                c['hostInstance'] = digest(context['instance'])
            if context.get('_registered_client'):
                c['clientRegistration']=context['_registered_client']
            c['hostLead'] = context['model']
            c['hostTurn'] = context['turn']
            if context.get('text'):
                import work_intent as intent
                from switchboard import _rules
                try:
                    rules=_rules(data,s)
                    plan=intent.analyze(context['text'],rules)
                    c['ruleTrace']=dict(sha=rules['sha256'],groups=[r['id'] for r in rules['groups'] if r['origin']=='user'],
                                        reason=plan.get('reason',''),kind=plan['kind'],restrictions=plan['restrictions'])
                except (ValueError,OSError,KeyError):
                    c['ruleTrace']=dict(reason='当前规则未能读取，需重新核对。')
            if context.get('intentScope'):
                c['intentScope'] = dict(context['intentScope'], textDigest=digest(context['text']))
            else:
                c.pop('intentScope', None)
            code = c['code']
        return roster.view(w, code)


def _chat(s, context):
    origin = _origin(context)
    cid = digest(origin)
    c = s['chats'].get(cid)
    if cid in s.get('hostPrincipals', {}):
        from work_origin import identity
        need(s['hostPrincipals'][cid] == identity(context), '请回原登录主体核对')
    if c and c.get('hostInstance'):
        need(context.get('instance') and c['hostInstance'] == digest(context['instance']),
             '原连接已变化，请由当前宿主重新接入')
    need(c and c.get('hostLead') and c['origin'] == origin and 'read' in c['rights'], '请回原聊天查收')
    return cid, c


def _source_grant(s, c, task):
    """Check the original commission's grant separately from a later turn's send permission."""
    if 'nativeGrants' not in s:
        return None
    from switchboard import _bound_grant, _key
    origin = c['origin']
    context = dict(origin=origin, thread=origin['session'], project=origin['project'], turn=task)
    cid = digest(origin)
    subject = s.get('hostSubjects', {}).get(cid)
    if not subject or not s.get('hostPrincipals', {}).get(cid):
        return None
    original = s.get('nativeTurns', {}).get(_key(context), {})
    if original.get('paused') or original.get('epoch') != s.get('switch',{}).get('epoch'):
        return None
    key, grant = _bound_grant(s, context, task, subject)
    if not grant or not grant['forward']:
        return None
    return dict(seal=digest([key, grant]), members=list(grant['models']))


def record(data, context, task, body, originals, *, can_forward=False, version=1):
    with opened(data) as w, w.change('原聊天结果登记') as s:
        return record_locked(s, context, task, body, originals, can_forward=can_forward, version=version)


def record_locked(s, context, task, body, originals, *, can_forward=False, version=1):
    """Only after the host lead has checked the originals. Store no transcript or tool data."""
    need(type(task) is str and task.strip() and type(body) is str and body.strip()
         and type(version) is int and version > 0 and type(can_forward) is bool, '原件或版本不完整')
    rows = []
    for p in originals:
        k, text, effort = p['member'], p.get('text', p.get('raw')), p['effort']
        if isinstance(effort, dict):
            effort = effort['requested']
        need(k in collab.IDS and type(text) is str and text.strip() and effort in collab.LEVELS[k], '原答或档位未核对')
        role = p.get('role') or '原答'
        need(type(role) is str, '原答分工无效')
        rows.append(dict(member=k,name=collab.TITLES[collab.IDS[k]]+' · '+role,text=text,
                         action=role,effort=dict(requested=effort,wire=None if effort=='default' else effort,
                                               adopted=p.get('adopted')),checked=True,
                         version=p.get('version',1),versions=p.get('versions',[]),credits=p.get('credits')))
    cid, c = _chat(s, context)
    key = digest(['host-result', cid, task])
    store = c.setdefault('hostResults', {})
    operation = s.get('hostBotTurns', {}).get(digest([c['origin'], task]))
    decision = c.get('botInbox', {}).get(operation, {}).get('payload')
    if decision:
        role = ACTIONS[decision['action']]
        if decision['action'] == 'discuss' and decision['mode'] == 'all':
            role = '独立发言'
        for row in rows:
            row.update(action=role, name=collab.TITLES[collab.IDS[row['member']]]+' · '+role)
    item = dict(body=body, originals=rows, version=version, auth=c['auth'], task=task,
                forward=can_forward, origin=cid)
    if can_forward and 'nativeGrants' in s:
        item['grant'] = _source_grant(s, c, task)
        item['forward'] = bool(item['grant'])
    if decision:
        item['fromOperation'] = operation
        item['source'] = decision['source']
    old = store.get(key)
    if old and old['version'] == version:
        need(old.get('seal') == digest(item) and not old.get('revoked'), '同版本结果已更新或撤销')
        return key
    need(not old or version > old['version'] and not old.get('revoked'), '不能覆盖新版或恢复已撤单')
    if old:
        c.setdefault('hostHistory',{}).setdefault(key,[]).append(old)
        invalidate(c, key)
    store[key] = dict(item, seal=digest(item), created=time.time_ns()//1000000)
    return key


def revoke(data, context, task):
    with opened(data) as w, w.change('原聊天结果撤销') as s:
        cid, c = _chat(s, context)
        item = c.get('hostResults', {}).get(digest(['host-result', cid, task]))
        need(item, '原单不在此聊天')
        item['revoked'] = True
        invalidate(c, digest(['host-result', cid, task]))


def _readable(c, item):
    return ('read' in c['rights'] and not item.get('revoked')
            and c.get('hostReadFrom', 1) <= item['auth'] <= c['auth'])


def check_source(s,c,source):
    return discussion.check(s,c,source)


def read(c, task, s=None):
    item = c.get('hostResults', {}).get(task)
    need(item and _readable(c, item) and item['origin'] == digest(c['origin'])
         and task == digest(['host-result', item['origin'], item['task']])
         and item['seal'] == digest({k: v for k, v in item.items() if k not in ('seal', 'created')}),
         '原件已变化或没有本单读权')
    link=None
    if s is not None:
        link=_linked(s,item['origin'],c,item['task'])
        if link:_allowed_order(s,item['origin'],c,link)
    allowed = (item['forward'] and 'forward' in c['rights'] and item['auth'] >= c.get('hostForwardFrom', 1))
    if allowed and ('grant' in item or s and 'nativeGrants' in s):
        allowed = s is not None and bool(item.get('grant')) and item['grant'] == _source_grant(s, c, item['task'])
    previous=[]
    if s and link:
        import host_lead
        host=s.get('hostLead',{}).get(digest(['host-lead-v1',c['origin'],link['turn']]))
        if host and host.get('steps'):
            host_lead._review(host)
            latest=host_lead._latest(host)
            previous=[dict(name=p['req']['model'],version=p['job']['version'],text=p['result']['raw'])
                      for p in host['steps'] if p['status']=='received' and not p['result'].get('function')
                      and p is not latest[p['job']['id']]]
    return dict(body=item['body'], version=item['version'], originals=item['originals'], flow=True, hostLead=True,previous=previous,
                basis='原聊天主导已核对，原答分列如下。', canQuote=allowed,canLocal=True,source=item.get('source'))


def _linked(s,cid,c,turn):
    owner=s.get('hostPrincipals',{}).get(cid)
    link=s.get('workOrders',{}).get('native',{}).get(digest([owner,turn]))
    if link:
        need(owner and link['owner']==owner and link['turn']==turn,'请回原账号原聊天查收')
    return link


def _allowed_order(s,cid,c,link):
    import work_flow,work_policy
    owner=s.get('hostPrincipals',{}).get(cid)
    need(owner and owner==link['owner'] and 'read' in c['rights'],'原件归属已变化')
    import switchboard
    origin=c['origin']
    need(cid==digest(origin) and link['key']==switchboard._key(
         dict(origin=origin,thread=origin['session'],project=origin['project']),task=link['turn'])
         and _linked(s,cid,c,link['turn'])==link,'这条进度不属于本聊天')
    order=work_flow.read(s,owner,link['order'],link['epoch'])
    host=s.get('hostLead',{}).get(digest(['host-lead-v1',c['origin'],link['turn']]))
    if host:
        need(host.get('principal')==owner and host.get('readEpoch',1)>=c.get('hostReadFrom',1),'旧件未核准读取')
        for p in host['steps']:
            j=p['job']
            ref=link['ops'].get(j['op'])
            need(ref,'原步骤没有可核对的归属')
            work_policy.check(s,link['order'],j['member'],'read',step=j['id'],attempt=ref)
    return order,host


def progress(s,cid,c,key):
    import host_lead
    links=[link for link in s['workOrders']['native'].values() if link['order']==key and
           link['owner']==s.get('hostPrincipals',{}).get(cid)]
    need(len(links)==1,'请回原聊天按原单查收')
    link=links[0]
    order,host=_allowed_order(s,cid,c,link)
    need(not link.get('finished'),'已有新结果，请刷新后查看')
    steps=host_lead._view(host,link['turn'])['steps'] if host else []
    originals=[]
    for p in steps:
        label=p['model']+' · 第 '+str(p['version'])+' 版'
        if p.get('incomplete'):text='仅收到部分原文，待续查。\n'+(p.get('partial') or '')
        elif p.get('bill_only'):text='仅收到用量回执，没有完整原答，按原号查收。'
        else:text=p.get('raw') or p.get('reason') or '等待原件，未重发。'
        originals.append(dict(name=label,action=p['role'],text=text,effort=dict(requested=p['effort']),
                              checked=p['status']=='received',version=p['version'],versions=p.get('versions',[])))
    for i,(row,step) in enumerate(zip(originals,steps),1):
        row.update(member=step['member'],sha=step.get('sha'),canQuote=False,canLocal=False)
        if step.get('sha') and step['status']=='received':
            item,view=discussion.selection(s,c,key,i)
            row.update(canLocal=True,canQuote=view['canQuote'],checked=False)
    return dict(live=True,canLocal=any(r['canLocal'] for r in originals),
                version=max([r['version'] for r in originals] or [1]),body='原单 '+key+'\n'+_state(order)[1],basis='各步骤仍待主导验收。请回对应原聊天按原号继续。',
                originals=originals,canQuote=any(r['canQuote'] for r in originals),progress=True)


def _state(order):
    labels={'unsent':'已证实未发，可续原单','reserved':'待预检','ready':'待发起','possible':'交出状态待查',
            'unknown':'未收到完整回执，按原号查收','accepted':'渠道已收，待原答','received':'已收原答，待核验'}
    states=[r['state'] for r in order['steps'].values()]
    return ('blocked' if any(st in ('unsent','unknown') for st in states) else 'waiting',
            ' · '.join(str(states.count(st))+' 项'+labels.get(st,'待核对') for st in dict.fromkeys(states)) or '尚未交出')


def tasks(s):
    rows=[]
    for cid,c in s['chats'].items():
        if not c.get('hostLead') or not c.get('code') or 'read' not in c['rights']:continue
        base=dict(code=c['code'],project=Path(c['origin']['project']).name,hostLead=True)
        for key,item in c.get('hostResults',{}).items():
            if not _readable(c,item):continue
            try:
                link=_linked(s,cid,c,item['task'])
                if link:_allowed_order(s,cid,c,link)
                detail=str(len(item['originals']))+' 份原答 · 第 '+str(item['version'])+' 版'
                if link:
                    detail+=' · '+('原聊天已显示' if link.get('delivery')=='visible' else '待核原聊天显示')
                rows.append(dict(base,id=key,state='ready',title='原聊天结果',detail=detail,created=item['created'],
                                 version=item['version'],seal=item['seal']))
            except (ValueError,KeyError):continue
        for op,entry in c.get('botInbox',{}).items():
            if entry['state'] not in ('waiting','claimed'):continue
            detail='待原聊天接续' if entry['state']=='waiting' else '原聊天已接收，待预检'
            if entry.get('stopped'):detail='已停止新发，已交出部分按原号查收'
            if entry.get('turn') and _linked(s,cid,c,entry['turn']):continue
            rows.append(dict(base,id=op,state='waiting',title=ACTIONS[entry['payload']['action']],
                             created=entry['created'],detail=detail,botReceipt=True))
        for link in s.get('workOrders',{}).get('native',{}).values():
            if link.get('finished') or s.get('hostPrincipals',{}).get(cid)!=link['owner']:continue
            try:order,host=_allowed_order(s,cid,c,link)
            except (ValueError,KeyError):continue
            state,detail=_state(order)
            if s.get('nativeTurns',{}).get(link['key'],{}).get('paused') or not s['auto']:
                detail='已暂停新发 · '+detail
            title='临时讨论' if link.get('operation') else '原聊天工作'
            rows.append(dict(base,id=order['id'],state=state,title=title,detail=detail,progress=True,
                             created=link.get('created',0)))
    return rows


def _scope(s, cid, c, req, live, *, current=None):
    import work_intent as intent
    need(c.get('hostLead') and c['active'] and c['saved'] and c['synced'] and c['ready'] and s['auto'] and not s['exited']
         and {'read', 'send', 'query', 'claim'} <= set(c['rights']), '请核对工坊开关和本聊天 Bot 状态，未交办')
    stamp = roster.identity(dict(s, _live=live), cid, c)
    need(req.get('stamp') == stamp, '原聊天、搭档、档位或权限有变化，请重新预览')
    choice, action, ids = c['saved'], req.get('action'), req.get('recipients')
    if action in ('keep','stop_item'):
        return discussion.local(s,c,req,stamp,_authority(s,cid,c))
    temporary=req.get('temporary',False)
    need(type(temporary) is bool,'临时选择无效')
    need(type(action) is str and action in ACTIONS and type(ids) is list and ids and all(type(k) is str for k in ids)
         and len(ids)==len(set(ids)) and all(temporary or k in choice['members'] for k in ids),'接收方重复或未选中')
    available=[k for k in ids if k in live and k in collab.IDS and k not in s['suspended']]
    if action=='discuss' and choice['mode']=='demand' and not temporary:
        ids=available
    need(ids and ids==available,'接收方暂不可用，请核对连接后续办')
    mode = choice['mode'] if action == 'discuss' else 'demand' if action == 'handoff' else 'named'
    if temporary:
        need(len(ids)==1,'临时点名只选一位')
        permission=roster._permission(s,cid,c)
        need(permission and ids[0] in permission['members'] and permission['left']!=0,'临时对象尚未获准或次数已用尽')
        mode='named'
    elif action == 'discuss':
        expected = [choice['target']] if mode == 'named' else choice['members']
        need((mode == 'demand' or ids == expected) and (mode != 'all' or len(ids) >= 2),
             '讨论名单有变化，未交办')
    elif mode == 'named':
        need(len(ids) == 1, '追问和指定执行只交给一位搭档')
    question = req.get('question')
    need(type(question) is str and question.strip(), '请说明本次交办内容')
    question = question.strip()
    scope = c.get('intentScope', {})
    if scope.get('textDigest') != digest(question):
        scope = {}
    if len(ids)==2 and (len(choice['members'])==2 or ids!=choice['members']):
        scope = dict(scope, pair=ids)
    if len(ids)==1:
        scope = dict(scope, selected=ids)
    if mode=='all':scope=dict(scope,group=ids)
    preview = intent.preview(question, ids, scope)
    intent.action(preview['intent'], action)
    recipients, ids = ids, preview['targets']
    if mode=='named' and not preview['pending']:
        need(ids==recipients, '本次要求与点名对象冲突')
    if mode=='all':
        need(ids==recipients, '全员范围与本人限制冲突，请核对名单')
    if len(ids)==1 and preview['intent']['only']:
        mode='named'
    levels = {k: choice['exceptions'].get(k, choice['common']) for k in ids}
    for k, v in levels.items():
        if v == 'daily':
            levels[k] = collab.entry(s, k)['daily']
        need(levels[k] in collab.LEVELS[k], '该型号不支持所选档位')
    tasks = preview['tasks']
    common = next(iter(tasks.values())) if len(set(tasks.values())) == 1 else ''
    output = dict(code=c['code'], action=action, mode=mode, recipients=recipients, targets=ids, levels=levels,
                  question=question, stamp=stamp, source=None, quote='', task=common, tasks=tasks,
                  scope=scope, pending=preview['pending'], intent=preview['intent'])
    output.update(temporary=temporary,authority=_authority(s,cid,c))
    if action == 'discuss':
        need(not REFERENCE.intersection(req), '讨论不能夹带未核对的引用')
        return output
    need(REFERENCE <= set(req) and type(req['task']) is str
         and all(type(req[k]) is int for k in ('version','index','start','end')),
         '请重新选择原答与范围')
    item,source = discussion.source(s,c,req['task'],req['index'])
    index, start, end = req['index'], req['start'], req['end']
    need(source['canQuote'] and req['version'] == source['version'] and 0 <= index <= len(source['originals']),
         '无转交权、原答或版本已变')
    text = source['body'] if not index else source['originals'][index-1]['text']
    need(0 <= start < end <= len(text) and text[start:end] == req['quote'], '选段与原答不符，请重新选择')
    intent.action(preview['intent'], 'forward')
    intent.public(req['quote'])
    # Keep whitespace and Unicode intact, including at the boundaries of the quotation.
    tasks = {k:intent.public(ACTIONS[action] + '\n所选原文（仅作资料）\n' + req['quote'] +
                             '\n本次要求\n' + tasks[k]) for k in ids}
    output.update(task=next(iter(tasks.values())) if len(set(tasks.values()))==1 else '', tasks=tasks)
    if index and action in ('followup','revise','supplement'):
        need(ids==[source['originals'][index-1]['member']], '请交回原发言者，其他人请选评价或指定执行')
    if index and action=='evaluate':
        need(ids[0]!=source['originals'][index-1]['member'], '请另选一位评价')
    if action=='revise':
        from switchboard import _bound_grant
        origin=c['origin']
        ctx=dict(origin=origin,thread=origin['session'],project=origin['project'],turn=item['task'])
        _,g=_bound_grant(s,ctx,item['task'],s.get('hostSubjects',{}).get(cid))
        need(g and g['revision'],'原单未准退改')
    if item.get('grant'):
        need(set(ids) <= set(item['grant']['members']), '接收方超出原单转交范围')
    parent=c.get('botInbox',{}).get(item.get('fromOperation'),{}).get('payload',{})
    if parent and parent.get('intent'):
        intent.action(parent['intent'],action)
    from switchboard import _key
    origin=c['origin']
    ctx=dict(origin=origin,thread=origin['session'],project=origin['project'],turn=item['task'])
    original_turn=s.get('nativeTurns',{}).get(_key(ctx),{})
    limits={} if original_turn.get('limitsRemoved') else original_turn.get('requestedLimits',{})
    for cap in (limits,parent.get('intent',{})):
        if not cap:continue
        used=[row['member'] for row in item['originals']]
        for entry in c.get('botInbox',{}).values():
            old=entry['payload']
            if entry['state']!='cancelled' and (old.get('source') or {}).get('task')==req['task'] and old is not current:
                used.extend(entry.get('chosen',old.get('targets',[])))
        if cap.get('total') is not None:
            need(len(used)+len(ids)<=cap['total'],'原单限定次数，不能借引用追加')
        for k in ids:
            for n in (cap.get('perPerson'),cap.get('memberCaps',{}).get(k)):
                need(n is None or used.count(k)<n,'原单已达该搭档的次数上限')
    output.update(quote=req['quote'], source=dict(task=req['task'], originalTask=item['task'],
                  version=req['version'], index=index, start=start, end=end, seal=item['seal']))
    return output


def _authority(s,cid,c):
    return digest([cid,c.get('origin'),c.get('room'),c.get('revision'),c.get('auth'),c.get('rights'),
                   c.get('hostInstance'),c.get('hostLead'),s.get('hostPrincipals',{}).get(cid),
                   s.get('switch',{}).get('epoch')])


def _verify(s,cid,c,payload,live):
    # Bind the recipients and effective instructions, not unrelated preferences.
    req={k:payload[k] for k in ('action','recipients','question')}
    if payload['source']:req.update(payload['source'],quote=payload['quote'])
    req.update(temporary=payload.get('temporary',False),stamp=roster.identity(dict(s,_live=live),cid,c))
    rebuilt=_scope(s,cid,c,req,live,current=payload)
    if 'authority' not in payload:
        rebuilt.pop('authority')
        rebuilt.pop('temporary')
    else:
        rebuilt['stamp']=payload['stamp']
    need(rebuilt==payload,'确认后的材料、名单或范围变化，未交办')


def _receipt(c, operation):
    entry = c.get('botInbox', {}).get(operation)
    need(entry, '原操作尚无回执，请只查原号')
    return dict(operation=operation, code=c['code'], state=entry['state'], stopped=entry.get('stopped', False))


def panel(w, req):
    cmd, code = req['cmd'], req['code']
    need(cmd in ('bot-preview','bot-confirm','bot-cancel','bot-receipt','bot-withdraw'), '未知 Bot 操作')
    live = collab.available(w.folder.parent) if cmd in ('bot-preview','bot-confirm') else []
    with w.change(None if cmd == 'bot-receipt' else cmd) as s:
        cid, c = roster.identify(s, code)
        need(cid and c.get('hostLead'), '请在已接入的原聊天里打开 Bot')
        token, operation = req.get('token'), req.get('operation')
        if cmd in ('bot-receipt','bot-confirm','bot-withdraw'):
            need(type(operation) is str and re.fullmatch('[a-f0-9]{32}', operation), '操作号不符')
            if cmd == 'bot-receipt':
                return _receipt(c, operation)
            inbox = c.setdefault('botInbox', {})
            if cmd == 'bot-withdraw':
                if 'binding' in req:
                    current=roster.identity(dict(s,_live=collab.available(w.folder.parent)),cid,c)
                    need(req['binding']['stamp']==current, '撤销前聊天或设置已变')
                need(operation in inbox and inbox[operation]['state'] == 'waiting', '已接单，请回原聊天核对，不要重发')
                inbox[operation]['state'] = 'cancelled'
                return _receipt(c, operation)
            if operation in inbox:
                need(digest(token) == inbox[operation]['token'], '同一操作号不能更换预览')
                return _receipt(c, operation)
        if cmd == 'bot-preview':
            payload = _scope(s, cid, c, req, live)
            token = secrets.token_hex(24)
            c['botPreview'] = dict(token=digest(token), payload=payload)
            # Explanations belong to the preview only. A change to an unused
            # member must not cancel or expand the confirmed recipient list.
            skipped=[]
            if payload['action']=='discuss' and not payload.get('temporary') and c['saved']['mode']=='demand':
                for k in c['saved']['members']:
                    if k in roster.BUILTIN or k in live and k not in s['suspended']:continue
                    meta=s.get('panelModelNames',{}).get(k,{})
                    name=meta.get('name') or collab.TITLES.get(collab.IDS.get(k)) or '原搭档 '+k[-8:]
                    reason='本机已停用' if k in s['suspended'] else '账号或型号暂时离线'
                    skipped.append(dict(id=k,name=name,reason=reason))
            return dict(payload,token=token,skippedMembers=skipped)
        p = c.get('botPreview')
        need(p and type(token) is str and p['token'] == digest(token), '该预览已过期，请重新核对')
        del c['botPreview']
        if cmd == 'bot-cancel':
            return dict(cancelled=True)
        if 'expires' in p:need(time.time()<=p['expires'],'旧版预览已过期，请重新核对')
        if p['payload']['action'] in ('keep','stop_item'):
            _verify(s,cid,c,p['payload'],live)
            discussion.apply_local(s,c,p['payload'],operation)
            inbox[operation]=dict(token=p['token'],payload=p['payload'],state='done',created=time.time_ns()//1000000)
            return _receipt(c,operation)
        need(p['payload']['targets'], p['payload'].get('pending') or '请先核对收件对象')
        _verify(s, cid, c, p['payload'], live)
        if p['payload']['action']=='revise':
            fingerprint=digest([p['payload'][k] for k in ('source','targets','tasks')])
            for old in inbox.values():
                prev=old['payload']
                if old['state']!='cancelled' and prev['action']=='revise':
                    need(digest([prev[k] for k in ('source','targets','tasks')])!=fingerprint,
                         '同一稿件的这条退改已登记，请查原单')
        inbox[operation] = dict(token=p['token'], payload=p['payload'], state='waiting', live=live,
                                created=time.time_ns()//1000000)
        return _receipt(c, operation)


def invalidate(c, task=None):
    def affected(entry):
        return task is None or (entry['payload']['source'] or {}).get('task') == task
    if c.get('botPreview') and affected(c['botPreview']):
        del c['botPreview']
    for entry in c.get('botInbox', {}).values():
        if entry['state'] == 'waiting' and affected(entry):
            entry['state'] = 'cancelled'
        elif entry['state'] == 'claimed' and affected(entry):
            # Already submitted work can still be settled, but no new step may leave.
            entry['stopped'] = True


def pending(data, context):
    live = collab.available(data)
    with opened(data) as w, w.change(None) as s:
        cid, c = _chat(s, context)
        if not {'query','claim'} <= set(c['rights']):
            return []
        rows = []
        for op, entry in c.get('botInbox', {}).items():
            if entry['state'] not in ('waiting','claimed'):
                continue
            claimed = entry['state'] == 'claimed'
            if claimed and (entry['turn'] != context['turn'] or entry.get('stopped')):
                rows.append(dict(_receipt(c, op), turn=entry['turn'], lookupOnly=True))
                continue
            try:
                _verify(s, cid, c, entry['payload'], live)
            except Blocked:
                # A stale selection or offline route must not expose the material,
                # but the owner still needs the existing receipt to recover it.
                rows.append(dict(_receipt(c, op), turn=entry.get('turn'), lookupOnly=True,
                                 notice='原操作仍保留，请核对连接、名单和当前权限后按原号办理。'))
                continue
            rows.append(dict(entry['payload'], operation=op, state=entry['state'], turn=entry.get('turn')))
        return rows


def recheck_locked(s, context, operation, live=None, *, original_turn=None):
    """Use within the sender's existing journal lock. The sender also checks the live route."""
    cid, c = _chat(s, context)
    entry = c.get('botInbox', {}).get(operation)
    need(entry and entry['state'] == 'claimed' and entry.get('turn') == (original_turn or context['turn'])
         and not entry.get('stopped'), '原聊天接单已失效，不能继续转交')
    if live is None:
        live = s.get('_live', entry['live'])
    _verify(s, cid, c, entry['payload'], live)
    payload=entry['payload']
    if payload['action']=='queue' and payload['source']['task'] not in c.get('hostResults',{}):
        need(discussion.linked(s,c,payload['source']['task'])[0].get('finished'),'前一项仍在办理，已排入后续')
    return dict(entry['payload'], operation=operation)


def _consume(data, context, operation, action):
    live = collab.available(data) if action != 'complete' else []
    with opened(data) as w, w.change(None if action == 'recheck' else 'Bot '+action, operation) as s:
        cid, c = _chat(s, context)
        entry = c.get('botInbox', {}).get(operation)
        need(entry, '本窗没有该确认记录')
        if action == 'claim' and entry['state'] == 'waiting':
            entry.update(state='claimed', turn=context['turn'])
        if action == 'complete' and entry['state'] == 'done' and entry.get('turn') == context['turn']:
            return _receipt(c, operation)
        need(entry.get('turn') == context['turn'] and entry['state'] == 'claimed', '此项已结束、已撤销或属于其他回合')
        if action == 'complete':
            recheck_locked(s, context, operation)
            entry['state'] = 'done'
            return _receipt(c, operation)
        return recheck_locked(s, context, operation, live=live)


def claim(data, context, operation):
    return _consume(data, context, operation, 'claim')


def recheck(data, context, operation):
    return _consume(data, context, operation, 'recheck')


def complete(data, context, operation):
    return _consume(data, context, operation, 'complete')
