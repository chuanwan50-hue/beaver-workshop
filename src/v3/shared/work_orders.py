"""One local work ledger. Call inside LocalJournal.change, never from plugin input.

The host verifies scope, authority and provenance. An operation, the source
event, an output version and a transport attempt are four different identities.
Only the first committed reserved -> possible may cross the handoff boundary.
"""
from copy import deepcopy
from graphlib import CycleError, TopologicalSorter
import unicodedata

from ledger import Blocked, digest, need


def _id(value):
    need(type(value) is str and value.isprintable() and value.strip() == value and value and value != '*',
         '需要完整的原始编号')
    return value


def _number(value):
    need(type(value) is int and value > 0, '代次或版本无效')
    return value


def _book(s):
    return s.setdefault('workOrders', {})


def _index(book, name):
    return book.setdefault(name, {})


def _order(book, owner, order, epoch):
    item = book.get('orders', {}).get(_id(order))
    need(item and item['id'] == order and item['owner'] == _id(owner), '原委托不属于当前办理者')
    need(_number(item['epoch']) == _number(epoch), '原委托办理代次已变化')
    need(not item.get('frozen'), '交接期间原委托已冻结')
    return item


def get(s, owner, order, epoch):
    """Return the live order, never a detached working copy."""
    return _order(s.get('workOrders', {}), owner, order, epoch)


def _jobs(jobs, mode):
    need(type(jobs) is list and (jobs or mode == 'continue'), '请提供本次步骤')
    seen = set()
    for row in jobs:
        need(type(row) is dict and {'id', 'member', 'task'} <= row.keys()
             and row.keys() <= {'id', 'member', 'task', 'baseVersion', 'depends', 'materials'},
             '分工字段不符')
        key = _id(row['id'])
        _id(row['member'])
        need(key not in seen, '同批步骤编号重复')
        seen.add(key)
        task = row['task']
        need(type(task) is str and task.strip() and '\0' not in task, '缺少有效任务')
        if 'baseVersion' in row:
            need(mode in ('continue', 'revise'), '新步骤不能引用旧版本')
            _number(row['baseVersion'])
        for name in ('depends', 'materials'):
            refs = row.get(name, [])
            need(type(refs) is list and all(_id(i) for i in refs)
                 and len(set(refs)) == len(refs), '依赖或材料引用无效')


def _plan(book, owner, event, jobs, order, mode, epoch):
    _id(owner)
    _id(event)
    source = book.get('sources', {}).get(event)
    need(source is None or source.get('owner') == owner, '本人事件与办理者不符')
    need(mode in ('new', 'continue', 'revise', 'extend'), '委托动作无效')
    _jobs(jobs, mode)
    item = None
    if mode == 'new':
        need(order is None and (epoch is None or _number(epoch) == 1), '新办不得指定旧委托')
        epoch = 1
    else:
        if epoch is None:
            epoch = 1  # after a transfer require an explicit generation
        item = _order(book, owner, order, epoch)
    # A new operation must still resolve the very same source and output plan.
    return item, digest([owner, event, order, epoch, mode, jobs])


def bind(s, owner, event, jobs, *, basis, order=None, mode='new', epoch=None):
    """Trusted ingress only. Bind a verified, independent decision to its entire plan.

    basis names the original decision/approved products, not a generated call ID.
    It cannot be rebound even with a new event, assignee or entry point.
    """
    book = _book(s)
    _id(basis)
    _, plan = _plan(book, owner, event, jobs, order, mode, epoch)
    previous = book.get('events', {}).get(event)
    if previous:
        need(previous['owner'] == owner, '原事件不属于当前办理者')
        if mode == 'new' and plan not in previous['plans']:
            _order(book, owner, previous['order'], previous['epoch'])
    bases = _index(book, 'bases')
    bindings = _index(book, 'bindings').setdefault(event, {})
    need(bases.get(basis, plan) == plan and bindings.get(plan, basis) == basis,
         '独立产物的原始依据已用于另一分工')
    bases[basis] = plan
    bindings[plan] = basis
    return plan


def _clue(text):
    # A collision requires explicit evidence. It never assigns ownership.
    return ''.join(c for c in unicodedata.normalize('NFKC', text)
                   if not c.isspace() and unicodedata.category(c) != 'Cf')


