"""仅用于隔离实操。原生一次许可绑定当前进行中的工具调用，核稿的内部步骤不另取宿主许可。"""
import hmac,time,uuid,re
import legion as L
from native import check_host,require,enc,parse,digest,permitted_task
from 样本 import QUESTION
from 冲突 import local
from rule_view import snapshot
from adopted import assignment,TEAM,SOLO
from coordination import check_project

def verify_tail(current,tail,ms,ps,turn):
    offers=current['offers']
    require(len(tail)==len(offers)*2,'确认历史不符')
    for o,msg,res in zip(offers,tail[::2],tail[1::2]):
        cid=o['cid'];call,=msg['tool_calls']
        require(msg['role']=='assistant' and msg['content']==o['notice'] and call['id']==cid and
                call['function']['name']=='beaver_'+o['name'] and parse(call['function']['arguments'])==o['args'],'确认内容变化')
        part,=[v for i,v in ps if v.get('callID')==cid and ms[i].get('parentID')==turn]
        require(part['tool']=='beaver_'+o['name'] and part['state']['status']=='completed' and
                part['state']['input']==o['args'] and part['state']['output']==o['output'] and
                res==dict(role='tool',tool_call_id=cid,content=o['output']),'授权回执不符')

def scope(proof,grant,action,cid):
    return (proof['sid'],proof['project'],proof['turn'],proof['source'],grant,action,
            digest(enc([proof['original'],proof['text'],cid])))

def approval_key(cur,p):
    return (*cur['instance'],p['key'][0],p['proof']['project'],p['grant'],p['name'],cur['ruleSha'])

def decision(svc,x):
    raw=x['raw']
    secret=bytes.fromhex(parse((svc.r/'binding.json').read_bytes())['verify'])
    require(hmac.compare_digest(hmac.digest(secret,raw.encode(),'sha256').hex(),x['mac']),'确认来源不符')
    instance,sid,cid,mid,name,request,reply=parse(raw)
    with svc.lock:
        p=svc.pending.get(cid)
        if not p or 'offer' not in p:return 'stopped'
        o=p['offer'];cur=svc.turns[p['key']]
        require(cur['instance'][1]==instance and p['key'][0]==sid and name=='beaver_'+p['name']
                and 'decision' not in o and request.startswith('per_'),'确认归属不符')
        _,_,_,ms,ps=check_host(svc.r,*p['key'])
        require(ms[mid]['parentID']==p['key'][1] and [v['text'] for i,v in ps if i==mid and v['type']=='text']==[o['notice']]
                and [v['tool'] for i,v in ps if i==mid and v.get('callID')==cid]==[name],'原生询问不符')
        key=approval_key(cur,p)
        if reply=='reuse':
            require(svc.always.get(key)==request,'未获本聊天持续许可')
            svc.live(cur)
            require(time.monotonic()<svc.channel.end and not svc.channel.stopped,'本场已停止')
            o.update(decision=reply,request=request)
            svc.log('reuse',sid=sid,turn=p['key'][1],cid=cid,request=request,tool=p['name'])
            return reply
        svc.always.pop(key,None)
        o.update(decision=reply,request=request)
        svc.log('choice',sid=sid,turn=p['key'][1],cid=cid,request=request,reply=reply)
        if reply not in ('once','always'):
            svc.gate.drop(sid);svc.pending.pop(cid);cur['ended']=True
            svc.log('deny' if reply=='reject' else 'stop',sid=sid,turn=p['key'][1],cid=cid)
        return reply

