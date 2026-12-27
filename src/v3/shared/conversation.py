"""Host-side presentation of independently verified, complete replies.

The adapter owns the transport. No model response can supply an origin, issue
permissions, set a target chat or acknowledge its own visibility.
"""
from ledger import need,digest
import host_lead,work_native,work_origin,work_policy
from workbench import opened


def replies(data,ctx,turn,*,recheck):
    """Read published or in-progress statements in the order they were received."""
    with opened(data) as w,w.change(None) as s:
        import bot_actions,switchboard
        need(switchboard.alive(s) and recheck(ctx),'原聊天已退出或改变')
        _,chat=bot_actions._chat(s,ctx)
        entry=work_native.link(s,ctx,turn)
        need(entry and entry['owner']==work_origin.identity(ctx),'请回对应聊天查收')
        clock=s.get('nativeTurns',{}).get(entry['key'],{})
        need(clock.get('epoch')==s.get('switch',{}).get('epoch') and not clock.get('paused') and
             not s.get('switch',{}).get('paused'),'原单已暂停或尚未接续，不再主动展示')
        task=s['hostLead'][host_lead._key(ctx,turn)]
        work_native.access(s,ctx,turn,task)
        rows=host_lead._view(task,turn)['steps']
        output=[]
        for p in rows:
            if p['status']!='received' or not p.get('sha') or p['id'] in task.get('omitted',{}):continue
            attempt=entry['ops'][p['op']]
            work_policy.check(s,entry['order'],p['member'],'display',step=p['id'],attempt=attempt)
            verified=p.get('served') or p['model']
            need(verified.removeprefix('workbuddy/')==p['model'].removeprefix('workbuddy/'),'回件型号与原单不符')
            item=host_lead._latest(task)[p['id']]
            output.append(dict(id=p['id'],member=p['member'],model=verified,version=p['version'],
                               sha=p['sha'],text=p['raw'],received=item.get('receivedAt',0)))
        return sorted(output,key=lambda row:row['received'])


def reference(data,ctx,turn,step,version,sha,quote,*,recheck):
    """Map a natural-language quotation to exactly one verified member statement."""
    import bot_actions
    rows=replies(data,ctx,turn,recheck=recheck)
    found=[r for r in rows if r['id']==step and r['version']==version and r['sha']==sha]
    need(len(found)==1 and type(quote) is str and quote and found[0]['text'].count(quote)==1,
         '请核对原话、作者和版本，重复片段请从原答选取')
    with opened(data) as w,w.change(None) as s:
        cid,c=bot_actions._chat(s,ctx)
        link=work_native.link(s,ctx,turn)
        need(link and not link.get('finished'),'请从最新原件选取')
        key=link['order']
        v=bot_actions.progress(s,cid,c,key)
        ids=[i+1 for i,p in enumerate(v['originals']) if p.get('sha')==sha and p['version']==version]
        need(len(ids)==1 and recheck(ctx),'原话已更新')
        start=found[0]['text'].index(quote)
        return dict(task=key,version=version,index=ids[0],start=start,end=start+len(quote),quote=quote)
