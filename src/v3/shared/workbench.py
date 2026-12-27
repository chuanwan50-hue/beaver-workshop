"""Shared desktop API and single-writer local receiver. One UTF-8 JSON per process."""
import sys, os, time, json, argparse, secrets
from pathlib import Path
from contextlib import contextmanager
sys.path.insert(0,str(Path(__file__).resolve().parent))
from ledger import need, encode, digest, Blocked
from v3workshop import Workshop
from sessions import binding
from local_tasks import NAMES, DEFAULT, parse, worker, summary, catalog, compute
from delivery import ticket, publish, supersede, file_data, verify_current

VERSION='0.2.0-dev.9'
FORMAT='beaver-v3-vhkv-3'
OWNER='local-receiver'

def canonical(p):
    p=Path(p)
    need(p.is_absolute() and p.resolve()==p and not p.is_symlink() and not str(p).startswith(('//',chr(92)*2)),'需要本机绝对目录，不支持链接')
    return p

def new_folder(p):
    p=canonical(p)
    if not p.exists():p.mkdir(mode=0o700,parents=True)
    need(p.is_dir() and p.resolve(strict=True)==p,'资料目录不可用')
    return p

@contextmanager
def opened(root):
    root=new_folder(root)
    marker=root/'workshop.format'
    store=root/'journal'
    if not marker.exists():
        files=list(root.iterdir())
        need(not files or (os.name=='nt' and len(files)==1 and files[0].name=='.vhkv-win-candidate'
            and files[0].is_file() and not files[0].is_symlink()),'所选目录已有其他资料，请使用全新候选目录')
        with marker.open('x',encoding='ascii') as f:f.write(FORMAT)
    need(file_data(marker)==FORMAT.encode(),'旧版或未知格式，仅可从兼容入口核历史，未回写')
    started=time.monotonic()
    while True:
        try:
            fresh=not store.exists()
            w=Workshop(store,catalog=catalog() if fresh else None,limit=0,calls=100000,slots=24)
            break
        except (BlockingIOError,FileExistsError):
            if time.monotonic()-started>6:raise Blocked('收件进程忙，请稍后查看')
            time.sleep(.05)
    try:
        with w.change(None) as s:
            expected=catalog()
            need(set(s['catalog'])==set(expected) and all(dict(r,daily=expected[k]['daily'])==expected[k] and r['daily'] in r['supports'] for k,r in s['catalog'].items())
                 and s['pool']['limit']==0,'当前资料不属于此离线版')
        if s.get('switch') and not s['exited']:
            from switchboard import alive, control_locked
            if not alive(s):
                with w.change('工坊进程已关闭') as current:
                    control_locked(w,current,'exit')
        yield w
    finally:w.close()

def actor_for(w,origin,effort=None):
    with w.change(None) as s:known=digest(origin) in s['chats']
    return w.attach(origin,OWNER) if known else w.enroll(origin,OWNER,lead='local',effort=effort)

def settings(w,actor,bot):
    mode=bot['mode']
    if not mode=='off':
        w.bot(actor,True)
        view=w.view(actor)
        selection=bot['members']
        target=selection[0] if mode=='named' else None
        raw='demand' if mode=='auto' else mode
        old=view['saved']
        if not old or (old['mode'],old['members'],old['target'])!=(raw,selection,target):
            draft=w.edit(actor,view['stamp'],selection,mode=raw,target=target)
            w.save(actor,secrets.token_hex(12),draft)
    else:w.bot(actor,False)

