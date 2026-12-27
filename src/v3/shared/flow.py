"""Public text, bounded multi-step workers. Recompute the authorised batches from verified replies."""
import re, math
from ledger import digest, need, encode
from collab import IDS, CLOUD, LEVELS, entry, public
from sessions import level
from delivery import file_data
from pathlib import Path

PREFIX='智能协作 公开文字 '
POLICY='public-steps-1'
MAX_STEPS=12
ONCE_RECIPIENTS=True

def constraints(q):
    need(not re.search(r'(?:预算|上限|限额|限次|最多|不超过|不多于|至多|只能|仅限|只许|限制|只用|不许超过|不超|限用|限)[^。；\n]{0,24}(?:元|块钱|美元|积分|次|tokens?|额度|费用)|(?:\d|[一二三四五六七八九十两])[\s]*(?:元以内|积分以内|次以内)|不要(?:提交|发送|协作)|只(?:预演|预览|本机)|仅(?:在)?本机|禁止(?:转交|外发)|不准(?:外发|联网)|不(?:要|许|能)调用',q,re.I),
         '本入口无法保证硬限额或不外发，未提交。')
    return q

def scope(q,mode,target):
    text=re.sub(r'\s+','',q.casefold())
    # “分别核对公开报价” is distributive. Leave “这部分别公开” and actual stop requests intact.
    text=re.sub(r'(?<!部)分别(?=核对|核算|复核|检查|计算|整理|比较|评估|查阅|讨论|回答|分析)', '逐一', text)
    need(not re.search(r'(?:只|仅|留|限)(?:在|供|给|限于)?(?:本机|本地|自己|预览|预演|内部)|(?:不|别|禁止|拒绝|暂停|停下|不要|不许|不得|暂缓|勿)(?:再|先|向外|将其|要|允许|可|能|得|做|对外|往外|进行|去|实际|真的){0,3}(?:外传|上传|出网|代办|办理|开工|派活|派单|执行|交办|发送|外发|调用|转交|共享|联网|提交|协作)|先别做|先不做|只讨论不|仅作预览|暂不处理|不要动手|先聊清楚',text),
         '本次要求仅预览、本地处理或暂缓，未向模型发送。')
    need(not re.search(r'(?:别|不|禁止|不要|不得|切勿|勿|不许|不准|拒绝|不允许|不可以|请勿).{0,10}(?:模型|AI|人工智能|搭档|第三方|任何人|外部|别人|他人|互联网|服务商|云端).{0,10}(?:看|知|读|收到|访问|见|接触|参与|获取|使用|得知|处理|收到)|(?:不|禁止|别|不要|勿|不得|不许).{0,8}(?:分享|披露|发送|上网|传输|透露|上传|外传|传出|给别人|传给|泄露|出本机|公开|外泄|离开本机)|只给自己|严禁外传|仅供内部|不出本机|本地处理|本机处理|机密内容|仅供本人|暂缓办理|暂不办理',text,re.I),
         '正文限制了外发或可见范围，未提交。')
    need(not re.search(r'(?:限|至多|最多|不得超过|不超|只能|仅限|只限|不得多于|不多于|控制在|少于|不许超过|不得多过).{0,10}(?:[0-9一二三四五六七八九十两]+|几)(?:个)?(?:人|位|名|家|个模型|个搭档|模型|次|轮)|(?:只问|仅问|单问|只请|只发给|仅发给|仅请|只允许|只邀请|只能让|仅让)[0-9一二三四五六七八九十两]+',text),
         '本次设有人数或调用次数限制，请先把名单和回答方式调整到指定范围，未发。')
    need(not re.search(r'(?:不|别|不用|不要|不准|禁止|不得|免|不必|无需|不能|不许|取消|停止)[^。！？；;!?]{0,5}(?:汇总|归纳|总结|追问|再问|提问|再讨论|返工|重写|修改|复验|复核|转发|再传)|(?:只|仅)(?:需|要|允许)?(?:各自|每人|每位|独立|分别)?(?:回答|发言|作答|答)(?:一|1)次',text),
         '本次限制了后续步骤，无法按所选流程完整执行，未发。')
    aliases={'deepseek':'deepseek','深度求索':'deepseek','智谱':'glm','glm':'glm','kimi':'kimi','月之暗面':'kimi','minimax':'minimax','海螺':'minimax'}
    names='|'.join(aliases)
    limits=re.findall(r'(?:只|仅|单独|只能|只准|只许|仅限)(?:允许|请|问|找|让|叫|给|发给|向|交给|委托|限|供|由|邀请|转给|用|咨询|转交给|能给|给到|托付给|让给|限于|分享给|能让|让给他)?(?:模型)?[「“:：]?('+names+r')',text)
    excluded=re.search(r'(?:不要|别|不让|禁止|不能|不可|不准|排除|不许|不得|不发给|不交给|除了)(?:再|让|给|发给|交给|问|邀请|调用|传给|用|请|包括|由){0,3}('+names+r')|(?:'+names+r')(?:不要|不参与|不得|不能|不可|除外)',text)
    need(not excluded,'正文排除了搭档，请先调整名单并去掉冲突要求，未发。')
    if limits:
        named=set(aliases[x] for x in re.findall(names,text))
        need(len(named)==1,'正文限定了多位搭档，请先核对名单，未发。')
        need(mode=='named' and all(aliases[x]==target for x in limits),'请用点名选择正文限定的唯一搭档，未发给其他人。')
    else:
        need(not re.search(r'(?:只问|只发给|仅限.{1,12}看|只允许.{1,12}看|只让.{1,10}参与|其他人不参与|不得转发|不许转发|仅发给)',text),
             '接收范围不明确，请先点名并核对正文。')

