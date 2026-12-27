"""Trusted, local policy decisions inside one LocalJournal.change transaction.

No host, network or DB calls here. The sole writer binds each input to its
authenticated host event and serializes the durable possible() commit and the
irreversible handoff. Never accept grants, claims or evidence from a plugin.
"""
import math
import time
from copy import deepcopy

from ledger import Blocked, digest, need


_NEW = {'send', 'tool', 'network', 'write', 'forward'}
_CONTENT = {'read', 'display', 'export', 'forward', 'verify', 'cache', 'cite'}
_RIGHTS = _NEW | _CONTENT | {'settle', 'query', 'claim', 'notify', 'poll'}
_ACTIONS = {'stop', 'resume', 'pause', 'unpause', 'once', 'exit', 'open',
            'continue', 'close_bot', 'open_bot', 'grant', 'revoke', 'restore',
            'unseal', 'withdraw'}
_FIELDS = {'grant': {'rights', 'limits', 'expires', 'project', 'planOnly'},
           'revoke': {'rights', 'attempt'}, 'restore': {'rights', 'attempt'}, 'unseal': {'attempt'},
           'withdraw': {'source'}}


def _policy(s):
    p = s.setdefault('workOrders', {}).setdefault(
        'policy', dict(seq=0, inputs={}, streams={}, holds={}, bills={}))
    need(not p.get('recoveryBlocked'), '恢复尚未核齐最新停令、权限和用量，仅保留状态')
    return p


def _tick(p):
    p['seq'] += 1
    return p['seq']


def _id(v, wildcard=False):
    need(type(v) is str and v.strip() == v and v and (wildcard or v != '*'),
         '缺少有效的范围或原号')
    return v


def _count(n):
    need(type(n) is int and n >= 0, '用量、位次或上界不明确')
    return n


def _key(x):
    return _id(x.get('pool')), _id(x.get('unit'))


def receive(s, event, scope, *, stream=None, position=None, previous=None):
    """Commit this before interpretation. Unknown scope must enter as '*'."""
    p = _policy(s)
    _id(event)
    _id(scope, True)
    token = dict(scope=scope, stream=stream, position=position, previous=previous)
    old = p['inputs'].get(event)
    if old:
        need(digest(old['token']) == digest(token), '同一输入的范围或位置已变')
        return old['received']
    if stream is not None:
        last = p['streams'].get(_id(stream))
        _count(position)
        if previous is not None:
            _count(previous)
        need(previous == last and (last is None or position > last), '宿主位置缺失或倒退')
        p['streams'][stream] = position
    else:
        need(position is None and previous is None, '宿主位置缺少来源')
    seq = _tick(p)
    p['inputs'][event] = dict(received=seq, token=token)
    return seq


def _scope(c):
    return c['order'], c.get('member', '*'), c.get('step', '*')


def _validate(p, row, c):
    need(type(c) is dict, '输入变更格式不明')
    op = c.get('action')
    need(type(op) is str and op in _ACTIONS and
         c.keys() <= {'action', 'order', 'member', 'step'} | _FIELDS.get(op, set()),
         '未知的许可变化或约束')
    order = _id(c.get('order'), True)
    need(row['token']['scope'] in ('*', order), '解释超出登记范围')
    for name in ('member', 'step'):
        if name in c:
            _id(c[name])
    if op in ('grant', 'revoke', 'restore'):
        rights = c.get('rights')
        need(type(rights) is list and rights and
             all(type(r) is str and r in _RIGHTS for r in rights), '授权动作不明')
    if op == 'grant':
        need(order != '*' and type(c.get('planOnly', False)) is bool, '须核具体委托与来源')
        if 'expires' in c:
            t = c['expires']
            need((type(t) is int or type(t) is float and math.isfinite(t)) and t > 0, '许可期限不明')
        if 'project' in c:
            _id(c['project'])
        limits = c.get('limits', [])
        need(type(limits) is list, '硬上限不明')
        for cap in limits:
            need(type(cap) is dict and cap.keys() <= {'pool', 'unit', 'limit', 'scope'},
                 '硬上限字段不明')
            _key(cap)
            _count(cap.get('limit'))
            scope = cap.get('scope', 'pool')
            need(scope in ('pool', 'order', 'member', 'attempt', 'project') and
                 (scope != 'project' or c.get('project')), '限额归属不明')
    if op in ('exit', 'open'):
        need(_scope(c) == ('*', '*', '*'), '退出和重开须对应实例')
    if op in ('continue', 'close_bot', 'open_bot', 'once', 'unseal'):
        need(order != '*', '须指定委托')
    if op == 'once':
        need('member' in c and 'step' in c, '单次例外须指定成员及步骤')
    if op == 'unseal' or 'attempt' in c:
        h = p['holds'].get(_id(c.get('attempt')))
        need(h and _matches(c, h['order'], h['member'], h['step']), '单件操作与原件归属不符')
    if op == 'withdraw':
        old = p['inputs'].get(_id(c.get('source')))
        need(old and old['received'] < row['received'] and 'resolved' in old and
             all(_matches(c, *_scope(x)) for x in old['changes']), '撤回依据或范围不符')