def submit(w,origin,turn,text,*,effort=None,late=False,source=None):
    """Only reached via local UI or independently matched host metadata, never tool-supplied text."""
    from teamwork import parse_request
    plan=parse_request(text) if source else None
    material=plan['material'] if plan else parse(text)
    if plan:late=True
    need(len(text.encode())<=8192,'输入过长')
    project=canonical(origin['project'])
    need(project.is_dir() and type(turn) is str and turn.strip()==turn and 0<len(turn)<=128,'原始回合不完整')
    actor=actor_for(w,origin,effort)
    with w.change(None) as s:
        c=w.chat(s,actor,'read')
        previous=c['turns'].get(turn)
        if previous:
            old=s['tasks'][previous]
            need(old.get('input')==digest(text) and old['event']['groups'][0]['material']==material,'同回合不同内容')
            need(c['auth']==old['decision']['auth'] and 'read' in old['rights'],'原操作权限已变化')
    if previous:
        if not old.get('native') and old.get('created'):
            ticket(w,actor,previous)
            if not old.get('background'):advance(w,previous)
        need(old.get('created'),'登记中断，原件待核')
        return previous
    with w.change(None) as s:
        c=w.chat(s,actor,'read')
        need(s['auto'] and not s['exited'],'自动协作已暂停，未新增任务')
        if c.get('code'):
            saved=c['saved'] if c['active'] else None
            if saved:
                from collab import available
                s['_live']=available(w.folder.parent)
                from roster import check
                check(s,saved)
                bot=dict(mode='auto' if saved['mode']=='demand' else saved['mode'],members=saved['members'],target=saved['target'])
            else:bot=DEFAULT
        else:bot=s.get('local_bot',DEFAULT)
        managed=bool(c.get('code'))
        if managed and saved:bot['preferences']=saved
    if bot['mode']!='off':
        from collab import IDS
        if any(k in IDS for k in bot['members']):
            need(not plan and bot['mode']=='auto','当前已选真实搭档，请使用「智能协作 公开文字 」加可公开的要求。未向模型发送。')
            bot=DEFAULT
    if plan:
        need(managed and bot['mode']=='off','免费分步核算只用于普通协作。请先关闭本聊天 Bot，不能替代已选搭档。')
    if not managed:settings(w,actor,bot)
    groups=[]
    if bot['mode']!='off':
        selected=bot['members'] if bot['mode']=='all' else [bot.get('target') or bot['members'][0]]
        groups.append(dict(id='talk',action='discuss',mode='demand' if bot['mode']=='auto' else bot['mode'],
            members=selected,material=material,needs=[],selection=w.view(actor)['stamp'][2:4],explicit=bot['mode']=='named'))
        groups.append(dict(id='result',action='execute',members=selected[:1],needs=['talk'],material=material))
    else:
        groups.append(dict(id='result',action='independent',members=list(NAMES),needs=[],material=material))
    members=sorted({m for g in groups for m in g['members']})
    with w.change('本机请求确认',turn) as s:
        c=w.chat(s,actor,'send')
        e=dict(source='person',submitted=True,origin=origin,purpose=material['label'],turn=turn,
               request='local-'+turn,groups=groups,allowed=members,version=1,authors=[],once=False)
        if plan:e['team']=plan
        grant=dict(source='confirmed-setting',submitted=True,question=e['request'],scope=digest(e),auth=c['auth'],
                   expires=int(time.time())+86400,rights=sorted(set(c['rights'])-{'forward'}),spans={},
                   calls=sum(len(g['members']) for g in groups),limit=0,unit=s['pool']['unit'],
                   routes={m:binding(s['catalog'][m]) for m in members},levels={m:list(s['catalog'][m]['supports']) for m in members})
        s['confirmations'][digest([actor[0],e,grant])]=c['auth']
    record=dict(input=digest(text),created=time.time_ns(),bot=bot,source=source,background=late)
    tid=w.register(actor,e,grant,local_record=record)
    ticket(w,actor,tid)
    if not late:advance(w,tid)
    return tid

def advance(w,tid):
    with w.change(None) as s:
        t=s['tasks'][tid]; origin=t['event']['origin']; n=t['native']
        need(not t.get('problem'),'任务已暂停')
        from peer import evidence
        evidence(t,t['event']['groups'][0]['material'])
        need(n['state'] in ('waiting','possible') and s['auto'] and not t.get('stopped'),'已停止或不再等待')
        need(canonical(origin['project']).is_dir(),'项目已移走')
        if t.get('source'):
            from native import recheck
            recheck(t)
    actor=w.attach(origin,OWNER)
    if n['state']=='waiting':
        for g in t['event']['groups']:
            keys=w.reserve(actor,tid,g['id'])
            for k in keys:
                status=w.dispatch(actor,k)
                sent=w._trace('send',k)
                need(len(sent)==1 and status in ('possible','accepted','received'),'交出状态不明，保留原单')
                if status=='received':continue
                p=sent[0]; member=p['route']['model']
                result=worker(p['material'],member,p['effort'])
                from local_tasks import opinion
                text=opinion(member,p['material'],result) if g['action']=='discuss' else encode(result)
                r=dict(ref=k,id='local-'+k,attempt=p['attempt'],route=p['route'],material=digest(p['material']),
                       status='complete',text=text,adopted=None)
                need(w.receive(k,r)=='received','回件已隔离')
            for k in keys:
                w.claim(actor,k)
                w.check(actor,k)
        w.finish(actor,tid,'result')
    if t.get('source'):
        from native import recheck
        recheck(t)
    return publish(w,actor,tid,origin,t['link'])

