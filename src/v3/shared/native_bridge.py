"""Route a verified Codex tool call. Authority comes from the host and local settings."""
import re
import time
from copy import deepcopy

import collab
import bot_actions
import codex_native
import host_lead
import work_origin
import switchboard as sw
from ledger import digest, need
from workbench import opened

INPUT_SCHEMA = deepcopy(host_lead.INPUT_SCHEMA)
_fields = INPUT_SCHEMA['properties']
_fields['action']['enum'].extend(('bot', 'local', 'tool', 'tool_read', 'quick', 'watch'))
_fields['early'] = dict(type='boolean',description='多人时首份原答到达即返回，其他人只继续收件。')
_fields['page'] = dict(type='integer', minimum=1, description='已获准本机步骤的原答页码')
_fields['operation'] = dict(type='string', pattern='^[a-f0-9]{32}$',
                            description='只用本窗已确认的待办号，后续查收和收口沿用。')
_fields['members'] = dict(type='array', minItems=1, uniqueItems=True,
                          items=dict(type='string'), description='按需可在确认名单内选择。')


def _binding(data, ctx):
    with opened(data) as w, w.change(None) as state:
        return state.get('hostBotTurns', {}).get(digest([ctx['origin'], ctx['turn']]))


def _bot_step(k):
    return 'bot_'+(digest(k)[:24] if k.startswith('ch_') else k)


def _bot_job(data, ctx, req, op,recheck):
    need(op and set(req) <= {'action', 'operation', 'members'}, '请取本窗已确认的操作号')
    live = collab.available(data)
    key = digest([ctx['origin'], ctx['turn']])
    with opened(data) as w, w.change('认领本窗临时操作', key) as state:
        bindings = state.setdefault('hostBotTurns', {})
        need(bindings.get(key, op) == op, '请先查收本回合已接手的原单')
        if key not in bindings:
            turn = sw._key(ctx)
            prior = state.get('hostLead', {}).get(host_lead._key(ctx, ctx['turn']))
            need(not prior and not any(p['turn'] == turn and p['deadline'] > time.time() for p in state.get('nativePlans', {}).values())
                 and not any(p['turn'] == turn for p in state.get('nativeSent', {}).values()),
                 '本回合已有普通工作，请先收原单')
        _, chat = bot_actions._chat(state, ctx)
        entry = chat.get('botInbox', {}).get(op)
        need(entry, '本窗没有该确认记录')
        if entry['state'] == 'waiting':
            entry.update(state='claimed', turn=ctx['turn'])
        item = bot_actions.recheck_locked(state, ctx, op, live=live)
        need(item['task'] == item['task'].strip(), '预览正文边界已变化，请重新核对')
        targets = item['targets']
        selected = req.get('members', targets)
        need(type(selected) is list and selected and all(type(k) is str and k in targets for k in selected)
             and len(selected) == len(set(selected)) and (item['mode'] == 'demand' or selected == targets),
             '不能改变已确认的接收范围')
        need(entry.get('chosen', selected) == selected, '待办已认领，不能变更收件名单')
        if key not in bindings:
            info, turn, gkey, grant, bot = sw._inspect(state, data, ctx, 'plan', ctx['turn'], live, op)
            jobs = [dict(id=_bot_step(k), member=k, task=item.get('tasks', {}).get(k, item['task']), role='执行', version=1,
                         op=host_lead._op(host_lead._key(ctx, ctx['turn']), _bot_step(k), 1)) for k in selected]
            if len(jobs)>1:
                for j in jobs:j['individual']=True
            sw._batch(state, ctx, info, turn, gkey, grant, bot, op, jobs, False)
        entry['chosen'] = selected
        seal=digest([ctx['origin'],ctx['turn'],op,entry['payload'],selected])
        need(entry.setdefault('claimSeal',seal)==seal,'已确认操作的内容发生变化')
        need(recheck(ctx) is True, '请从原聊天接单')
        bindings[key] = op
        # Claim and a recoverable, discoverable record must commit together.
        lead_key = host_lead._key(ctx,ctx['turn'])
        state.setdefault('hostLead',{}).setdefault(lead_key,dict(
            key=lead_key,input=digest(ctx['text']),lead=ctx['model'],steps=[],finish=None,
            readEpoch=chat['auth'],operation=op,preflight='waiting'))
    return dict(action='dispatch', jobs=[dict(id=_bot_step(k), member=k, task=item.get('tasks', {}).get(k, item['task'])) for k in selected])


