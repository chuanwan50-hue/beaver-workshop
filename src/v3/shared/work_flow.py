"""Common original-work coordinator. All calls here are internal host/desktop calls.

The sender never owns a portable permit. Its submit method crosses the handoff
boundary only, with collection outside the lock. No wire action supplies proofs.
"""
from copy import deepcopy
from ledger import Blocked, digest, need
from workbench import opened
import work_orders as orders
import work_policy as policy
import work_transfer as transfer
import work_receipts as receipts
import work_origin as origin


def ingest(data, ctx, *, scope='*'):
    """Commit the input fence before slow interpretation, even if it later fails."""
    with opened(data) as w, w.change('原始发言待判定') as s:
        owner, event = origin.remember(s, ctx)
        if scope != '*':
            item = s['workOrders'].get('orders', {}).get(scope)
            need(item and item['owner'] == owner, '该输入不属于原委托')
        kw = {}
        if ctx.get('stream') is not None:
            kw=dict(stream=ctx['stream'],position=ctx['position'],previous=ctx.get('previous'))
        policy.receive(s,event,scope,**kw)
        return event


def decide(data, ctx, jobs, grants, *, order=None, epoch=None, mode='new', basis=None, changes=()):
    """A trusted interpreter supplies grants and basis from independent local evidence."""
    with opened(data) as w, w.change('确认工作、原始决定及分工') as s:
        owner, event = origin.remember(s, ctx)
        args = dict(order=order, mode=mode, epoch=epoch)
        if basis:
            orders.bind(s, owner, event, jobs, basis=basis, **args)
        op = digest(['work-plan', owner, event, order, mode, basis])
        item = orders.ensure(s, owner, event, op, jobs, **args)
        effects = []
        for grant in grants:
            need('order' not in grant and 'action' not in grant and
                 grant.get('member') in {r['member'] for r in item['steps'].values()},
                 '授权对象未绑定原委托')
            effects.append(dict(action='grant', order=item['id'], **grant))
        for effect in changes:
            need(effect.get('order') == item['id'], '控制范围不属于本委托')
            effects.append(effect)
        policy.resolve(s, event, effects)
        return deepcopy(item)


def control(s, label, changes):
    """Called within the same local transaction as the panel lifecycle change."""
    seq = s.setdefault('workOrders', {}).get('controlSeq', 0) + 1
    s['workOrders']['controlSeq'] = seq
    event = digest(['desktop-control', seq, label])
    policy.receive(s, event, '*')
    return policy.resolve(s, event, changes)


def reserve(s, owner, item, step, op, envelope, *, policy_claims=None):
    """The authenticated route and exact prepared wire contents are immutable after this."""
    key = item['id']
    current = transfer.guard(s, key, owner, item['epoch'], (policy_claims or {}).get('action','send'), step=step)
    row = current['steps'].get(step)
    need(row and row['version'] == item['steps'][step]['version']
         and envelope['member'] == row['member'] and envelope['task'] == row['task'],
         '收件人、原文或步骤版本不符')
    attempt = orders.begin(s, owner, key, item['epoch'], step, op)
    need(attempt['version'] == row['version'] and attempt['id'] == row['attempt'],
         '旧操作不能认领新版')
    claims = dict(policy_claims or {}, envelope=digest(envelope))
    policy.reserve(s, attempt['id'], claims)
    return deepcopy(attempt)


def submit(data, ctx, attempt, envelope, *, fence, handoff):
    """The adapter must serialize acceptance of new input with this final handoff."""
    payload = deepcopy(envelope)
    need(callable(fence) and callable(handoff), '通道没有受控的提交边界')
    owner = origin.identity(ctx)
    with opened(data) as w, fence(ctx):
        with w.change('提交前复核并登记可能交出', attempt) as s:
            a = s['workOrders']['attempts'][attempt]
            need(a['owner'] == owner, '非原办理者')
            transfer.guard(s, a['order'], owner, a['epoch'], 'send', step=a['step'])
            policy.possible(s, attempt, envelope=digest(payload))
            orders.transition(s, attempt, 'possible', wire=digest(payload))
        return handoff(attempt, payload)