def _changes(item, event, jobs, mode, basis):
    steps = item['steps']
    changes = {}
    for row in jobs:
        key = row['id']
        old = steps.get(key)
        if mode in ('continue', 'revise'):
            need(old and row.get('baseVersion', old['version']) == old['version'],
                 '请核对原步骤及当前版本')
            if mode == 'continue':
                need(all(old[k] == v for k, v in row.items() if k != 'baseVersion'),
                     '续办不得改人、改内容或改材料')
                continue
            need(old['state'] == 'received' and old['attempt'], '改稿前请先取得原件')
            need('baseVersion' in row or old['version'] == 1 or basis,
                 '连续退改请引用本次原稿版本')
            need(basis or row['task'] != old['task'] or
                 row.get('materials', old['materials']) != old['materials'],
                 '原件已有结果，同文退改须核明新的修改依据')
        else:
            need(not old, '此步骤已经登记')
        history = []
        if old:
            history = old['history'] + [{k: v for k, v in old.items() if k != 'history'}]
        changes[key] = dict(id=key, member=row['member'], task=row['task'],
                            version=old['version'] + 1 if old else 1,
                            event=event, basis=basis, state='ready',
                            depends=list(row.get('depends', (old or {}).get('depends', []))),
                            materials=list(row.get('materials', (old or {}).get('materials', []))),
                            attempt=None, attempts=[], history=history)
    if changes:
        proposed = {**steps, **changes}
        dependencies = {key: row['depends'] for key, row in proposed.items()}
        need(all(dep in proposed for deps in dependencies.values() for dep in deps), '前序步骤无效')
        try:
            TopologicalSorter(dependencies).prepare()
        except CycleError:
            raise Blocked('步骤依赖成环') from None
    return changes


def _reference(source, plan):
    ref = source['plans'][plan]
    # Early phase-two journals held a single order per event.
    if type(ref) is int:
        return dict(order=source['order'], epoch=source['epoch'], version=ref)
    return ref


def _receipt(item, version):
    """Replaying the old plan must not return a new draft as the old receipt."""
    if version == item['version']:
        return item
    need(0 < version < item['version'], '原决定版本不符')
    decisions = [d for d in item['decisions'] if d['version'] <= version]
    versions = {}
    for decision in decisions:
        if decision['mode'] != 'continue':
            for key in decision['steps']:
                versions[key] = versions.get(key, 0) + 1
    steps = {}
    for key, selected in versions.items():
        current = item['steps'][key]
        if current['version'] == selected:
            steps[key] = current
        else:
            old = current['history'][selected - 1]
            steps[key] = dict(old, history=current['history'][:selected - 1])
    return deepcopy(dict(item, steps=steps, version=version, decisions=decisions))


def ensure(s, owner, event, op, jobs, *, order=None, mode='new', epoch=None):
    """Register a plan once. Continue refers to existing steps, never creates one."""
    book = _book(s)
    _id(op)
    item, plan = _plan(book, owner, event, jobs, order, mode, epoch)
    operations = _index(book, 'operations')
    events = _index(book, 'events')
    orders = _index(book, 'orders')
    prior = operations.get(op)
    if prior:
        need(prior['kind'] == 'ensure' and prior['plan'] == plan, '同一操作号的分工已变化')
        item = _order(book, owner, prior['order'], prior['epoch'])
        return _receipt(item, _reference(events[event], plan)['version'])
    source = events.get(event)
    bindings = book.get('bindings', {}).get(event, {})
    basis = bindings.get(plan)
    if source:
        need(source['owner'] == owner, '事件属于其他办理者')
        if plan in source['plans']:
            ref = _reference(source, plan)
            item = _order(book, owner, ref['order'], ref['epoch'])
        elif mode == 'new':
            _order(book, owner, source['order'], source['epoch'])
            need(basis, '原事件已办理，请引用原步骤或另证独立产物')
        else:
            linked = any(_reference(source, p)['order'] == order and
                         _reference(source, p)['epoch'] == item['epoch'] for p in source['plans'])
            need(linked and (mode == 'continue' or basis), '原事件不能改指其他委托或另行派发')
    if not source or plan not in source['plans']:
        need(not bindings or basis or mode == 'continue', '分工与已核原始依据不符')
        if mode == 'new':
            # Text alone cannot decide if a new round is a continuation. Do
            # not open a second ungrounded order under an existing principal.
            if not basis:
                need(not any(owner in (o['owner'], o['target'], o.get('origin')) for o in orders.values()),
                     '已有委托，请引用原单或核明独立交办依据')
                clues = {_clue(j['task']) for j in jobs}
                need('' not in clues and len(clues) == len(jobs), '同文多份请核明各自独立依据')
            key = digest(['order-v1', owner, event, basis])
            need(key not in orders, '请核对原事件索引')
            item = dict(id=key, owner=owner, origin=owner, target=owner, epoch=1,
                        version=1, event=event, steps={}, decisions=[])
        elif mode == 'extend':
            need(basis, '新增步骤需要独立的产物依据')
        changes = _changes(item, event, jobs, mode, basis)
        if mode in ('extend', 'revise'):
            item['version'] += 1
        item['steps'].update(changes)
        item['decisions'].append(dict(event=event, mode=mode, basis=basis, plan=plan,
                                      version=item['version'], steps=[j['id'] for j in jobs]))
        orders[item['id']] = item
        if not source:
            source = events[event] = dict(owner=owner, order=item['id'], epoch=item['epoch'], plans={})
        source['plans'][plan] = dict(order=item['id'], epoch=item['epoch'], version=item['version'])
    version = _reference(source, plan)['version']
    operations[op] = dict(kind='ensure', plan=plan, order=item['id'], epoch=item['epoch'], version=version)
    return _receipt(item, version)


