"""Integrate native tasks, temporary discussions and retries with the common ledger.

All parameters here are internal to the host bridge. No new permission or source
reference is accepted from the tool's JSON. Legacy turn references stay readable.
"""
import re
import time
import unicodedata
from ledger import digest, need
import work_flow as flow
import work_orders as orders
import work_policy as policy
import work_receipts as receipts
from work_origin import identity


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text)
                   if not c.isspace() and unicodedata.category(c) != 'Cf').strip('。！!')


def material(row):
    from switchboard import PREFIXES
    text=unicodedata.normalize('NFKC',row['task']).strip()
    while True:
        prefix=next((p for p in PREFIXES if text.startswith((p+':',p+'\n'))),None)
        if not prefix:return normalized(text)
        text=text[len(prefix)+1:].lstrip()


def link(s, ctx, turn):
    book = s.get('workOrders', {})
    return book.get('native', {}).get(digest([identity(ctx), turn]))


def prior(s, ctx, *, include_finished=False):
    account = identity(ctx)
    book = s.get('workOrders', {})
    return [entry for entry in book.get('native', {}).values() if entry['owner'] == account
            and entry['turn'] != ctx['turn'] and (include_finished or not entry.get('finished'))]


def resolve_stop(s, entry, *, stopped):
    # Resolve the actual pending event, never a general "resume" for another restriction.
    for event,oid in list(s.get('unresolvedStops',{}).items()):
        if oid==entry['order']:
            policy.resolve(s,event,[dict(action='stop',order=oid)] if stopped else [])
            del s['unresolvedStops'][event]


def _clarified_stop(s,ctx,candidates,text):
    from work_intent import instructions
    line = normalized(instructions(text))
    # Match explicit commands to original step text or the existing order ID.
    # Unlinked mentions and quoted text cannot release a pending stop.
    clauses = [c for c in re.split('[，,；;。]',line) if c]
    matched=[]
    continuing=[]
    exclusive=False
    for clause in clauses:
        stop = re.fullmatch(r'(?:请)?(只|仅)?(?:暂停|停下|停止|停)(.+?)(?:那项|这项|任务|那单)?',clause)
        resume = re.fullmatch(r'(?:请)?(?:(?:继续|恢复)(.+?)(?:那项|这项|任务|那单)?|(.+?)(?:照常|继续|接着做|恢复))',clause)
        if not (stop or resume):
            return None
        phrase = stop[2] if stop else (resume[1] or resume[2])
        selected=[e for e in candidates if phrase in (e['order'],e['turn']) or
                  any(normalized(row['task'])==phrase for row in s['workOrders']['orders'][e['order']]['steps'].values())]
        if len(selected)!=1:
            return None
        if stop:
            matched.extend(selected)
            exclusive = bool(stop[1])
        else:
            continuing.extend(selected)
    if not matched and continuing:
        # Clear only the pending ambiguity. Never lift an actual stop, pause or revocation.
        for entry in continuing:
            resolve_stop(s,entry,stopped=False)
        return None
    if len(matched)!=1 or matched[0] in continuing:
        return None
    for entry in candidates:
        if exclusive or entry in continuing or entry in matched:
            resolve_stop(s,entry,stopped=entry==matched[0])
    return matched[0]


