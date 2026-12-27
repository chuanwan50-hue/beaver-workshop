"""Local gateway transport. Only the journal owner may cross the handoff boundary."""
import datetime,http.client,json,math,os,re,sqlite3,time,urllib.parse
from pathlib import Path
from ledger import need,digest,encode,Blocked
from teamwork import MODELS,expected,run_one
import work_channels as channels


def reply_capacity(folder, caps=None):
    # Leave space for the JSON parser, the journal snapshot, previous state and concurrent workers.
    import shutil
    caps=caps or {}
    if os.name=='nt':
        import ctypes
        stats=(ctypes.c_ulonglong*8)()
        stats[0]=ctypes.sizeof(stats)
        need(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stats)),'无法核实内存余量')
        memory=stats[2]
    elif os.sys.platform=='darwin':
        import ctypes as ct
        # Darwin HOST_VM_INFO64 begins with free, active and inactive page counts.
        # Use free plus reclaimable inactive pages, never total installed memory.
        lib=ct.CDLL(None)
        counts=(ct.c_uint32*64)()
        size=ct.c_uint32(len(counts))
        host=lib.mach_host_self()
        try:
            need(lib.host_statistics64(host,4,counts,ct.byref(size))==0 and size.value>=3,
                 '未核实本机可回收内存')
            memory=(counts[0]+counts[2])*os.sysconf('SC_PAGE_SIZE')
        finally:
            lib.mach_port_deallocate(ct.c_uint32.in_dll(lib,'mach_task_self_'),host)
    else:
        memory=os.sysconf('SC_PAGE_SIZE')*os.sysconf('SC_AVPHYS_PAGES')
    import threading
    workers=max(threading.active_count(),1)
    room=min(memory//(32*workers),shutil.disk_usage(folder).free//(16*workers))
    if caps.get('replyBytes'):room=min(room,caps['replyBytes'])
    need(room>0,'本机没有足够的回件空间')
    return room


def bounded(response,limit,raw):
    size=getattr(response,'length',None)
    need(size is None or 0<=size<=limit,'回件超过当前可用容量，请按原号核对')
    read=getattr(response,'read1',None)
    if not read:
        data=response.read(limit+1)
        need(len(data)<=limit,'回件超过当前可用容量，请按原号核对')
        raw.extend(data)
    while read:
        block=read(min(65536,limit+1-len(raw)))
        if not block:break
        need(len(raw)+len(block)<=limit,'回件超过当前可用容量，请按原号核对')
        raw.extend(block)
    if getattr(response,'length',None):raise http.client.IncompleteRead(b'',response.length)
    return raw


def get(endpoint):
    conn=http.client.HTTPConnection('127.0.0.1',3425,timeout=8)
    try:
        conn.request('GET','/v1/'+endpoint)
        r=conn.getresponse()
        need(r.status==200,'本机喜鹊暂不可核对')
        return json.loads(bounded(r,reply_capacity(Path(__file__).parent),bytearray()))
    finally:conn.close()


def quota():
    """Optional local telemetry. Never start a CLI, refresh remotely or probe the model."""
    try:
        rows=get('magpie/quotas')['data']
        return rows if type(rows) is list else []
    except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException):return []


def inventory():
    models=get('models')['data']
    need(type(models) is list,'本机型号列表不完整')
    try:
        accounts=get('magpie/accounts?models=1')['data']
        need(type(accounts) is list,'本机账号列表不完整')
    except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException):
        accounts=[]
        for provider in sorted({m['owned_by'] for m in models if isinstance(m,dict) and channels._text(m.get('owned_by'))}):
            try:
                rows=get('magpie/accounts?models=1&provider='+urllib.parse.quote(provider,safe=''))['data']
                accounts.extend(a for a in channels._rows(rows) if a.get('provider')==provider)
            except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException):continue
    return models,[],accounts


def snapshot():
    models,_,accounts=inventory()
    return models,quota(),accounts


def _balance(amounts,a):
    # Never use a stale, missing, zero or low reading as a substitute for service status.
    try:
        q,=[r for r in channels._rows(amounts) if r.get('provider')==a['provider'] and r.get('user')==a['user']
            and r.get('plan')==a.get('plan') and not r.get('error')]
        w,=[v for v in q['windows'] if v.get('name')=='Total credits']
        left=w['limit']-w.get('amount',0)
        when=datetime.datetime.fromisoformat(q['readAt'].replace('Z','+00:00')).timestamp()
        if math.isfinite(left) and math.isfinite(when):return left,when
    except (KeyError,TypeError,ValueError,OverflowError,AttributeError,OSError):pass
    return None,None