def _partial(s,ctx,turn,task,req,latest,missing,grant,taskkey,recheck):
    import work_native, work_policy, work_orders, work_receipts
    entry=work_native.link(s,ctx,turn)
    item=work_orders.get(s,work_origin.identity(ctx),entry['order'],entry['epoch'])
    received={k:p for k,p in latest.items() if p['status']=='received' and not p['result'].get('function')}
    need(received and len(req['checks'])==len(received) and {x['id'] for x in req['checks']}==set(received),
         '部分交付须逐项核实已收原件')
    need(all(not p.get('requiresAll') for p in latest.values()),'全员任务仍缺件')
    # Separate the result from a precise, non-final notice. The missing
    # subject cannot be a bare claim that all steps were checked.
    parts=re.split(r'[。；;\n]',req['summary'].strip(' 。；;\n'))
    end=len(parts)
    while end>0 and re.search(r'未收|待收|缺件|未回|受阻|未完成|待核|未交出',parts[end-1]):
        end-=1
    need(0<end<len(parts),'请在部分成果后逐项说明缺件')
    absent=sorted(p['job']['id'] for p in missing)
    for p in missing:
        j=p['job']
        need(any(j['task'] in line or re.search(r'(?<![A-Za-z0-9_])'+re.escape(j['id'])+r'(?![A-Za-z0-9_])',line)
                 for line in parts[end:]),'请明确写出未收的任务或步骤号')
    result_text='。'.join(parts[:end]).strip().removeprefix('已')
    expected='。'.join(p['result']['raw'].strip(' 。；;\n') for p in received.values())
    checked=[]
    joint=work_receipts.joint_calculation([(received[c['id']]['job']['task'],received[c['id']]['result']['raw'],
                  c['reason'],c['id']) for c in req['checks']],result_text)
    for c in req['checks']:
        p=received[c['id']];j=p['job'];ref=entry['ops'][j['op']]
        sent=s['nativeSent'].get(digest([taskkey,j['id'],j['version']]))
        need(sent and sent['attempt']==ref and sent['grant']==digest(grant)
             and c['sha']==host_lead._sha(p) and not item['steps'][j['id']]['depends'], '仅可交付已核实的独立原件')
        work_policy.check(s,item['id'],j['member'],'verify',step=j['id'],attempt=ref)
        original=work_receipts.original(s,ref)
        need(original['text']==p['result']['raw'] and c['reason'].strip(' 。!！') not in ('好','通过','对','正确','已核',''),
             '原件或核验理由不完整')
        fact=joint.get(c['id']) or work_receipts.calculation(j['task'],original['text'],result_text,c['reason'])
        need(fact or expected==result_text,'无法独立核实这部分成品，请提供原件或可复算依据')
        checked.append(dict(id=j['id'],version=j['version'],attempt=ref,sha=c['sha'],proof=fact or '原文逐字一致'))
    need(recheck(ctx) is True,'当前原聊天已变化')
    receipt=dict(task=turn,state='partial',complete=False,missing=absent,verified=checked,
                 summary=req['summary'],delivery='awaiting_host',version=item['version'])
    key=digest([entry['order'],item['version'],checked,absent])
    store=task.setdefault('partial',{})
    need(store.setdefault(key,receipt)==receipt,'同批部分成果已登记，不能改写原记录')
    return dict(receipt,record=key)