def resolve(s, event, changes):
    """Persist the complete interpretation once, even when changes is empty."""
    p = _policy(s)
    row = p['inputs'].get(_id(event))
    need(row and type(changes) is list, '待判定输入不存在或解释不完整')
    if 'resolved' in row:
        need(digest(changes) == digest(row['changes']), '同一输入已有不同解释')
        return row['resolved']
    for c in changes:
        _validate(p, row, c)
    # One source cannot both stop and restart, or grant two conflicting versions.
    seen = set()
    for c in changes:
        tag = c['action']
        for left, right in (('stop', 'resume'), ('pause', 'unpause'), ('exit', 'open'),
                            ('close_bot', 'open_bot'), ('revoke', 'restore')):
            if tag == right:
                tag = left
        for part in c['rights'] if tag == 'revoke' else [c.get('source')]:
            k = (tag, _scope(c), c.get('attempt'), part)
            need(k not in seen, '同一输入含重复或互斥决定，需先核明')
            seen.add(k)
    seq = _tick(p)
    row.update(resolved=seq, changes=deepcopy(changes))
    # A fresh grant after reopening cannot silently resume an existing order.
    if any(c['action'] == 'exit' for c in changes):
        row['existing'] = list(s['workOrders'].get('orders', {}))
    return seq


def _matches(c, order, member, step):
    return all(a == '*' or a == b for a, b in zip(_scope(c), (order, member, step)))


def _rules(p, order, member, step):
    rows = []
    for event, row in p['inputs'].items():
        if row['token']['scope'] in ('*', order):
            need('resolved' in row, '相关输入已收到，正在判定')
            rows.append((event, row))
    # SQLite encodes dictionary keys in sorted order. Resolve latency and
    # message timestamps must never reorder the actual host admissions.
    rows.sort(key=lambda pair: pair[1]['received'])
    withdrawn = {c['source'] for _, r in rows for c in r['changes']
                 if c['action'] == 'withdraw'}
    for event, row in rows:
        for c in row['changes']:
            if not _matches(c, order, member, step):
                continue
            if event in withdrawn and c['action'] not in (
                    'revoke', 'stop', 'pause', 'exit', 'close_bot', 'withdraw'):
                continue
            yield event, row, c


def _context(s, order, member, step, attempt):
    _id(order)
    _id(member)
    h = None
    if attempt is not None:
        h = _policy(s)['holds'].get(_id(attempt))
        need(h and h['order'] == order and h['member'] == member and
             (step is None or h['step'] == step), '原件不属于该委托、成员或步骤')
        step = h['step']
    if step is not None:
        _id(step)
    return step, h