def stop_requested(s, ctx):
    from work_intent import analyze, resolve_names
    latest = ctx['text']
    inputs = ctx.get('inputs', [])
    if len(inputs)>1:
        size = inputs[-1].get('length')
        if type(size) is not int or not 0 < size <= len(latest):
            raise policy.Blocked('本人补充位置未核实，未执行新动作')
        latest = latest[-size:]
        need(digest(latest)==inputs[-1]['sha'], '本人补充与原件不符')
    decision = analyze(latest)
    members = decision.get('pauseMembers') or []
    if decision['kind'] != 'hold' and not members and not s.get('unresolvedStops'):
        return []
    candidates = prior(s, ctx)
    this = link(s, ctx, ctx['turn'])
    if this and not this.get('finished'):
        candidates = [this]
    if not members and (len(candidates)>1 or s.get('unresolvedStops')):
        chosen=_clarified_stop(s,ctx,candidates,latest)
        if chosen:
            candidates=[chosen]
        elif decision['kind']!='hold':
            return []
    elif decision['kind']!='hold' and not members:
        return []
    if len(candidates) != 1:
        if len(candidates)>1:
            for earlier in candidates:
                event = digest(['ambiguous-stop',identity(ctx),ctx.get('event') or ctx['turn'],earlier['order']])
                if earlier['order'] not in s.get('unresolvedStops',{}).values():
                    if event in s.get('workOrders',{}).get('policy',{}).get('inputs',{}):
                        continue
                    policy.receive(s,event,earlier['order'])
                    s.setdefault('unresolvedStops',{})[event] = earlier['order']
            return [dict(pending=True,orders=[e['order'] for e in candidates],
                         notice='有多份在办工作，请按原单确认停止范围。核明前暂停相关新发。')]
        return []
    entry = candidates[0]
    order = entry['order']
    item = orders.get(s, identity(ctx), order, entry['epoch'])
    if members and decision['kind'] != 'hold':
        active = {x['member'] for x in item['steps'].values()}
        members = sorted(set(resolve_names(decision,active)['pauseMembers']) & active)
        if not members:
            return []
    else:
        members = []
    event = digest(['native-stop', identity(ctx), ctx.get('event') or ctx['turn'], order])
    policy.receive(s, event, order)
    policy.resolve(s, event, [dict(action='stop', order=order, member=k) for k in members]
                   or [dict(action='stop', order=order)])
    if not members:
        s['nativeTurns'][entry['key']]['paused'] = True
    for k, plan in list(s.get('nativePlans', {}).items()):
        if plan['turn'] == entry['key'] and (not members or plan.get('member') in members):
            del s['nativePlans'][k]
    return [dict(order=order,members=members)] if members else [order]


def review_sources(s, ctx, entry, member, text, grant):
    # Quoting a prior answer does not create a new public input. Match all
    # equivalent sources, then re-check each attempt at the final handoff.
    from work_intent import instructions, public
    need(grant.get('forward') and not entry.get('operation') and not entry.get('finished')
         and re.search(r'转交|前稿|原答|复核结论|复核原稿|另一个人复核',instructions(ctx['text'])),
         '没有转交原答核对的依据')
    item=orders.get(s,identity(ctx),entry['order'],entry['epoch'])
    matches=[]
    for step in item['steps'].values():
        if step['state']!='received' or step['member']==member:
            continue
        ref=step['attempt']
        if any(p.get('result',{}).get('function') and entry['ops'].get(p['job']['op'])==ref
               for t in s.get('hostLead',{}).values() for p in t.get('steps',[])):
            continue
        policy.check(s,item['id'],step['member'],'read',step=step['id'],attempt=ref)
        original=receipts.original(s,ref)
        if original['text']!=text:
            continue
        sent=s.get('nativeSent',{}).get(digest([entry['key'],step['id'],step['version']]))
        need(sent and sent['attempt']==ref and sent['grant']==digest(grant) and not sent['operation'],
             '原答归属、来源许可或版本变化')
        policy.check(s,item['id'],step['member'],'forward',step=step['id'],attempt=ref)
        matches.append(step['id'])
    need(matches,'请引用本单已收且获准转交的原答')
    public(text)
    return sorted(matches)