def _finish(data, ctx, req, operation,recheck):
    # One commit for step acceptance, the panel copy and the Bot receipt.
    req = dict(req)
    turn = req.pop('task',ctx['turn'])
    host_lead._parse(req)
    key = host_lead._key(ctx, turn)
    with opened(data) as w, w.change('原主导核验与结果登记', key) as state:
        info, taskkey, _, grant, _ = sw._inspect(state, data, ctx, 'finish', turn, [], operation)
        expected = state.get('hostBotTurns', {}).get(digest([ctx['origin'], turn]))
        need(expected == operation, '本回合待办与收口不符')
        store = state.setdefault('hostLead', {})
        need(turn == ctx['turn'] or key in store, '原工作不在当前聊天')
        task = store.setdefault(key, dict(key=key, input=digest(ctx['text']), lead=ctx['model'], steps=[], finish=None))
        need((turn != ctx['turn'] or task['input'] == digest(ctx['text'])) and task['lead'] == ctx['model'] and task['key'] == key,
             '原主导或交办已变化')
        import work_native
        work_native.access(state,ctx,turn,task)
        host_lead._review(task)
        latest = host_lead._latest(task)
        if not task.get('published'):
            need(not info.get('taskPaused') and not info.get('waiting') and not info.get('paused'),
                 '请先核对当前停令和接续状态，不登记为完成')
            import live_discussion
            _,chat=bot_actions._chat(state,ctx)
            live_discussion.before_finish(state,chat,work_native.link(state,ctx,turn),task,req)
        missing = [p for p in latest.values() if p['status']!='received' or p['result'].get('function')]
        if missing:
            need(not operation and not task.get('finish') and grant and not info['paused']
                 and not info['taskPaused'] and not info['waiting'], '当前不能交付部分结果')
            return _partial(state,ctx,turn,task,req,latest,missing,grant,taskkey,recheck)
        host_lead._checks(task, req)
        need(not task['finish'] or task['finish'] == req, '已提交的验收结论不可替换')
        if task.get('published'):
            need(task['finish'] == req, '已登记的结果不符')
            return dict(host_lead._view(task, turn), **task['published'])
        need(task['steps'], '没有收到原答，不能收口')
        side = {}
        if task['steps']:
            actual = state['nativeTurns'][taskkey]
            need(grant and actual['epoch']==info['epoch'], '旧代或授权已变化，只能查原件')
            # Verification has no external effect. A stop still forbids
            # new work, forwarding or implying that the result is visible.
            from work_policy import check as check_right
            owner = work_native.link(state,ctx,turn)
            need(owner,'未找到可核原件的登录主体')
            for part in latest.values():
                j=part['job']
                omitted=j['id'] in task.get('omitted',{})
                for right in (('read','verify') if omitted else ('read','verify','display')):
                    check_right(state,owner['order'],j['member'],right,step=j['id'],attempt=owner['ops'][j['op']])
            for p in task['steps']:
                if p['status']=='blocked':
                    continue
                job = p['job']
                sent = state['nativeSent'].get(digest([taskkey, job['id'], job['version']]))
                need(sent and sent['grant'] == digest(grant) and sent['operation'] == operation
                     and sent['op'] == digest(job['op']), '原许可或投递记录不匹配')
            if operation:
                _, chat = bot_actions._chat(state, ctx)
                entry = chat['botInbox'][operation]
                need(entry.get('turn')==turn and entry['state']=='claimed' and
                     entry.get('claimSeal')==digest([ctx['origin'],turn,operation,entry['payload'],entry['chosen']]),
                     '原预览或本窗认领记录与原单不符')
                # Stopping new work does not revoke verification of an existing receipt.
                # A cancelled claim or withdrawn source, however, cannot be published.
                source=entry['payload'].get('source')
                if source:
                    bot_actions.check_source(state,chat,source)
                if entry.get('stopped'):
                    info['forward']=False
                need([p['job']['member'] for p in host_lead._latest(task).values()] == entry['chosen'], '接收名单不齐')
                entry['state'] = 'done'
                side['botReceipt'] = bot_actions._receipt(chat, operation)
            steps = [p for p in host_lead._view(task, turn)['steps'] if p['id'] not in task.get('omitted',{})]
            need(steps,'所有步骤已停止，只保留原件')
            side['record'] = bot_actions.record_locked(state, ctx, turn, req['summary'], steps,
                can_forward=info['forward'], version=max(p['version'] for p in steps))
        need(recheck(ctx) is True, '未能核实原回合')
        task.update(finish=req, published=side)
        entry = work_native.link(state,ctx,turn)
        if entry:
            work_native.accept(state, ctx, entry, task)
            entry.update(finished=True,delivery='awaiting_host')
        return dict(host_lead._view(task, turn), **side)


def invoke(root, data, context, request):
    return invoke_verified(root,data,context,request,recheck=codex_native.recheck)


