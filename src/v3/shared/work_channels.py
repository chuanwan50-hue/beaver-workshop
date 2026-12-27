"""Capabilities from the local gateway. Never infer an authorization from its inventory."""
import re
import threading
import time
from collections import Counter
from ledger import Blocked, digest, encode, need


def _text(v):
    return type(v) is str and bool(v) and v.strip()==v and v.isprintable()


def _rows(rows):
    return [r for r in rows if type(r) is dict] if isinstance(rows,(list,tuple)) else []


def _list(v):
    return [k for k in v if _text(k)] if isinstance(v,(list,tuple)) else []


def _positive(row,*names):
    return next((row[k] for k in names if type(row.get(k)) is int and row[k]>0),None)


def _minimum(*values):
    return min((v for v in values if v is not None),default=None)


def discover(models,accounts):
    """Join by provider AND model. A broken account cannot veto an unrelated service."""
    data={}
    models=_rows(models)
    accounts=_rows(accounts)
    by_model=Counter((r['owned_by'],r['id']) for r in models if _text(r.get('owned_by')) and _text(r.get('id')))
    by_pin=Counter((r['provider'],r['pin']) for r in accounts if r.get('on') is True
                   and _text(r.get('provider')) and _text(r.get('pin')))
    for a in accounts:
        provider,user,pin=(a.get(k) for k in ('provider','user','pin'))
        if not all(map(_text,(provider,user,pin))):continue
        available=a.get('on') is True and by_pin[provider,pin]==1 and not (
            a.get('error') or a.get('exhausted') or a.get('available') is False or a.get('connected') is False)
        plan=a.get('plan') if _text(a.get('plan')) else None
        kind=a.get('kind') or a.get('authType') or ('login' if provider=='workbuddy' else 'unknown')
        if not _text(kind):continue
        free=plan=='Free plan' and provider=='workbuddy' and not a.get('paidFallback')
        billing='free' if free else ('plan' if a.get('planOnly') is True and plan else 'metered-or-unknown')
        identity=digest([provider,kind,user,pin])
        allowed=set(_list(a.get('models')))
        for m in models:
            model=m.get('id')
            if not _text(model) or m.get('owned_by')!=provider or by_model[provider,model]!=1:continue
            slug=model.removeprefix(provider+'/')
            if model not in allowed and slug not in allowed:continue
            connected=('/v1/chat/completions' in _list(m.get('native_endpoints')) and
                       m.get('available') is not False and not m.get('error') and a.get('connected') is not False)
            levels=list(dict.fromkeys(v for v in _list(m.get('reasoning_levels')) if v not in ('daily','default')))
            if m.get('allow_default') is not False:levels.append('default')
            key='ch_'+digest([identity,model,plan,billing])
            family=m.get('family') if _text(m.get('family')) else None
            label=m.get('display_name') if _text(m.get('display_name')) else slug
            default=m.get('default_effort')
            if default not in levels:default='default' if 'default' in levels else None
            caps=dict(packetBytes=_minimum(_positive(m,'max_request_bytes','max_body_bytes'),_positive(a,'max_request_bytes','max_body_bytes')),
                      context=_positive(m,'context_length','context_window'),output=_positive(m,'max_output_tokens','max_completion_tokens'),
                      slots=_positive(a,'max_concurrency','concurrency'),modelSlots=_positive(m,'max_concurrency'),
                      idle=_positive(m,'idle_timeout') or _positive(a,'idle_timeout'),
                      replyBytes=_minimum(_positive(m,'max_response_bytes'),_positive(a,'max_response_bytes')),
                      tools=m.get('tool_call') is True,
                      image='image' in _list(m['modalities'].get('input')) if type(m.get('modalities')) is dict else False)
            data[key]=dict(id=key,name=label,model=model,provider=provider,account=identity,kind=kind,
                source=f"{provider} · {kind} · {identity[:8]} · {plan or '套餐待核'}",
                billing=billing,plan=plan,family=family,supports=levels,daily=default,cloud=True,
                connected=connected,active=a.get('on') is True,available=bool(connected and available and levels),
                capabilities=caps)
    return data


def resolve(snapshot,model,effort,member=None,*,authorize=None):
    """Resolve against a trusted fresh snapshot, not routing fields supplied by a tool."""
    models,_,accounts=snapshot
    found=discover(models,accounts)
    choices=[r for r in found.values() if r['available'] and model==r['model'] and effort in r['supports']
             and (r['id']==member if member is not None else r['billing']=='free')]
    need(len(choices)==1,'所选来源、账号、型号或档位缺失、停用或有歧义')
    row=choices[0]
    if authorize is not None:
        import copy
        need(authorize(copy.deepcopy(row)) is True,'本单未获该账号、套餐或费用许可')
    else:
        need(row['billing']=='free','该账号需核本单费用授权，未自动转收费')
    hit=[a for a in _rows(accounts) if a.get('provider')==row['provider'] and a.get('on') is True and
         _text(a.get('user')) and _text(a.get('pin')) and digest([row['provider'],row['kind'],a['user'],a['pin']])==row['account']]
    need(len(hit)==1,'账号归属不明确')
    return row,hit[0]


