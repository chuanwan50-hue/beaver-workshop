"""Text commissions. The original turn supplies the text. A UI preview never sends."""
from pathlib import Path
import http.client,json,time,secrets,os,re
from ledger import need,digest
from delivery import ticket,publish,file_data,first
MODELS={'deepseek-v4.1-flash':'DeepSeek V4.1 Flash','glm-5.4':'智谱 GLM 5.4','kimi-k3.2-flash':'Kimi K3.2 Flash','minimax-m4-highspeed':'MiniMax M4 Highspeed'}
PREFIX='workbuddy/'
def source_text(text):
    m=re.fullmatch(r'(?:请)?(?:河狸)?工坊[，,:： \n]+(.+)',text.strip(),re.S)
    need(m and 0<len(m[1].strip().encode())<=8000,'请在原聊天说「请工坊，」再写本次要求，正文限 8000 字节。')
    return m[1].strip()

def register(w,actor,origin,turn,text,source):
    prompt=source_text(text)
    with w.change(None) as s:
        c=w.chat(s,actor,'read')
        need(s['auto'] and not s['exited'] and c['ready'] and 'send' in c['rights'],'自动协作已暂停')
        old=c['turns'].get(turn)
        if old:
            t=s['tasks'][old]
            need(t['input']==digest(text) and t.get('writing') and t['event']['origin']==origin,'原操作已经登记，请核对原件')
            need(c['auth']==t['decision']['auth'] and 'read' in t['rights'],'原权限已变化')
    if old:
        if not t.get('native'):ticket(w,actor,old)
        return old
    with w.change('创建文字原单',turn) as s:
        c=w.chat(s,actor,'read')
        need(turn not in c['turns'] and s['auto'] and not s['exited'] and c['ready'] and 'send' in c['rights'],'已有操作，核对原单')
        tid=digest([actor[0],turn,'writing'])
        need(tid not in s['tasks'],'原委托已存在')
        mat=dict(kind='writing',label='文字委托',prompt=prompt)
        event=dict(origin=origin,turn=turn,version=1,purpose='文字委托',request=tid,groups=[dict(id='text',material=mat)])
        t=dict(event=event,cid=actor[0],input=digest(text),source=source,background=True,created=time.time_ns(),paused=False,resume=False,end_wait=False,
               rights=list(c['rights']),version=1,groups={},final=None,writing=dict(state='preview',rev=0),
               decision=dict(scope=digest(event),auth=c['auth'],expires=int(time.time())+86400))
        s['tasks'][tid]=t;c['turns'][turn]=tid
    ticket(w,actor,tid)
    return tid

def final_text(t):
    d=t['writing']
    need(d['state']=='approved' and matched(d,d.get('receipt',{})) and d.get('claimed') and d['actual']==d['model'] and digest(d['raw'])==d['hash']
         and d['approval']==digest([d['hash'],d['basis'],d['final'],t['event'],d['id']]),'核准依据或原答不完整')
    return d['final'].strip()+'\n'

def lookup(w,s,a,write=False):
    from native import recheck
    tid=a['task'];t=s['tasks'].get(tid)
    need(t and 'writing' in t,'没有对应的文字委托')
    c=s['chats'][t['cid']];d=t['writing'];e=t['event'];n=t['native']
    need(c['origin']==e['origin']==n['target'] and c.get('code')==a['code'] and c['turns'].get(e['turn'])==tid
        and 'read' in c['rights'] and 'read' in t['rights'] and t['decision']['auth']==c['auth'] and c['ready']
        and not t.get('stopped') and t['version']==n['version']==e['version'] and t['decision']['scope']==digest(e),'委托、聊天或权限已经变化')
    if write:
        need(s['auto'] and not s['exited'] and not t['paused'] and not t['resume'] and n['state']=='waiting'
            and t['decision']['expires']>time.time() and 'send' in c['rights'] and 'send' in t['rights'],'任务暂停、过期或已办')
        need(first(t['link'])==n['name'] and file_data(Path(e['origin']['project'])/n['name'])==n['pending'].encode(),'原文件已变化')
        recheck(t)
    return t,c,d

def get_models():
    h=http.client.HTTPConnection('127.0.0.1',3425,timeout=4)
    try:
        h.request('GET','/v1/models')
        r=h.getresponse();need(r.status==200,'本机喜鹊未就绪')
        rows=json.loads(r.read(3_000_000))['data']
        return {m['id']:MODELS[m['id'][len(PREFIX):]] for m in rows if m.get('id','').startswith(PREFIX)
            and m['id'][len(PREFIX):] in MODELS and m.get('owned_by')==PREFIX.split('/')[0]
            and '/v1/chat/completions' in m.get('native_endpoints',[])}
    finally:h.close()

