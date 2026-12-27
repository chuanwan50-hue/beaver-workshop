"""Explicit, numeric-only free-plan commissions. No text, paths or chat metadata on the wire."""
import json,re,time
from pathlib import Path
from ledger import Blocked,need,digest,encode
from quote import compute
from local_tasks import parse

MODELS=('workbuddy/deepseek-v4.1-flash','workbuddy/glm-5.4')
PREFIX='免费协作 合成题 '
ROLES=('核算','复查')

def parse_request(text):
    text=text.strip()
    if not text.startswith(PREFIX):return
    x=text[len(PREFIX):]
    need(re.fullmatch(r'(?:合计 [0-9]{1,6}(?: [0-9]{1,6}){1,19}|比价 [0-9]{1,6}[+][0-9]{1,6} 和 [0-9]{1,6}[+][0-9]{1,6})',x),
         '仅接受合成整数。例「免费协作 合成题 合计 17 26 38」。不接收私有信息、任意正文或硬性预算。')
    m=parse(x)
    return dict(material=m,models=list(MODELS),level='high',policy='free-serial-v1',submissions=2)

def register(s,t,tid):
    e=t['event'];c=s['chats'][t['cid']]
    need(t['source'] and t['background'] and not c['active'] and not t.get('peer')
         and t['decision']['scope']==digest(e),'请核原聊天委托')
    # v2 readers must fail closed instead of performing this job as a local task.
    s['schema']=max(s['schema'],2)
    t['team']=dict(state='waiting',expires=int(time.time())+1200,owner=c['revision'],room=c['room'],
                   version=c['version'],steps=[dict(model=m,state='reserved',op='bw-'+digest([tid,i])[:36]) for i,m in enumerate(MODELS)])

def packet(t,index):
    if t.get('collab'):
        from collab import packet as text_packet
        return text_packet(t,index)
    plan=t['event']['team'];steps=t['team']['steps']
    return dict(op=steps[index]['op'],index=index,material=plan['material'],
                previous=steps[0]['parsed'] if index else None)

def expected(m,index):
    if index:return compute(m)
    if 'offers' in m:return dict(totals=compute(m)['totals'])
    return dict(partials=[sum(m['rows'][:i+1]) for i in range(len(m['rows']))])

def valid(w,s,tid,index,phase):
    if s['tasks'][tid].get('collab'):
        from collab import valid as valid_text
        return valid_text(w,s,tid,index,phase)
    from native import recheck
    from workbench import OWNER
    from delivery import file_data,first
    t=s['tasks'][tid];team=t['team'];e=t['event'];n=t['native'];c=s['chats'][t['cid']]
    p=team['steps'][index];a=t['decision'];plan=e['team']
    need(not s['exited'] and s['auto'] and not t['paused'] and not t['resume'] and not t.get('stopped') and not t.get('problem')
         and s['guarded'] and s['compatible'] and c['ready'] and c['synced'] and not c['active'] and not t.get('peer')
         and c['owner']==OWNER and c['revision']==team['owner'] and c['room']==team['room'] and c['version']==team['version']
         and t['version']==n['version']==e['version'] and c['auth']==a['auth']==n['authority'] and min(team['expires'],a['expires'])>time.time()
         and {'send','query','read','check','claim','present'}<=set(c['rights'])&set(t['rights'])
         and n['state']=='waiting' and c['origin']==e['origin']==n['target'] and c['turns'][e['turn']]==tid
         and a['scope']==digest(e) and n['turn']==e['turn'] and plan['material']==e['groups'][0]['material']
         and plan['models']==list(MODELS) and plan['policy']=='free-serial-v1' and plan['level']=='high' and plan['submissions']==2
         and team['state']=='waiting' and p['state']==phase and p['model']==MODELS[index]
         and p['op']=='bw-'+digest([tid,index])[:36],'暂停、到期或原单、选人、权限变化，未继续')
    if index:verify(team['steps'][0],plan['material'],0)
    need(first(t['link'])==n['name'] and file_data(Path(e['origin']['project'])/n['name'])==n['pending'].encode(),'查收位置已经变化')
    recheck(t)
    return t,p