def route(required=MODELS,effort='high',snapshot_data=None,*,member=None,authorize=None):
    """Old tuple API, now using one unambiguous account and only the requested level."""
    data=snapshot_data if snapshot_data is not None else snapshot()
    need(required,'未指定型号')
    matches=[channels.resolve(data,m,effort,member,authorize=authorize) for m in required]
    need(len({r['account'] for r,_ in matches})==1,'旧批次需核同一账号')
    a=matches[0][1]
    left,when=_balance(data[1],a)
    return left,a['pin'],a['user'],when

def body(req):
    if 'policy' in req:
        from collab import body as public_body
        return public_body(req)
    need(set(req)=={'op','index','material','previous'} and re.fullmatch(r'bw-[0-9a-f]{36}',req['op']),'无效工单')
    i=req['index'];m=req['material']
    need(type(i) is int and i in (0,1),'不支持此角色')
    is_sum=m.get('kind')=='sum'
    if is_sum:
        nums=m['rows']
        need(type(nums) is list and 2<=len(nums)<=20 and m==dict(label='合计',kind='sum',rows=nums),'仅支持整数合计')
    else:
        need(set(m)=={'label','offers'} and m['label']=='报价' and len(m['offers'])==2 and all(set(v)=={'goods','shipping'} for v in m['offers']),'仅支持整数报价')
        nums=[v[k] for v in m['offers'] for k in ('goods','shipping')]
    need(all(type(x) is int and 0<=x<=999999 for x in nums),'仅支持已约定的合成整数')
    need(encode(req['previous'])==encode(expected(m,0) if i else None),'前一步还没有核过')
    what=('按顺序逐个累加，只回键 partials 对应每步累计值的整数数组' if is_sum else '每份货款加另付运费，只回键 totals 对应按原顺序的两个到手总价整数数组')
    if i:
        what=('逆序复算，只回 total 整数和、count 整数个数' if is_sum else '从原报价复算。只回 totals 两个到手价的整数数组、difference 整数绝对差和 best 较低价序号整数，同价为0，第一份为1，第二份为2')+'。核对已验的分项数据 '+encode(req['previous'])
    prompt='只算合成数字，不用工具、不联网不转交。输出一个严格 JSON 对象，不解释。'+what+'。原题 '+encode(m)
    return dict(model=MODELS[i],messages=[dict(role='user',content=prompt)],reasoning_effort='high',max_tokens=2400,stream=False)

def usage(op):
    need(type(op) is str and op.strip()==op and op and op.isprintable(),'原号无效')
    # Page by actual results. Never mistake an incomplete index for proof of non-delivery.
    rows=[]
    while True:
        query='magpie/usage/requests?period=all&q='+urllib.parse.quote(op,safe='')+'&limit=100'
        if rows:query+='&offset='+str(len(rows))
        page=get(query)
        batch=page['rows']
        need(type(batch) is list and not any(r in rows for r in batch),'用量分页重复，原号待核')
        rows.extend(batch)
        if len(rows)>=page.get('total',len(rows)):break
        need(batch,'原单记录不完整')
    return [r for r in rows if r.get('session')==op]


def settle(rows,op,model,user,response,effort='high',*,provider='workbuddy'):
    need(bool(rows) and all(r.get('provider')==provider and r.get('providerAccount')==user and r.get('req')==model
        and not r.get('swapped') and (effort=='default' or r.get('effort')==effort) and r.get('session')==op
        for r in rows),'账号、型号或档位不同，保留原件')
    hit,=[r for r in rows if r['status']==200 and not r.get('handed_on')]
    need(effort=='default' or hit.get('adopted_effort') in (None,effort),'服务实际采纳的档位与请求不符')
    need(all(r is hit or r['status']!=200 and r.get('handed_on') for r in rows)
         and hit.get('served') in (model,model.removeprefix(provider+'/')) and response and hit.get('response_id')==response
         and all(r.get('rid') and type(r.get('credits')) in (int,float) and math.isfinite(r['credits']) and r['credits']>=0 for r in rows)
         and len({r['rid'] for r in rows})==len(rows)==int(hit.get('tries') or 1),'原单或积分未核清')
    return dict(op=op,model=model,response=response,effort=effort,matched=True,status=200,
                provider=provider,identity=digest(user),served=hit['served'],wire=None if effort=='default' else effort,
                gatewayEffort=hit.get('effort'),adopted=hit.get('adopted_effort'),
                credits=round(sum(r['credits'] for r in rows),8),records=[{k:r.get(k) for k in ('rid','status','in','out','credits','tries','handed_on')} for r in rows])


