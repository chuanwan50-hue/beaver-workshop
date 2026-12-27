"""Host-private adapter for model-requested, pre-authorized local actions.

Never accept a Binding, a target verifier, a source record or a job from tool
arguments. Only the trusted transport authenticates the requesting model and
makes a separate, metered final handoff. This module sends nothing.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re

from ledger import Blocked, digest, need
from workbench import opened
import switchboard
import work_flow
import work_intent
import work_native
import work_origin
import work_policy
import work_tools
import work_transfer


@dataclass(frozen=True)
class _Binding:
    permit: work_tools.Permit
    job: str
    context: str
    ref: str
    records: object
    target: object
    max_bytes: int
    data: object

    @property
    def name(self):
        p = self.permit
        key = digest(['worker_tool', self.job, self.context, p.order, p.epoch, p.step,
                      p.version, p.plan.material, self.ref, self.max_bytes])
        return 'local_'+p.plan.kind+'_'+key[:32]


def _job(member, job):
    need(type(member) is str and member.strip() and type(job) is dict and
         job.get('member')==member and type(job.get('version')) is int and job['version']>0
         and all(type(job.get(k)) is str and job[k].strip() for k in ('id','op','task')),
         '缺少原搭档工单、步骤、版本或操作号')
    return digest(job)


def _context(ctx):
    need(work_origin.capability(ctx)['autonomous'],'缺少受信本人来源和停令屏障')
    return digest([work_origin.evidence(ctx),ctx['turn'],ctx['instance'],ctx['position']])


def _records(records):
    rows = records() if callable(records) else records
    need(type(rows) is dict,'缺少当前本机来源许可')
    return rows


def _source(b, member):
    p = b.permit
    rows = _records(b.records)
    ref = dict(id=p.plan.material, version=p.version, seal=b.ref)
    # The common provenance checker handles identity, expiry-by-revocation,
    # parent seals and cycles. Reject strings masquerading as recipient lists.
    pending, seen = [ref], set()
    while pending:
        parent = pending.pop()
        need(type(parent) is dict and type(parent.get('id')) is str and
             type(parent.get('version')) is int and parent['version']>0,
             '原工具材料版本不可核对')
        key = parent['id']
        if key in seen:
            continue
        seen.add(key)
        row = rows.get(key)
        need(type(row) is dict and type(row.get('version')) is int and
             all(type(row.get(k,[])) in (list,tuple) and
                 all(type(v) is str and v for v in row.get(k,[]))
                 for k in ('direct','derived','purposes'))
             and type(row.get('parents',[])) in (list,tuple), '来源或目标范围不明')
        pending.extend(row.get('parents',[]))
    need(set(p.plan.sources)<=seen, '缺少原工具各派生来源的接收范围')
    # A text or web body contains original content. A diff includes unchanged
    # source lines as well as the transformed text, so it requires both rights.
    for derived in ([False,True] if p.plan.kind=='edit' else [p.plan.kind not in ('text','web')]):
        work_intent.provenance(rows,[ref],member,purpose='worker_tool',derived=derived)


def bind(ctx, member, job, step, *, records, target=None, max_bytes=None, data=None):
    """Bind already established approvals. This does not grant or persist a right.

    records is a live host mapping or zero-argument resolver. target is a
    host-only verifier for an independently managed job outside work_native.
    Optional data allows specs() to preflight a committed journal snapshot.
    """
    p = work_tools._lookup(ctx,dict(action='tool',id=step))
    owner,event,_ = work_origin.evidence(ctx)
    need((owner,event,ctx['instance'])==(p.owner,p.event,p.instance)
         and (target is None or callable(target)), '原工具与当前委托或接收方不匹配')
    limit = p.plan.packet_bytes if max_bytes is None else max_bytes
    need(type(limit) is int and limit>0,'未核当前回传容量')
    row = _records(records).get(p.plan.material)
    need(type(row) is dict,'未绑定该工具实际输入和本次用途')
    result = _Binding(p,_job(member,job),_context(ctx),digest(row),records,target,limit,
                      Path(data) if data is not None else None)
    _source(result,member)
    return result


def _entries(ctx, member, job):
    key = _job(member,job)
    table = ctx.get('_worker_tools',{})
    need(type(table) is dict,'搭档工具清单不明')
    group = table.get((member,job['id']),())
    if type(group) is _Binding:
        group = (group,)
    need(type(group) in (list,tuple) and all(type(b) is _Binding for b in group),
         '仅接受本机绑定的原工具步骤')
    need(len({b.name for b in group})==len(group), '工具绑定重复')
    return [b for b in group if b.job==key]


def _scope(ctx, member, job, b):
    p = b.permit
    need(_context(ctx)==b.context and _job(member,job)==b.job and
         work_tools._lookup(ctx,dict(action='tool',id=p.step))==p,
         '原上下文、工具或工单已变化')
    _source(b,member)
    if b.target is not None:
        need(b.target(ctx,member,job) is True,'接收工单或转交许可已失效')


def _intent(ctx, member, rules=None):
    decision = work_intent.resolve_names(work_intent.analyze(ctx['text'],rules),[member])
    work_intent.action(decision,'forward')
    work_intent.action(decision,'send')
    need(member not in decision['exclude'] and (not decision['only'] or member in decision['only'])
         and not decision.get('continuationOnly') and not decision.get('advanceOnly'),
         '原文未准向当前搭档交出工具材料')


def _target(s,ctx,member,job,b,planning):
    entry = work_native.link(s,ctx,ctx['turn'])
    if not entry:
        need(b.target is not None, '本机未找到可核原搭档工单')
        return
    owner = work_origin.identity(ctx)
    need(not entry.get('operation'),'临时讨论不包含本机工具或附件转交授权')
    need(not entry.get('finished') and entry['owner']==owner and entry['turn']==ctx['turn'],
         '原搭档工单已结束或归属变化')
    ref = entry['ops'].get(job['op'])
    a = s['workOrders']['attempts'].get(ref)
    expected = ('reserved','possible','accepted') if planning else ('possible','accepted')
    need(a and a['owner']==owner and a['epoch']==entry['epoch'] and a['order']==entry['order']
         and a['step']==job['id'] and a['member']==member and a['version']==job['version']
         and a['op']==job['op'] and a['state'] in expected,'未找到本次目标的有效原尝试')
    if not planning and s.get('hostLead'):
        # Tool execution is a new effect. A native authorization may have
        # been replaced while the provider was generating its request.
        grant=switchboard._grant(s,ctx,ctx['turn'])[1]
        sent=s.get('nativeSent',{}).get(digest([entry['key'],job['id'],job['version']]))
        chat=s.get('chats',{}).get(digest(ctx['origin']))
        need(grant and grant.get('forward') and sent and sent['grant']==digest(grant)
             and sent['attempt']==ref and not s['nativeTurns'][entry['key']].get('paused')
             and (not chat or {'read','send','forward'}<=set(chat['rights'])),
             '目标工单已暂停或转交许可已变')
    for right in ('send','forward'):
        item = work_transfer.guard(s,entry['order'],owner,entry['epoch'],right,step=job['id'])
        row = item['steps'][job['id']]
        need(row['attempt']==ref and row['member']==member and row['version']==job['version']
             and row['task']==job['task'] and a['request']==digest([job['task'],row['materials']]),
             '目标工单的原题、成员、材料或版本已变化')
        work_policy.check(s,entry['order'],member,right,step=job['id'],attempt=ref,
                          bot=bool(entry.get('operation')))


def _live(s,data,ctx,member,job,b,*,planning=False):
    need(any(x is b for x in _entries(ctx,member,job)),'原工具绑定已撤销或被替换')
    need(b.data is None or b.data==data,'本机办理目录变化')
    _scope(ctx,member,job,b)
    need(switchboard.alive(s),'工坊已退出')
    _intent(ctx,member,switchboard._rules(data,s))
    p = b.permit
    _,row = work_tools._check(s,ctx,p,execute=True)
    work_tools._intent_guard(data,s,ctx,p.plan)
    work_transfer.guard(s,p.order,p.owner,p.epoch,'forward',step=p.step)
    work_policy.check(s,p.order,'local','forward',step=p.step,attempt=row['attempt'],
                      sources=p.plan.sources,bot=p.bot)
    _target(s,ctx,member,job,b,planning)
    return row


def _snapshot(data):
    # Caller holds the sole journal writer at the effect boundary. Do not
    # recursively acquire that lock or open a second mutable journal here.
    return switchboard._read(data/'journal'/'core.db','SELECT body FROM state WHERE id=1')


def specs(ctx, member, job):
    """Return OpenAI function schemas. Their names confer no authority."""
    if not ctx.get('_worker_tools'):
        return []
    result = []
    for b in _entries(ctx,member,job):
        try:
            if b.data is not None:
                state = _snapshot(b.data)
                row = _live(state,b.data,ctx,member,job,b,planning=True)
                need(row['state'] in ('ready','received'), '本机步骤未决，请核对原号')
            else:
                need(b.target is not None,'须指定已提交的本机账本或当前目标核验器')
                _scope(ctx,member,job,b)
                _intent(ctx,member)
        except (Blocked,OSError,KeyError,TypeError):
            continue
        describe = dict(text='读取已选文字原件',image='识别已选图片文字',python='运行已核准的计算副本',
                        web='读取已核准的公开页面',edit='在已核准副本执行指定修改')
        result.append(dict(type='function',function=dict(name=b.name,
                      description=describe[b.permit.plan.kind]+'。本机限定步骤，无需参数。',
                      parameters=dict(type='object',properties={},required=[],additionalProperties=False))))
    return result


def _call(call):
    need(type(call) is dict and set(call)=={'id','type','function'} and call['type']=='function'
         and type(call['id']) is str and call['id'].strip()==call['id'] and call['id']
         and call['id'].isprintable(),'缺少可核的函数调用原号')
    fn = call['function']
    need(type(fn) is dict and set(fn)=={'name','arguments'} and type(fn['name']) is str
         and type(fn['arguments']) is str and re.fullmatch(r'[ \r\n\t]*\{[ \r\n\t]*\}[ \r\n\t]*',fn['arguments']),
         '仅准已登记的无参数函数，不能补填材料或操作')
    return call['id'],fn['name']


def execute(data,ctx,member,job,call):
    """Run at most the bound tool, returning local evidence and one complete body."""
    call_id,name = _call(call)
    matches = [x for x in _entries(ctx,member,job) if x.name==name]
    need(len(matches)==1,'调用不属于当前搭档、原工单或已登记工具')
    b = matches[0]
    p = b.permit
    data = Path(data)
    need(b.data is None or b.data==data,'本机办理目录变化')
    need((data/'journal'/'core.db').is_file(),'缺少原本机工单账本')
    _scope(ctx,member,job,b)
    fence = ctx['_commit_fence']

    @contextmanager
    def checked(_):
        # work_tools enters its fence under the single writer before every
        # process launch, network operation, local commit and result receipt.
        with fence(ctx):
            _live(_snapshot(data),data,ctx,member,job,b)
            yield

    local = dict(ctx,_commit_fence=checked)
    try:
        page = work_tools.invoke(data,local,dict(action='tool',id=p.step))
    except Blocked:
        raise
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):
        raise Blocked('工具执行失败，请在本机查原号，不自动重试') from None
    with opened(data) as w, fence(ctx), w.change(None) as s:
        row = _live(s,data,ctx,member,job,b)
        text = page.get('text')
        need(page.get('pages')==page.get('page')==1 and type(text) is str and text.strip()
             and len(text.encode())<=b.max_bytes,'工具原答未收齐或超过本次回传容量，禁止截断')
        need(row['state']=='received' and page.get('attempt')==row['attempt']
             and page.get('kind')==p.plan.kind and not page.get('modelExecuted',True),
             '该回件不属于原工具或实际执行端')
        original = work_flow.original(s,ctx,p.order,p.epoch,p.step,p.version)
        need(original['text']==text and original['sha']==page.get('original')==digest(text),
             '回件正文与本机原件不一致')
        work_intent.public(text)
        return dict(id=call_id,name=name,kind=p.plan.kind,text=text,step=p.step,
                    attempt=row['attempt'],sha=original['sha'],executor=page['executor'],
                    modelExecuted=False,member=member,op=job['op'],version=job['version'])


def continuation(task,job,call,receipt):
    from host_lead import _op
    from ledger import encode
    need(job['version']==1 and receipt['id']==call['id'] and receipt['op']==job['op']
         and receipt['member']==job['member'] and receipt['sha']==digest(receipt['text']),
         '工具回件不属于本次调用')
    feedback='根据本次工具原答核对原题'
    body=encode(dict(task=job['task'],draft=encode(call),feedback=feedback))
    return dict(id=job['id'],member=job['member'],version=2,op=_op(task['key'],job['id'],2),
                task=body,original=job['task'],draft=encode(call),feedback=feedback,
                role='工具续答',toolReply=receipt)


def _return(data,ctx,job):
    import host_lead
    s=_snapshot(data)
    member=job['member']
    key=host_lead._key(ctx,ctx['turn'])
    task=s['hostLead'][key]
    host_lead._review(task)
    receipt=job['toolReply']
    prev=[p for p in task['steps'] if p['job']['op']==receipt['op']]
    need(len(prev)==1 and prev[0]['status']=='received','未核实原模型请求')
    part=prev[0]
    initial=part['job']
    call=part['result']['function']
    need(part['result']['localReceipt']==receipt and continuation(task,initial,call,receipt)==job,
         '回传内容或函数号与原件不符')
    selected=[x for x in _entries(ctx,member,initial) if x.name==receipt['name']]
    need(len(selected)==1 and selected[0].data==data,'缺少当前工具绑定')
    b=selected[0]
    _scope(ctx,member,initial,b)
    _intent(ctx,member,switchboard._rules(data,s))
    live=work_native.link(s,ctx,ctx['turn'])
    need(live and not live.get('finished') and not live.get('operation'),'目标委托不可续办')
    old=live['ops'][initial['op']]
    for right in ('read','forward'):
        work_transfer.guard(s,live['order'],live['owner'],live['epoch'],right,step=job['id'])
        work_policy.check(s,live['order'],member,right,step=job['id'],attempt=old)
    p=b.permit
    _,row=work_tools._check(s,ctx,p,execute=True)
    work_tools._intent_guard(data,s,ctx,p.plan)
    work_transfer.guard(s,p.order,p.owner,p.epoch,'forward',step=p.step)
    work_policy.check(s,p.order,'local','forward',step=p.step,attempt=row['attempt'],sources=p.plan.sources,bot=p.bot)
    raw=work_flow.original(s,ctx,p.order,p.epoch,p.step,p.version)
    need(row['attempt']==receipt['attempt'] and raw['text']==receipt['text'] and raw['sha']==receipt['sha']
         and len(raw['text'].encode())<=b.max_bytes,'工具结果已撤回、变更或超出许可')
    work_intent.public(raw['text'])  # validate without trimming the original
    return dict(call=call,text=raw['text'])


def support(data,ctx,job,plan):
    """No wire field supplies a file, function, destination or result."""
    if not ctx.get('_worker_tools') and not job.get('toolReply'):return None
    member=job['member']
    if job.get('toolReply'):
        need(plan.get('forward') and not plan.get('once'),'工具回件未获转交许可')
        return _return(data,ctx,job)
    entries=_entries(ctx,member,job)
    if not entries:return None
    need(plan.get('forward') and not plan.get('once') and job['version']==1 and
         all(b.data==data and b.target is None for b in entries),'原任务未核准工具或附件范围')
    schemas=specs(ctx,member,job)
    need(schemas and len(schemas)==len(entries),'工具或附件许可已变化')
    images=ctx.get('_worker_images',())
    selected=[b for b in entries if b.name in images]
    if not selected:
        import sys
        need(sys.platform=='darwin' or all(b.permit.plan.kind!='image' for b in entries),
             '此端没有已核实的本机识图工具')
        return dict(functions=schemas)
    import base64
    import work_tool_runtime as runtime
    need(len(selected)==len(entries)==1,'原图与工具须分别核准交出')
    b=selected[0]
    _live(_snapshot(data),data,ctx,member,job,b,planning=True)
    p=b.permit.plan
    need(p.kind=='image' and p.attachment and not p.sources,'仅可转交已登记的原始图片')
    work_intent.provenance(_records(b.records),[dict(id=p.material,version=b.permit.version,seal=b.ref)],
                           member,purpose='worker_image',derived=False)
    raw=runtime.read_file(p)
    need(runtime.sha(raw)==p.sha256 and raw.startswith(b'\x89PNG\r\n\x1a\n'),'图片原件或类型不符')
    return dict(png=base64.b64encode(raw).decode('ascii'))