def verify(p,m,i):
    r=p['proof']
    need(p['state']=='verified' and p['model']==MODELS[i] and p['rawHash']==digest(p['raw'])
         and p['parsed']==parse_answer(p['raw'],m,i) and p['response']==r['response'] and r['model']==p['model']
         and r['op']==p['op'] and r['effort']=='high' and r['status']==200 and r['matched'] and r['credits']>=0
         and p['seal']==digest([p['rawHash'],r,m,i]),'原件与回执待核')

def parse_answer(raw,m,i):
    need(type(raw) is str and 0<len(raw.encode())<=4096,'未收到有效原答')
    def exact(rows):
        need(len(rows)==len(dict(rows)),'回复含重复字段')
        return dict(rows)
    v=json.loads(re.sub(r'^\x60{3}(?:json)?\s*|\s*\x60{3}$','',raw.strip()),object_pairs_hook=exact)
    need(encode(v)==encode(expected(m,i)),'复算不一致，原答已保留')
    return v

def report(t,m):
    team=t['team']
    need(team['state']=='verified' and len(team['steps'])==2,'分步核算未通过')
    for i,p in enumerate(team['steps']):verify(p,m,i)
    return '\n'+detail(t)+'。两份原答均已按原题复算。\n'

def detail(t):
    team=t['team'];names={'reserved':'未发','possible':'发送待核','original':'已收待核','verified':'已核','held':'隔离待核'}
    labels=[]
    for i,p in enumerate(team['steps']):
        pr=p.get('proof') or p.get('billOnly') or {}
        state=names[p['state']]
        if p['state']=='possible' and p.get('raw'):state='原件已收，积分待核'
        if p.get('billOnly'):state='仅有用量，渠道没有返回原答，不能交付或重发'
        if not p.get('billOnly') and p['state']=='possible' and p.get('queried'):state+='，自动核对已结束，可在原聊天说「查收」仅查原号'
        if 'credits' in pr:state+=' '+str(pr['credits'])+' 免费积分'
        if p['state'] in ('possible','held','original'):state+=' '+p['op']
        labels.append(p['model'].split('/')[-1]+' '+(p.get('role') or ROLES[i])+' '+state)
    return ' · '.join(labels)+((' · '+team['reason']) if team.get('reason') else '')

def pick(data):
    from workbench import opened
    with opened(data) as w,w.change(None) as s:
        if s['auto'] and not s['exited']:
            for k,t in s['tasks'].items():
                team=t.get('team')
                if t.get('native',{}).get('state')!='waiting' or not team or any(p.get('billOnly') for p in team['steps']) or team['state']!='waiting' or t.get('problem') or t.get('stopped') or t['resume'] or t['paused']:continue
                if time.time_ns()-t['created']<2_000_000_000:continue
                for i,p in enumerate(team['steps']):
                    if p['state']=='verified':continue
                    if p['state'] in ('reserved','original'):return k,i,p['state']
                    if p['state']=='possible' and (p.get('lookup') or not p.get('queried') and p['next']<=time.time()):return k,i,'possible'
                    if t['event'].get('team',{}).get('flow'):continue
                    break

def hold(data,tid,reason):
    from workbench import opened
    with opened(data) as w,w.change('分步核算停止',tid) as s:
        team=s['tasks'][tid]['team']
        if team['state']=='waiting':team.update(state='held',reason=reason)

def pending(t,p):
    # Bound automatic lookups, never create another submission. Manual lookup remains available.
    if t['event'].get('team',{}).get('flow') and p.get('lookups',0)<3:
        p['lookups']=p.get('lookups',0)+1
        p.update(queried=False,next=time.time()+[3,10,30][p['lookups']-1])
    else:p['queried']=True