def _permit(s, order, member, action, *, step=None, attempt=None, bot=False):
    need(type(action) is str and action in _RIGHTS and type(bot) is bool, '动作不明')
    step, h = _context(s, order, member, step, attempt)
    p = _policy(s)
    needed = {action}
    if action in _CONTENT:
        needed.add('read')
    if action == 'poll':
        needed.add('query')
    sending = action in _NEW
    item = s['workOrders'].get('orders', {}).get(order)
    if item:
        if sending or action in ('display', 'notify', 'poll', 'export'):
            need(not item.get('frozen'), '接任冻结中，禁止新增影响')
        if 'transferRights' in item:
            need(needed.issubset(item['transferRights']), '动作超出接任范围')
        blocked = item.get('blockedSteps', ())
        need(not blocked or action == 'query' or step and step not in blocked,
             '该步骤尚未完成交接隔离')
    grants, revoked, stopped, paused, closed = {}, set(), set(), set(), set()
    stamp = last_exit = sealed = unsealed = first = 0
    once = None
    exited = waiting = False
    for event, row, c in _rules(p, order, member, step):
        op, key = c['action'], _scope(c)
        seq, received = row['resolved'], row['received']
        if op == 'grant':
            grants[key] = (received, c)
            first = first or received
        elif op in ('revoke', 'restore'):
            if 'attempt' in c and c['attempt'] != attempt:
                continue
            key = (key, c.get('attempt'))
            for right in c['rights']:
                if right in needed:
                    if op == 'revoke':
                        revoked.add((key, right))
                        if right == 'read':
                            sealed = received
                    else:
                        if right == 'read' and (key, right) in revoked:
                            # A late response commissioned while access was
                            # revoked is not a new, post-restoration original.
                            sealed = received
                        revoked.discard((key, right))
            if not needed.intersection(c['rights']):
                continue
        elif op == 'unseal':
            if c['attempt'] != attempt or 'read' not in needed:
                continue
            if not any(right == 'read' for _, right in revoked):
                unsealed = received
        elif op == 'exit':
            exited, last_exit, once = True, received, None
            waiting = order in row['existing'] or bool(first)
        elif op == 'open':
            exited = False
        elif op == 'withdraw':
            # Removing a positive decision changes the computed grant/rights.
            continue
        elif op == 'continue':
            if received > last_exit and not exited:
                waiting = False
        elif not sending:
            continue
        elif op in ('stop', 'resume'):
            (stopped.add if op == 'stop' else stopped.discard)(key)
            if op == 'stop':
                once = None
        elif op in ('pause', 'unpause'):
            (paused.add if op == 'pause' else paused.discard)(key)
            once = None
        elif op in ('close_bot', 'open_bot'):
            if not bot:
                continue
            (closed.add if op == 'close_bot' else closed.discard)(key)
        elif op == 'once':
            if action != 'send':
                continue
            once = event
        stamp = max(stamp, seq)
    need(not exited and not s.get('exited'), '工坊已退出')
    if action in _NEW or action in ('notify', 'poll', 'display'):
        need((not s.get('switch') or s.get('guarded') is True and s.get('compatible') is True), '当前执行入口或版本不可用')
    need(grants, '未找到本单有效授权')
    # One complete decision must cover the action. No union of unrelated grants.
    _, grant = max(grants.values(), key=lambda pair: (
        sum(v != '*' for v in _scope(pair[1])), pair[0]))
    # A narrower assignment must not silently remove an order-wide price,
    # expiry or package restriction. Its rights still come from one decision.
    if sending and len(grants) > 1:
        distinct = [g for _, g in grants.values()]
        projects = {g['project'] for g in distinct if 'project' in g}
        need(len(projects) <= 1, '同一委托的项目归属不一致')
        grant = dict(grant, limits=[cap for g in distinct for cap in g.get('limits', [])],
                     planOnly=any(g.get('planOnly') for g in distinct))
        if projects:
            grant['project'] = next(iter(projects))
        dates = [g['expires'] for g in distinct if 'expires' in g]
        if dates:
            grant['expires'] = min(dates)
    need(grant.get('expires', float('inf')) > time.time(), '许可已过期')
    need(not revoked and needed.issubset(grant['rights']), '该动作未获准或已撤权')
    if 'read' in needed and sealed:
        need(h and (h['reserved'] > sealed or unsealed > sealed), '旧件已封存，须逐件核准')
    if action in ('notify', 'poll'):
        need(not waiting, '退出前旧单尚未明确恢复后台动作')
    if action in ('forward','display','cite','cache'):
        need(not stopped and not waiting, '该项已停止或仍待接续，仅保留原件')
    if sending:
        need(not stopped, '此项已有单独停令')
        need(not closed, '本单临时邀请已关闭')
        need(not waiting, '重开后本单尚未明确继续')
        if paused or s.get('auto') is False or s.get('switch', {}).get('paused'):
            need(once and not any(a != attempt and item.get('once') == once and
                 (item['state'] != 'released' or 'possible' in item)
                 for a, item in p['holds'].items()), '已暂停，缺少可用的单次例外')
        else:
            once = None
    return dict(stamp=stamp, grant=grant, once=once)


