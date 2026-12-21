"""Only launched by the isolated controller. Never forward host history or system prompts."""
import sys,time,uuid,threading,hashlib,http.client,os,copy,json,contextlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from 样本 import QUESTION,lookup
from 冲突 import local,original_parent
from service import Service,HTTP,ThreadingHTTPServer,sse,WIRE
from native import enc,parse,require,digest,check_host,extract,permitted_task
from 场次 import LEAD,WORK,ORDER,TURNS,LIMIT,URL
from offline_wire import _parse_port
from reply import decode
from 回合 import context,request,guard
from visible import final_text

import legion as L
from rule_view import snapshot
from trace_check import audit
from adopted import assignment, SOLO, TEAM

class Channel:
    def __init__(self,r,live,url,end,log):
        require(not live,'只允许隔离控制器连接本机')
        self.r=r;self.log=log;self.live=(r/'受控转发').exists();self.url=url;self.port=_parse_port(url)
        require((live and url==URL) or (not live and self.port!=3425),'连接不符')
        self.end=end;self.stopped=False;self.count={'lead':0,'worker':0}
        self.lock=threading.Lock();self.seen=set();self.positions=[];self.sessions={}
    def turn(self,proof,rows):
        proj=Path(proof['project']).name
        _,fresh,us,ms,parts=check_host(self.r,proof['sid'],proof['turn'])
        n=len(us)-1
        if proj=='B' and not rows and n==0 and context(proof,rows)=='single':
            return proj,n
        if n>1 and context(proof,rows)=='lookup':
            original_parent(self.r,proof,us,ms,parts)
            n=1
        require(rows==fresh and proj=='A' and n<2,'超出本机试验范围')
        require((n==0 and permitted_task(proof)=='review') or (n==1 and context(proof,rows)=='lookup'),'仅允许核稿与原单查件')
        self.expected=rows
        require(self.sessions.setdefault(proj,proof['sid'])==proof['sid'],'聊天变化')
        if n==1 and not self.positions:
            # 重开只能走下方原单查件，缺原件立即拒绝。
            self.positions.append((proj,n))
        elif not self.positions or self.positions[-1]!=(proj,n):
            require(self.positions==ORDER[:len(self.positions)] and ORDER[len(self.positions)]==(proj,n),'回合顺序错误')
            self.positions.append((proj,n))
        return proj,n
    def send(self,role,key,body,before=None):
        model=LEAD if role=='lead' else WORK
        raw=enc(body);require(body['model']==model and body['stream'] is False and len(raw.encode())<55000,'请求超范围')
        require(not any(x in raw for x in ('竹灯','Q651','石桥','M719','内部报价：','/Users/','Bearer ','BEGIN PRIVATE','AGENTS.md','paihuo','Desktop/','sk-ant-')),'含未批准信息')
        require(key[1] in ('A','B') and not any(x in raw for x in (('秋季画展','周三开幕','请您尽快查看') if key[1]=='A' else ('春季书展','周五开幕','请及时查收'))),'跨窗材料')
        with self.lock:
            if (self.r/'面板版本').exists():
                import sqlite3
                db=self.r.parents[1]/'legion.sqlite3'
                with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as con:
                    doc=parse(con.execute('select body from team where id=1').fetchone()[0])
                require(not doc['paused'] and str(doc['rev'])==(self.r/'面板版本').read_text(),'本场已暂停或桌面设置发生变化')
            require(not self.stopped and time.monotonic()<self.end and self.count[role]<LIMIT[role] and key not in self.seen,'已停止、到限或重复')
            if before:before()
            self.seen.add(key);self.count[role]+=1;seq=sum(self.count.values())
            self.log('attempt',seq=seq,role=role,model=model,route=self.url,sha=digest(raw),key=key,body=body)
        try:
            left=self.end-time.monotonic();require(left>0 and not self.stopped,'本场已停止')
            with contextlib.closing(http.client.HTTPConnection('127.0.0.1',self.port,timeout=min(65,left))) as conn:
                conn.request('POST','/v1/chat/completions',raw.encode(),headers={'Content-Type':'application/json','Accept':'application/json','Connection':'close'})
                resp=conn.getresponse()
                require(resp.status==200,'上游 HTTP '+str(resp.status))
                data=resp.read(2000001)
                require(0<len(data)<=2000000 and resp.length in (None,0),'回包超长或截断')
            res=decode(data,model,tools=role=='lead')
            self.log('return',seq=seq,role=role,bodySha=digest(raw),rawSha=hashlib.sha256(data).hexdigest(),reply=res)
            require(not self.stopped and time.monotonic()<self.end,'迟到或已停')
            return res
        except Exception as exc:
            self.stopped=True
            self.log('wire_stop',seq=seq,reason=type(exc).__name__,status=getattr(locals().get('resp'),'status',None))
            raise