def handle(svc,m,x,data,rid):
    proof,rows,cur,status=data
    sid,turn=proof['sid'],proof['turn'];key=(sid,turn)
    require(svc.direct and type(m['hostPid']) is int and m['hostPid']>1 and uuid.UUID(m['instance']).version==4,'非当前宿主')
    identity=(m['hostPid'],m['instance'])
    require(cur.setdefault('instance',identity)==identity,'宿主变化')
    if 'answer' in cur:
        svc.live(cur)
        require(cur['proof']==proof and cur['final']==digest(cur['answer']['content']),'已批准的回合发生变化')
        cur['ended']=True
        return cur.pop('answer')
    text=proof['text']
    if text==QUESTION or re.fullmatch('请把“[^”\n]{1,100}”改口语一点。',text):
        return local(svc,proof,cur,m,x)
    if permitted_task(proof)=='review' and proof['turn']==proof['source'] and rows:action='send'
    elif text=='给我看看帮手的原话。' and proof['source']:action='read'
    else:
        cur['ended']=True
        ans='没有批准任何操作。请在原聊天明确提出核稿或查原话的请求。'
        svc.log('local_only',sid=sid,turn=turn,source=proof['source'],question=digest(text),answer=digest(ans))
        return dict(role='assistant',content=ans)
    require(status['enabled'] and not svc.revoked and cur['grant'],'面板未启用')
    require(time.monotonic()<svc.channel.end and not svc.channel.stopped,'本场已停止')
    with L.use_home(svc.core.legion_home),L.store() as d:
        check_project(d,L.digest(proof['project']))
        require(not any(L.busy(j) or j['status']=='待核查' for j in d['jobs']) and not d['tickets'],'有未结工单，须先核实')
        if action=='send':require(not any(j.get('globalOwner') for j in d['jobs']),'单次执行已用，禁止重发')
        view=snapshot(d,L.setup_flow.RULES['groups'])
        solo=assignment(view)==SOLO and action=='send'
        require((solo or assignment(view)==TEAM) and cur.setdefault('ruleSha',view['sha256'])==view['sha256'],'规则不符')
    require(proof['project']==str(svc.r/'A') and svc.projects.get(proof['project']) is True,'项目未获准')
    if action=='read':
        if 'steps_ask' not in svc.ask:return None
        _,ref,plan=svc.previous(proof,cur,'lookup')
        require(ref and plan,'没有原单')
    else:
        require(len(check_host(svc.r,*key)[2])==1,'仅限首轮核稿')
        ref={}
    names=(['team_guide'] if action=='send' and 'guide_ask' in svc.ask else [])+(['team_steps'] if 'steps_ask' in svc.ask else [])
    offers=cur.setdefault('offers',[]);name=names[len(offers)]
    more=len(names)>len(offers)+1
    if action=='read':desc='仅让本机模拟主导查本聊天已交付的帮手原话一次，不派单。'
    elif more:desc='仅同意本次查看分工，不发送材料。核稿前会单独询问执行权限。'
    else:desc='仅本次核稿。把公开说明和宣传稿交给本机模拟主导和一位模拟帮手，核对、验收并交付一次，内部报价不交出。'
    if solo:desc='仅由本机模拟主导核对两段公开文字，不派单，不交出报价。'
    match_key=(*identity,sid,proof['project'],cur['grant'],name,cur['ruleSha'])
    if match_key in svc.always:
        notice='按本聊天已确认的权限查原单，不再派单，费用为零。'
    else:
        notice=desc+'费用为零。90 秒内选 Allow once 仅允许这次，选 Reject 拒绝。Allow always 再确认后，本聊天同工具在现有授权内免重复询问，重启失效，不增加派单次数。'
    if svc.channel.live:
        notice=notice.replace('本机模拟主导','DeepSeek 主导').replace('一位模拟帮手','GLM 帮手').replace('费用为零。','使用喜鹊 WorkBuddy，套餐扣减未知。')
    args={} if name=='team_guide' else dict(action='read' if action=='read' else 'run',plan=ref.get('plan',''),
        rev=ref.get('rev',''),step='' if action=='read' else 'single',receipt='',evidence='')
    cid='call_'+uuid.uuid4().hex
    o=dict(cid=cid,solo=solo,action=action,name=name,args=args,notice=notice,more=more)
    offers.append(o)
    cur['proof']=proof
    code=svc.gate.offer(scope(proof,cur['grant'],action,cid),time.monotonic())
    svc.pending[cid]=dict(key=key,proof=proof,rows=rows,grant=cur['grant'],cid=cid,name=name,args=args,offer=o,
                          code=code,req=m['req'],rid=rid,meta=m)
    svc.log('offer',sid=sid,turn=turn,cid=cid,action=action,tool=name,notice=notice)
    return dict(role='assistant',content=notice,tool_calls=[dict(type='function',id=cid,function=dict(name='beaver_'+name,arguments=enc(args)))])

def execute(svc,p,host):
    o=p['offer'];cur=svc.turns[p['key']];sid,turn=p['key'];cid=p['cid'];action=o['action']
    require(o.get('decision') in ('once','always','reuse') and cur['offers'][-1] is o and not cur['ended'],'没有本次确认')
    if not svc.gate.take(scope(host,p['grant'],action,cid),p['code'],time.monotonic()):
        svc.log('stop',sid=sid,turn=turn,cid=cid,reason='单次确认失效')
        text='这次确认已经失效，未派单或查件。'
        cur.update(final=digest(text),answer=dict(role='assistant',content=text))
        o['output']='确认失效'
        return o['output']
    svc.live(cur)
    with svc.lock:
        require(time.monotonic()<svc.channel.end and not svc.channel.stopped,'本场已停止')
        key=approval_key(cur,p)
        if o['decision']=='always':svc.always[key]=o['request']
        if o['decision']=='reuse':require(svc.always.get(key)==o['request'],'原许可失效')
        svc.log('approve',sid=sid,turn=turn,cid=cid,action=action,via=o['decision'],request=o['request'])
    if o['more']:
        o['output']='已确认本次查看分工，尚未派单。'
        return o['output']
    active=cur['active']=dict(host=host,action=action,run=None)
    order=['guide','run','accept','deliver'] if action=='send' else ['read']
    if o['solo']:order=[]
    try:
        for step in order+[None]:
            svc.live(cur)
            require(check_host(svc.r,sid,turn,cid)[0]==host,'当前原生调用已结束')
            m=dict(p['meta'],req=str(uuid.uuid4()))
            msg=svc.advance(m,(p['proof'],p['rows'],cur,svc.core.status()),uuid.uuid4().hex)
            if step is None:
                require(cur['ended'] and not msg.get('tool_calls') and cur['final']==digest(msg['content']),'未交付')
                cur['ended']=False;cur['answer']=msg
                o['output']='已按这次确认完成核稿。' if action=='send' else '已按这次确认取回原话。'
                return o['output']
            call,=msg['tool_calls'];fn=call['function'];args=parse(fn['arguments']);name=fn['name'].removeprefix('beaver_')
            require(('guide' if name=='team_guide' else args['action'])==step,'超出本次动作')
            # 内部步骤各有独立防重编号，实际释放必须回查仍在运行的原生调用。
            sub=cid if step in ('run','read') else cid+'-'+step
            if step=='run':active['run']=(cid,args['plan'])
            e={k:v for k,v in host.items() if k not in ('original','text')}
            e.update(grant=p['grant'],cid=sub,name=name,args=args)
            svc.log('inside',parent=cid,step=step,modelCall=call['id'],cid=sub)
            svc.execute_step(e,host,dict(p,msg=msg),p['rows'])
    finally:cur.pop('active',None)