def _dependencies(item, row):
    deps = {k: item['steps'][k] for k in row['depends']}
    need(all(d['state'] == 'received' for d in deps.values()), '前序步骤未收齐')
    return {k: v['version'] for k, v in deps.items()}


def begin(s, owner, order, epoch, step, op):
    """Reserve the unique attempt for a step version. This never grants send rights."""
    item = get(s, owner, order, epoch)
    book = _book(s)
    row = item['steps'].get(_id(step))
    need(row, '原步骤不存在')
    attempts = _index(book, 'attempts')
    operations = _index(book, 'operations')
    plan = digest([owner, order, epoch, step])
    prior = operations.get(_id(op))
    if prior:
        need(prior['kind'] == 'begin' and prior['plan'] == plan, '同一操作号的尝试归属已变化')
        return attempts[prior['attempt']]
    previous = row['attempt']
    if previous is None:
        need(row['state'] == 'ready' and not row['attempts'], '原步骤状态不符')
    else:
        old = attempts.get(previous)
        need(old and old['state'] == row['state'] == 'unsent' and old.get('unsentProof'),
             '此步骤已有原号，只能查收或核对未发确证')
    deps = _dependencies(item, row)
    key = digest(['attempt-v1', order, step, row['version'], len(row['attempts']) + 1])
    need(key not in attempts, '原尝试索引不符')
    attempt = dict(id=key, order=order, step=step, owner=owner, epoch=epoch, op=op,
                   event=row['event'], version=row['version'], member=row['member'],
                   state='reserved', previous=previous, depends=deps, evidence=[],
                   request=digest([row['task'], row['materials']]))
    attempts[key] = attempt
    row['attempts'].append(key)
    row.update(attempt=key, state='reserved')
    operations[op] = dict(kind='begin', plan=plan, order=order, epoch=epoch, attempt=key)
    return attempt


_NEXT = {'reserved': ('possible', 'unsent'),
         'possible': ('accepted', 'received', 'unknown', 'unsent'),
         'unknown': ('accepted', 'received', 'unsent'),
         'accepted': ('received',), 'received': (), 'unsent': ()}


def _unsent(attempt, proof):
    need(type(proof) is dict and proof.get('attempt') == attempt['id']
         and proof.get('unsent') is True and proof.get('fenced') is True
         and _id(proof.get('ref')), '需要原号未交出及旧出口失效的确证')
    if attempt['state'] != 'reserved':
        need(proof.get('unaccepted') is True and proof.get('cleared') is True,
             '可能已交出，须核实未受理且无在途占用')


def transition(s, attempt, state, **evidence):
    """Record trusted evidence. Only possible is a one-shot, current-owner gate."""
    book = _book(s)
    a = book.get('attempts', {}).get(_id(attempt))
    need(a and a['id'] == attempt, '原尝试不存在')
    before = a['state']
    need(type(state) is str and state in _NEXT, '尝试状态无效')
    try:
        stamp = digest([state, evidence])
    except (TypeError, ValueError):
        raise Blocked('回执证据须可存档') from None
    if before == state:
        need(state not in ('reserved', 'possible') and
             any(x['digest'] == stamp for x in a['evidence']), '重复提交或同状态证据不符')
        return a
    need(state in _NEXT[before], '原尝试状态不可倒退或重发')
    item = book['orders'][a['order']]
    row = item['steps'][a['step']]
    current = row['version'] == a['version'] and row['attempt'] == attempt
    if state == 'possible':
        _order(book, a['owner'], a['order'], a['epoch'])
        need(current and row['state'] == 'reserved' and row['member'] == a['member']
             and _dependencies(item, row) == a['depends']
             and digest([row['task'], row['materials']]) == a['request'],
             '办理者、步骤、材料或前序成果已变化')
    elif state == 'unsent':
        _unsent(a, evidence.get('proof'))
        a['unsentProof'] = deepcopy(evidence['proof'])
    a['evidence'].append(dict(state=state, digest=stamp, data=deepcopy(evidence)))
    a['state'] = state
    if current:
        row['state'] = state
    return a
