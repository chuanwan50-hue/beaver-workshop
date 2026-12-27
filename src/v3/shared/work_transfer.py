"""Host-only transfer of one order inside LocalJournal.change.

issue is called by the trusted host after it checked the original instruction,
the account/project pair, reachability and both live instances. Never expose it,
fences, the check callback or proof IDs as model-supplied bridge parameters.
"""
import math
import time
from copy import deepcopy
from ledger import need, digest

_RIGHTS = {'send','tool','network','write','forward','read','display','export',
           'verify','cache','cite','settle','query','claim','notify','poll','control'}


def _id(x):
    need(type(x) is str and x and x.strip() == x and x.isprintable() and x != '*', '缺少受信编号')
    return x


def _rights(xs):
    need(type(xs) in (list, tuple, set) and xs and all(type(x) is str and x in _RIGHTS for x in xs),
         '交接范围不明')
    return sorted(set(xs))


def _order(s, order):
    item = s.get('workOrders', {}).get('orders', {}).get(_id(order))
    need(item and item['id'] == order, '找不到原委托')
    return item


def _row(s, transfer):
    row = s.get('workOrders', {}).get('transfers', {}).get(_id(transfer))
    need(row and row['id'] == transfer, '未登记的交接凭据')
    return row


def _active(item, owner, epoch):
    need(type(epoch) is int and epoch > 0 and item['epoch'] == epoch and item['owner'] == _id(owner),
         '办理者或代次不符')


def _expiry(value):
    need(type(value) in (int, float) and math.isfinite(value) and time.time() < value, '交接凭据已过期')


def issue(s, order, owner, epoch, target, *, event, ref, source_instance, instance, rights, expires):
    """Bind the attested handoff to a recorded user decision, never to copied text."""
    item = _order(s, order)
    _active(item, owner, epoch)
    _expiry(expires)
    book = s['workOrders']
    source = book.get('sources', {}).get(_id(event))
    need(source and source.get('owner') == owner and source.get('body'), '本人原始交接依据未核对')
    need(_id(target) != owner, '普通视图切换不能接任')
    rights = _rights(rights)
    key = digest(['transfer-v1', order, event, _id(ref)])
    binding = dict(order=order, owner=owner, epoch=epoch, target=target,
                   source_instance=_id(source_instance), instance=_id(instance),
                   event=event, source=digest(source), ref=ref, expires=expires,
                   rights=rights, delivery=item['target'], version=item['version'])
    rows = book.setdefault('transfers', {})
    if key in rows:
        need(rows[key]['binding'] == binding, '同一交接依据不能更换对象或范围')
        return key
    need(not item.get('frozen'), '原委托已有交接在办')
    need(not any(r['binding']['order'] == order and r['binding']['event'] == event
                 for r in rows.values()), '本人同一次交接事件不能另办')
    rows[key] = dict(id=key, binding=binding, state='issued')
    return key


def _check(s, item, b):
    _active(item, b['owner'], b['epoch'])
    _expiry(b['expires'])
    source = s['workOrders'].get('sources', {}).get(b['event'])
    need(source and digest(source) == b['source'] and item['target'] == b['delivery']
         and item['version'] == b['version'], '交接依据、交付地或版本已变')


def prepare(s, order, owner, epoch, target, proof, *, source_instance=None):
    row = _row(s, proof)
    b = row['binding']
    need(type(epoch) is int and (order,owner,epoch,target,source_instance) ==
         (b['order'],b['owner'],b['epoch'],b['target'],b['source_instance']), '原方、目标或连接不符')
    item = _order(s, order)
    _check(s, item, b)
    if row['state'] == 'prepared':
        need(item.get('frozen') == proof, '冻结已变化')
        return proof
    need(row['state'] == 'issued' and not item.get('frozen'), '交接已办理或有其他交接在办')
    item['frozen'] = proof
    row['state'] = 'prepared'
    return proof


def _isolation(item, isolated):
    steps = item['steps']
    allowed = set(steps) - set(item.get('blockedSteps', ()))
    if isolated is not None:
        need(type(isolated) in (list, tuple, set) and all(type(k) is str and k in allowed for k in isolated),
             '隔离范围不属于现有可办步骤')
        allowed = set(isolated)
    # Unknown/accepted attempts remain query-only by their original attempt ID.
    # A local reservation must be retired with unsent proof before its step moves.
    need(not any(steps[k]['state'] == 'reserved' for k in allowed),
         '旧队列尚未收妥，请先核实未发或仅转已隔离步骤')
    need(allowed and all(set(steps[k].get('depends', ())) <= allowed for k in allowed),
         '整单未隔离或步骤仍依赖被冻结部分')
    return sorted(set(steps)-allowed)