def unsent(s, attempt, proof):
    receipts.ensure_unsubmitted(s, attempt)
    policy.release(s, attempt, proof)
    return orders.transition(s, attempt, 'unsent', proof=proof)


def read(s, owner, order, epoch, *, action='read'):
    item = orders.get(s, owner, order, epoch)
    result = deepcopy(item)
    for row in result['steps'].values():
        transfer.guard(s,order,owner,epoch,action,step=row['id'])
        policy.check(s, order, row['member'], action, step=row['id'], attempt=row['attempt'])
        if action not in ('read', 'display', 'verify', 'forward', 'export', 'cite', 'cache'):
            # A status or settlement right cannot be used as a body projection.
            continue
        history = []
        for old in row['history']:
            try:
                policy.check(s, order, old['member'], action,
                             step=old['id'], attempt=old['attempt'])
            except Blocked:
                continue
            history.append(old)
        row['history'] = history
    if action not in ('read', 'display', 'verify', 'forward', 'export', 'cite', 'cache'):
        result = dict(id=order, epoch=item['epoch'], version=item['version'],
                      steps={k: {f: row[f] for f in ('id','state','version','attempt')}
                             for k, row in item['steps'].items()})
    return result



def first_receipt(data, ctx, transfer_id, step):
    # Resumption is an internal host event, never a model declaration.
    owner = origin.identity(ctx)
    need(ctx.get('instance') and not ctx.get('observedOnly'), '接任实例未核实')
    with opened(data) as w, w.change('接任首轮取回原件',transfer_id) as s:
        return transfer.first(s,transfer_id,owner,instance=ctx['instance'],step=step,
                              check=policy.check,collect=receipts.original)


def original(s, ctx, order, epoch, step, version):
    # Select a single allowed revision. Do not carry earlier materials along.
    owner = origin.identity(ctx)
    item = transfer.guard(s,order,owner,epoch,'read',step=step)
    target = item['steps'][step]
    versions = [row for row in [target,*target['history']] if row['version']==version]
    need(type(version) is int and len(versions)==1, '原件版本不符')
    row = versions[0]
    need(row['attempt'] and row['state']=='received','该版尚无可核原件')
    policy.check(s,order,row['member'],'read',step=step,attempt=row['attempt'])
    return receipts.original(s,row['attempt'])


def deliver(data, ctx, order, epoch, version, target, parts, scope, part, *, fence, post):
    # No reusable posting permission is returned. A failed/uncertain post stays possible.
    need(callable(fence) and callable(post), '宿主未提供有序投递能力')
    owner = origin.identity(ctx)
    payload = deepcopy(parts)
    selected = deepcopy(part)
    need(selected in payload and scope['thread']==ctx['thread'] and scope['account']==ctx.get('account')
         and scope['project']==ctx['project'] and scope['account'], '目标聊天、账号或项目不符')
    with opened(data) as w, fence(ctx):
        with w.change('交付前逐件核权',order) as s:
            token = presentable(s, owner, order, epoch, version, target, payload, scope, issue=selected)
        return post(token, selected)


def presentable(s, owner, order, epoch, version, target, parts, scope, *, issue=None):
    item = orders.get(s, owner, order, epoch)
    need(item['target']==target and item['version']==version, '目标或成品版本发生变化')
    for key in receipts.sources(s, order, version, parts):
        source = s['workOrders']['attempts'][key]
        transfer.guard(s, order, owner, epoch, 'display', step=source['step'])
        policy.check(s, order, source['member'], 'display', step=source['step'], attempt=key)
    delivery = receipts.stage(s,order,version,target,parts,owner=owner,epoch=epoch,scope=scope)
    if issue is None:
        return delivery
    return receipts.issue(s,delivery['id'],issue,owner=owner,epoch=epoch,scope=scope)
