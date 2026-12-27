"""Offline host and deterministic receiver. Only packaged in the separate showcase."""
import json,os,sys,time,threading
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import legion as L, global_link as G, coordination as C

SAMPLE=['周末排队太久','拿铁温度刚好','店员帮忙打包','座位旁没有插座','私密甲·电话尾号3812','蛋糕不够新鲜','外卖包装漏了','取餐叫号听不清','杯盖松动烫手','新品桂花香很淡','私密乙·会员编号7251','门口停车不方便']
LABELS=['等候','饮品','服务','设施','本地','餐食','包装','取餐','安全','饮品','本地','交通']
DEFAULT=dict(other=False,mode='split',sort='workshop',review='local',only='workshop',parts=2,parallel=2,calls=3,repair=True,extend=False)

def do(op,**kw):return L.action(dict(v=1,op=op,**kw))

class Host:
    def __init__(self,root):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
        os.environ.update(HOME=str(self.root),LEGION_HOME=str(self.root/'workshop'),CODEX_HOME=str(self.root/'.codex'),LEGION_PANEL_SESSION='offline-showcase',LEGION_LAUNCH='',LEGION_WORKER='')
        self.first_sent=threading.Event();self.lock=threading.Lock();self.fault='';self.who='A';self.turn=L.uid();self.model='gpt-6';self.traffic=[]
        self.tools=[]
        for kind in ('codex','agy'):
            path=self.root/'bin'/kind;path.parent.mkdir(exist_ok=True)
            if not path.exists():path.touch(mode=0o700)
            self.tools.append(dict(kind=kind,path=str(path),name='模拟'+kind))
        L.clients.paths=lambda:[self.root/'bin'];L.clients.scan=lambda:self.tools
        L.clients.discover=lambda k,p:['gpt-6' if k=='codex' else 'gemini-4-neon']
        L.clients.call=self.receive;L.clients.panel_parent=lambda:True
        def denied(*a,**kw):raise RuntimeError('演示禁止连接外部服务或打开其他客户端。')
        L.clients.activate=L.clients.confirm=L.network=denied
        with L.store() as d:
            self.key=d.get('globalLink',{}).get('key',''); self.plan=d.get('demoActive',{}).get('A','')

    def setup(self,s):
        C.scope(s)
        with L.store() as d: empty=not d['members']; registered=bool(d.get('globalLink',{}).get('record'))
        if empty:
            first=do('plan',mode='desktop',online=True)
            assert first['pick'][0] and first['pick'][1] and not first['pick'][2]
            do('save_plan',token=first['token']);draft=do('plan',mode='draft',online=True)
            assert first['pick']==draft['pick'];do('apply_plan',token=draft['token'])
        if registered:
            with L.store() as d:
                if not d['globalLink'].get('coord'): raise ValueError('请先核对旧入口。')
        do('global_on',rev=do('settings')['rev'],acknowledged=True,routine=True,coord=s)
        with L.store() as d:
            self.key=d['globalLink']['key']
            if not registered:d['demoActive']={};self.plan=''
            return dict(renewed=registered,names=L.setup_flow.settings(d)['activeNames'],tools=[t['name'] for t in G.available(d['globalLink'])])

    def receive(self,kind,endpoint,model,msg,*a,**kw):
        assert kind=='agy' and endpoint==self.tools[1]['path'] and model=='gemini-4-neon'
        if kw.get('probe'):
            assert msg==L.setup_flow.PROBE
            return dict(answer='LEGION_OK',served=model)
        rows=json.loads(msg.splitlines()[-1]);ids=[r['id'] for r in rows]
        assert all(x not in msg for x in ('私密甲','私密乙','3812','7251','个人偏好样本'))
        assert not set(ids)&{'05','11'}
        kw['before_send']()
        with self.lock:self.traffic.append(dict(ids=ids,model=model,body=msg,at=time.time()))
        if '01' in ids:self.first_sent.set()
        if self.fault=='lost' and '09' in ids:
            self.first_sent.wait(2)
            raise TimeoutError()
        if self.fault=='slow':time.sleep(0.35)
        if self.fault=='inflight':
            for _ in range(60):
                if a[0]():raise TimeoutError()
                time.sleep(.1)
        urgent='按处理紧急程度' in msg
        answer=[]
        for r in rows:
            i=int(r['id'])-1
            if r['id']=='09' and self.fault in ('wrong','twice') and ('仅补缺项' not in msg or self.fault=='twice'):
                answer.append(dict(id='08',text='取餐 · 取餐叫号听不清'));continue
            label=('优先处理' if i in (6,8) else '例行跟进') if urgent else LABELS[i]
            answer.append(dict(id=r['id'],text=label+' · '+r['text']))
        return dict(answer=json.dumps(answer,ensure_ascii=False),served=model,receiptId='local-'+L.uid())

    def rpc(self,name,**args):
        meta=dict(threadId=self.who,sessionId=self.who,callId=L.uid())
        meta['x-codex-turn-metadata']=dict(thread_id=self.who,session_id=self.who,turn_id=self.turn,model=self.model)
        return G.call(L,self.key,dict(name='team_'+name,arguments=args,_meta=meta))

    def steps(self,action,k='',receipt='',evidence=''):
        return self.rpc('steps',action=action,step=k,receipt=receipt,evidence=evidence,plan=self.plan,rev=str(self.rev))

    def start(self,scenario,*,event=None,deadline=None):
        self.first_sent.clear()
        self.fault=scenario; rows=[dict(id='%02d'%i,text=t,share=i not in (5,11)) for i,t in enumerate(SAMPLE,1)]
        specs=[dict(id=k,ids=[r['id'] for r in data if r['share']],needs=[],category='sort') for k,data in [('A',rows[:6]),('B',rows[6:])]]
        specs.append(dict(id='merge',ids=[],needs=['A','B'],category='merge'))
        with L.store() as d:
            l=G.gate(L,d,self.key)
            cap=dict(version='离线原窗 1',tools=G.tools_ready(l),brief=G.tool_mode(l)=='plan',isolated=True,wake=scenario!='wait')
            ext={k:'unsent' for k in ('A','B')} if scenario=='declined' else {}
            if scenario=='offline':ext={'A':'pending','B':'pending'}
            self.plan=C.register(L,d,L.digest(self.who),self.model,'店铺'+self.who,event or L.uid(),rows,specs,capability=cap,external=ext,deadline=deadline)
            d.setdefault('demoActive',{})[self.who]=self.plan
        self.guide()

    def guide(self):
        self.turn=L.uid();guide=self.rpc('guide');self.rev=guide['rev'];return guide

    def evaluate(self,out):
        for row in out['steps']:
            if row['phase']!='待验收':continue
            with L.store() as d:urgent=d['flows'][self.plan]['criteria'].get(row['step'])=='urgency'
            def matches(item):
                i=int(item['id'])-1
                label=('优先处理' if i in (6,8) else '例行跟进') if urgent else LABELS[i]
                return item['text']==label+' · '+SAMPLE[i]
            good=row['check']['ok'] and all(matches(x) for x in row['rows'])
            out=self.steps('accept' if good else 'rework',row['step'],row['receipt'],'逐项核对编号、分类与对应原文一致' if good else '编号或分类未通过，复核相关项')
        return out

    def process(self,out):
        out=self.evaluate(out)
        if any(r['phase']=='待返工' for r in out['steps']):out=self.evaluate(self.steps('run'))
        if all(r['phase'] in ('已验收','可汇总') for r in out['steps']):out=self.steps('deliver',evidence='对照两店编号、原文和当前版本，私密项留在本窗')
        return out

    def command(self,a):
        op=a['op']; self.who=a.get('who','A')
        with L.store() as d:self.plan=d.get('demoActive',{}).get(self.who,'')
        if op=='confirm':
            result=self.setup(a['scope'])
            result['active']={}
            if result['renewed']:
                with L.store() as d:projects=list(d.get('demoActive',{}))
                for project in projects:result['active'][project]=self.command(dict(op='read',who=project))
            return result
        if op=='disable':
            do('global_off');blocked=False
            try:self.guide()
            except ValueError:blocked=True
            return dict(blocked=blocked)
        self.guide()
        if op=='interrupt':
            with L.store() as d:
                p=C.owned(L,d,G.gate(L,d,self.key,collecting=True),L.digest(self.who),self.model,self.plan)
                if p.get('interruptKey')!=a.get('event') or not a.get('event'):raise ValueError('请等待当前任务开始。')
                C.stop(d,p,True)
                return dict(stopped=True)
        if op=='title':return dict(title='两家店的顾客，最想我们改什么？')
        if op in ('normal','wrong','twice','wait','lost','declined','offline','slow','inflight'):
            if self.plan and self.steps('read')['remind']:raise ValueError('这批回执还没核对，请先点继续核对或在悬浮条选稍后。')
            event=a.get('event') or L.uid()
            self.start(op,event=event)
            if op=='inflight':
                with L.store() as d:d['flows'][self.plan]['interruptKey']=a.get('event','')
            out=self.steps('run')
            if op!='wait' and not out['stopped']:out=self.process(out)
        elif op=='continue':out=self.process(self.steps('read'))
        elif op=='urgency':
            self.steps('urgency','B');out=self.process(self.steps('run'))
        elif op in ('summary','detail'):
            out=self.process(self.steps(op))
        elif op=='replay':
            out=self.steps('read')
        elif op=='previous':
            with L.store() as d:
                l=G.gate(L,d,self.key,collecting=True)
                plans=[p['id'] for p in d.get('flows',{}).values() if p['grant']==l['grant'] and p['owner']==L.digest(self.who) and p['model']==self.model and p['epoch']==d['leadEpoch'] and not p['withdrawn']]
                if self.plan not in plans or len(plans)<2:raise ValueError('本聊天只有这一件。')
                self.plan=plans[plans.index(self.plan)-1];d['demoActive'][self.who]=self.plan
            out=self.steps('read')
        else:out=self.steps(op)
        with L.store() as d:
            p=d['flows'][self.plan];out['trace']=[]
            out['historyCount']=sum(f['owner']==p['owner'] and f['grant']==p['grant'] and not f['withdrawn'] for f in d['flows'].values())
            for x in p['attempts']:
                j=C.job_for(d,x['job']);out['trace'].append(dict(step=x['step'],ids=x['ids'],state=x['state'],retry=bool(x['retry']),job=x['job'][:8],phase=L.workshop.phase(j) if j else '未交接',reason=j.get('evidence','') if j else '',body=x.get('body',''),version=x['version'],answer=j.get('answer','') if j else ''))
        return out

if __name__=='__main__':
    os.umask(0o077)
    try:
        root=Path(sys.argv[1]).resolve()
        if root.name!='离线用户' or not (root.parent/'.demo-home').is_file():raise ValueError('缺少隔离环境。')
        result=Host(root).command(json.load(sys.stdin))
    except Exception as e:result=dict(error=str(e) or type(e).__name__)
    print(json.dumps(result,ensure_ascii=False))