def cited(s,c,ref):
    k=ref['id'];t=s['tasks'][k]
    need(k in c['turns'].values() and t.get('collab') and t['native']['state']=='ready'
        and t['event']['origin']==c['origin'] and t['native']['target']==c['origin']
        and not any(t.get(x) for x in ['stopped','problem','resume','paused'])
        and t['decision']['scope']==digest(t['event']) and t['decision']['auth']==c['auth']
        and t['version']==t['native']['version']==ref['version']
        and {'read','forward'}<=set(t['rights'])&set(c['rights']),'仅可引用本聊天内仍可读取和转交的已交付版本')
    from collab import final_text
    need(t['team']['state']=='verified' and not any(p.get('billOnly') for p in t['team']['steps']),'原答尚未验收')
    from delivery import filename
    need(t['native']['name']==filename(t['event']['groups'][0]['material']['label'],k),'引用位置不符')
    text=final_text(t)
    need(text==t['final']['body'] and digest(text)==t['final']['sha'] and
         file_data(Path(c['origin']['project'])/t['native']['name'])==text.encode(),'引用成品已变化')
    i=ref['seq']
    need(0<=i<=len(t['team']['steps']),'原答序号不存在')
    value=public(t['team']['steps'][i-1]['raw'] if i else text,12000)
    need('sha' not in ref or ref['sha']==digest(value),'引用内容有变化')
    return value