def effort_for(row,*,explicit=None,personal=None,common='daily',daily=None):
    """An explicit personal 'daily' skips the common override. Unsupported means stop."""
    selected=next((x for x in (explicit,personal,common,'daily') if x is not None))
    chosen=(daily if daily is not None else row.get('daily')) if selected=='daily' else selected
    need(chosen and chosen in row['supports'],'指定档位不受支持，未降档')
    return dict(source=selected,requested=chosen,wire=None if chosen=='default' else chosen,adopted=None)


def packet_body(req):
    """Wire representation is deterministic even when recovering offline or after an account switch."""
    need(set(req)-{'support'}=={'op','index','policy','model','member','effort','role','system','content','routes'}
         and req['policy']=='public-steps-1' and re.fullmatch('bw-[0-9a-f]{36}',req['op'])
         and re.fullmatch('ch_[0-9a-f]{64}',req['member']) and type(req['index']) is int and req['index']>=0
         and _text(req['model']) and _text(req['effort']) and req['effort']!='daily' and req['routes']==[],
         '渠道请求字段不符')
    from collab import public
    public(req['content'])
    need(type(req['system']) is str and req['system'].strip() and '\0' not in req['system'],'协作规则异常')
    wire=dict(model=req['model'],stream=False,messages=[dict(role='system',content=req['system']),
                                                      dict(role='user',content=req['content'])])
    if 'support' in req:
        extra=req['support']
        need(type(extra) is dict,'本机补充材料不符')
        if set(extra)=={'functions'}:
            wire['tools']=extra['functions']
        elif set(extra)=={'png'}:
            need(type(extra['png']) is str and extra['png'].startswith('iVBORw0KGgo'),'仅限获准 PNG 原图')
            wire['messages'][1]['content']=[dict(type='text',text=req['content']),
                dict(type='image_url',image_url=dict(url='data:image/png;base64,'+extra['png']))]
        else:
            need(set(extra)=={'call','text'},'工具回传字段不符')
            from worker_permit import _call
            call_id,_=_call(extra['call'])
            public(extra['text'])
            wire['messages'].extend([dict(role='assistant',content=None,tool_calls=[extra['call']]),
                                    dict(role='tool',tool_call_id=call_id,content=extra['text'])])
    if req['effort']!='default':wire['reasoning_effort']=req['effort']
    return wire


def fits(wire,capabilities,*,count_tokens=None,reserve=0):
    """Include JSON escaping, instructions and output reservation. A byte is a conservative
    estimate for byte-fallback tokenizers only. Inject an exact counter when available."""
    if 'tools' in wire or any(m.get('role')=='tool' for m in wire.get('messages',[])):
        if not capabilities.get('tools'):return False
    if any(type(m.get('content')) is list for m in wire.get('messages',[])):
        if not capabilities.get('image'):return False
    payload=encode(wire).encode()
    cap=capabilities.get('packetBytes')
    if cap and len(payload)>cap:return False
    limit=capabilities.get('output')
    output=wire.get('max_completion_tokens',wire.get('max_tokens',reserve))
    need(type(output) is int and output>=0,'输出预留无效')
    if limit and output>limit:return False
    context=capabilities.get('context')
    if not context:return True
    tokens=count_tokens(wire) if count_tokens else len(payload)
    need(type(tokens) is int and tokens>=0,'模型上下文计量无效')
    return tokens<context and tokens+output<=context


def segments(text,pack,capabilities,*,source,count_tokens=None,reserve=0):
    """Prepare only. Each proposed part must still obtain its own step and permission.
    pack(text, ordinal) returns the FINAL payload including all metadata and instructions."""
    need(type(text) is str and text and _text(source),'缺少材料或原件位置')
    sha=digest(text)
    result=[]
    start=0
    while start<len(text):
        number=len(result)+1
        def ok(end):
            return fits(pack(text[start:end],number),capabilities,count_tokens=count_tokens,reserve=reserve)
        # Exponential search prevents repeatedly encoding an entire large remaining file.
        lo=start
        hi=start+1
        while hi<=len(text) and ok(hi):
            lo=hi
            if hi==len(text):break
            hi=min(len(text),start+(hi-start)*2)
        while lo+1<hi:
            mid=(lo+hi)//2
            if ok(mid):lo=mid
            else:hi=mid
        need(lo>start,'系统指令、引文或附件已占满当前单包，保留原件待重新安排')
        if lo<len(text):
            boundary=text.rfind('\n',start,lo)
            if boundary>=start and ok(boundary+1):lo=boundary+1
        piece=text[start:lo]
        result.append(dict(number=number,start=start,end=lo,source=source,original=sha,content=piece,
                           wire=digest(pack(piece,number)),bytes=len(encode(pack(piece,number)).encode())))
        start=lo
    return result