class Unavailable(Blocked):
    """This local attempt cannot proceed. No submit capability has been issued."""
    def __init__(self,reason,req,post,proposal=None):
        super().__init__(reason)
        self.ticket=dict(hash=digest(req),wire=digest(post),member=req['member'],at=time.time(),
                         localOnly=True)
        if proposal is not None:self.ticket['materialPlan']=proposal


class Sender:
    def __init__(self,folder,preflight=None,*,authorize=None):
        self.folder=Path(folder)
        self.preflight=preflight
        self.authorize=authorize
        self.http=self.db=self.slot=self.row=self.ready=None

    def prepare(self,req):
        need(self.db is None and not getattr(self,'prepared',None),'同一传输对象不可重领')
        self.req=req
        self.post=body(req)
        from workbench import canonical
        canonical(self.folder)
        path=canonical(self.folder/'free-operations.db')
        need(not path.exists() or (path.is_file() and path.stat().st_nlink==1),'用量库不可核对')
        self.db=sqlite3.connect(path,timeout=2)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS ops(op TEXT PRIMARY KEY, sig TEXT, receipt TEXT)')
        need(not self.db.execute('SELECT 1 FROM ops WHERE op=?',(req['op'],)).fetchone() and not usage(req['op']),'原操作已登记，仅查原号')
        if req.get('routes') and not self.preflight:
            self.preflight=snapshot()
            for member in req['routes']:route([member['model']],member['effort'],self.preflight)
        if 'member' in req:
            data=self.preflight if self.preflight is not None else snapshot()
            try:
                self.row,a=channels.resolve(data,req['model'],req['effort'],req['member'],authorize=self.authorize)
            except Blocked as exc:
                raise Unavailable(str(exc),req,self.post) from exc
            self.pin,self.user=a['pin'],a['user']
            left,when=_balance(data[1],a)
            if not channels.fits(self.post,self.row['capabilities']):
                if req.get('support'):
                    raise Unavailable('所选型号未声明所需能力或当前容量不足，未发送材料',req,self.post)
                try:
                    proposal=channels.material_plan(req,self.row,source=req['op'])
                except Blocked as exc:
                    raise Unavailable(str(exc),req,self.post) from exc
                # Keep offsets and exact draft digest, never a second copy of private input.
                for part in proposal['parts']:part.pop('content')
                raise Unavailable('最终包装超出本型号单包，已保留原件和分段范围。请逐段核权。',req,self.post,proposal)
        else:
            left,self.pin,self.user,when=route([self.post['model']] if 'policy' in req else MODELS,self.post['reasoning_effort'],self.preflight)
        self.ticket=dict(hash=digest(req),at=time.time(),remaining=left,balanceAt=when,account=digest(self.pin),identity=digest(self.user),wire=digest(self.post))
        if self.row:self.ticket.update(member=req['member'],provider=self.row['provider'],billing=self.row['billing'])
        # A durable preflight row is consumed in the SAME transaction that
        # inserts the only outbound operation. It can instead be fenced after a crash.
        from switchboard import _birth
        import uuid
        permit=uuid.uuid4().hex
        self.ticket.update(permit=permit, pid=os.getpid(), birth=_birth(os.getpid()))
        self.prepared=digest(self.ticket)
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS preflight(permit TEXT PRIMARY KEY, op TEXT, seal TEXT, state TEXT)')
            self.db.execute("INSERT INTO preflight VALUES(?,?,?,'ready')",(permit,req['op'],self.prepared))
        return self.ticket

    def detach(self):
        # The sending worker reopens its connection. Do not hold one descriptor per queued job.
        if self.db:
            self.db.close()
            self.db=None

    def _attach(self):
        if self.db is None:
            from workbench import canonical
            path=canonical(self.folder/'free-operations.db')
            need(path.is_file() and path.stat().st_nlink==1,'原单传输登记不可核实')
            self.db=sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=2)
            self.db.execute('PRAGMA synchronous=FULL')

    def precommit(self,req,ticket):
        self.ready=None
        need(not ticket.get('localOnly') and digest(req)==ticket['hash'] and getattr(self,'prepared',None)==digest(ticket) and digest(self.post)==ticket['wire'],
             '工单或最终报文已变化')
        # Do not hold the final owner lock while waiting for a provider slot or looking up an account.
        if self.row:
            if self.slot is None:self.slot=channels.capacity.acquire(self.row)
            row,a=channels.resolve(inventory(),req['model'],req['effort'],req['member'],authorize=self.authorize)
            need(a['pin']==self.pin and a['user']==self.user and row['account']==self.row['account'] and
                 channels.fits(self.post,row['capabilities']) and row['capabilities']['slots']==self.row['capabilities']['slots']
                 and row['capabilities']['modelSlots']==self.row['capabilities']['modelSlots'],'接收方或容量变化，需重新预检')
        else:
            current=get('magpie/accounts?models=1&provider=workbuddy')['data']
            active=[a for a in channels._rows(current) if a.get('provider')=='workbuddy' and a.get('on') is True and a.get('pin')==self.pin]
            need(len(active)==1 and active[0].get('plan')=='Free plan' and not active[0].get('paidFallback')
                 and active[0].get('user')==self.user and not active[0].get('error') and not active[0].get('exhausted')
                 and self.post['model'].removeprefix('workbuddy/') in active[0].get('models',[]),'免费套餐或接收账号变化，停止发送')
        self.ready=(digest(req),digest(ticket),digest(self.post),digest([self.pin,self.user]))

    def submit(self,req,ticket):
        need(not ticket.get('localOnly'),'未取得实际提交资格')
        if not self.ready:
            need(not self.row,'须在最终独占前完成渠道复核')
            self.precommit(req,ticket)
        need(self.ready==(digest(req),digest(ticket),digest(self.post),digest([self.pin,self.user])),'实际请求或预检已变化')
        if self.row:
            # Re-resolve the exact account at the handoff. Already holding the
            # capacity slot, so this cannot wait for another worker's slot.
            self.precommit(req,ticket)
        self.ready=None
        self._attach()
        with self.db:
            n=self.db.execute("UPDATE preflight SET state='sent' WHERE permit=? AND op=? AND seal=? AND state='ready'",
                              (ticket['permit'],req['op'],digest(ticket))).rowcount
            need(n==1,'旧预检已失效或可能交出，只查原号')
            self.db.execute('INSERT INTO ops VALUES(?,?,NULL)',(req['op'],ticket['hash']))
        self.http=http.client.HTTPConnection('127.0.0.1',3425,timeout=6)
        headers={'Content-Type':'application/json','Authorization':'Bearer magpie','X-Magpie-Session':req['op'],'X-Magpie-Account':urllib.parse.quote(self.pin,safe='/@.-_')}
        self.http.request('POST','/v1/chat/completions',body=encode(self.post).encode(),headers=headers)
        # Socket timeout applies to inactivity, never total running time.
        self.http.sock.settimeout(self._idle())

    def _idle(self):
        import socket
        declared=(self.row or {}).get('capabilities',{}).get('idle')
        if declared:return declared
        if socket.getdefaulttimeout() is not None:return socket.getdefaulttimeout()
        # Only a no-progress timeout, never a deadline for an active stream.
        return 135

    def _release(self,delay=None):
        if self.slot:
            channels.capacity.release(self.slot,delay)
            self.slot=None

    def collect(self):
        op=self.req['op'];model=self.post['model']
        result=dict(op=op,hash=self.ticket['hash'],unconfirmed=True,status=None)
        try:
            r=self.http.getresponse()
            result['status']=r.status
            if r.status==429:
                retry=getattr(r,'getheader',lambda k:None)('Retry-After')
                if retry and str(retry).isdigit():
                    result['retryAfter']=int(retry)
                    self._release(result['retryAfter'])
            if r.status!=200:
                self.save(result)
                return result
            raw=bytearray()
            try:
                bounded(r,reply_capacity(self.folder,(self.row or {}).get('capabilities')),raw)
                v=json.loads(raw)
                one,=v['choices'];msg=one['message']
                text=msg.get('content')
                valid=(msg.get('role')=='assistant' and not msg.get('tool_calls') and one.get('finish_reason')=='stop'
                       and v.get('model')==model and type(v.get('id')) is str and v['id'] and type(text) is str and text.strip())
                if msg.get('tool_calls') and self.post.get('tools'):
                    from worker_permit import _call
                    need(msg.get('role')=='assistant' and one.get('finish_reason')=='tool_calls'
                         and v.get('model')==model and type(v.get('id')) is str and v['id']
                         and type(msg['tool_calls']) is list and len(msg['tool_calls'])==1,
                         '本步只接受一个已绑定的完整函数请求')
                    call=msg['tool_calls'][0]
                    _,name=_call(call)
                    need(name in [t['function']['name'] for t in self.post['tools']],'渠道请求了未授权的函数')
                    result=dict(op=op,hash=self.ticket['hash'],response=v['id'],raw=encode(call),function=call,proof=None)
                elif valid and not self.post.get('tools'):
                    result=dict(op=op,hash=self.ticket['hash'],response=v['id'],raw=text,proof=None)
                else:
                    result.update(incomplete=True,partial=text if type(text) is str else '',response=v.get('id'),
                                  returnedModel=v.get('model'),finish=one.get('finish_reason'))
            except Blocked as exc:
                result.update(incomplete=True,reason=str(exc),bytes=len(raw))
            except (ValueError,OSError,http.client.HTTPException,KeyError,TypeError,AttributeError) as exc:
                import base64
                if isinstance(exc,http.client.IncompleteRead):raw.extend(exc.partial)
                result.update(incomplete=True,fragment=base64.b64encode(raw).decode(),bytes=len(raw))
            self.save(result)
            return result
        finally:self._release()

    def recover(self,req,ticket):
        from workbench import canonical
        from collab import body as public_body
        op=req['op'];wire=public_body(req,historical=True) if 'policy' in req else body(req)
        model=wire['model']
        provider=ticket.get('provider','workbuddy')
        if 'member' in req:
            need(ticket.get('member')==req['member'] and provider,'原号渠道归属不符')
        need(digest(req)==ticket['hash'] and digest(wire)==ticket['wire'],'原单或材料已变化')
        path=canonical(self.folder/'free-operations.db')
        need(path.is_file() and path.stat().st_nlink==1,'原用量库不可核对')
        self.db=sqlite3.connect(path,timeout=2)
        row=self.db.execute('SELECT receipt FROM ops WHERE op=? AND sig=?',(op,ticket['hash'])).fetchone()
        if not row:
            need(not self.db.execute('SELECT 1 FROM ops WHERE op=?',(op,)).fetchone(),'原号材料不符')
            if not usage(op):
                from switchboard import _birth
                if ticket.get('permit') and ticket.get('birth') and _birth(ticket['pid'])!=ticket['birth']:
                    # A missing lookup is never sufficient. Revoke the exact durable
                    # preflight and prove that no operation was committed under this ID.
                    with self.db:
                        n=self.db.execute("UPDATE preflight SET state='fenced' WHERE permit=? AND op=? AND seal=? "
                            "AND state IN ('ready','fenced') AND NOT EXISTS(SELECT 1 FROM ops WHERE op=?)",
                            (ticket['permit'],op,digest(ticket),op)).rowcount
                    if n==1:
                        return dict(op=op,hash=ticket['hash'],unsentFence=digest([op,digest(ticket),'fenced']))
                return dict(op=op,hash=ticket['hash'],missing=True)
            row=(None,)
        if not row[0]:
            # The gateway exposes usage, not a downloadable response body.
            rows=usage(op)
            if not rows:return None
            user=rows[0].get('providerAccount')
            need(user and digest(user)==ticket['identity'],'原单账号有变化')
            if not any(r.get('status')==200 for r in rows):
                if not all(r.get('status')==429 and r.get('req')==model and r.get('provider')==provider
                           and r.get('session')==op and r.get('providerAccount')==user and not r.get('swapped')
                           and r.get('rid') for r in rows):return None
                last=[r for r in rows if not r.get('handed_on')]
                if len(last)!=1 or len(set(r['rid'] for r in rows))!=len(rows) or int(last[0].get('tries') or 1)!=len(rows):return None
                return dict(op=op,hash=ticket['hash'],failure=dict(status=429,records=len(rows),
                       requested=req.get('effort','high'),gateway=last[0].get('effort'),settled=False))
            hit,=[r for r in rows if r.get('status')==200]
            bill=settle(rows,op,model,user,hit['response_id'],req.get('effort','high'),provider=provider)
            return dict(op=op,hash=ticket['hash'],billOnly=bill)
        result=json.loads(row[0])
        need(result['op']==op and result['hash']==ticket['hash'],'原单证据不一致')
        if 'member' in req:
            result.update(member=req['member'],wire=ticket['wire'])
        if result.get('unconfirmed'):
            # Keep truncated/partial evidence separate from usable originals, even after a bill arrives.
            rows=usage(op)
            if result.get('status')==429 and rows and all(
                    r.get('status')==429 and r.get('session')==op and r.get('provider')==provider and
                    r.get('req')==model and not r.get('swapped') and r.get('rid') and
                    digest(r.get('providerAccount'))==ticket['identity'] for r in rows):
                last=[r for r in rows if not r.get('handed_on')]
                if len(last)==1 and len(set(r['rid'] for r in rows))==len(rows)==int(last[0].get('tries') or 1):
                    result['failure']=dict(status=429,records=len(rows),requested=req.get('effort','high'),
                                           gateway=last[0].get('effort'),settled=False)
            if rows and any(r.get('status')==200 for r in rows):
                user=rows[0].get('providerAccount')
                need(user and digest(user)==ticket['identity'],'实际账号与授权不符')
                hit,=[r for r in rows if r.get('status')==200]
                result['billOnly']=settle(rows,op,model,user,hit['response_id'],req.get('effort','high'),provider=provider)
                self.save(result)
            return result
        if not result['proof']:
            rows=usage(op)
            if not rows or not any(x.get('status')==200 for x in rows):return result
            user=rows[0].get('providerAccount')
            need(user and digest(user)==ticket['identity'],'实际账号与授权不符')
            if max(int(x.get('tries') or 1) for x in rows)>len(rows):return result
            result['proof']=settle(rows,op,model,user,result['response'],req.get('effort','high'),provider=provider)
            self.save(result)
        return result
    def save(self,result):
        with self.db:
            n=self.db.execute('UPDATE ops SET receipt=? WHERE op=? AND sig=?',(encode(result),result['op'],result['hash'])).rowcount
            need(n==1,'查收记录变化')
    def close(self):
        self._release()
        if self.http:self.http.close()
        if self.db:self.db.close()
        self.http=self.db=None