def check(s, order, member, action, *, step=None, attempt=None, bot=False, sources=()):
    """Check the requested action and every underlying original for derived work."""
    result = _permit(s, order, member, action, step=step, attempt=attempt, bot=bot)
    need(type(sources) in (list, tuple), '原件列表不明')
    stack, checked = list(sources), set()
    holds = _policy(s)['holds']
    if attempt and action in _CONTENT:
        stack.extend(holds[attempt]['claims'].get('sources', ()))
    while stack:
        ref = _id(stack.pop())
        if ref in checked:
            continue
        checked.add(ref)
        src = holds.get(ref)
        need(src and src['order'] == order and src['state'] in ('possible', 'settled'),
             '派生来源不属本单或未能交出')
        right = 'forward' if action in _NEW else action if action in _CONTENT else 'read'
        child = _permit(s, order, src['member'], right, attempt=ref)
        result['stamp'] = max(result['stamp'], child['stamp'])
        stack.extend(src['claims'].get('sources', ()))
    return result['stamp']


def _identity(s, attempt, claims):
    root = s['workOrders']
    a = root.get('attempts', {}).get(attempt)
    fields = {}
    for name in ('order', 'member', 'step'):
        value = claims.get(name, a.get(name) if a else None)
        if value is not None or name != 'step':
            _id(value)
        need(a is None or a.get(name) == value, '预留对象与原尝试不符')
        fields[name] = value
    order = root.get('orders', {}).get(fields['order'])
    if 'attempts' in root or 'orders' in root:
        need(a and order and a.get('state') == 'reserved' and not order.get('frozen'),
             '原步骤未预留、已冻结或可能已交出')
        step = order['steps'].get(fields['step'])
        need(step and step.get('attempt') == attempt and step['member'] == a['member'] and
             step['version'] == a['version'] and order['owner'] == a['owner'] and
             order['epoch'] == a['epoch'], '办理者、版本或步骤已变化')
        fields.update(owner=a['owner'], epoch=a['epoch'], version=a['version'],
                      task=digest(step['task']))
    fields['instance'] = s.get('switch', {}).get('epoch')
    return fields


def _meters(claims, limits):
    bounds = claims.get('bounds', [])
    need(type(bounds) is list, '用量上界不明确')
    meters = {}
    for b in bounds:
        need(type(b) is dict and b.keys() <= {'pool', 'unit', 'max', 'controlled', 'basis'},
             '计量字段不明')
        key = _key(b)
        need(key[1] != 'submissions', '产品提交按实际交出裁决计次')
        n = b.get('max')
        if n is not None:
            _count(n)
        m = meters.setdefault(key, dict(pool=key[0], unit=key[1], max=0, used=0,
                                        controlled=True, final=False))
        m['controlled'] &= b.get('controlled') is True and type(b.get('basis')) is str and bool(b['basis'].strip())
        m['max'] = None if n is None or m['max'] is None else m['max'] + n
    for cap in limits:
        key = _key(cap)
        if key[1] == 'submissions':
            meters[key] = dict(pool=key[0], unit=key[1], max=1, used=0, controlled=True, final=False)
        m = meters.get(key)
        need(m and m['max'] is not None and m['controlled'], '硬限的共享池、计价或最大增量无法保证')
    return list(meters.values())