def plan_for(s,c,q,live):
    constraints(q)
    saved=c['saved'] if c['active'] else None
    pref=s.get('preferences',{}).get('saved')
    from roster import selection
    choice=saved or selection(dict(s,_live=live),dict(c,code=True,active=False,saved=None))
    mode=saved['mode'] if saved else 'demand'
    target=saved['target'] if saved and mode=='named' else None
    m=re.fullmatch(r'(追问|执行|转办)\s+([0-9a-f]{12})\s+(\d{1,2})\s+(.+)',q,re.S)
    if m and m[4].startswith('@'):
        once=re.fullmatch(r'@([a-zA-Z0-9_.,-]+)\s+(.+)',m[4],re.S)
        need(saved and once and once[2].strip(),'请核对本轮收件人和要求，未发。')
        requested=once[1].split(',')
        if m[1]=='转办':
            need(requested==saved['members'],'转办名单已变，请重新预览。')
            mode,target='demand',None
        else:
            need(len(requested)==1 and requested[0] in saved['members'],'本轮只能点名一位本窗已选搭档。')
            mode,target='named',requested[0]
    else:once=None
    scope(once[2] if once else q,mode,target)
    ids=[target] if target else choice['members']
    need(ids and len(ids)==len(set(ids)) and all(k in IDS and k in live and k not in s['suspended'] for k in ids),
         '本轮需要可用的真实搭档，名单缺席或包含本机工具，整轮未发。请重新选择。')
    if mode=='all':need(len(ids)>=2,'请至少选两位讨论，单人可点名。')
    levels={k:level(entry(s,k),choice['exceptions'].get(k,choice['common'])) for k in ids}
    ctx=dict(q=q,members=ids,mode=mode,target=target,bot=bool(saved),allow_followup=True)
    if mode=='demand':ctx['process_evidence']=True
    ref=None
    if m:
        act,short,seq,ask=m.groups()
        if once:ask=once[2]
        need(saved and mode==('demand' if act=='转办' else 'named'),'追问或执行须点名，转办请选按需搭档')
        keys=[k for k in c['turns'].values() if k.startswith(short)]
        need(len(keys)==1,'当前聊天没有唯一对应的已交付任务')
        ref=dict(id=keys[0],version=s['tasks'][keys[0]]['version'],seq=int(seq))
        quote=cited(s,c,ref);ref['sha']=digest(quote)
        if act=='转办':
            ctx.update(q=ask,quote=quote)
        else:ctx.update(q=ask,action='followup' if act=='追问' else 'execute',quote=quote)
    elif re.match(r'^(追问|执行|转办)\s+',q):
        need(False,'引用格式为动作、12位任务号、原答序号、本次要求，空格分隔。未发。')
    plan=dict(material=dict(label='协作',kind='public',prompt=q),policy=POLICY,mode=mode,bot=bool(saved),flow=True,
              context=ctx,levels=levels,settings=s['settings'],selection=digest(saved),sourceRef=ref,
              preferences=None if saved else digest(pref),routes=[dict(model='workbuddy/'+IDS[k],effort=levels[k]['requested']) for k in ids])
    start=action(plan,[])
    need('jobs' in start,start.get('error','没有可执行步骤'))
    plan['jobs']=start['jobs']
    return plan

def action(plan,steps):
    ctx=plan['context']
    if plan['mode']=='demand':from auto_flow import next_action
    else:from bot_flow import next_action
    hist=[dict(member=p['member'],role=p['role'],raw=p['raw']) for p in steps]
    a=next_action(dict(ctx,history=hist))
    need(isinstance(a,dict) and len(a)==1,'步骤格式无效')
    if 'error' in a:return dict(error=str(a['error'])[:250])
    if 'final' in a:
        need(steps,'缺少实发原答')
        return dict(final=public(a['final'],48000).strip()+'\n')
    batch=a.get('jobs')
    need(isinstance(batch,list) and 0<len(batch)<=len(ctx['members']) and len(steps)+len(batch)<=MAX_STEPS,'任务分解无效或已到停止条件')
    result=[]
    for j in batch:
        k=j['member']
        need(k in ctx['members'] and set(j)=={'member','role','system','content'} and k not in [x['member'] for x in result],
             '步骤接收方不在名单或同一组内重复')
        need(type(j['role']) is str and 0<len(j['role'])<=32,'无效职责')
        public(j['content'],48000)
        need(type(j['system']) is str and 0<len(j['system'].encode())<16000,'指令超长')
        result.append(dict(j,model='workbuddy/'+IDS[k],effort=plan['levels'][k],batch=len(steps)))
    if plan['mode']=='all' and not steps:need([j['member'] for j in result]==ctx['members'],'全员缺席，整轮未发')
    return dict(jobs=result)

def extend(t,jobs):
    steps=t['team']['steps'];tid=t['event']['request']
    for j in jobs:steps.append(dict(j,state='reserved',op='bw-'+digest([tid,len(steps)])[:36]))

def packet(t,i):
    plan=t['event']['team'];p=t['team']['steps'][i]
    return dict(op=p['op'],index=i,policy=POLICY,model=p['model'],effort=p['effort']['requested'],
                role=p['role'],system=p['system'],content=p['content'],routes=plan['routes'] if i==0 else [])

