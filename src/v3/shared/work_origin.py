"""Host-only evidence. No caller-supplied user, grant, receipt or target overrides."""
from ledger import digest, need
from quote import compute, render
from local_tasks import parse


def identity(ctx):
    need(not ctx.get('observedOnly'), '历史观察不能办理原委托')
    origin = ctx.get('origin')
    need(type(origin) is dict and set(origin) == {'host', 'user', 'project', 'session'}
         and all(type(k) is str and k.strip() for k in origin.values())
         and origin['project'] == ctx.get('project') and origin['session'] == ctx.get('thread'),
         '原聊天或项目不符')
    return digest(['work-owner-v1', origin, ctx.get('account')])


def evidence(ctx):
    """Machine provenance comes from the active host adapter, never an MCP argument."""
    owner = identity(ctx)
    required = ('event', 'turn', 'call', 'text')
    need(all(type(ctx.get(k)) is str and ctx[k].strip() for k in required)
         and ctx.get('source') == 'composer', '缺本人原始发言或活动调用')
    ref = digest(['work-event-v1', owner, ctx['event'], ctx.get('revision')])
    content = digest([ctx['text'], ctx.get('attachments', [])])
    return owner, ref, content


def remember(s, ctx):
    owner, ref, content = evidence(ctx)
    source = dict(owner=owner, body=content, turn=ctx['turn'], event=ctx['event'],
                  revision=ctx.get('revision'), position=ctx.get('position'))
    sources = s.setdefault('workOrders', {}).setdefault('sources', {})
    need(sources.setdefault(ref, source) == source, '同一来源的原件或位置已经变化')
    return owner, ref


def capability(ctx):
    # Resolve only facts attested at ingress. A log position is not a submission fence.
    missing = [label for key, label in (('account','登录主体'),('instance','连接代次'),
               ('event','本人事件'),('revision','原件版本'),('position','输入位置'))
               if ctx.get(key) is None or ctx[key] == '']
    if ctx.get('observedOnly'):
        missing.append('仅有历史观察')
    if ctx.get('source') != 'composer' and not (ctx.get('_registered_client') and ctx.get('source') in ('user','app_input')):
        missing.append('本人发言')
    if any(not i.get('id') for i in ctx.get('inputs', [])):
        missing.append('原始发言标识')
    if not callable(ctx.get('_commit_fence')):
        missing.append('停令与提交顺序')
    return dict(missing=missing, autonomous=not missing, visible=False)


def check_local(s,ctx):
    cid=digest(ctx['origin'])
    owner=identity(ctx)
    need(s.get('hostPrincipals',{}).get(cid,owner)==owner,'请回原登录主体核对')
    chat=s.get('chats',{}).get(cid)
    if chat:
        need(chat['origin']==ctx['origin'] and {'read','check'}<=set(chat['rights']),
             '原窗读取或核验许可已撤回')
        need(not chat.get('hostInstance') or ctx.get('instance') and
             chat['hostInstance']==digest(ctx['instance']),'原连接已变化，请重新核对')


def local(s, ctx):
    """Read only the matched turn. Deterministic local work does not use a provider."""
    need(not ctx.get('attachments') and len(ctx.get('inputs', [])) <= 1, '多段或附件须先分别核对，未将其拼作可执行原文')
    owner, ref = remember(s, ctx)
    material = parse(ctx['text'])
    result = compute(material)
    body = render(material, result)
    key = digest(['local-result-v1', owner, ref])
    records = s['workOrders'].setdefault('local', {})
    record = dict(owner=owner, source=ref, result=result, body=body, version=1,
                  target=owner, sha=digest(body), presentation='awaiting_host')
    need(records.setdefault(key, record) == record, '已有原件与本次复算不一致')
    return dict(task=key, state='verified_local', result=result, summary=body,
                presentation=record['presentation'], externalRequests=0)


def check_record(s, ctx, key):
    owner = identity(ctx)
    record = s.get('workOrders', {}).get('local', {}).get(key)
    need(record and record['owner'] == owner and record['target'] == owner, '本窗没有该原件')
    need(digest(record['body']) == record['sha'], '成品已变化')
    return dict(task=key, state='verified_local', summary=record['body'],
                presentation=record['presentation'], externalRequests=0)