def run_batch(data,factory=None):
    """Check a whole wave, then serialize only the commit and handoff, not model execution."""
    from concurrent.futures import ThreadPoolExecutor
    from teamwork import pick,valid,hold
    from workbench import opened
    choice=pick(data)
    if not choice:return False
    tid,i,phase=choice
    build=factory or (lambda:Sender(data/'journal'))
    if phase!='reserved':return run_one(data,build(),choice)
    with opened(data) as w,w.change(None) as s:
        t=s['tasks'][tid];plan=t['event'].get('team',{})
        smart=plan.get('flow')
        if smart:
            steps=t['team']['steps']
            todo=[(tid,j,'reserved') for j,p in enumerate(steps) if p['state']=='reserved' and p['batch']==steps[i]['batch']]
            routes=plan['routes'] if i==0 else [dict(model=steps[j]['model'],effort=steps[j]['effort']['requested']) for _,j,_ in todo]
    if not smart:return run_one(data,build(),choice)
    if not factory:
        try:
            preflight=snapshot()
            for m in routes:route([m['model']],m['effort'],preflight)
        except Exception as exc:
            hold(data,tid,str(exc) if isinstance(exc,Blocked) else '本机模型预检失败，未发送本组')
            return False
        build=lambda:Sender(data/'journal',preflight)
    if len(todo)<=1:return run_one(data,build(),choice)
    with ThreadPoolExecutor(max_workers=min(len(todo),os.cpu_count() or len(todo))) as executor:
        futures=[executor.submit(run_one,data,build(),step) for step in todo]
        return any([f.result() for f in futures])

def serve_local(data,stop):
    from workbench import operate
    import threading,tempfile
    from collab import catalog,POLICY
    def refresh():
        while not stop.is_set():
            try:
                ids=catalog()
                with tempfile.NamedTemporaryFile(dir=data/'journal',delete=False) as f:
                    f.write(encode(dict(at=time.time(),models=ids,version=POLICY)).encode())
                os.replace(f.name,data/'journal'/'local-models.json')
            except (OSError,ValueError,KeyError):pass
            stop.wait(6)
    threading.Thread(target=refresh,daemon=True).start()
    while not stop.wait(1):
        try:
            if run_batch(data):operate(data,{'op':'tick'})
        except (ValueError, OSError, sqlite3.Error):continue