def plan(s, ctx, turnkey, jobs, grant, operation, once):
    owner = identity(ctx)
    book = s.setdefault('workOrders', {})
    native = book.setdefault('native', {})
    key = digest([owner, ctx['turn']])
    entry = native.get(key)
    source = digest(['native-event', owner, ctx.get('event') or ctx['turn'], ctx.get('revision')])
    rows = [{k:j[k] for k in ('id', 'member', 'task')} for j in jobs]
    rev = any(j['version'] > 1 for j in jobs)
    bot = bool(operation)
    if entry and all(j['op'] in entry['ops'] for j in jobs):
        item = orders.get(s, owner, entry['order'], entry['epoch'])
        for job in jobs:
            a = book['attempts'][entry['ops'][job['op']]]
            need(a['state'] == 'reserved' and a['request'] == digest([job['task'], []])
                 and a['member'] == job['member'] and a['version'] == job['version']
                 and entry['operation'] == operation, '已交出或实际操作已变')
        return entry
    operation_id = digest(['native-plan', source, [j['op'] for j in jobs]])
    event = source
    if any(j.get('retryOf') for j in jobs):
        need(entry and entry['operation'] == operation and not once,
             '原委托或操作不符，单次例外不可自动续办')
        item = orders.get(s, owner, entry['order'], entry['epoch'])
        for job in jobs:
            old = book['attempts'].get(entry['ops'].get(job.get('retryOf')))
            need(old and old['state']=='unsent' and old.get('unsentProof')
                 and old['unsentProof'].get('fenced') and old['step']==job['id']
                 and old['version']==job['version'] and old['owner']==owner
                 and old['id']==item['steps'][job['id']]['attempt']
                 and old['member']==job['member'] and old['request']==digest([job['task'],[]]),
                 '原操作未证实未发或已被接续，请查原号')
    elif rev:
        need(entry and len(jobs) == 1, '需在原工作上退改')
        job = jobs[0]
        event = digest(['revision', source, job['id'], job['version'], job.get('feedback')])
        rows[0]['baseVersion'] = job['version']-1
        item = orders.ensure(s, owner, event, operation_id, rows, order=entry['order'],
                             epoch=entry['epoch'], mode='revise')
    else:
        # A continuation, or a second route to pending work, cannot create a fresh attempt.
        if not entry:
            active = prior(s, ctx)
            separate = bool(re.match(r'^(?:请|麻烦)?(?:再|另|另外|单独)(?:做|写|算|核|给|开|请|让|派|出|来|安排|组织)', normalized(ctx['text'])))
            if operation and not separate:
                # A second independent confirmed preview has a distinct local receipt.
                separate = bool(active and all(e.get('operation') and e['operation'] != operation for e in active))
            for earlier in ([] if separate else active):
                old = book['orders'][earlier['order']]
                need(not any(material(r) in material(j) or material(j) in material(r)
                             for r in old['steps'].values() for j in jobs),
                     '本窗已有相同待办，请按原号查收或核明独立目的')
            need(not active or separate or not re.search(r'接着|继续|上一单|上次|原单|接续|重试|查收|刚才|还是|那道题|只做一遍', normalized(ctx['text'])),
                 '请沿用已有委托，不另交出')
            basis = digest(['commission', source])
            if len({material(r) for r in rows}) != len(rows):
                need(bot or len({r['member'] for r in rows}) == len(rows),
                     '重复材料需要分别交办的依据')
            orders.bind(s, owner, source, rows, basis=basis)
            item = orders.ensure(s, owner, source, operation_id, rows)
            entry = native[key] = dict(owner=owner, turn=ctx['turn'], key=turnkey,
                                       order=item['id'], epoch=item['epoch'], ops={}, operation=operation,created=time.time_ns()//1000000)
        else:
            need(entry['operation'] == operation, '同一委托不能换入口重做')
            old = orders.get(s, owner, entry['order'], entry['epoch'])
            need(not any(material(r) in material(j) or material(j) in material(r)
                         for r in old['steps'].values() for j in jobs),
                 '同一产物已有原单，不能换人或换入口重做')
            for r in rows:
                if r['task'] not in ctx['text']:
                    r['depends']=review_sources(s,ctx,entry,r['member'],r['task'],grant)
            basis = digest(['independent-output',source,[normalized(r['task']) for r in rows]])
            args = dict(order=old['id'], epoch=old['epoch'], mode='extend')
            orders.bind(s, owner, source, rows, basis=basis, **args)
            item = orders.ensure(s, owner, source, operation_id, rows, **args)
    oid = item['id']
    effects = []
    for member in sorted({r['member'] for r in rows}):
        decision = dict(action='grant',order=oid,member=member,planOnly=True,
                        rights=['send','read','query','claim','verify','display','settle'])
        if grant.get('forward'):
            decision['rights'].append('forward')
        if grant['expires'] != 'unlimited':
            decision['expires'] = grant['expires']
        if grant['calls'] != 'unlimited':
            decision['limits'] = [dict(pool=grant['source'],unit='submissions',limit=grant['calls'])]
        effects.append(decision)
    if once:
        need(len(rows)==1 and rows[0]['member']==once,'单次例外与原指定对象不符')
        effects.append(dict(action='once',order=oid,member=once,step=rows[0]['id']))
    decision_event = digest(['authorization',operation_id,digest(grant)])
    policy.receive(s, decision_event, oid)
    policy.resolve(s, decision_event, effects)
    for job in jobs:
        envelope = dict(job, authorization=digest(grant), operation=operation)
        attempt = flow.reserve(s, owner, item, job['id'], job['op'], envelope,
                               policy_claims=dict(plan=True,bot=bot,bounds=[
                                   dict(pool=grant['source'],unit='credits-1e-8',max=None,controlled=False)]))
        entry['ops'][job['op']] = attempt['id']
    return entry


def possible(s, ctx, job, grant, operation):
    entry = link(s, ctx, ctx['turn'])
    need(entry and entry['operation'] == operation, '未找到本窗受控委托')
    attempt = entry['ops'][job['op']]
    envelope = dict(job, authorization=digest(grant), operation=operation)
    flow.transfer.guard(s, entry['order'], identity(ctx), entry['epoch'], 'send', step=job['id'])
    binding = s['workOrders'].get('receipts',{}).get('inbox',{}).get(attempt)
    need(binding and binding['route'].get('account'), '交出前未核实渠道主体和收件归属')
    policy.possible(s, attempt, envelope=digest(envelope))
    orders.transition(s, attempt, 'possible', wire=digest(envelope))
    return attempt


def _settle_proof(s, ref, base, proof):
    from decimal import Decimal
    rows = proof.get('records') or []
    if not rows:
        return  # A provider without line evidence remains unpriced.
    need(proof.get('identity') == base['route']['account'] and
         len({r['rid'] for r in rows}) == len(rows), '账单主体或流水号不符')
    amounts = [Decimal(str(r['credits'])) * 100000000 for r in rows]
    need(all(n.is_finite() and n>=0 and n==int(n) for n in amounts) and
         sum(amounts)==Decimal(str(proof['credits']))*100000000,'服务逐笔金额未核齐')
    hold = s['workOrders']['policy']['holds'][ref]
    meter = next(m for m in hold['meters'] if m['unit']=='credits-1e-8')
    for i,(row,n) in enumerate(zip(rows,amounts)):
        key = digest([base['route']['channel'],base['route']['account'],row['rid']])
        bill = dict(attempt=ref,pool=meter['pool'],unit=meter['unit'],id=key,
                    amount=int(n),final=i==len(rows)-1)
        receipts.record(s,ref,dict(base,kind='bill',ref=key,bill=bill,service=row['rid']))
        policy.settle(s, ref, bill)


def update(s, ctx, turn, task):
    entry = link(s, ctx, turn)
    if not entry:
        return
    book = s['workOrders']
    for p in task['steps']:
        ref = entry['ops'].get(p['job']['op'])
        if not ref:
            continue
        attempt = book['attempts'][ref]
        if attempt['state']=='unsent':
            need(p['status']=='blocked' and not p.get('result') and not p.get('billOnly'),
                 '原未发证明与后到凭据冲突，须按原号对账')
            continue
        if attempt['state']=='received':
            continue
        request, ticket = p['req'], p['ticket']
        # Take the authenticated billing identity from the transport preflight.
        # Some historical/synthetic transports have no billing principal.
        route = dict(channel=ticket.get('provider') or request['model'].split('/')[0],account=ticket.get('identity'),
                     model=request['model'],effort=request['effort'])
        if route['account'] and attempt['state'] == 'reserved':
            receipts.bind(s,ref,route)
        # A successful, matched service response or billing-only proof is
        # evidence of handoff even if the main record and body were lost.
        proof = (p.get('result') or {}).get('proof') or p.get('billOnly')
        if route['account'] and proof and attempt['state'] in ('possible','unknown','accepted'):
            need(proof.get('op') == attempt['op'] == request['op'] and
                 proof.get('model') == route['model'] and proof.get('effort') == route['effort']
                 and proof.get('matched') is True and proof.get('status') == 200
                 and proof.get('response') and digest(request) == ticket['hash'], '受理凭据归属不明')
            policy.check(s, entry['order'], attempt['member'], 'settle', attempt=ref)
            base = dict(attempt=ref, member=attempt['member'], version=attempt['version'],
                        request=attempt['request'], route=route, response=proof['response'])
            evidence = digest([ref, ticket['hash'], proof['response']])
            receipts.record(s, ref, dict(base, kind='submitted', ref=evidence))
            receipts.record(s, ref, dict(base, kind='accepted', ref=evidence))
            if attempt['state'] != 'accepted':
                orders.transition(s, ref, 'accepted', evidence=evidence)
            _settle_proof(s,ref,base,proof)
            for meter in book['policy']['holds'][ref]['meters']:
                if meter['unit']=='submissions' and not meter['final']:
                    policy.settle(s,ref,dict(attempt=ref,pool=meter['pool'],unit='submissions',
                                  id=digest(['submission',ref]),amount=1,final=True))
        if p['status'] == 'received':
            if route['account']:
                v = p['result']
                policy.check(s,entry['order'],attempt['member'],'claim',attempt=ref)
                policy.check(s,entry['order'],attempt['member'],'read',attempt=ref)
                need(v['proof']['model']==route['model'] and v['proof']['effort']==route['effort']
                     and v['proof']['response']==v['response'] and v['proof']['matched'] is True,
                     '回件未匹配实际渠道')
                base = dict(attempt=ref, member=attempt['member'], version=attempt['version'],
                            request=attempt['request'],route=route,response=v['response'])
                status = receipts.record(s,ref,dict(base,kind='piece',index=1,count=1,
                          text=v['raw'],sha=digest(v['raw']),ref=v['response']))
                need(status['complete'], '原件尚未完整')
            orders.transition(s, ref, 'received', reply=p['seal'])
            for meter in book['policy']['holds'][ref]['meters']:
                if meter['unit'] == 'submissions' and not meter['final']:
                    policy.settle(s, ref, dict(attempt=ref, pool=meter['pool'], unit='submissions',
                                              id=digest(['submission',ref]),amount=1,final=True))
        elif p['status']=='blocked' and p.get('unsentFence') and attempt['state'] in ('possible','unknown'):
            old = digest(p['job']['op'])
            sent_key = s['nativeOps'][old]
            sent = s['nativeSent'][sent_key]
            need(sent.get('attempt')==ref and sent['op']==old and ticket.get('permit')
                 and p['unsentFence']==digest([p['job']['op'],digest(ticket),'fenced']), '原号停发凭据不符')
            pool = s['nativePools'][book['policy']['holds'][ref]['meters'][0]['pool']]
            need(pool['used']>0,'原始额度记录不一致')
            flow.unsent(s,ref,dict(attempt=ref,ref=p['unsentFence'],unsent=True,fenced=True,
                                    unaccepted=True,cleared=True))
            pool['used']-=1
            s.setdefault('nativeUnsent',{})[old] = s['nativeSent'].pop(sent_key)
        elif p['status'] == 'blocked' and attempt['state'] == 'reserved':
            plans = s.get('nativePlans', {})
            for key in [k for k,v in plans.items() if v['op'] == digest(p['job']['op'])]:
                del plans[key]
            flow.unsent(s,ref,dict(attempt=ref,ref=digest(['preflight',ref]),unsent=True,fenced=True))
        elif p.get('reason') and attempt['state'] == 'possible':
            orders.transition(s, ref, 'unknown', evidence=digest(p['reason']))


def accept(s, ctx, entry, task):
    # Bind only independently recalculable single-task results here.
    # Other deliverables require their own original evidence reader.
    final = task.get('finish')
    if final and final.get('checks') and 'verification' not in entry:
        item = orders.get(s, identity(ctx), entry['order'], entry['epoch'])
        current = {p['job']['id']:p for p in task['steps']}
        single = len({p['job']['task'] for p in current.values()}) == 1
        if not all(p['ticket'].get('identity') for p in current.values()):
            return
        checks = []
        for c in final['checks']:
            p = current[c['id']]
            ref = entry['ops'][p['job']['op']]
            policy.check(s, item['id'], p['job']['member'], 'verify', step=c['id'], attempt=ref)
            raw = receipts.original(s, ref)
            need(raw['text'] == p['result']['raw'], '主导原文与原尝试不符')
            if not receipts.calculation(p['job']['task'], raw['text'], final['summary'] if single else raw['text'], c['reason']):
                return
            checks.append(dict(id=c['id'], attempt=ref, sha=raw['sha'], reason=c['reason']))
        parts = [dict(id='body', kind='text', text=final['summary'])]
        v = receipts.verify(s, item['id'], item['version'], owner=item['owner'], epoch=item['epoch'],
                            parts=parts, checks=checks)
        entry['verification'] = v['id']


def access(s, ctx, turn, task):
    entry = link(s, ctx, turn)
    need(not task.get('principal') or task['principal'] == identity(ctx), '登录主体变化或无法确认，只能回原账号核对')
    if task.get('steps'):
        need(entry and task.get('principal') == identity(ctx), '旧工作缺少可核账号绑定，仅保留原件')
    if entry:
        flow.read(s, identity(ctx), entry['order'], entry['epoch'])
        # This legacy view exposes raw versions and revision feedback together.
        # Do not project sealed versions through an allowed sibling or a new grant.
        for part in task.get('steps', []):
            job = part['job']
            ref = entry['ops'].get(job['op'])
            need(ref, '原步骤没有可信的尝试归属')
            policy.check(s, entry['order'], job['member'], 'read', step=job['id'], attempt=ref)
    chat = s.get('chats',{}).get(digest(ctx['origin']))
    if chat and task.get('steps'):
        need('read' in chat['rights'] and task.get('readEpoch',1) >= chat.get('hostReadFrom',1),
             '旧件读取许可已撤销')
        record = (task.get('published') or {}).get('record')
        if record:
            from bot_actions import read
            read(chat, record, s)


def reference(s, ctx, request):
    """Resolve continuation or receipt references without accepting a new sender."""
    earlier = prior(s,ctx)
    book = s.get('workOrders',{})
    if request['action'] == 'finish':
        if request.get('task'):
            return request['task']
        if link(s,ctx,ctx['turn']):
            return ctx['turn']
        checks = {x['sha'] for x in request.get('checks',[])}
        import host_lead
        matches = []
        for e in earlier:
            t = s.get('hostLead',{}).get(host_lead._key(ctx,e['turn']))
            if t and checks and checks == {host_lead._sha(p) for p in host_lead._latest(t).values()
                                          if p['status']=='received'}:
                matches.append(e['turn'])
        need(len(matches)<=1, '请指定需要验收的原工作')
        return matches[0] if matches else ctx['turn']
    earlier = prior(s,ctx,include_finished=True)
    if not earlier or request['action'] != 'dispatch':
        return None
    jobs = request.get('jobs') or []
    if not jobs or not re.search(r'接着做|继续|上一单|接续|查收|原单', normalized(ctx['text'])):
        return None
    if re.match(r'^(?:请|麻烦)?(?:再|另|另外|单独)(?:做|写|算|核|给|开|请|让|派|出|来|安排|组织)', normalized(ctx['text'])):
        return None
    matches = [e for e in earlier if all(any(normalized(r['task']) in normalized(j['task'])
               for r in book['orders'][e['order']]['steps'].values()) for j in jobs)]
    need(len(matches)==1,'请核对要接续的原工作，未重新派发')
    return matches[0]['turn'] if matches else None
