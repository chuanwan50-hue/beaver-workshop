"""Deliver verified late output through the existing host connection, once."""
import sys,os,subprocess,threading,time,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from workbench import opened,answer,checked_answer,canonical,operate,need
from native import recheck
from delivery import file_data
from ledger import digest

def eligible(w,root,known):
    with w.change(None) as s:
        if not s['auto'] or s['exited']:return []
        return [k for k,t in s['tasks'].items() if t.get('background') and t.get('source')
                and t['source']['scope']==str(root) and t['event']['origin']['session'] in known
                and t.get('native',{}).get('state')=='ready' and not t.get('notice') and not t.get('problem') and not t.get('stopped')
                and (not t.get('team') or t['team']['state']=='verified' and not any(p.get('billOnly') for p in t['team']['steps']))
                and t.get('retryAfter',0)<=time.time() and t.get('rejections',0)<2]

def prepare(w,root,tid):
    with w.change('原聊天回传登记',tid) as s:
        t=s['tasks'][tid]
        need(not t.get('notice') and t['source']['scope']==str(root) and s['auto'],'请核对原交付')
        need(not t.get('problem') and t.get('background') and not t.get('stopped'),'交付已暂停')
        recheck(t)
        body=checked_answer(w,s,tid)
        sid=t['event']['origin']['session']
        t['notice']=dict(state='possible',body=body,request='beaver-'+tid,session=sid,parent=t['event']['turn'])
        return dict(threadId=sid,input=[],parentTurnId=t['event']['turn'],turnTrigger='automation',
                    toolOutput=dict(kind='toolResult',name='beaver_result',output=body,retain=True))

def confirm(w,tid,turn,items):
    with w.change('回读原聊天末答',tid) as s:
        t=s['tasks'][tid];n=t['notice']
        outs=[x for x in items if x['type']=='functionCallOutput' and x.get('name')=='beaver_result']
        finals=[x for x in items if x['type']=='agentMessage' and x.get('phase')=='final_answer']
        need(not any(x['type']=='userMessage' for x in items) and len(outs)==len(finals)==1 and
             outs[0]['output']==finals[0]['text']==n['body'] and n['state']=='possible','原答待核')
        n.update(state='confirmed',turn=turn)

def user_thread(header,sid,project):
    return (header.get('id')==sid==header.get('sessionId') and header.get('threadSource')=='user'
            and header.get('ephemeral') is False and header.get('modelProvider')=='localtest'
            and header.get('cwd')==project)

def rejected(w,tid,error):
    # Only a protocol rejection before invocation is proof of non-acceptance.
    if not isinstance(error,dict) or error.get('code') not in (-32600,-32601,-32602):return False
    with w.change('回传请求未被受理',tid) as s:
        t=s['tasks'][tid];n=t['notice']
        need(n['state']=='possible' and n['request']=='beaver-'+tid and not n.get('turn'),'原回执已更新')
        t['rejections']=t.get('rejections',0)+1
        t['retryAfter']=time.time()+5
        t.pop('notice')
    return True

class DeliveryGate:
    """Persist only composer input actually waiting behind this profile's notification."""
    def __init__(self,data=None):
        self.pending={};self.tasks={};self.data=data;self.inflight={}
    def begin(self,sid,tid=None):
        need(sid not in self.pending,'回传已在途')
        self.pending[sid]=[];self.tasks[sid]=tid
    def hold(self,x,line):
        sid=x.get('params',{}).get('threadId') if isinstance(x.get('params'),dict) else None
        if sid not in self.pending or x.get('method')!='turn/start':return False
        if self.data is not None:
            tid=self.tasks[sid]
            with opened(self.data) as w,w.change('原聊天输入等待回传',tid) as s:
                t=s['tasks'][tid];n=t['notice'];o=t['event']['origin']
                need(n['session']==sid==o['session'] and n['state']=='possible','回传状态变化')
                row=dict(state='held',request=x,origin=o,parent=n['parent'],auth=t['decision']['auth'])
                row['key']=digest([tid,o,n['parent'],x])
                t.setdefault('composer',[]).append(row)
        self.pending[sid].append(line)
        return True
    def finish(self,sid):
        self.tasks.pop(sid,None)
        return self.pending.pop(sid,[])
    def release(self,sid,write):
        tid=self.tasks.get(sid)
        for line in self.finish(sid):
            if self.data is not None:
                with opened(self.data) as w,w.change('放行原聊天输入',tid) as s:
                    t=s['tasks'][tid]
                    row=next(i for i in t['composer'] if i['state']=='held')
                    need(row['request']==json.loads(line) and row['origin']==t['event']['origin']
                         and row['parent']==t['event']['turn'] and row['auth']==s['chats'][t['cid']]['auth'],'输入归属变化')
                    row['state']='possible'
                rid=row['request'].get('id')
                need(rid is not None and rid not in self.inflight,'待核输入编号不唯一')
                self.inflight[rid]=(tid,row['key'],sid)
                write(line)
            else:write(line)

    def acknowledge(self,x):
        if 'method' in x or x.get('id') not in self.inflight:return
        tid,key,sid=self.inflight.pop(x['id'])
        turn=((x.get('result') or {}).get('turn') or {}).get('id')
        if not turn:return
        with opened(self.data) as w,w.change('宿主已受理原输入',tid) as s:
            t=s['tasks'][tid]
            need(sid==t['event']['origin']['session'],'聊天已变化')
            rows=t['composer']
            rows.remove(next(i for i in rows if i['state']=='possible' and i['key']==key))
            t['composerTail']=turn