def usage(s, pool, unit, *, order=None, member=None, project=None):
    """All amounts in one exact service unit. Unknown exposure is never zero."""
    key = _id(pool), _id(unit)
    out = dict(used=0, reserved=0, pending=0, unknown=0, overrun=0)
    for h in _policy(s)['holds'].values():
        if h['state'] == 'released' or (order is not None and order != h['order']) or (
                member is not None and member != h['member']) or (
                project is not None and project != h['project']):
            continue
        for m in h['meters']:
            if _key(m) != key:
                continue
            out['used'] += m['used']
            if m['max'] is not None and m['used'] > m['max']:
                out['overrun'] += 1
            if m['final']:
                continue
            if m['max'] is None or not m['controlled']:
                out['unknown'] += 1
            else:
                column = 'reserved' if h['state'] == 'reserved' else 'pending'
                out[column] += max(0, m['max'] - m['used'])
    return out


def _within(s, h, limits, *, included):
    for cap in limits:
        key = _key(cap)
        scope = cap.get('scope', 'pool')
        filters = {}
        if scope in ('order', 'member'):
            filters['order'] = h['order']
        if scope == 'member':
            filters['member'] = h['member']
        if scope == 'project':
            filters['project'] = h['project']
        delta = next(m['max'] for m in h['meters'] if _key(m) == key)
        if scope == 'attempt':
            total = delta
        else:
            u = usage(s, *key, **filters)
            need(not u['unknown'] and not u['overrun'], '同池有未明占用或越界账单')
            total = u['used'] + u['reserved'] + u['pending'] + (0 if included else delta)
        need(total <= cap['limit'], '本次预留将超过已准次数或费用')


def _cursor(p, cursor):
    need(type(cursor) is dict and cursor.keys() == {'stream', 'position'} and
         p['streams'].get(_id(cursor['stream'])) == _count(cursor['position']),
         '最新宿主位置尚未核齐')


def _preflight(s, attempt, claims, *, final=False):
    p = _policy(s)
    fields = _identity(s, attempt, claims)
    order, member, step = fields['order'], fields['member'], fields['step']
    bot, action = claims.get('bot', False), claims.get('action', 'send')
    need(type(action) is str and action in _NEW, '非交出动作不能预留')
    permit = _permit(s, order, member, action, step=step,
                     attempt=attempt if final else None, bot=bot)
    sources = claims.get('sources', [])
    need(type(sources) is list, '派生原件身份不明')
    if sources:
        permit['stamp'] = check(s, order, member, action, step=step,
                                attempt=attempt if final else None, bot=bot, sources=sources)
    grant = permit['grant']
    need(not grant.get('planOnly') or claims.get('plan') is True, '只能使用已准套餐')
    if 'stamp' in claims:
        need(_count(claims['stamp']) == permit['stamp'], '原计划已失效')
    if 'cursor' in claims and not final:
        _cursor(p, claims['cursor'])
    return fields, permit


def _shared_limits(p, h, limits):
    """Apply the current pool and project caps across all identified routes."""
    keys = {_key(m) for m in h['meters']}
    combined = list(limits)
    if not keys:
        return combined
    current = {}
    for row in p['inputs'].values():
        for decision in row.get('changes', ()):
            if decision['action'] != 'grant':
                continue
            scope = _scope(decision)
            previous = current.get(scope)
            if previous is None or previous[0] < row['received']:
                current[scope] = (row['received'], decision)
    for _, grant in current.values():
        for cap in grant.get('limits', ()):
            scope = cap.get('scope', 'pool')
            if scope not in ('pool', 'project') or _key(cap) not in keys:
                continue
            if scope == 'project' and h['project'] != grant['project']:
                continue
            if cap not in combined:
                combined.append(cap)
    return combined


def reserve(s, attempt, claims):
    """A single preflight. Call inside the same change as work_orders.begin."""
    p = _policy(s)
    _id(attempt)
    need(type(claims) is dict and claims.keys() <=
         {'order', 'member', 'step', 'action', 'bot', 'stamp', 'bounds', 'plan',
          'envelope', 'sources', 'cursor'}, '未知预留字段，不能忽略限制')
    if 'envelope' in claims:
        _id(claims['envelope'])
    need(type(claims.get('plan', False)) is bool, '套餐范围不明')
    old = p['holds'].get(attempt)
    if old:
        need(digest(claims) == digest(old['claims']), '同一尝试的预留内容已变化')
        return deepcopy(old)
    fields, permit = _preflight(s, attempt, claims)
    grant = permit['grant']
    limits = grant.get('limits', [])
    h = dict(fields, id=attempt, claims=deepcopy(claims), state='reserved',
             stamp=permit['stamp'], policy=digest(permit), once=permit['once'],
             project=grant.get('project'), meters=_meters(claims, limits))
    combined = _shared_limits(p, h, limits)
    if combined != limits:
        h['meters'] = _meters(claims, combined)
    _within(s, h, combined, included=False)
    h['reserved'] = _tick(p)
    p['holds'][attempt] = h
    return deepcopy(h)