def seal(t,code,model):
    return digest([t['input'],t['event'],t['decision'],code,model,'high',t['writing']['rev']])

def send(root,a):
    from workbench import opened
    model=a['model']
    need(a.get('confirmed') is True and model in get_models(),'接收方未就绪或尚未确认')
    h=http.client.HTTPConnection('127.0.0.1',3425,timeout=70)
    try:
        with opened(root) as w:
            with w.change('本次文字委托可能已发',a['task']) as s:
                t,c,d=lookup(w,s,a,True)
                need(d['state']=='preview' and a['stamp']==seal(t,a['code'],model),'原单已发或正文有变化')
                prompt=t['event']['groups'][0]['material']['prompt']
                need(not re.search(r'(?i)(?:Bearer\s+\S+|[a-z]:[\\/]Users[\\/]|/Users/|/home/|BEGIN [A-Z ]*PRIVATE KEY|sk-[a-z0-9_-]{12,})',prompt),'正文可能含私有路径或凭据，请去除后重新交办')
                body=dict(model=model,messages=[dict(role='user',content=prompt)],stream=False,reasoning_effort='high',max_tokens=4500)
                op='beaver-'+secrets.token_hex(15)
                d.update(state='possible',op=op,model=model,requested='high',confirmed=a['stamp'],at=time.time(),wire=digest(body))
            h.request('POST','/v1/chat/completions',body=json.dumps(body,ensure_ascii=False).encode(),
                headers={'Content-Type':'application/json','X-Magpie-Session':op,'Authorization':'Bearer magpie'})
        response=h.getresponse();data=response.read(512001)
        need(response.status==200 and len(data)<=512000,'原单响应异常。仅核对本单，不自动重发。')
        res=json.loads(data)
        with opened(root) as w:
            with w.change('文字原件入库',a['task']) as s:
                t=s['tasks'][a['task']];d=t['writing']
                need(d.get('op')==op and d['state']=='possible','原单已变化或已收件')
                d.update(state='held',received=time.time(),actual=res.get('model'),id=res.get('id'),response=digest(res))
                choices=res.get('choices') or []
                if len(choices)==1 and isinstance(choices[0],dict):
                    msg=choices[0].get('message') or {};raw=msg.get('content')
                    if type(raw) is str and 0<len(raw.encode())<=32000:
                        d.update(raw=raw,hash=digest(raw))
                        if d['actual']==model and d['id'] and choices[0].get('finish_reason')=='stop' and msg.get('role')=='assistant' and not msg.get('tool_calls') and raw.strip():
                            d['state']='received'
        with opened(root) as w,w.change(None) as s:
            t,c,d=lookup(w,s,a)
            need('query' in c['rights'] and 'query' in t['rights'] and d['op']==op,'查询权限已变')
        proof=receipt(op)
        with opened(root) as w:
            with w.change('原窗领取文字回件',a['task']) as s:
                t,c,d=lookup(w,s,a,True)
                need('claim' in c['rights'] and 'claim' in t['rights'] and d['state']=='received','型号、权限或回件不匹配，已隔离')
                need('query' in c['rights'] and 'query' in t['rights'] and matched(d,proof),'未核实实际渠道，请查原单')
                d.update(state='review',claimed=True,rev=d['rev']+1,receipt=proof)
                return dict(state='review')
    finally:h.close()

def recover(w):
    from workbench import OWNER
    from native import recheck
    with w.change(None) as s:
        if not s['auto'] or s['exited']:return
        todo=[(k,t) for k,t in s['tasks'].items() if t.get('writing',{}).get('state')=='approved'
              and t.get('native',{}).get('state') in ('waiting','possible') and not t.get('stopped')]
    for tid,t in todo:
        try:
            recheck(t)
            origin=t['event']['origin']
            publish(w,w.attach(origin,OWNER),tid,origin,t['link'])
        except (KeyError,ValueError,OSError):continue

def receipt(op):
    need(re.fullmatch('beaver-[0-9a-f]{30}',op or ''),'本次没有可核对的原号')
    h=http.client.HTTPConnection('127.0.0.1',3425,timeout=5)
    try:
        h.request('GET','/v1/magpie/usage/requests?period=all&q='+op+'&limit=5')
        r=h.getresponse()
        need(r.status==200,'该渠道没有返回用量回执')
        rows=[x for x in json.loads(r.read(2000000))['rows'] if x.get('session')==op]
        need(len(rows)==1,'没有唯一原回执，已保留原单，不会重发')
        return {k:rows[0].get(k) for k in ('req','served','status','effort','response_id','credits','swapped','handed_on')}
    finally:h.close()