def verify_segments(parts,original,pack,*,source):
    """Require contiguous ordered coverage before a whole-document review can begin."""
    sha=digest(original)
    offset=0
    for n,p in enumerate(parts,1):
        need(p['number']==n and p['start']==offset and p['end']>offset and p['source']==source and
             p['original']==sha and original[offset:p['end']]==p['content'] and
             digest(pack(p['content'],n))==p['wire'] and len(encode(pack(p['content'],n)).encode())==p['bytes'],'分段缺失、错序或材料已变化')
        offset=p['end']
    need(offset==len(original) and offset>0,'末段缺失')
    return True


def material_plan(req,row,*,source,count_tokens=None,reserve=0):
    """Plan only. Never convert one authorized submission into multiple requests.
    The lead revalidates the individual jobs, order, dependencies and cross-part consistency."""
    need(req['member']==row['id'] and req['model']==row['model'] and req['effort'] in row['supports'],
         '材料与目标型号或档位不符')
    wire=packet_body(req)
    cap=row['capabilities']
    def pack(text,n):
        return dict(wire,messages=[wire['messages'][0],dict(role='user',content=text)])
    parts=segments(req['content'],pack,cap,source=source,count_tokens=count_tokens,reserve=reserve)
    verify_segments(parts,req['content'],pack,source=source)
    return dict(source=source,original=digest(req['content']),member=row['id'],model=row['model'],
                parts=parts,needsWholeReview=len(parts)>1,requiredSubmissions=len(parts))


def bind_parts(plan,requests):
    """Bind separately admitted native step IDs before submission. This does not send."""
    need(len(requests)==len(plan['parts']) and
         len({r['op'] for r in requests})==len(requests),'分段原号重复或未配齐')
    parts=[]
    for p,r in zip(plan['parts'],requests):
        need(r['member']==plan['member'] and r['model']==plan['model'] and
             r['content']==p['content'] and digest(packet_body(r))==p['wire'],'最终分段与已核报文不一致')
        parts.append(dict(p,op=r['op'],request=digest(r)))
    return dict(plan,parts=parts)


def coverage(plan,receipts):
    """Only authenticated complete receipts matching the planned wire cover a part."""
    by_op={}
    for r in receipts:
        if not isinstance(r,dict) or r.get('incomplete') or r.get('unconfirmed'):continue
        proof=r.get('proof') or {}
        if (proof.get('matched') is True and proof.get('model')==plan['model'] and
            proof.get('status')==200 and proof.get('op')==r.get('op') and
            proof.get('response') and proof['response']==r.get('response') and
            r.get('member')==plan['member'] and type(r.get('raw')) is str and r['raw'].strip()):
            need(by_op.setdefault(r['op'],r)==r,'同一原号回件冲突')
    missing=[]
    order=[]
    offset=0
    for n,p in enumerate(plan['parts'],1):
        need(p['number']==n and p['original']==plan['original'] and p['source']==plan['source']
             and p['start']==offset and p['end']==offset+len(p['content']) and p.get('op'),
             '分段未绑定、错序或原件变化')
        offset=p['end']
        r=by_op.get(p['op'])
        if not r or r.get('wire')!=p['wire'] or r.get('hash')!=p['request']:missing.append(n)
        else:order.append(r['op'])
    need(len(plan['parts'])==plan['requiredSubmissions'] and
         digest(''.join(p['content'] for p in plan['parts']))==plan['original'],'原件覆盖范围不完整')
    need(len(set(order))==len(order),'同一原号不能重复充当多个已收段落')
    return dict(missing=missing,orderedOps=order,complete=not missing,needsWholeReview=plan['needsWholeReview'])


class Capacity:
    """One process shares gateway signals across workers. No persistent rights or retry queue."""
    def __init__(self):
        self.changed=threading.Condition()
        self.busy=Counter()
        self.until={}

    def acquire(self,row):
        a=row['account']
        caps=row['capabilities']
        limits=[(a,caps['slots']),(row['id'],caps['modelSlots'])]
        with self.changed:
            while True:
                wait=self.until.get(a,0)-time.monotonic()
                if wait>0:raise Blocked(f'渠道限流，约 {wait:.1f} 秒后可重核未发步骤')
                if all(not cap or self.busy[k]<cap for k,cap in limits):break
                self.changed.wait()
            for k,_ in limits:self.busy[k]+=1
        return (a,row['id'])

    def release(self,keys,delay=None):
        with self.changed:
            if delay is not None:
                self.until[keys[0]]=max(self.until.get(keys[0],0),time.monotonic()+delay)
            for k in keys:self.busy[k]-=1
            self.changed.notify_all()


capacity=Capacity()