def run_one(data,channel,choice=None):
    """The opaque receiver reopens the journal for every check, including the final handoff."""
    from workbench import opened
    choice=choice or pick(data)
    if not choice:return False
    tid,i,phase=choice
    try:
        if phase=='reserved':
            # Never turn a previous preview's queue into a fresh model submission.
            # Legacy recovery below is lookup-only.
            with opened(data) as w,w.change('保留旧版历史，暂停旧队列',tid) as s:
                s['tasks'][tid]['resume']=True
                s['tasks'][tid]['problem']='旧版待办未交出，请核对原工作。'
            return False
        elif phase=='possible':
            # Keep the OS owner lock across both commit and handoff, as on submit.
            with opened(data) as w:
                with w.change(None) as s:
                    t,p=valid(w,s,tid,i,phase)
                    need(p.get('lookup') or not p.get('queried'),'已核对过原单')
                    ticket=p['ticket'];request=packet(t,i)
                    result=p.get('lookup')
                if not result:
                    # An interrupted read may be repeated by id. Only a completed read consumes the check.
                    result=channel.recover(request,ticket)
                    with w.change('保存原号查询回执',tid) as s:
                        t,p=valid(w,s,tid,i,phase)
                        if result:
                            need(result['op']==p['op'] and result['hash']==ticket['hash'],'原单不符')
                            p['lookup']=result
                        if result:p['queried']=True
                        else:pending(t,p)
            if not result:return False
        if phase!='original':
            with opened(data) as w,w.change('分步原件留存',tid) as s:
                t=s['tasks'][tid];p=t['team']['steps'][i]
                if t.get('stopped') or t['native']['state']!='waiting' or 'read' not in t['rights'] or 'read' not in s['chats'][t['cid']]['rights']:return False
                need(p['state']=='possible' and result['op']==p['op'] and result['hash']==ticket['hash'],'不接受其他原单')
                p.pop('lookup',None)
                if result.get('missing'):
                    p.update(state='held',missing=True)
                    t['team'].update(state='held',reason='发送端无登记，原号亦未见用量，保持隔离，禁止重发')
                    return False
                if result.get('unconfirmed'):
                    p.update(next=time.time()+5,http=result['status'])
                    if phase=='possible':pending(t,p)
                    return True
                if result.get('failure'):
                    p.update(state='held',failure=result['failure'])
                    t['team'].update(state='held',reason='网关限流，没有原答。积分待核，未继续或重发')
                    return False
                if result.get('billOnly'):
                    p['billOnly']=result['billOnly']
                    p['state']='held'
                    t['team'].update(state='held',reason='只有用量回执，无法交付，禁止重发')
                    return False
                p.pop('billOnly',None)
                p.update(response=result['response'],raw=result['raw'],rawHash=digest(result['raw']))
                if not result['proof']:
                    p.update(next=time.time()+(1 if t['event']['team'].get('flow') else 5 if t.get('collab') else 2))
                    if phase=='possible':pending(t,p)
                    return True
                p.update(state='original',proof=result['proof'])
        with opened(data) as w,w.change('逐项领取及复算',tid) as s:
            t,p=valid(w,s,tid,i,'original');m=t['event']['team']['material']
            if t.get('collab'):
                from collab import accept
                accept(t,i)
                return True
            p.update(parsed=parse_answer(p['raw'],m,i),seal=digest([p['rawHash'],p['proof'],m,i]),state='verified')
            verify(p,m,i)
            if i:t['team']['state']='verified'
    except Exception as exc:
        if isinstance(exc,Blocked) and str(exc) in ('原答的查收位置不符','原件未写完','未找到该聊天的唯一原件') and phase=='reserved':
            with opened(data) as w,w.change(None) as s:
                t=s['tasks'][tid]
                if t['team']['steps'][i]['state']=='reserved' and time.time_ns()-t['created']<15_000_000_000:return False
        with opened(data) as w,w.change('核对传输状态',tid) as s:
            p=s['tasks'][tid]['team']['steps'][i]
            if p['state']=='possible':
                if phase=='reserved':p['next']=time.time()+3
                if phase=='possible':
                    p.pop('lookup',None)
                    if isinstance(exc,(OSError,TimeoutError)):pending(s['tasks'][tid],p)
                    else:p['queried']=True
                return False
            if p['state']=='verified':return False
            if p['state']=='original':
                p['state']='held'
                s['tasks'][tid]['team'].update(state='rejected',reason='原件或验收依据未通过，保留原答，查收不会重发')
                return False
        reason=str(exc) if isinstance(exc,Blocked) else '渠道或原件未核实，保留原号，不会重发'
        hold(data,tid,reason)
    finally:channel.close()
    return True

def freeze(s,quit=False):
    for t in s['tasks'].values():
        team=t.get('team')
        if team and team['state']=='waiting':
            team.update(state='held',reason='已退出，未办项保持停止' if quit else '已暂停，未办项保持停止')
