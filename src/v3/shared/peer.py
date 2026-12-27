"""Optional independent text checks. Only the trusted host owns the one-shot transport."""
import json,time,re
from ledger import digest,need,encode
from quote import compute

def arm(w,origin_scope,project,material,operation,model,effort,expires):
    need(type(expires) is int and time.time()<expires<=time.time()+1800,'临时核算已到期')
    need(re.fullmatch(r'[A-Za-z0-9._-]{12,90}',operation) and model and effort,'核对编号、模型和档位')
    with w.change('原聊天单次核对许可',operation) as s:
        need(not s.get('peer') and not s['tasks'] and s['auto'] and not s['exited'],'已有操作，不重复登记')
        s['peer']=dict(scope=str(origin_scope),project=str(project),material=digest(material),model=model,
                       effort=effort,operation=operation,expires=expires,remaining=1,state='armed')

def bind(s,t,tid):
    p=s.get('peer')
    if not p or p['state']!='armed' or not t.get('source') or not t['background']:return
    e=t['event']
    if t['source']['scope']!=p['scope'] or e['origin']['project']!=p['project'] or digest(e['groups'][0]['material'])!=p['material']:return
    need(p['expires']>time.time() and p['remaining']==1,'核对许可已到期')
    p.update(state='waiting',tid=tid,request=e['request'],origin=digest(e['origin']),version=e['version'],
             auth=t['decision']['auth'],turn=e['turn'],input=t['input'])
    t['peer']=dict(state='waiting',operation=p['operation'],model=p['model'],effort=p['effort'])

def valid(w,s,operation,state):
    p=s['peer'];tid=p['tid'];t=s['tasks'][tid];c=s['chats'][t['cid']];e=t['event']
    need(operation==p['operation']==t['peer']['operation'] and p['state']==state==t['peer']['state'],'原单状态有变化，停止操作')
    need(c['ready'] and not s['exited'] and s['auto'] and not t.get('stopped') and not t.get('problem') and not t['paused']
         and not t['resume'] and p['expires']>time.time() and c['auth']==p['auth'] and p['version']==t['version']==e['version']
         and p['turn']==e['turn'] and p['request']==e['request'] and p['input']==t['input'] and p['origin']==digest(c['origin'])==digest(e['origin'])
         and t['decision']['scope']==digest(e) and t['native']['state']=='waiting','原聊天、权限或材料已变')
    need({'send','read','check','present'}<=set(c['rights'])&set(t['rights']),'缺少权利')
    material=e['groups'][0]['material']
    need(digest(material)==p['material'] and e['origin']['project']==p['project'] and t['source']['scope']==p['scope'],'材料或项目不符')
    from native import recheck
    recheck(t)
    return p,t,material

def dispatch(root,approval,start):
    from workbench import opened
    with opened(root) as w:
        with w.change('模型核对可能已发',approval['operation']) as s:
            p,t,m=valid(w,s,approval['operation'],'waiting')
            need(all(approval.get(k)==p[k] for k in ('model','material','scope','project','effort','operation','expires')) and p['remaining']==1,'本次许可不匹配')
            p.update(remaining=0,state='possible',at=time.time())
            t['peer']['state']='possible'
        # Hold the OS lock through synchronous handoff, release before awaiting the answer.
        return start(p,m)

def receive(root,operation,model,rid,original):
    from workbench import opened
    with opened(root) as w:
        with w.change('收到模型原件',operation) as s:
            p=s['peer']; t=s['tasks'][p['tid']]
            need(p['operation']==operation and p['state']=='possible' and rid and not t['peer'].get('raw'),'仅收原单，不重复领取')
            p['state']='received'
            t['peer'].update(state='received',id=rid,actual=model,raw=original,rawDigest=digest(original))
        with w.change('核准模型回件',operation) as s:
            p,t,m=valid(w,s,operation,'received')
            need(p['model']==model and type(original) is str and len(original)<8192,'型号或正文不符，保留原件')
            parsed=json.loads(re.sub(r'^```(?:json)?\s*|\s*```$','',original.strip()))
            need(encode(parsed)==encode(compute(m)),'模型核对未通过，不放行错误稿')
            p['state']='verified'
            t['peer'].update(state='verified',claimed=True,verified=digest(parsed))
        return p['tid']

def evidence(t,material):
    if t.get('team'):
        from teamwork import report
        return report(t,material)
    peer=t.get('peer')
    if not peer:return ''
    need(peer['state']=='verified' and peer['verified']==digest(compute(material)) and peer['claimed']
        and peer['rawDigest']==digest(peer['raw']) and peer['actual']==peer['model'],'独立核对尚未通过')
    return '\n核对模型 · '+peer['actual'].split('/')[-1]+'，原始回件已逐项复算。\n'