def context_for(home,sid,turn,project):
    from native import transcript
    contexts=[r['payload'] for r in transcript(home,sid) if r['type']=='turn_context' and r['payload']['turn_id']==turn]
    need(contexts and all(c.get('cwd')==project for c in contexts),'原始回合项目不符')
    ctx=contexts[-1]
    need(ctx.get('model') and ctx.get('effort') in ('minimal','low','medium','high','xhigh'),'回合档位未知')
    return ctx['model'],ctx['effort']

def recover_composer(w,h,root,tid):
    with w.change(None) as s:
        t=s['tasks'][tid];o=t['event']['origin'];sid=o['session'];n=t['notice'];c=s['chats'][t['cid']]
        rows=t.get('composer',[])
        need(rows and n['state']=='confirmed' and n['parent']==t['event']['turn'] and n['session']==sid
            and o==c['origin'] and o['host']==h.identity and t['source']['scope']==str(root)
            and c['auth']==t['decision']['auth'] and c['ready'] and s['auto'] and not s['exited']
            and {'query','read','send'}<=set(c['rights'])&set(t['rights']),'原输入待核')
        row=rows[0];x=row['request'];a=x['params'];parts=a.get('input')
        need(row['state']=='held' and row['origin']==o and row['parent']==n['parent'] and row['auth']==c['auth']
            and row['key']==digest([tid,o,n['parent'],x]) and x['method']=='turn/start'
            and a['threadId']==sid and a.get('turnTrigger')=='composer' and not a.get('toolOutput')
            and a.get('cwd') in (None,o['project']) and not a.get('parentTurnId')
            and isinstance(parts,list) and len(parts)==1 and parts[0].get('type')=='text' and type(parts[0].get('text')) is str,'原输入需人工核对')
    header=h.call('thread/read',threadId=sid)['thread']
    need(user_thread(header,sid,o['project']),'原输入归属不符')
    history=h.turns(sid)
    need(history and history[-1]['id']==t.get('composerTail',n['turn']) and history[-1]['status']=='completed','后续已有输入，不重发')
    model,effort=context_for(root/'codex',sid,history[-1]['id'],o['project'])
    need(a.get('model') in (None,model) and (a.get('effort') or effort) in ('minimal','low','medium','high','xhigh'),'待核输入指定了不同型号或未知档位')
    a=dict(a,model=model,effort=a.get('effort') or effort)
    r=h.call('thread/resume',threadId=sid,excludeTurns=True,modelProvider='localtest',model=model,
             config=dict(model_reasoning_effort=a['effort']))
    need(user_thread(r['thread'],sid,o['project']) and r['modelProvider']=='localtest','恢复目标有变化')
    with w.change('原输入转交前登记',tid) as s:
        live=s['tasks'][tid]['composer'][0]
        need(live==row,'原输入已处理')
        live['state']='possible'
    # Do not retain the journal lock while the host runs MCP tools.
    return a,row['key']

def complete_composer(data,h,tid,a,key):
    sid=a['threadId']
    uid=h.call('turn/start',**a)['turn']['id']
    while True:
        ev=h.get()
        if ev.get('method')=='turn/completed' and ev['params']['threadId']==sid and ev['params']['turn']['id']==uid:break
    final=h.turns(sid)[-1]
    texts=[i['content'][0]['text'] for i in final['items'] if i['type']=='userMessage']
    need(final['id']==uid and final['status']=='completed' and texts==[a['input'][0]['text']],'待核原输入回执')
    with opened(data) as w,w.change('核回原输入',tid) as s:
        task=s['tasks'][tid]
        need(task['composer'][0]['key']==key and task['composer'][0]['state']=='possible','原输入归属变化')
        o=task['event']['origin']
        need(context_for(Path(task['source']['scope'])/'codex',sid,uid,o['project'])==(a['model'],a['effort']),'实际型号或档位变化，保留原单')
        task['composer'].pop(0)
        task['composerTail']=uid