def reserve_batch(s, items):
    """Stage the whole group before publishing a single hold, even if caught."""
    need(type(items) in (list, tuple) and items and
         all(type(x) in (list, tuple) and len(x) == 2 for x in items), '预留批次不完整')
    p = _policy(s)
    ids = [_id(x[0]) for x in items]
    need(len(set(ids)) == len(ids) and all(a not in p['holds'] for a in ids),
         '整组含重复或已登记的尝试')
    trial = dict(s, workOrders=dict(s['workOrders'], policy=dict(p, holds=p['holds'].copy())))
    rows = [reserve(trial, a, claims) for a, claims in items]
    p.update(trial['workOrders']['policy'])
    return rows


def possible(s, attempt, *, envelope=None, cursor=None):
    """Only a new transition authorizes the one irreversible boundary."""
    p = _policy(s)
    h = p['holds'].get(_id(attempt))
    need(h and h['state'] == 'reserved', '无预留或可能已交出，只查原号')
    claims = h['claims']
    need(envelope == claims.get('envelope'), '最终接收方、内容、工具或路由与计划不符')
    if 'cursor' in claims:
        _cursor(p, cursor)
        need(cursor['stream'] == claims['cursor']['stream'], '宿主来源不符')
    else:
        need(cursor is None, '预留时没有绑定宿主位置')
    fields, permit = _preflight(s, attempt, claims, final=True)
    need(all(h[k] == v for k, v in fields.items()) and digest(permit) == h['policy'],
         '原计划、授权、实例或办理代次已变化')
    combined = _shared_limits(p, h, permit['grant'].get('limits', []))
    _meters(claims, combined)
    _within(s, h, combined, included=True)
    h.update(state='possible', possible=_tick(p))
    return deepcopy(h)


def release(s, attempt, proof):
    """Expiry, missing replies, cancellation requests and negative lookups do not qualify."""
    p = _policy(s)
    h = p['holds'].get(_id(attempt))
    need(h and type(proof) is dict and proof.get('attempt') == attempt and
         proof.get('unsent') is True and proof.get('fenced') is True, '缺原号未发及队列失效确证')
    _id(proof.get('ref'))
    if h['state'] == 'released':
        need(digest(h['proof']) == digest(proof), '同号未发证据不一致')
        return False
    a = s['workOrders'].get('attempts', {}).get(attempt)
    inbox = s['workOrders'].get('receipts', {}).get('inbox', {}).get(attempt, {})
    need(not any(inbox.get(k) for k in ('submission', 'accepted', 'pieces', 'bills', 'sha')),
         '原号已有交出、受理、原件或用量证据，不可按未发释放')
    need('owner' not in h or a, '原尝试缺失，不可释放')
    need(not a or a['state'] in ('reserved', 'possible', 'unknown', 'unsent'),
         '原号已有受理或收件记录')
    need(h['state'] in ('reserved', 'possible') and 'updated' not in h and
         all(not m['used'] and not m['final'] for m in h['meters']), '原号已计量，不能按未发释放')
    if 'possible' in h:
        need(not any(r['state'] in ('confirmed', 'running') for r in h.get('cancellation', [])),
             '已有运行或服务终止证据，须按原号对账')
        need(proof.get('unaccepted') is True and proof.get('cleared') is True,
             '未决原号需确认未受理且无在途、费用或未结占用')
    h.update(state='released', proof=deepcopy(proof), released=_tick(p))
    return True