def content(w,s,tid):
    t=s['tasks'][tid];n=t['native']
    origin=t['event']['origin']
    c=s['chats'][t['cid']]
    actor=(t['cid'],OWNER,c['revision'],w.generation)
    need(n['state']=='ready' and not t.get('stopped'),'尚无可读成品')
    _,body=verify_current(w,actor,s,tid,origin)
    file=Path(origin['project'])/n['name']
    need(file_data(file)==body,'原文件已变更，停止展示')
    return body.decode('utf-8')

def answer(w,tid):
    with w.change(None) as s:return checked_answer(w,s,tid)

def checked_answer(w,s,tid):
    t=s['tasks'][tid]
    content(w,s,tid)
    m=t['event']['groups'][0]['material']
    if t.get('collab'):
        from collab import final_text
        from flow import label
        title=label(t)
        from teamwork import detail
        return t['link']+' · '+title+'。'+detail(t)+'\n\n'+final_text(t).strip()
    if 'writing' in t:return t['link']+' · 已按核准稿交付。\n\n'+t['writing']['final'].strip()
    lines=[t['link']+' · '+summary(compute(m))]
    if t.get('peer') or t.get('team'):
        from peer import evidence
        lines.append(evidence(t,m).strip())
    for key in t['groups'].get('talk',[]):
        a=s['attempts'][key]
        lines.append(__import__('roster').BUILTIN[a['member']][0]+'原答（本机） · '+a['original']['text'])
    return '\n\n'.join(lines)

def stop(w,tid):
    from delivery import retire
    # Revocation is final before any filesystem change, even on a power loss.
    with w.change('登记停止及撤权',tid) as s:
        t=s['tasks'][tid];n=t['native']
        if not t.get('stopped'):
            need(n['state']=='waiting','已交付或提交未明，无法撤回')
            t.update(stopped=True,rights=[],version=t['version']+1)
            w.cancel(s,tid=tid)
            if t.get('team'):t['team'].update(state='held',reason='本单已停止')
            n.update(state='retiring',escrow=secrets.token_hex(16))
    retire(w,tid)