def relay(exe,root,args):
    if 'app-server' not in args:return subprocess.call([exe]+args)
    from projects import authorized
    data=root.parent
    need(file_data(root/'beaver.profile')==file_data(root/'codex/installation_id'),'实例不符')
    p=subprocess.Popen([exe]+args,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    gate=threading.RLock()
    handoff=DeliveryGate(data)
    idle_since={}
    busy=set();known={};requests={};turns={};items={};reads=set()
    def write(line):
        p.stdin.write(line);p.stdin.flush()
    def release(sid):
        if handoff.pending.get(sid):busy.add(sid)
        handoff.release(sid,write)
    def inbound():
        try:
            for line in sys.stdin.buffer:
                x=json.loads(line)
                with gate:
                    if handoff.hold(x,line):continue
                    if x.get('method') in ('thread/read','thread/resume') and x.get('id') is not None:
                        reads.add(x['id'])
                    if x.get('method') in ('turn/start','turn/steer','turn/interrupt'):
                        busy.add(x['params']['threadId'])
                    write(line)
        finally:
            with gate:
                p.stdin.close()
    def tick():
        while p.poll() is None:
            time.sleep(1.1)
            try:
                with gate:available=set(known)-busy
                if not available:continue
                operate(data,{'op':'tick'})
                with gate:
                    with opened(data) as w:
                        for tid in eligible(w,root,available):
                            with w.change(None) as s:origin=s['tasks'][tid]['event']['origin']
                            sid=origin['session']
                            if known.get(sid)!=origin['project']:continue
                            if sid in busy or p.stdin.closed or time.monotonic()-idle_since.get(sid,0)<2.8:continue
                            params=prepare(w,root,tid)
                            handoff.begin(sid,tid)
                            rid='beaver-'+tid;requests[rid]=(tid,sid);busy.add(sid)
                            write((json.dumps(dict(id=rid,method='turn/start',params=params))+'\n').encode())
            except (ValueError,OSError,KeyError):continue
    threading.Thread(target=inbound,daemon=True).start()
    threading.Thread(target=tick,daemon=True).start()
    for line in p.stdout:
        x=json.loads(line);m=x.get('method');a=x.get('params',{})
        with gate:
            handoff.acknowledge(x)
            if not m and x.get('id') in requests:
                tid,sid=requests.pop(x['id'])
                if 'result' in x:turns[(sid,x['result']['turn']['id'])]=tid
                else:
                    with opened(data) as w:known_rejection=rejected(w,tid,x.get('error'))
                    if known_rejection:
                        busy.discard(sid)
                        release(sid)
                    else:
                        # Unknown status. Preserve the queued text, never duplicate the turn.
                        handoff.finish(sid)
                        busy.discard(sid)
                continue
            if not m and x.get('id') in reads:
                reads.discard(x['id'])
                existing=(x.get('result') or {}).get('thread') or {}
                if existing.get('id') and user_thread(existing,existing['id'],existing.get('cwd')) and authorized(root,existing.get('cwd')):
                    known[existing['id']]=existing['cwd']
            if m=='thread/started':
                t=a['thread']
                if user_thread(t,t['id'],t.get('cwd')) and authorized(root,t.get('cwd')):
                    known[t['id']]=t['cwd']
            elif m=='turn/started':busy.add(a['threadId'])
            elif m=='item/completed':
                key=(a['threadId'],a['turnId'])
                if key in turns:items.setdefault(key,[]).append(a['item'])
            elif m=='turn/completed':
                sid=a['threadId'];key=(sid,a['turn']['id'])
                matched=key in turns
                if matched or sid not in handoff.pending:
                    busy.discard(sid)
                    idle_since[sid]=time.monotonic()
                if matched:
                    tid=turns.pop(key);rows=items.pop(key,[])
                    if a['turn']['status']=='completed':
                        try:
                            with opened(data) as w:confirm(w,tid,key[1],rows)
                        except (ValueError,OSError,KeyError):pass
                sys.stdout.buffer.write(line);sys.stdout.buffer.flush()
                if matched:release(sid)
                continue
        sys.stdout.buffer.write(line);sys.stdout.buffer.flush()
    return p.wait()

def reconcile(w,h,root,tid):
    with w.change(None) as s:
        t=s['tasks'][tid];o=t['event']['origin'];sid=o['session'];n=t['notice']
        c=s['chats'][t['cid']]
        need(n['state']=='possible' and n['request']=='beaver-'+tid and sid==n['session']
             and o==c['origin'] and n['parent']==t['event']['turn'] and t['source']['scope']==str(root)
             and {'query','read','present'}<=set(c['rights'])&set(t['rights']),'无法核实原回执')
    need(answer(w,tid)==n['body'],'成品变化')
    header=h.call('thread/read',threadId=sid)['thread']
    need(sid==header['id']==header['sessionId'] and o['project']==header['cwd'] and
         user_thread(header,sid,o['project']) and o['host']==h.identity,'聊天不匹配')
    found=[];after=False
    for row in h.turns(sid):
        if row['id']==n['parent']:after=True;continue
        if after and row['status']=='completed' and any(i.get('type')=='functionCallOutput'
            and i.get('name')=='beaver_result' and i.get('output')==n['body'] for i in row['items']):found.append(row)
    if len(found)==1:confirm(w,tid,found[0]['id'],found[0]['items'])

def resume_offline(lab,data):
    """Called under the profile owner lock while its GUI process is absent."""
    from connection import connect
    root=lab.root
    need(lab.home==root/'codex' and not (lab.home/'auth.json').exists(),'实例不符')
    operate(data,{'op':'tick'})
    with opened(data) as w:
        with w.change(None) as s:
            known={t['event']['origin']['session'] for t in s['tasks'].values() if t.get('source') and t['source']['scope']==str(root)}
            uncertain=[k for k,t in s['tasks'].items() if (t.get('source') or {}).get('scope')==str(root)
                       and t.get('notice',{}).get('state')=='possible' and 'read' in t['rights']
                       and 'query' in t['rights'] and not t.get('stopped')]
            waiting=[k for k,t in s['tasks'].items() if t.get('composer') and (t.get('source') or {}).get('scope')==str(root)]
        todo=eligible(w,root,known)
    if not todo and not uncertain and not waiting:return 0
    count=0
    with connect(lab) as h:
        need(not h.call('account/read',refreshToken=False)['account'] and
             file_data(root/'beaver.profile').decode()==h.identity,'实例非本次离线窗口')
        for tid in uncertain:
            with opened(data) as w:
                try:reconcile(w,h,root,tid)
                except (ValueError,KeyError,OSError,RuntimeError):continue
        for tid in waiting:
            while True:
                try:
                    with opened(data) as w:a,key=recover_composer(w,h,root,tid)
                    complete_composer(data,h,tid,a,key)
                except (KeyError,ValueError,OSError,RuntimeError):break
        for tid in todo:
            try:
                with opened(data) as w:
                    with w.change(None) as s:
                        t=s['tasks'][tid];o=t['event']['origin'];sid=o['session']
                    recheck(t)
                    before=h.call('thread/read',threadId=sid)['thread']
                    need(before['id']==before['sessionId']==sid and before['modelProvider']=='localtest' and before['cwd']==o['project']
                         and not before['ephemeral'] and before.get('threadSource')=='user','禁止改投')
                    history=h.turns(sid)
                    need(history and all(x['status']=='completed' for x in history),'请先核对未完成回合')
                    last=history[-1]['id']
                    model,effort=context_for(lab.home,sid,last,o['project'])
                    resumed=h.call('thread/resume',threadId=sid,excludeTurns=True,modelProvider='localtest',model=model,config=dict(model_reasoning_effort=effort))
                    need(resumed['modelProvider']=='localtest' and resumed['thread']['id']==sid and resumed['thread']['cwd']==o['project'],'恢复目标冲突')
                    params=prepare(w,root,tid)
                    try:r=h.call('turn/start',**params,model=model,effort=effort)
                    except RuntimeError as exc:
                        if rejected(w,tid,getattr(exc,'rpc_error',None)):continue
                        raise
                    new_id=r['turn']['id']
                    while True:
                        x=h.get()
                        if x.get('method')=='turn/completed' and x['params']['threadId']==sid and x['params']['turn']['id']==new_id:break
                    rows=h.turns(sid)
                    need([r['id'] for r in rows]==[r['id'] for r in history]+[new_id] and rows[-1]['status']=='completed','待核对原回合')
                    confirm(w,tid,new_id,rows[-1]['items'])
                    count+=1
            except (ValueError,KeyError,OSError,RuntimeError) as exc:
                # Isolate one unreadable history. Do not reuse a desynchronised transport.
                if isinstance(exc,RuntimeError) and not hasattr(exc,'rpc_error'):raise
                continue
    return count

if __name__=='__main__':
    root=canonical(Path(os.environ['CODEX_HOME']).parent)
    sys.exit(relay(sys.argv[1],root,sys.argv[2:]))