def body(req):
    if 'member' in req:
        from work_channels import packet_body
        return packet_body(req)
    need(set(req)=={'op','index','policy','model','effort','role','system','content','routes'} and req['policy']==POLICY
         and re.fullmatch('bw-[0-9a-f]{36}',req['op']) and type(req['index']) is int and 0<=req['index']<MAX_STEPS
         and req['model'] in CLOUD and req['effort'] in LEVELS[CLOUD[req['model']]],'未核准的协作步骤')
    public(req['content'],48000)
    need(type(req['system']) is str and 0<len(req['system'].encode())<16000,'协作规则异常')
    return dict(model=req['model'],reasoning_effort=req['effort'],stream=False,
        messages=[dict(role='system',content=req['system']),dict(role='user',content=req['content'])])

def check_reply(t,i):
    p=t['team']['steps'][i];r=p['proof'];req=packet(t,i)
    need(p['state']=='verified' and p['rawHash']==digest(p['raw']) and p['ticket']['hash']==digest(req)
         and p['ticket']['wire']==digest(body(req)) and p['response'] and p['response']==r['response']
         and r['op']==p['op'] and r['model']==p['model'] and r['effort']==req['effort'] and r['matched'] is True
         and r['status']==200 and type(r['credits']) in (int,float) and math.isfinite(r['credits']) and r['credits']>=0
         and p['seal']==digest([p['rawHash'],r,req]),'协作原件、型号、档位或账单不符')

def replay(t,upto=None):
    plan=t['event']['team'];steps=t['team']['steps'];n=0
    need(plan['policy']==POLICY and plan['material']==t['event']['groups'][0]['material'],'正文或版本变化')
    while n<len(steps):
        a=action(plan,steps[:n]);jobs=a.get('jobs',[])
        need(jobs and n+len(jobs)<=len(steps) and (n or jobs==plan['jobs']),'缺少已登记的分工')
        for j,spec in enumerate(jobs,n):
            p=steps[j]
            need(all(p[k]==v for k,v in spec.items()) and p['op']=='bw-'+digest([t['event']['request'],j])[:36],'与原始分工不符')
            if p['state']=='verified':check_reply(t,j)
            elif upto is None or not n<=upto<n+len(jobs):need(False,'前序原件未核实')
        n+=len(jobs)
        if upto is not None and upto<n:
            need(n==len(steps),'未核实步骤后出现错误依赖')
            return
    return action(plan,steps)

def valid(s,c,t,i):
    plan=t['event']['team']
    need(plan['bot'] or plan['preferences']==digest(s.get('preferences',{}).get('saved')),'默认名单已经变更')
    if plan['sourceRef']:
        value=cited(s,c,plan['sourceRef'])
        need(value==plan['context'].get('quote'),'引用材料与原答有变')
    replay(t,i)

def accept(t,i):
    team=t['team'];steps=team['steps'];p=steps[i]
    public(p['raw'],24000)
    p.update(state='verified',parsed=dict(reason='原件与回执逐项核对'),seal=digest([p['rawHash'],p['proof'],packet(t,i)]))
    check_reply(t,i)
    if not all(v['state']=='verified' for v in steps):return
    a=replay(t)
    if 'jobs' in a:extend(t,a['jobs'])
    elif 'error' in a:team.update(state='rejected',reason=a['error'])
    else:
        team['state']='verified'
        t['final']=dict(version=t['version'],body=a['final'],sha=digest(a['final']))

def final_text(t):
    need(t['team']['state']=='verified','该任务尚未核准')
    return replay(t)['final']

def label(t):
    plan=t['event']['team']
    if plan['mode']=='named':return '点名原答，未经异家验收'
    if plan['mode']=='all':return '全员原答已齐，首位兼任主持，汇总另计'
    if not plan.get('flow'):return '已由另一家模型验收'
    steps=t['team']['steps']
    return '本次按需协作 · '+('单人自查' if len({p['member'] for p in steps})==1 else '多模型分工')+' · '+str(sum(p['role'].startswith('返工') for p in steps))+' 次返工'