def status(w):
    with w.change(None) as s:
        rows=[]
        for tid,t in sorted(s['tasks'].items(),key=lambda x:x[1].get('created',0),reverse=True):
            if ('read' not in t['rights'] and not t.get('stopped')) or 'read' not in s['chats'][t['cid']]['rights']:continue
            o=t['event']['origin']; n=t.get('native',{});state=n.get('state','blocked')
            state='stopped' if state=='superseded' or t.get('stopped') else state
            row=dict(id=tid,project=Path(o['project']).name,thread=o['session'],title={'合计':'合计核对','报价':'报价复核','清单':'清单去重'}.get(t['event']['purpose'],t['event']['purpose']),
                     state=state,path='',detail='等待收件',mode=t.get('bot',DEFAULT)['mode'],created=t.get('created',0)//1000000)
            if 'writing' in t and state=='waiting':
                state_map={'preview':'待确认接收方','possible':'已提交，等待原单回执，勿重发','held':'来源或正文待核，已隔离','received':'原件已到，领取待核','review':'原答待核准','approved':'核准稿待核对'}
                row.update(writing=True,detail=state_map[t['writing']['state']])
            if 'writing' in t and state=='possible' and t['writing']['state']=='approved':
                row.update(writing=True,state='waiting',detail='核准稿待恢复，点击核对')
            if state=='ready':
                try:
                    content(w,s,tid)
                    row.update(path=str(Path(o['project'])/n['name']),detail=__import__('flow').label(t) if t.get('collab') else '已按核准稿交付' if 'writing' in t else summary(compute(t['event']['groups'][0]['material'])))
                except (ValueError,OSError):
                    row.update(state='blocked',detail='读权、核准版本或文件已变化，已停止展示')
            elif state=='stopped':row.update(detail='已撤销')
            elif (state!='waiting' and not row.get('writing')) or t.get('problem'):row.update(state='blocked',detail=t.get('problem','交付状态不明，未重发'))
            if state=='ready' and t.get('notice',{}).get('state')=='possible':row['detail']+=' · 原聊天回执待核'
            if t.get('composer'):row['detail']+=' · 有待核对的原聊天输入，未重复提交'
            if t.get('rejections',0)>=2:row['detail']+=' · 客户端拒绝自动通知，请从原链接查收'
            if 'team' in t and not t.get('stopped'):
                from teamwork import detail
                row['detail']+=' · '+detail(t)
                if t['team']['state'] in ('held','rejected'):row['state']='blocked';row['detail']=detail(t)
            rows.append(row)
        return dict(ok=True,version=VERSION,paused=not s['auto'],tasks=rows,bot=s.get('local_bot',DEFAULT),
            sent=len([a for a in s['attempts'].values() if a['state'] not in ('cancelled','held')]),cost=0)

def operate(root,x):
    marker = canonical(root)/'workshop.format'
    if marker.is_file() and file_data(marker) == b'beaver-v3-vhkv-2':
        need(x.get('op')=='status','旧版资料仅可查看历史，未运行旧队列')
        from legacy_history import inventory
        return dict(ok=True,version=VERSION,paused=True,tasks=[],historical=inventory(root),
                    sent=None,cost=None,bot=dict(mode='off',members=[]))
    with opened(root) as w:
        op=x.get('op')
        if op=='pause':
            need(type(x.get('value')) is bool,'请选择暂停或继续')
            with w.change('切换自动协作') as s:
                if s.get('switch'):
                    from switchboard import control_locked
                    control_locked(w,s,'pause' if x['value'] else 'resume')
                else:s['auto']=not x['value']
                if x['value'] and not s.get('switch'):
                    from teamwork import freeze
                    freeze(s)
                    w.cancel(s)
        elif op=='bot':
            mode=x.get('mode'); members=x.get('members')
            need(mode in ('off','auto','all','named') and type(members) is list and
                 all(type(m) is str and m in NAMES for m in members) and len(members)==len(set(members))
                 and (mode=='off' or members) and (mode!='named' or len(members)==1),'请核对成员和回答方式')
            with w.change('保存本机搭档') as s:
                s['local_bot']=dict(mode=mode,members=members)
                for t in s['tasks'].values():
                    if t.get('native',{}).get('state')=='waiting' and t['bot']['mode']!='off' and t['bot']!=s['local_bot']:
                        t['problem']='临时搭档已更改，未续办旧任务'
                        w.cancel(s,tid=s['chats'][t['cid']]['turns'][t['event']['turn']])
        elif op=='read':
            with w.change(None) as s:
                need(x.get('id') in s['tasks'],'未找到原任务')
                return dict(ok=True,body=content(w,s,x['id']))
        elif op=='stop':stop(w,x['id'])
        elif op=='local':
            # Built-in local tools have their own workspace. They cannot select a Codex thread.
            project=new_folder(root/'本机结果')
            here=dict(host='beaver-local',user='owner',project=str(project),session='本机工具')
            submit(w,here,x.get('request') or secrets.token_hex(16),x['text'],late=x['text'].strip().startswith('后台 '))
        elif op=='tick':
            from delivery import retire
            with w.change(None) as pending:
                stopped=[k for k,t in pending['tasks'].items() if t.get('stopped') and t.get('native',{}).get('state')=='retiring']
            for k in stopped:retire(w,k)
            from writing import recover
            recover(w)
            with w.change(None) as s:
                work=[k for k,t in s['tasks'].items() if s['auto'] and not t['resume'] and not t['paused'] and t.get('link') and not t.get('problem') and 'writing' not in t
                      and (not t.get('peer') or t['peer']['state']=='verified')
                      and (not t.get('team') or t['team']['state']=='verified')
                      and t['native']['state'] in ('waiting','possible')
                      and (not t.get('background') or time.time_ns()-t['created']>1_500_000_000)]
            for k in work:
                try:
                    if s['tasks'][k].get('collab'):
                        from collab import publish_ready
                        publish_ready(w,k)
                    else:advance(w,k)
                except (ValueError,OSError) as exc:
                    with w.change('停止异常任务',k) as s:
                        s['tasks'][k]['problem']=str(exc) if isinstance(exc,Blocked) else '原路径不可用'
        else:need(op=='status','不支持此操作')
        return status(w)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--data',required=True,type=Path)
    args=parser.parse_args()
    try:
        raw=sys.stdin.buffer.readline(65537)
        need(0<len(raw)<=65536,'输入过长')
        x=json.loads(raw.decode('utf-8-sig'))
        need(type(x) is dict,'需要一个请求')
        out=operate(args.data,x)
    except Exception as exc:
        out=dict(ok=False,error=str(exc) if isinstance(exc,Blocked) else '资料或请求不可用，已停止。请核对版本、路径和权限。')
    sys.stdout.buffer.write((encode(out)+'\n').encode('utf-8'))

if __name__=='__main__':main()