def matched(d,p):
    return bool(p.get('status')==200 and p.get('req')==d['model'] and p.get('served')
                and p['served'].split('/')[-1]==d['model'].split('/')[-1]
                and not p.get('swapped') and not p.get('handed_on') and p.get('effort')==d['requested']
                and p.get('response_id')==d.get('id') and d.get('id'))

def handler(root,a):
    from workbench import opened,OWNER,stop
    cmd=a['cmd'];tid=a['task']
    if cmd=='text-send':return send(root,a)
    with opened(root) as w:
        with w.change(None) as s:
            t,c,d=lookup(w,s,a)
            e=t['event'];state=d['state'];code=c['code']
            actor=(t['cid'],OWNER,c['revision'],w.generation)
            if cmd=='text-view':
                ret=dict(state=state,question=e['groups'][0]['material']['prompt'],op=d.get('op'),model=d.get('model'))
                if state=='preview':ret['directory']=True
                if state=='review':
                    recheck_text(t)
                    ret.update(raw=d['raw'],stamp=seal(t,code,d['model']))
                return ret
        if cmd=='text-query':
            need(state in ('possible','held','received') and 'query' in c['rights'] and 'query' in t['rights'],'无原单查询权限')
            retained_op=d['op']
            proof=receipt(retained_op)
            match=proof['req']==d['model'] and proof['served'] and proof['served'].split('/')[-1]==d['model'].split('/')[-1]
            need(match and not proof['swapped'] and not proof['handed_on'],'通道或型号不同，回执保留待核')
            with w.change('核对网关原单',tid) as s:
                t,c,d=lookup(w,s,a)
                need('query' in c['rights'] and 'query' in t['rights'] and d['state']==state and d['op']==retained_op,'查询期间授权或原单变化')
                d['receipt']=proof
                if state=='received' and matched(d,proof):
                    t,c,d=lookup(w,s,a,True)
                    need('claim' in c['rights'] and 'claim' in t['rights'] and d['actual']==d['model']
                         and digest(d['raw'])==d['hash'],'不能确认原件')
                    d.update(state='review',claimed=True,rev=d['rev']+1)
            return dict(status=proof['status'],model=proof['served'],credits=proof['credits'],state=d['state'])
        if cmd=='text-recover':
            need(state=='approved','尚未核准')
            recover(w)
            with w.change(None) as s:
                t,c,d=lookup(w,s,a)
                need(t['native']['state']=='ready','原件变化或尚未同步，未覆盖')
                return dict(state='ready')
        if cmd=='text-models':
            need(state=='preview','任务已更新')
            return dict(options=[dict(id=k,name=v,stamp=seal(t,code,k)) for k,v in get_models().items()])
        if cmd=='text-stop':
            stop(w,tid)
            return dict(stopped=True)
        need(cmd=='text-accept' and a.get('confirmed') is True and state=='review','只可核准已领取的原答')
        with w.change('核验文字成品',tid) as s:
            t,c,d=lookup(w,s,a,True)
            recheck_text(t)
            need({'check','present'}<=set(c['rights'])&set(t['rights']) and d['state']=='review' and d.get('claimed')
                 and a['stamp']==seal(t,code,d['model']) and digest(d['raw'])==d['hash'],'原件或核验权限已变')
            final=a['final'].strip();basis=a['basis'].strip()
            need(0<len(final.encode())<=32000 and 2<=len(basis)<=500 and not re.fullmatch(r'(?i)(待补充|待定|todo|tbd|\.\.\.|未完成|占位稿|略)[。！! ]*',final),'需填写可交付正文和核验依据')
            need(not re.search(r'(?i)(?:!\[|<img\b|<iframe\b|<script\b|javascript:|file:/{2})',final),'成品含外部资源或本地路径，请核对后改为纯文字')
            d.update(state='approved',final=final,basis=basis,approval=digest([d['hash'],basis,final,t['event'],d['id']]))
            body=final_text(t);t['final']=dict(version=t['version'],body=body,sha=digest(body))
        return dict(state=publish(w,actor,tid,t['event']['origin'],t['link']))

def recheck_text(t):
    from native import recheck
    recheck(t)
    d=t['writing']
    need(matched(d,d.get('receipt',{})) and d.get('claimed') and d.get('raw') and digest(d['raw'])==d['hash'] and d['actual']==d['model'],'请核对原件')