def settle(s, attempt, bill):
    """One verified incremental service line. Never infer payment from content."""
    p = _policy(s)
    h = p['holds'].get(_id(attempt))
    need(h and type(bill) is dict and bill.get('attempt') == attempt,
         '用量与原号不符')
    pool, unit = _key(bill)
    key = digest([pool, unit, _id(bill.get('id'))])
    amount = _count(bill.get('amount'))
    need(type(bill.get('final')) is bool, '需说明此单位是否结清')
    check(s, h['order'], h['member'], 'settle', attempt=attempt)
    if key in p['bills']:
        need(digest(p['bills'][key]) == digest(bill), '同号异账')
        return False
    need(h['state'] == 'possible', '原号尚未交出或已结清')
    meter = next((m for m in h['meters'] if _key(m) == (pool, unit)), None)
    need(meter and not meter['final'], '账单与预留池、单位或结算进度不符')
    need(unit != 'submissions' or (amount == 1 and bill['final']), '产品提交按原号只记一次')
    p['bills'][key] = deepcopy(bill)
    meter['used'] += amount
    meter['final'] = bill['final']
    h['updated'] = _tick(p)
    if all(m['final'] for m in h['meters']):
        h['state'] = 'settled'
    return True


def cancellation(s, attempt, state, ref):
    """A stop is not a provider acknowledgment and neither settles costs."""
    p = _policy(s)
    h = p['holds'].get(_id(attempt))
    need(h and h['state'] in ('possible', 'settled') and
         state in ('requested', 'confirmed', 'failed', 'running', 'unknown'),
         '取消原号或回执不符')
    ref = _id(ref)
    log = h.setdefault('cancellation', [])
    for row in log:
        if row['ref'] == ref:
            need(row['state'] == state, '同号取消回执不一致')
            return row['seq']
    need(not log or log[-1]['state'] != 'confirmed', '已有终止确证')
    seq = _tick(p)
    log.append(dict(ref=ref, state=state, seq=seq))
    return seq


def checkpoint(s, binding):
    """Return a local recovery copy. Store its digest in a separate trusted journal."""
    policy = _policy(s)
    related = {k: v for k, v in s['workOrders'].items() if k != 'policy'}
    return dict(binding=_id(binding), related=digest(related), policy=deepcopy(policy))


def recover_policy(s, binding, latest, *, anchor):
    """Fail closed. Commit a False return, do not roll back the blocked state.

    The caller retrieves the independent *current* anchor, restores the matching
    order, ownership and receipt journals first, then invokes this function. A
    self-hash supplied with a backup does not prove freshness.
    """
    root = s.setdefault('workOrders', {})
    current = root.setdefault('policy', {})
    current['recoveryBlocked'] = True
    if (type(latest) is not dict or not anchor or digest(latest) != anchor or
            latest.get('binding') != _id(binding) or type(latest.get('policy')) is not dict or
            latest.get('related') != digest({k: v for k, v in root.items() if k != 'policy'})):
        return False
    fresh = latest['policy']
    if (type(fresh.get('seq')) is not int or fresh['seq'] < current.get('seq', 0) or
            any(type(fresh.get(k)) is not dict for k in ('inputs', 'holds', 'streams', 'bills')) or
            fresh.get('recoveryBlocked')):
        return False
    root['policy'] = deepcopy(fresh)
    return True


def impact(s, order, *, member=None, step=None):
    """Trusted control UI, after owner checks. No raw material, grant or body."""
    p = _policy(s)
    _id(order)
    if member is not None:
        _id(member)
    if step is not None:
        _id(step)
    pending = [r['received'] for r in p['inputs'].values()
               if r['token']['scope'] in ('*', order) and 'resolved' not in r]
    items = []
    for a, h in p['holds'].items():
        if (h['order'] != order or member is not None and h['member'] != member or
                step is not None and h['step'] != step):
            continue
        state = s['workOrders'].get('attempts', {}).get(a, {}).get('state', h['state'])
        status = dict(attempt=a, state=state, accounting=h['state'],
                      cancellation=(h.get('cancellation') or [{}])[-1].get('state'))
        if h['state'] == 'reserved':
            try:
                _, permit = _preflight(s, a, h['claims'], final=True)
                need(digest(permit) == h['policy'], '原计划已失效')
            except Blocked as exc:
                status['blocked'] = str(exc)
        items.append(status)
    return dict(seq=p['seq'], pending=sorted(pending), items=items)