def invoke_verified(root,data,context,request,*,recheck):
    """No configurable transport, sender, grant or lifecycle operations on the wire."""
    need(type(request) is dict and type(request.get('action')) is str, '工具动作不完整')
    req = dict(request)
    action = req['action']
    need(action in ('status', 'dispatch', 'collect', 'revise', 'finish', 'bot', 'local', 'tool', 'tool_read','quick','watch'), '未知操作')
    if 'early' in req:
        need(action in ('dispatch','bot') and type(req['early']) is bool,'仅首次多人交办可先取已收发言')
        context=dict(context,_early=req.pop('early'))
    operation = req.get('operation')
    if 'operation' in req:
        need(type(operation) is str and re.fullmatch('[0-9a-f]{32}', operation)
             and action in ('bot', 'collect', 'finish', 'revise'), '操作号或动作不符')
    if not sw.status(data)['enabled']:
        return dict(state='off', members=[], pending=[], notice='工坊已退出，原聊天可继续独做')
    need(recheck(context) is True, '未核实原聊天')
    import work_native
    with opened(data) as w, w.change('核对本轮停令') as s:
        work_native.stop_requested(s,context)
    if action in ('tool', 'tool_read'):
        import work_tools
        result = work_tools.invoke(data, context, req)
        need(recheck(context) is True, '原聊天已变化')
        return result
    if action == 'local':
        need(set(req) == {'action'}, '本机复算只取当前本人原文')
        with opened(data) as w, w.change('本人原文 · 本机复算') as s:
            need(sw.alive(s) and not s['switch']['paused'], '工坊退出或暂停')
            work_origin.check_local(s,context)
            result = work_origin.local(s, context)
            need(recheck(context) is True, '原聊天已变化')
            return result
    view = bot_actions.bind(data, context)
    if action == 'quick':
        import live_discussion
        need(set(req)=={'action'},'快选只以原聊天为准')
        return live_discussion.request(data,context,recheck)
    if action == 'watch':
        need(set(req)<={'action','task'},'只按原单取当前发言')
        target=req.get('task',context['turn'])
        guard=sw.guard(data,recheck=recheck)
        guard('read',context,dict(action='collect',task=target),[])
        import work_native
        with opened(data) as w,w.change(None) as s:
            cid,chat=bot_actions._chat(s,context)
            link=work_native.link(s,context,target)
            need(link and not link.get('finished'),'当前聊天没有该在办原单')
            report=bot_actions.progress(s,cid,chat,link['order'])
            report.update(task=target,order=link['order'])
        need(recheck(context),'原聊天已变化')
        return report
    with opened(data) as w, w.change(None) as s:
        if action=='revise' and operation and not req.get('task'):
            _, chat = bot_actions._chat(s,context)
            own = chat.get('botInbox',{}).get(operation)
            need(own and own.get('turn') and own['state']=='claimed','未找到本窗在办原讨论')
            req['task']=own['turn']
        ref = work_native.reference(s,context,req)
        if ref and action == 'dispatch':
            req = dict(action='collect',task=ref)
            action = 'collect'
        if ref and action == 'finish':
            req['task'] = ref
        if action=='revise' and req.get('task') and req['task']!=context['turn']:
            prior = work_native.link(s,context,req['task'])
            need(prior and not prior.get('finished') and prior.get('operation')==operation, '退改须引用本窗在办原单')
        bound = s.get('hostBotTurns', {}).get(digest([context['origin'], req.get('task',context['turn'])]))
    if action == 'bot':
        with opened(data) as w, w.change(None) as state:
            _, chat = bot_actions._chat(state,context)
            pending = chat.get('botInbox',{}).get(operation)
            original = pending and pending.get('turn')
        if original and original != context['turn']:
            need(pending.get('state') in ('claimed','done'), '该待办已撤销')
            previous = dict(action='collect',task=original,operation=operation)
            return invoke_verified(root,data,context,previous,recheck=recheck)
        req = _bot_job(data, context, req, operation,recheck)
    elif action != 'status':
        need(bound == operation or (action == 'collect' and req.get('task') and not operation),
             '请按本回合原操作号查收，不另发')
        req.pop('operation', None)
    guard = sw.guard(data, recheck=recheck, operation=operation)
    if action == 'finish':
        guard('read', context, req, [])
        result = _finish(data, context, req, operation,recheck)
        guard('read', context, req, [])
    else:
        result = host_lead.invoke(data, context, req, guard=guard)
    recheck(context)
    if action == 'status':
        result['code'] = view['code']
        import live_discussion
        with opened(data) as w,w.change(None) as s:
            _,chat=bot_actions._chat(s,context)
            result['notes']=live_discussion.notes(s,chat)
            result['inProgress']=[dict(task=link['turn'],order=link['order'],operation=link.get('operation'))
                                  for link in s.get('workOrders',{}).get('native',{}).values()
                                  if link['owner']==work_origin.identity(context) and not link.get('finished')
                                  and link['turn']!=context['turn'] and 'query' in chat['rights']]
        result['botEnabled']=view['enabled']
        result['choice']=view['choice'] if view['enabled'] else None
        unresolved = [x for x in result.get('stoppedOrders',[]) if isinstance(x,dict) and x.get('pending')]
        if unresolved:
            result.update(can_send=False,notice=unresolved[0]['notice'])
        result['hostEvidence'] = work_origin.capability(context)
        import work_tools
        result['localTools'] = work_tools.available(data, context)
        result['delivery'] = 'awaiting_host'
        result['pending'] = bot_actions.pending(data, context) if view['enabled'] and not view['paused'] else []
        if bound:
            result['operation'] = bound
        if not result.get('members'):
            result.setdefault('notice', '本窗暂无可用且已获许可的搭档，原聊天可独做。请核对项目授权和本机免费来源。')
    if action == 'finish':
        result['delivery'] = 'awaiting_host'
    if operation:
        result['operation'] = operation
    recheck(context)
    return result