class Session(Service):
    def __init__(self,r,live,url,end,direct=False):
        from once_gate import Gate
        self.gate=Gate()
        self.always={}
        self.ask=()
        self.direct=direct
        super().__init__(r,'live' if live else 'dry',dict(url=url,model=WORK),{'A':True,'B':True})
        self.channel=Channel(r,live,url,end,self.log)
        self.log('scope',live=live,limits=LIMIT,lead=LEAD,worker=WORK,url=url,remaining=self.channel.end-time.monotonic())
    def panel(self,op,body):
        if self.hold:
            require(op in ('status','off'),'暂停期间不能开权')
            safe=super().panel(op,body)
            return dict(safe,enabled=False,grant='',jobs=[],paused=True)
        if op=='adopt':
            with self.lock,L.use_home(self.core.legion_home):
                require(body=={'id':'assign','text':SOLO} and self.channel.positions==[('A',0)]
                        and not self.channel.stopped and all(t['ended'] for t in self.turns.values()),'不能在处理中切换')
                state=L.setup_flow.action(L,{'op':'settings'})
                group=next(g for g in state['groups'] if g['id']=='assign')
                require(group['text'].splitlines()[0]==TEAM,'起点变化')
                L.setup_flow.action(L,dict(op='rule',id='assign',rev=state['rev'],text=group['text'].replace(TEAM,SOLO,1)))
                self.log('adopt',id='assign',before=state['rev'])
                return self.core.status()
        if op=='off':
            self.channel.stopped=True
            self.gate.clear()
            self.always.clear()
        with self.lock:
            result=super().panel(op,body)
            if op=='confirm' and result['enabled']:
                # 仅首次面板确认时采用本场项目策略，重开或恢复绝不改写。
                with L.use_home(self.core.legion_home),L.store() as d:
                    if not d.get('initialProjectChoice'):
                        require(not d.get('projectPolicy') and not d['jobs'],'已有项目限制，保留原件')
                        d['projectPolicy']={L.digest(p):dict(send=True,isolated=True,costUnknown=False,allowUnknown=False,hardLimit=False) for p in self.projects}
                        d['initialProjectChoice']=True
                    self.projects={p:d['projectPolicy'].get(L.digest(p),{}).get('send') is True for p in self.projects}
                self.channel.stopped=False
            return result
    def check_release(self,plan,attempt,ticket):
        super().check_release(plan,attempt,ticket)
        require(self.channel.positions[-1] in [('A',0),('A',1)] and ticket['destination']==dict(url=self.channel.url,model=WORK),'非许可工单')
    def send_text(self,msg,dest,before_send):
        channel=self.channel;proj,n=channel.positions[-1]
        rows=parse(msg.splitlines()[-1])
        expected=channel.expected
        require(rows==[dict(id=x['id'],text=x['text']) for x in expected] and dest==dict(url=channel.url,model=WORK),'材料或目的地变化')
        body=dict(model=WORK,messages=[dict(role='user',content=msg)],stream=False,max_tokens=1800)
        def checked_send():
            self.check_settings()
            before_send()
        z=channel.send('worker',('worker',proj),body,checked_send)
        answer=z['message']['content']
        self.log('received',rows=rows,via='matched-response',digest=digest(msg),echo=z['model'],**dest)
        parsed=parse(answer);require(isinstance(parsed,list),'执行原答格式不符')
        self.log('worker_return',rows=parsed,raw=digest(answer))
        return dict(answer=answer,model=z['model'],id=z['id'])
    def run_local_example(self,jid):
        # Installed only in the dedicated offline demo subprocess. No ordinary/real provider.
        require(not self.channel.live and not (self.r/'受控转发').exists()
                and (self.r/'面板版本').is_file() and self.r.name.startswith('duo-')
                and self.channel.positions==[('A',0)] and self.channel.count['worker']==0,
                '只允许本机离线示例的首次核稿')
        require(self.channel.expected and [x['text'] for x in self.channel.expected]==
                ['公开说明：青山书市预计周日开幕','宣传稿：青山书市保证周日开幕'],'只准内置公开演示材料')
        with L.store() as d:
            require(L.isolated_opencode_ready(d) and not d['jobs'] and len(d['tickets'])==1,
                    '须用当前进程的独立演练库')
            t=L.by(d,'tickets',jid)
            require(t['kind']=='work' and t.get('flow') and t['step']=='single'
                    and not t.get('retryOf') and not t.get('replaces'),'只允许一个本地演练分项')
            m=L.by(d,'members',t['member'])
            src=L.by(d,'sources',m['source'])
            require(src['kind']=='local_sim' and src.get('isolatedSim') is True and
                    Path(src['endpoint'])==self.r and src.get('destination')==self.route==t.get('destination')
                    and L._ISOLATED_RECEIVERS.get(str(self.r)) is self,'本场限定接收器不符')
            msg=L.outgoing(d,'work',t['prompt'],numbered=True)
            now=time.time()
            j=dict(t,start=now,deadline=now+t['workSeconds'],status='运行中',answer='',leadEpoch=d['leadEpoch'],
                   model=m['model'],source=src['id'],name=m['name'],takenAt=now)
            L.workshop.register(L,d,t,j)
            d['tickets'].remove(t)
            d['jobs'].insert(0,j)
        try:
            L._handoff(jid,t,msg)
            def release():
                L._check_dispatch(jid,t,msg,release=True)
            response=L._call_isolated_sim(src,m,msg,before_send=release)
            answer=response['answer']
            require(isinstance(answer,str) and answer.strip() and response.get('receiptId'),'缺本机回执')
            with L.store() as d:
                j=L.by(d,'jobs',jid)
                require(j['status']=='运行中' and j.get('releasedAt') and j.get('flow')==t['flow']
                        and j['configRev']==d['rev'] and not d['paused'],'原单已变化')
                j.update(status='已完成',end=time.time(),receivedAt=time.time(),answer=answer,
                         receipt=L.digest(answer),receiptId=response['receiptId'],served='',simulated=True)
        except Exception:
            L._withdraw_unsent(jid)
            raise

    def previous(self,proof,current,mode):
        # Only the immediately preceding displayed turn can be an implicit target.
        sid,turn=proof['sid'],proof['turn']
        fresh,rows,us,ms,parts=check_host(self.r,sid,turn)
        require(fresh==proof and self.projects.get(proof['project']) is True,'当前归属或项目许可变化')
        if len(us)<2:return None,None,None
        resumed=False
        parent=original_parent(self.r,proof,us,ms,parts) if len(us)>2 and mode=='lookup' else list(us)[-2]
        old=self.turns.get((sid,parent))
        if old is None and mode=='lookup' and parent==proof['source']:
            with L.use_home(self.core.legion_home),L.store() as d:
                owned=[(pid,p) for pid,p in d.get('flows',{}).items()
                       if p.get('nativeSid')==sid and p.get('nativeSource')==parent
                       and p.get('nativeProject')==proof['project'] and p.get('nativeFinal')]
                if len(owned)==1 and owned[0][1].get('withdrawn'):
                    raise ValueError('旧单授权不符')
                candidates=[(pid,p['nativeFinal']) for pid,p in owned if not p.get('withdrawn') and not p.get('stopped')]
            require(len(candidates)==1,'原聊天没有唯一已交付工单')
            pid,old=candidates[0]
            require(old['plan']==pid and old['grant']==current['grant'],'旧单授权不符')
            self.core.reference(proof,current['grant'],pid)
            self.log('reference_only' if self.ask and not current.get('active') else 'resume_read',sid=sid,parent=parent,plan=pid)
            resumed=True
        if not old or not old.get('final') or not old['ended']:return None,None,None
        if mode=='lookup':require(old['grant']==current['grant'],'旧单授权不符')
        require(old['grant']==current['grant'] and old['project']==proof['project'] and
                old['source']==proof['source'] and old['question']==digest(us[parent]) and
                old['material']==digest(proof['original']),'前一版已失权或材料已变化')
        text=final_text(ms,parts,parent,LEAD)
        require(digest(text)==old['final'],'前一版原生正文变化')
        if self.direct:
            require(resumed or old['instance']==current['instance'],'宿主实例已换')
            self.log('native_followup',sid=sid,turn=turn,parent=parent,sha=digest(text),pid=current['instance'][0])
        else:
            log=parse((self.r/'lifecycle.json').read_text())
            audit(log,sid,parent,text,(self.r/(parent+'.tty')).read_bytes())
            proof_project=Path(proof['project']).name
            for kind in ('answer','screen_match'):
                event,=[e for e in log if e['event']==kind and e.get('turn')==parent]
                require(event.get('sid')==sid and event.get('project')==proof_project,'显示归属不符')
            terminal=[e['pid'] for e in log if e['event']=='terminal' and e.get('sid')==sid]
            require(terminal and terminal[-1]==next(e['terminal'] for e in log if e['event']=='answer' and e.get('turn')==parent),'终端已换')
        plan=old.get('plan')
        ref=self.core.reference(proof,current['grant'],plan) if plan else None
        if mode=='lookup':return None,ref,plan
        return text,None,plan

    def model(self,m,x):
        with self.lock:
            data=self.validate_meta(m,x);rid='chatcmpl-'+uuid.uuid4().hex
            if data is None:return sse(dict(role='assistant',content='活动记录'),rid)
            proof,rows,current,status=data;key=(proof['sid'],proof['turn'])
            if self.hold:
                require(self.direct and time.monotonic()<self.channel.end and self.channel.stopped,'暂停期无效')
                require(type(m['hostPid']) is int and m['hostPid']>1 and uuid.UUID(m['instance']).version==4,'宿主不符')
                return sse(local(self,proof,current,m,x),rid)
            if self.ask:
                from 单次 import handle
                result=handle(self,m,x,data,rid)
                if result is not None:return sse(result,rid)
            if proof['text']==QUESTION and (self.r/'自造来源.sha256').exists():
                require(self.direct and proof['project']==str(self.r/'B') and len(check_host(self.r,*key)[2])==1,'仅限独立书架会话')
                require(current.setdefault('instance',(m['hostPid'],m['instance']))==(m['hostPid'],m['instance']),'宿主变化')
                require(any(z['function']['name']=='shelf_lookup' for z in x['tools']),'书架已停用')
                msg=lookup(current,proof,m['system'][0])
                self.log('shelf_local',sid=key[0],turn=key[1],done=current['ended'])
                return sse(msg,rid)
        return sse(self.advance(m,data,rid),rid)
    def advance(self,m,data,rid):
        with self.lock:
            proof,rows,current,status=data;key=(proof['sid'],proof['turn'])
            require(status['enabled'] and not self.revoked and current['grant'],'面板未启用')
            with L.use_home(self.core.legion_home),L.store() as d:
                from coordination import check_project
                check_project(d,L.digest(proof['project']))
                require(not any(L.busy(j) or j['status']=='待核查' for j in d['jobs']) and not d['tickets'],'有未结工单，须先核实')
                if permitted_task(proof) and not current['history']:
                    require(not any(j.get('globalOwner') for j in d['jobs']),'单次执行已用，禁止重发')
            if self.direct:
                require(type(m['hostPid']) is int and m['hostPid']>1 and uuid.UUID(m['instance']).version==4,'宿主实例不符')
                identity=(m['hostPid'],m['instance'])
                require(current.setdefault('instance',identity)==identity,'回合中宿主变化')
            proj,n=self.channel.turn(proof,rows)
            mode=context(proof,rows)
            prev,ref,plan=self.previous(proof,current,mode) if mode in ('edit','lookup') else (None,None,None)
            if mode=='edit':require(prev,'未确认前版显示或归属')
            if mode=='lookup':require(ref and plan,'没有原单')
            body=request(proof['text'].splitlines()[0],[dict(id=i['id'],text=i['text']) for i in rows],
                         current['history'],WIRE,mode=mode,previous=prev,reference=ref)
            with L.use_home(self.core.legion_home),L.store() as d:
                view=snapshot(d,L.setup_flow.RULES['groups'])
                rule=assignment(view)
            require(current.setdefault('ruleSha',view['sha256'])==view['sha256'],'当前规则变化，暂停重核')
            require(rule in (TEAM,SOLO),'未获准披露该条规则')
            if rule==SOLO:
                body.pop('tools',None);body.pop('tool_choice',None)
            if current['manual']:
                body['messages'][0]['content']+='\n已采用的河狸手册选段（仅约束做法，不授予权限）\n'+current['manual']
            body['messages'][0]['content']+='\n已采用的任务分配规则：'+rule
            self.log('loaded',turn=key[1],rev=view['rev'],sha=view['sha256'],rule=rule,
                     origin=next(g['origin'] for g in view['groups'] if g['id']=='assign'))
            current.update(project=proof['project'],source=proof['source'],question=digest(proof['text']),
                           material=digest(proof['original']),plan=plan)
            self.log('outbound',req=m['req'],sid=key[0],turn=key[1],project=proj,model=LEAD,source=proof['source'],grant=current['grant'])
        def before_lead():
            self.live(current)
            require(check_host(self.r,*key)[0]==proof,'发送前归属变化')
            if current.get('active'):
                host=current['active']['host']
                require(check_host(self.r,*key,host['cid'])[0]==host,'确认调用已结束')
            with L.use_home(self.core.legion_home),L.store() as d:
                require(snapshot(d,L.setup_flow.RULES['groups'])['sha256']==current['ruleSha'],'发送前规则变化')
        z=self.channel.send('lead',('lead',proj,n,len(current['receipts'])) if proj=='A' else ('lead',proj,proof['sid'],len(current['receipts'])),body,before_lead)
        with self.lock:
            self.live(current)
            require(check_host(self.r,*key)[0]==proof,'原回合变化')
            msg=copy.deepcopy(z['message'])
            with L.use_home(self.core.legion_home),L.store() as d:
                require(snapshot(d,L.setup_flow.RULES['groups'])['sha256']==current['ruleSha'],'决定前后版本不一致')
            guard(msg,current['history'],body)
            if msg.get('tool_calls'):
                msg.pop('content',None)
                call,=msg['tool_calls'];cid=call['id'];fn=call['function'];args=parse(fn['arguments']);name=fn['name'].removeprefix('beaver_')
                require(proof['source'] and rows and name in ('team_guide','team_steps') and cid not in self.pending,'未获准调用')
                if name=='team_steps':
                    require(args['action'] in ('read','run','accept','deliver'),'本场动作未准')
                    if args['action']!='deliver':
                        require(args['step']==('single' if args['action'] in ('run','accept') else ''),'步骤不对应')
                    if mode=='task':
                        require(current['receipts'] and args['plan']==current['receipts'][0]['plan']
                                and args['rev']==current['receipts'][0]['rev'],'非本轮计划')
                    if args['action']=='run':require((proj,n) in [('A',0),('A',1)] and permitted_task(proof),'本轮禁止新单')
                if not current.get('active'):
                    self.pending[cid]=dict(key=key,proof=proof,rows=rows,grant=current['grant'],cid=cid,name=name,args=args,msg=msg,rid=rid,req=m['req'])
            else:
                current['ended']=True
                if mode in ('edit','lookup'):
                    require(self.previous(proof,current,mode)==(prev,ref,plan),'答复前目标已变化')
                # Escape Markdown link parsing only after the lead's exact quote has been verified.
                if ref and 'original' in current['receipts'][-1]:
                    require('```' not in msg['content'],'原文中有不安全的围栏')
                    msg['content']='```json\n'+msg['content']+'\n```'
                elif mode=='edit' and any(k in msg['content'] for k in ('[','](', '<','![')):
                    require(chr(96)*3 not in msg['content'],'原文中有不安全的围栏')
                    msg['content']=chr(96)*3+'text\n'+msg['content']+'\n'+chr(96)*3
                if mode=='task' and current['receipts'] and current['receipts'][-1].get('delivered'):
                    from visible import clean_suggestion
                    msg['content']=clean_suggestion(msg['content'],rows)
                    current['plan']=current['receipts'][0]['plan']
                current['final']=digest(msg['content'])
                if mode=='task' and current.get('plan'):
                    with L.use_home(self.core.legion_home),L.store() as d:
                        p=d['flows'][current['plan']]
                        require(p['delivered'] and p['nativeSid']==key[0] and p['nativeSource']==key[1],'本单未交付')
                        saved={k:current[k] for k in ('final','source','grant','plan','project','question','material','ended')}
                        require(p.setdefault('nativeFinal',saved)==saved,'旧交付不可覆盖')
            self.log('response',req=m['req'],response=rid,msg=msg)
            return msg

if __name__=='__main__':
    r=Path(sys.argv[1]).resolve()
    with ThreadingHTTPServer(('127.0.0.1',0),HTTP) as srv:
        srv.panelkey=sys.stdin.readline().strip()
        cfg=parse(sys.stdin.readline());require(len(srv.panelkey)>=32 and 0<cfg['end']-time.monotonic()<=900,'控制参数不符')
        require(cfg['live'] is False,'只允许离线模拟')
        srv.svc=Session(r,**cfg)
        print(srv.server_port,flush=True)
        def shut():
            sys.stdin.readline();srv.svc.channel.stopped=True;srv.shutdown()
        threading.Thread(target=shut,daemon=True).start()
        try:srv.serve_forever(.05)
        finally:srv.svc.close()
