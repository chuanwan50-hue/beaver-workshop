"""Trusted host-only tools. JSON selects a previously approved step and page.

The host supplies an immutable, exact Plan, a Permit and a serializing live
fence. No action creates a grant, selects an arbitrary path or impersonates an
external model. Execution receipts use the same order ledger as send/collect.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import math
import re
import sys

from ledger import Blocked, digest, encode, need
from workbench import opened
import work_channels as channels
import work_flow as flow
import work_orders as orders
import work_origin as origin
import work_policy as policy
import work_receipts as receipts
import work_tool_runtime as runtime
import work_transfer as transfer


@dataclass(frozen=True)
class Plan:
    kind: str
    source: str                 # exact path relative to root, or full public URL
    byte_limit: int             # current available input bytes, from trusted host
    packet_bytes: int           # available reply envelope bytes after transport overhead
    root: str = ''
    sha256: str = ''            # expected raw bytes, mandatory for files
    old: str = ''
    new: str = ''
    timeout: float = 0         # host-selected idle/worker allowance, seconds
    relay: str = ''            # optional exact trusted tunnel IP, never inferred
    attachment: str = ''       # stable host attachment id, if from a message
    sources: tuple = ()        # underlying attempts, checked transitively

    @property
    def material(self):
        return digest(['host-tool-v1', asdict(self)])

    def job(self, step, task, *, depends=()):
        return dict(id=step, member='local', task=task, materials=[self.material], depends=list(depends))

    def validate(self):
        need(self.kind in ('text','image','python','edit','web') and type(self.source) is str
             and self.source.isprintable() and self.source.strip() == self.source and self.source
             and all(type(n) is int and n > 0 for n in (self.byte_limit,self.packet_bytes))
             and type(self.sources) is tuple and all(type(k) is str and k for k in self.sources),
             '工具或本机可用容量不明')
        if self.kind in ('image','python','web'):
            need(type(self.timeout) in (float,int) and math.isfinite(self.timeout)
                 and self.timeout > 0, '没有核定本次工具执行时限')
        if self.kind == 'web':
            need(not self.root and not self.attachment and not self.sources,
                 '公开查询不能夹带文件或本单派生资料')
            runtime.public_url(self.source)
        else:
            need(self.root and re.fullmatch('[a-f0-9]{64}', self.sha256) and not self.relay,
                 '需要具体副本与原始文件摘要')
        need(self.kind=='edit' or not (self.old or self.new), '该步骤不含改写')
        if self.kind == 'python':
            need(not getattr(sys,'frozen',False), '打包环境无已核独立解释器')


@dataclass(frozen=True)
class Permit:
    plan: Plan
    owner: str
    instance: str
    order: str
    epoch: int
    step: str
    version: int
    event: str
    bot: bool = False

    @classmethod
    def bind(cls, ctx, item, step, plan, *, bot=False):
        """Trusted ingress only. Never call with a request-supplied plan or context."""
        owner, event, _ = origin.evidence(ctx)
        row = item['steps'][step]
        need(item['owner']==owner and row['member']=='local' and row['event']==event
             and row['materials']==[plan.material], '本机计划不属于这份原始委托')
        return cls(plan,owner,ctx['instance'],item['id'],item['epoch'],step,row['version'],event,bot)


def _lookup(ctx, req):
    need(type(req) is dict and req.get('action') in ('tool','tool_read')
         and set(req)==({'action','id'} if req['action']=='tool' else {'action','id','page'})
         and type(req['id']) is str and type(req.get('page',1)) is int and req.get('page',1)>0,
         '只允许引用现有本机步骤及页码')
    grant = ctx.get('_tools',{}).get(req['id'])
    need(type(grant) is Permit and type(grant.plan) is Plan and grant.step==req['id']
         and type(grant.bot) is bool and origin.capability(ctx)['autonomous'],
         '缺少本机独立许可、受信来源或停令屏障')
    grant.plan.validate()
    return grant


def _check(s, ctx, g, *, execute=False):
    owner, event, content = origin.evidence(ctx)
    need(owner==g.owner and ctx.get('instance')==g.instance and event==g.event
         and ctx.get('_tools',{}).get(g.step)==g, '登录主体、连接、原件或本机许可已变化')
    origin.check_local(s,ctx)
    book = s['workOrders']
    source = book.get('sources',{}).get(event)
    need(source and source['body']==content and source['turn']==ctx['turn']
         and source['position']==ctx['position'], '本人原件或消息位置不一致')
    p = g.plan
    if p.attachment:
        refs = [a for a in ctx.get('attachments',[]) if type(a) is dict and a.get('id')==p.attachment]
        need(len(refs)==1 and refs[0].get('sha256')==p.sha256, '附件未绑定该原始事件和版本')
    item = orders.get(s,owner,g.order,g.epoch)
    row = item['steps'].get(g.step)
    need(row and row['member']=='local' and row['version']==g.version and row['event']==event
         and row['materials']==[p.material], '原步骤、版本或工具范围已变化')
    if execute:
        for dep in row['depends']:
            current = item['steps'][dep]
            need(current['state']=='received' and current['attempt'] in p.sources,
                 '前序原件尚未收齐或工具计划未绑定当前版本')
    rights = ['read','display']
    if execute:
        rights.append('tool')
        if p.kind in ('web','edit'):
            rights.append('network' if p.kind=='web' else 'write')
    if execute or row['attempt']:
        rights.append('cache')
    for action in rights:
        transfer.guard(s,g.order,owner,g.epoch,action,step=g.step)
        policy.check(s,g.order,'local',action,step=g.step,attempt=row['attempt'],
                     sources=p.sources,bot=g.bot)
    return item,row


def _base(attempt, plan, proof, sha):
    return dict(attempt=attempt, executor='主导本机代办', modelExecuted=False,
                kind=plan.kind, source=plan.attachment or plan.source, original=sha, evidence=proof)


def _pack(base, text, page, pages, start, end):
    return dict(base, page=page, pages=pages, start=start, end=end, text=text)


def _split(text, base, plan):
    # Worst-case count/offset width accounts for all metadata and JSON escaping.
    n = len(text)
    def pack(piece, number):
        return _pack(base,piece,number,n,n,n)
    caps = dict(packetBytes=plan.packet_bytes)
    parts = channels.segments(text,pack,caps,source=plan.material)
    channels.verify_segments(parts,text,pack,source=plan.material)
    return parts


def _existing(s, ctx, g, number):
    _,row = _check(s,ctx,g)
    key = row['attempt']
    need(key,'没有已办理的工具步骤')
    meta = s['workOrders'].get('tools',{}).get(key)
    need(meta and meta['material']==g.plan.material, '缺少原工具调用记录')
    if row['state']!='received':
        # A crash after replace but before receipt is reconciled by state, never by retry.
        result = dict(attempt=key,state=row['state'],resend=False,
                      effect=meta.get('effect','效果待核'))
        if g.plan.kind=='edit':
            current = runtime.sha(runtime.read_file(g.plan))
            result.update(current=current, effect=('与预期新件一致' if current==meta['after'] else
                          '与原件一致' if current==g.plan.sha256 else '内容另有变化'))
        return result
    try:
        record = flow.original(s,ctx,g.order,g.epoch,g.step,g.version)
        base,ends = meta['base'],meta['ends']
    except (KeyError,IndexError,TypeError):
        raise Blocked('原件缺片或页范围不完整，保留原号待核') from None
    need(base['original']==record['sha'] and base['attempt']==key
         and meta.get('manifest')==digest([base,ends]) and number<=len(ends)
         and ends[-1]==len(record['text']), '原始回件或页码不符')
    start,end = (0 if number==1 else ends[number-2]),ends[number-1]
    need(0<=start<end<=len(record['text']), '页面边界不符')
    page = _pack(base,record['text'][start:end],number,len(ends),start,end)
    need(len(encode(page).encode())<=g.plan.packet_bytes, '当前宿主单包余量不足')
    return page


def available(data, ctx):
    """Discover only valid id/kind pairs. No paths, material or portable proof."""
    if not ctx.get('_tools') or not origin.capability(ctx)['autonomous']:
        return []
    result = []
    with opened(data) as w, ctx['_commit_fence'](ctx), w.change(None) as s:
        for step in ctx['_tools']:
            try:
                g = _lookup(ctx,dict(action='tool',id=step))
                _,row = _check(s,ctx,g)
                if g.plan.kind=='image' and sys.platform!='darwin' and not row['attempt']:continue
                if not row['attempt']:
                    _check(s,ctx,g,execute=True)
                result.append(dict(id=step,kind=g.plan.kind,state=row['state']))
            except Blocked:
                continue
    return result


def _route(g):
    return dict(channel='local-host',account=g.owner,model='host-tool/'+g.plan.kind)


def _result(s, ctx, g, key, text, base, parts):
    _,row = _check(s,ctx,g,execute=True)
    need(row['attempt']==key and row['state']=='possible','原工具步骤状态不符')
    book = s['workOrders']
    a = book['attempts'][key]
    for part in parts:
        receipts.record(s,key,dict(attempt=key,member='local',version=g.version,
            request=a['request'],route=_route(g),ref=digest([key,part['number']]),kind='piece',
            index=part['number'],count=len(parts),text=part['content'],sha=base['original']))
    orders.transition(s,key,'received',sha=base['original'],executor='local-host')
    need(receipts.original(s,key)['text']==text,'整份工具原答不一致')
    ends = [part['end'] for part in parts]
    book['tools'][key].update(base=base,ends=ends,manifest=digest([base,ends]),effect='已回读')
    return _existing(s,ctx,g,1)


def _intent_guard(data, state, ctx, plan):
    # Veto only. A positive interpretation never replaces a local tool grant.
    import work_intent as intent
    from switchboard import _rules
    decision = intent.analyze(ctx['text'], _rules(data, state))
    need(decision['kind'] not in ('hold','amend') and
         not decision.get('continuationOnly') and not decision.get('advanceOnly'),
         '当前仅调整原委托或暂停，不新增工具动作')
    if plan.kind == 'web':
        intent.action(decision, 'network')
    if plan.kind in ('edit','python'):
        need('execute' not in decision['restrictions'], '本轮只讨论，不执行或改稿')
        if plan.kind == 'edit':
            need(not {'rewrite','numbers','execute'}.intersection(decision['restrictions']),
                 '仅核对或保留原文，不准写回')
            if decision['kind'] == 'local':
                need(not decision['pending'] and not decision['parts']
                     and not any(r['effect'] in ('confirmation','cost') for r in decision['evidence'])
                     and not any(t in intent.instructions(ctx['text']) for t in ('建议','咨询','预览','等我')),
                     '待本人确认或仅供咨询，保留原件')


def invoke(data, context, request):
    """Entry used by native_bridge. The request cannot grant or extend rights."""
    g = _lookup(context,request)
    ctx,p = context,g.plan
    fence = ctx['_commit_fence']
    key = child = None
    raw = output = diff = None
    proof = {}
    with opened(data) as w, fence(ctx):
        with w.change('本机工具·核对副本和最后授权') as s:
            item,row = _check(s,ctx,g)
            if row['attempt'] or request['action']=='tool_read':
                return _existing(s,ctx,g,request.get('page',1))
            need(p.kind!='image' or sys.platform=='darwin','该平台尚无已核的图片识别执行端')
            _check(s,ctx,g,execute=True)
            _intent_guard(data,s,ctx,p)
            if p.kind!='web':
                raw = runtime.read_file(p)
                need(runtime.sha(raw)==p.sha256,'附件或文件已变，未按旧版本办理')
                if p.kind=='edit':
                    output,diff = runtime.prepare_edit(p,raw)
                elif p.kind=='text':
                    need(raw.decode('utf-8').strip(),'附件没有有效文字')
            action = {'edit':'write','web':'network'}.get(p.kind,'tool')
            envelope = dict(member='local',task=row['task'],material=p.material,
                            version=g.version,action=action,executor='local-host',bot=g.bot)
            op = digest(['tool',g.order,g.epoch,g.step,g.version])
            a = flow.reserve(s,g.owner,item,g.step,op,envelope,
                             policy_claims=dict(action=action,bot=g.bot,sources=list(p.sources)))
            key = a['id']
            receipts.bind(s,key,_route(g))
            policy.possible(s,key,envelope=digest(envelope))
            orders.transition(s,key,'possible',wire=digest(envelope))
            meta = dict(material=p.material,kind=p.kind,executor='local-host')
            if output is not None:
                meta.update(before=p.sha256,after=runtime.sha(output))
            s['workOrders'].setdefault('tools',{})[key] = meta
    # Durable possible() precedes all effects. Drop the writer lock during slow work.
    @contextmanager
    def gate():
        with opened(data) as w, fence(ctx):
            with w.change(None) as s:
                _,current = _check(s,ctx,g,execute=True)
                _intent_guard(data,s,ctx,p)
                need(current['attempt']==key and current['state']=='possible','原工具已变')
            yield
    def check():
        with gate():
            pass
    try:
        if p.kind=='web':
            raw,text,proof = runtime.public_get(p,gate,check)
        elif p.kind in ('image','python'):
            with gate():
                child = runtime.start_worker(p.kind,p.timeout)
            text,proof = runtime.run_worker(child,p,raw,check)
        elif p.kind=='edit':
            text = diff
            proof.update(before=p.sha256,after=runtime.sha(output),readBack=True)
        else:
            text = raw.decode('utf-8')
        proof.update(inputSha256=runtime.sha(raw),inputBytes=len(raw))
        if p.kind=='web' and p.sha256:
            need(p.sha256==proof['inputSha256'],'公开资料与指定版本不符')
        base = _base(key,p,proof,digest(text))
        parts = _split(text,base,p)
        with opened(data) as w, fence(ctx):
            with w.change('本机工具·核实效果与原始回件',key) as s:
                _check(s,ctx,g,execute=True)
                if p.kind=='edit':
                    _intent_guard(data,s,ctx,p)
                    runtime.commit_edit(p,raw,output)
                return _result(s,ctx,g,key,text,base,parts)
    except Exception as exc:
        # State only. No exception detail, tool content, new submission or automatic release.
        with opened(data) as w, w.change('本机工具·保留原号核实效果',key) as s:
            book = s['workOrders']
            if book['attempts'][key]['state']=='possible':
                meta = book['tools'][key]
                if child is not None:
                    meta.update(pid=child.pid,exitCode=child.poll(),
                                effect='进程已退出' if child.poll() is not None else '仍在运行')
                orders.transition(s,key,'unknown',error=type(exc).__name__)
        if isinstance(exc,Blocked):
            raise
        raise Blocked('工具执行中断，已保留原号，请先核对效果') from None