def commit(s, transfer, target, *, instance=None, fence=None, rights=None, isolated=None):
    """Only after old executors have been fenced, under the same ownership lock."""
    row = _row(s, transfer)
    b = row['binding']
    need(_id(target) == b['target'] and _id(instance) == b['instance'], '目标或活动连接不符')
    _id(fence)
    effective = set(_rights(rights)) & set(b['rights'])
    need(isolated is None or (type(isolated) in (list, tuple, set)
         and all(type(k) is str for k in isolated)), '隔离依据无效')
    signature = digest([fence, _rights(rights), None if isolated is None else sorted(set(isolated))])
    if row['state'] == 'committed':
        need(signature == row['signature'], '原交接号不可换证或改范围')
        return deepcopy(row['receipt'])
    item = _order(s, b['order'])
    need(row['state'] == 'prepared' and item.get('frozen') == transfer, '未冻结或已撤回')
    _check(s, item, b)
    effective &= set(item.get('transferRights', _RIGHTS))
    need(effective, '接任双方没有共同权限')
    blocked = _isolation(item, isolated)
    receipt = dict(id=transfer, state='committed', order=b['order'], owner=target,
                   epoch=b['epoch']+1, target=b['delivery'], version=b['version'],
                   rights=sorted(effective), blockedSteps=blocked)
    item.update(owner=target, epoch=receipt['epoch'], transfer=transfer,
                transferRights=sorted(effective), blockedSteps=list(blocked))
    if blocked:
        item['isolatedSteps'] = sorted(set(item['steps']) - set(blocked))
    else:
        item.pop('isolatedSteps', None)
    del item['frozen']
    row.update(state='committed', signature=signature, fence=fence, receipt=receipt)
    return deepcopy(receipt)


def replay(s, transfer, caller):
    """A receipt is an immutable status, never a permit or an original answer."""
    row = _row(s, transfer)
    b = row['binding']
    need(_id(caller) in (b['owner'], b['target']), '不能查询他窗交接')
    if caller == b['target'] and row['state'] == 'committed':
        return deepcopy(row['receipt'])
    return dict(id=transfer, state=row['state'], order=b['order'])


def abort(s, transfer, owner, *, source_instance=None, exclusive=None):
    """No automatic thaw on timeout. Only an independently proven sole old owner."""
    row = _row(s, transfer)
    b = row['binding']
    need(_id(owner) == b['owner'] and _id(source_instance) == b['source_instance'], '非原活动连接')
    need(type(exclusive) is dict and set(exclusive)=={'transfer','owner','epoch','instance','only','proof'}
         and exclusive['transfer']==transfer and exclusive['owner']==owner and exclusive['epoch']==b['epoch']
         and exclusive['instance']==source_instance and exclusive['only'] is True and _id(exclusive['proof']),
         '需要受信宿主对本次交接、原连接和唯一办理权的确认')
    if row['state'] == 'aborted':
        need(row['exclusive'] == exclusive, '撤回依据已变')
        return replay(s, transfer, owner)
    item = _order(s, b['order'])
    _active(item, owner, b['epoch'])
    need(row['state'] in ('issued', 'prepared') and
         item.get('frozen') == (transfer if row['state'] == 'prepared' else None), '提交后不能解冻旧方')
    item.pop('frozen', None)
    row.update(state='aborted', exclusive=deepcopy(exclusive))
    return replay(s, transfer, owner)


