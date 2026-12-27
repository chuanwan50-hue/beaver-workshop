"""Single-chat panel cues and immutable, per-answer references for work in progress."""
from ledger import digest, need, Blocked
from workbench import opened
import time


def request(data, context, recheck):
    import bot_actions as bot, switchboard as sw
    with opened(data) as w, w.change('从原聊天唤起快选') as s:
        cid,c=bot._chat(s,context)
        need(sw.alive(s) and recheck(context), '请从运行中的原聊天重新打开搭档选择')
        event=digest([cid, context['turn'], context.get('event'), context.get('call'), bot._authority(s,cid,c)])
        queue=s.setdefault('quickRequests',{})
        cutoff=time.time()-60
        for name in [n for n,row in queue.items() if row['at']<cutoff]:
            del queue[name]
        queue.setdefault(event,dict(id=event,code=c['code'],stamp=bot._authority(s,cid,c),
                                     turn=context['turn'],at=time.time(),consumed=False))
        return dict(state='requested',code=c['code'],id=event,enabled=c.get('active',False),
                    notice='已向本机快选发出请求。保存名单前不会邀请。')


def take(w):
    import bot_actions as bot, switchboard as sw, roster
    with w.change(None) as s:
        if not sw.alive(s) or not any(not e['consumed'] for e in s.get('quickRequests',{}).values()):
            return dict(event=None)
    with w.change('核对并领取快选请求') as s:
        for e in sorted(s.get('quickRequests',{}).values(),key=lambda x:x['at']):
            if e['consumed']:continue
            e['consumed']=True
            try:cid,c=roster.identify(s,e['code'])
            except Blocked:continue
            if (not sw.alive(s) or not 0<=time.time()-e['at']<60 or not cid
                or e['turn']!=c.get('hostTurn') or e['stamp']!=bot._authority(s,cid,c)):continue
            return dict(event=dict(id=e['id'],code=e['code']))
        return dict(event=None)


def linked(s,c,key):
    import bot_actions as bot
    cid=digest(c['origin'])
    rows=[v for v in s.get('workOrders',{}).get('native',{}).values()
          if v['order']==key and v['owner']==s.get('hostPrincipals',{}).get(cid)]
    need(len(rows)==1,'请回原聊天核对这条发言')
    link=rows[0]
    order,host=bot._allowed_order(s,cid,c,link)
    need(host,'尚未收到可核对的发言')
    return link,order,host


def selection(s,c,key,index):
    import bot_actions as bot, host_lead, work_policy
    link,order,host=linked(s,c,key)
    rows=host_lead._view(host,link['turn'])['steps']
    need(type(index) is int and 1<=index<=len(rows),'请选一位成员的完整原答')
    p=rows[index-1]
    need(p['status']=='received' and p.get('sha') and p.get('raw'),'未收齐这条原答，不能引用')
    grant=bot._source_grant(s,c,link['turn'])
    turn=s.get('nativeTurns',{}).get(link['key'],{})
    permitted=bool(grant and 'forward' in c['rights'] and not turn.get('forwardRestricted',True)
                   and not turn.get('paused') and host.get('readEpoch',1)>=c.get('hostForwardFrom',1))
    if permitted:
        try:work_policy.check(s,key,p['member'],'forward',step=p['id'],attempt=link['ops'][p['op']])
        except Blocked:permitted=False
    if p['id'] in host.get('omitted',{}):permitted=False
    seal=digest([key,p['id'],p['sha'],p['version'],p['member'],grant,c['auth']])
    # Keep positions stable even when another member has not yet replied.
    record=dict(task=link['turn'],seal=seal,grant=grant,originals=rows,fromOperation=link.get('operation'))
    view=dict(version=p['version'],originals=[dict(r,text=r.get('raw','')) for r in rows],canQuote=permitted)
    return record,view


def source(s,c,key,index):
    import bot_actions as bot
    if key in c.get('hostResults',{}):return c['hostResults'][key],bot.read(c,key,s)
    return selection(s,c,key,index)


def check(s,c,src):
    item,view=source(s,c,src['task'],src['index'])
    need(item['task']==src['originalTask'] and view['version']==src['version'] and
         item['seal']==src['seal'],'原发言已更换或撤销，请重新选段')
    return view


def local(s,c,req,stamp,authority):
    keys=('task','version','index','start','end','quote')
    need(all(k in req for k in keys) and req['recipients']==[] and
         all(type(req[k]) is int for k in keys[1:5]),'请选择要操作的原话，无需指定收件人')
    key,index=req['task'],req['index']
    item,view=source(s,c,key,index)
    need(1<=index<=len(view['originals']) and view['version']==req['version'],'请重新选择搭档原答')
    row=view['originals'][index-1]
    a,b=req['start'],req['end']
    need(0<=a<b<=len(row['text']) and row['text'][a:b]==req['quote'],'选段已改变')
    if req['action']=='stop_item':
        need(key not in c.get('hostResults',{}) and not linked(s,c,key)[0].get('finished'),'这项工作已经结束')
    src=dict(task=key,originalTask=item['task'],version=req['version'],index=index,start=a,end=b,seal=item['seal'])
    return dict(action=req['action'],code=c['code'],recipients=[],targets=[],question=req.get('question',''),
                source=src,quote=req['quote'],stamp=stamp,authority=authority,task='',tasks={},levels={},
                mode='local',temporary=False,pending='',scope={},intent={})


def apply_local(s,c,payload,operation):
    import work_policy
    src=payload['source']
    view=check(s,c,src)
    row=view['originals'][src['index']-1]
    if payload['action']=='stop_item':
        link,order,host=linked(s,c,src['task'])
        event=digest(['stop_item',src,operation])
        work_policy.receive(s,event,src['task'])
        work_policy.resolve(s,event,[dict(action='stop',order=src['task'],step=row['id'],member=row['member'])])
        host.setdefault('omitted',{})[row['id']]=row['sha']
        for entry in c.get('botInbox',{}).values():
            ref=entry['payload'].get('source') or {}
            if ref.get('task')==src['task'] and ref.get('index')==src['index']:
                if entry['state']=='waiting':entry['state']='cancelled'
                if entry['state']=='claimed':entry['stopped']=True
    c.setdefault('localNotes',{})[operation]=dict(action=payload['action'],source=src,quote=payload['quote'],question=payload.get('question',''))


def notes(s,c):
    out=[]
    for op,note in c.get('localNotes',{}).items():
        try:check(s,c,note['source'])
        except (Blocked,KeyError):continue
        out.append(dict(note,operation=op))
    return out


def before_finish(s,c,link,task,request):
    if not link:return
    for entry in c.get('botInbox',{}).values():
        p=entry['payload'];src=p.get('source') or {}
        if src.get('task')!=link['order'] or p['action']=='queue':continue
        if entry.get('state')=='done' and p['action'] not in ('keep','stop_item'):
            check(s,c,src)
        if entry.get('state') in ('waiting','claimed') and not entry.get('stopped'):
            need(False,'这份原答还有待处理的插话，请先查原操作号或撤销')
    for k,v in task.get('omitted',{}).items():
        need(any(x['id']==k and x['sha']==v and '弃用' in x['reason'] for x in request['checks']),
             '已停止的观点必须明确标注弃用并说明原因')