def reconcile(s, transfer, target, *, instance, fence, steps):
    """Lift a partial freeze only after the host rechecked every affected exit.

    This cannot release an attempt or confer any new policy right. A late or
    unknown attempt is still query-only. A queued reservation first needs the
    normal, verified unsent transition under the same execution lock.
    """
    row = _row(s, transfer)
    b = row['binding']
    need(row['state'] == 'committed' and _id(target) == b['target'] and
         _id(instance) == b['instance'], '接任连接不符')
    item = _order(s, b['order'])
    _active(item, target, b['epoch']+1)
    need(item.get('transfer') == transfer and not item.get('frozen'), '原办理权已变化')
    need(type(steps) in (list,tuple,set) and steps and all(type(k) is str for k in steps),
         '需指明已隔离的原步骤')
    fence = _id(fence)
    selected = sorted(set(steps))
    prior = row.get('reconciled', {}).get(fence)
    if prior:
        need(selected == prior['steps'], '同一隔离凭据不能更换步骤')
        return deepcopy(prior)
    blocked = set(item.get('blockedSteps', ()))
    need(fence != row['fence'] and set(selected) <= blocked, '需新的隔离依据及被冻结的原步骤')
    remain = blocked - set(selected)
    for key in selected:
        job = item['steps'][key]
        need(job['state'] != 'reserved' and not remain.intersection(job.get('depends', ())),
             '旧队列或依赖尚未收妥')
    item['blockedSteps'] = sorted(remain)
    if remain:
        item['isolatedSteps'] = sorted(set(item.get('isolatedSteps', ())) | set(selected))
    else:
        item.pop('isolatedSteps', None)
    result = dict(steps=selected, blockedSteps=sorted(remain))
    row.setdefault('reconciled', {})[fence] = result
    return deepcopy(result)


def guard(s, order, owner, epoch, action, *, step=None):
    """Additional ceiling, not a substitute for live policy.check and host identity."""
    item = _order(s, order)
    _active(item, owner, epoch)
    need(not item.get('frozen'), '交接尚未确认')
    need(type(action) is str and action in _RIGHTS and action in item.get('transferRights', _RIGHTS),
         '动作超出接任范围')
    if step is not None:
        need(_id(step) in item['steps'], '找不到原步骤')
    blocked = item.get('blockedSteps', [])
    isolated = item.get('isolatedSteps', item['steps'])
    need(not blocked or action == 'query' or (step in isolated and step not in blocked
         and not set(item['steps'][step].get('depends', ())).intersection(blocked)), '受牵连步骤尚未隔离')
    return item


def first(s, transfer, target, *, instance, step, check, collect=None, reserve=None):
    """First real action: obtain a stored original, or reserve one unstarted step.
    Callbacks must be local, check current policy and must not dispatch externally.
    """
    row = _row(s, transfer)
    b = row['binding']
    need(row['state'] == 'committed' and target == b['target'] and _id(instance) == b['instance'],
         '未完成本次正式接任')
    need((collect is None) != (reserve is None) and callable(check), '首轮需指定一种可核实动作')
    action = 'read' if collect is not None else 'send'
    item = guard(s, b['order'], target, b['epoch']+1, action, step=_id(step))
    job = item['steps'][step]
    prior = row.get('first')
    if prior:
        need((prior['action'], prior['step']) == (action,step), '首轮已办理，请按原号查收')
        guard(s, b['order'], target, b['epoch']+1, 'query', step=step)
        check(s, item['id'], job['member'], 'query', step=step)
        return {k:deepcopy(prior[k]) for k in ('action','step','attempt','next','remaining')}
    args = dict(step=step)
    if collect is not None:
        need(callable(collect) and job['state'] == 'received' and job.get('attempt'), '原件尚未收妥')
        args['attempt'] = job['attempt']
    else:
        need(callable(reserve) and job['state'] in ('ready','unsent'), '已有尝试，只能按原号查收')
    check(s, item['id'], job['member'], action, **args)
    if collect is not None:
        original = collect(s, job['attempt'])
        need(type(original) is dict and original.get('attempt') == job['attempt']
             and original.get('step') == step and original.get('member') == job['member']
             and original.get('version') == job['version'] and type(original.get('text')) is str
             and original['text'].strip() and digest(original['text']) == original.get('sha'),
             '未取得原号、原版本的完整原件')
        next_action = '核验原件'
    else:
        reserve(s, item, step, digest(['first',transfer,step]))
        need(job['state'] == 'reserved' and job.get('attempt'), '未能登记原步骤')
        next_action = '交出前重核权限和停令'
    attempt = s['workOrders'].get('attempts', {}).get(job['attempt'])
    need(attempt and (attempt['order'], attempt['step'], attempt['version'], attempt['state']) ==
         (item['id'], step, job['version'], job['state']), '原尝试归属或版本不符')
    summary = dict(action=action, step=step, attempt=job['attempt'], next=next_action,
                   remaining=sum(x['state'] != 'received' for x in item['steps'].values()))
    row['first'] = deepcopy(summary)
    if collect is not None:
        summary['original'] = deepcopy(original)
    return summary
