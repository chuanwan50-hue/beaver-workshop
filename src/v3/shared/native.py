"""Narrow Codex MCP receiver, restricted to the selected offline profile and project roots."""
import json, os, re, sys, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from ledger import need, digest, Blocked
from workbench import opened, canonical, actor_for, submit, answer, stop
from local_tasks import HELP
from delivery import file_data

def transcript(home,sid):
    need(re.fullmatch('[0-9a-f-]{36}',sid or ''),'聊天标识不符')
    folder=canonical(home/'sessions')
    paths=list(folder.glob('????/??/??/rollout-*-'+sid+'.jsonl'))
    need(len(paths)==1,'未找到该聊天的唯一原件')
    f=canonical(paths[0])
    need(f.is_file() and f.stat().st_nlink==1 and f.stat().st_size<16*1024*1024,'原件不可核对')
    raw=f.read_bytes()
    need(raw.endswith(b'\n'),'原件未写完')
    return [json.loads(r) for r in raw.splitlines()]

def independent_followup(parts):
    # Only unambiguous independent local work can follow a delayed item.
    if len(parts)!=1 or parts[0].get('type')!='text':return False
    text=parts[0].get('text','').strip()
    if text in ('进度','查收','帮助','怎么用','查看搭档'):return True
    if text.startswith(('免费协作 公开文字 ','智能协作 公开文字 ')):
        from collab import question
        try:return bool(question(text))
        except ValueError:return False
    if text.startswith('免费协作 合成题 '):
        from teamwork import parse_request
        try:return bool(parse_request(text))
        except ValueError:return False
    if not re.match(r'^(?:后台 )?(?:合计|比价|清单去重)[ ：:]',text):return False
    try:
        from local_tasks import parse
        parse(text)
        return True
    except (ValueError,KeyError):return False

def bound(root,meta,*,complete=False):
    home=canonical(root/'codex')
    config=file_data(home/'config.toml').decode()
    need(not (home/'auth.json').exists() and 'model_provider = "localtest"' in config
        and 'base_url = "http://127.0.0.1:' in config and 'requires_openai_auth = false' in config,'仅接收已选离线实例')
    host=file_data(home/'installation_id').decode().strip()
    need(host and file_data(root/'beaver.profile').decode().strip()==host,'实例变更')
    x=meta['x-codex-turn-metadata']
    sid=meta['threadId']; turn=x['turn_id']; call=meta['callId']
    need(sid==meta['sessionId']==x['thread_id']==x['session_id'] and x.get('thread_source')=='user' and
         x.get('turn_trigger') in ('composer','user') and call and turn,'不是原聊天本人回合')
    items=transcript(home,sid)
    heads=[e['payload'] for e in items if e['type']=='session_meta']
    need(len(heads)==1,'会话身份不唯一')
    h=heads[0]
    need(h['id']==sid==h['session_id'] and h['model_provider']=='localtest' and h.get('source') in ('cli','vscode')
         and not any(h.get(k) for k in ('parent_id','agent_id','forked_from_id','parent_thread_id')),'非本机原聊天')
    trigger=x['turn_trigger']
    need((trigger=='composer' and h.get('source')=='vscode') or
         (trigger=='user' and h.get('source')=='cli' and h.get('originator')=='codex-tui'),'宿主来源与输入方式不符')
    project=canonical(h['cwd'])
    from projects import authorized
    need(authorized(root,project),'项目超出本机授权')
    active=False;ended=False;started=False;people=[];texts=[];calls=[];context=None
    for row in items:
        o=row['payload']; kind=row['type']; typ=o.get('type')
        if kind=='event_msg' and typ=='task_started':
            if o['turn_id']==turn:
                attr=o['turn_attribution']
                need(not started and attr['turn_id']==attr['root_turn_id']==turn and attr['turn_trigger']==trigger
                     and not attr.get('parent_turn_id') and not attr.get('initiating_agent_path'),'请在原聊天交办')
                active=started=True
            elif started:
                need(complete,'出现新回合，未提交')
                active=False
        if not active:
            if started and kind=='event_msg' and typ=='item_completed' and o.get('item',{}).get('type')=='UserMessage':
                later=o['item']['content']
                need(independent_followup(later),'有未经核对的新要求')
            continue
        if kind=='turn_context':
            need(o['turn_id']==turn and canonical(o['cwd'])==project and o['model']==x['model'],'回合项目或型号不符')
            context=o
        if kind=='event_msg' and typ=='item_completed' and o['item']['type']=='UserMessage':
            parts=o['item']['content']
            need(o['thread_id']==sid and o['turn_id']==turn and len(parts)==1 and parts[0]['type']=='text','需要一条纯文字')
            people.append(parts[0]['text'])
        if kind=='response_item' and typ=='message' and o.get('role')=='user':
            md=o.get('internal_chat_message_metadata_passthrough',{})
            if 'user.text' in md.get('content_item_kinds',[]):
                need(md['turn_id']==turn and md['content_item_kinds']==['user.text'] and len(o['content'])==1 and
                     md['content_item_metadata'][0]['provenance']['type']=='user','请使用本人输入的纯文本')
                texts.append(o['content'][0]['text'])
        if kind=='response_item' and typ=='function_call' and o.get('call_id')==call:
            need(context and people and o.get('namespace')=='mcp__beaver' and o['name']=='team' and
                 json.loads(o['arguments'])=={} and o.get('id')==meta['itemId'],'工具记录不符')
            calls.append(call)
        if (kind=='response_item' and typ=='function_call_output' and o.get('call_id')==call) or (kind=='event_msg' and typ in ('turn_aborted','task_complete')):
            ended=True
    need(started and context and len(people)==1 and texts==people and calls==[call] and (complete or not ended),'调用未匹配或已结束')
    origin=dict(user='local-profile',host=host,project=str(project),session=sid)
    return origin,turn,people[0],context.get('effort')

def recheck(t):
    src=t['source']
    origin,turn,text,_=bound(canonical(src['scope']),src['meta'],complete=True)
    if t.get('background'):
        history=transcript(Path(src['scope'])/'codex',origin['session'])
        replies=[r['payload']['item'] for r in history if r['type']=='event_msg' and r['payload'].get('type')=='item_completed'
                 and r['payload'].get('turn_id')==turn and r['payload']['item'].get('type')=='AgentMessage'
                 and r['payload']['item'].get('phase')=='final_answer']
        from delivery import first
        need(len(replies)==1 and first(replies[0]['content'][0]['text'])==t['native']['name'],'原答的查收位置不符')
    if t.get('collab'):
        from collab import question
        need(question(text)==t['event']['team']['material']['prompt'],'原文与本次授权不符')
    elif t.get('team'):
        from teamwork import parse_request
        need(parse_request(text)==t['event']['team'],'发送内容与原始数字不符')
    need(origin==t['event']['origin'] and turn==t['event']['turn'] and digest(text)==t['input'],'交付前原件已改变')

def run_tool(root,data,params):
    need(params.get('name')=='team' and params.get('arguments')=={},'工坊不接收代填的题面、授权或路径')
    meta=params['_meta']
    end=time.monotonic()+2.5
    while True:
        try:
            origin,turn,text,effort=bound(root,meta)
            break
        except (Blocked,OSError):
            if time.monotonic()>=end:raise
            time.sleep(.08)
    with opened(data) as w:
        from roster import notice_chat,view,save
        import secrets
        a=actor_for(w,origin,effort)
        notice_chat(w,a,effort)
        with w.change(None) as s:code=w.chat(s,a,'read')['code']
        if text.strip() in ('打开 Bot 模式','开启 Bot 模式','查看搭档','关闭 Bot','关闭 Bot 模式','帮助','怎么用'):
            v=view(w,code)
            if text.strip() in ('帮助','怎么用'):return HELP
            if text.strip().startswith('关闭'):
                if v['enabled']:save(w,dict(code=code,cmd='off',stamp=v['stamp'],operation=secrets.token_hex(16)))
                return '已关闭本次 Bot，普通协作不变。'
            names='、'.join(m['name'] for m in v['members'] if m['id'] in v['choice']['members'])
            return '本窗 '+code+(' · 已开启，搭档为 '+names if v['enabled'] else ' · 普通协作。点双河狸，为这条聊天选人后保存。')
        if text.strip() in ('进度','查收','停止本单','撤销这次报价的交付权限，不要再交付。','第一份运费已改，请不要交付旧版报价。'):
            a=actor_for(w,origin)
            with w.change(None) as s:
                c=w.chat(s,a,'read')
                ids=sorted(c['turns'].values(),key=lambda k:s['tasks'][k]['created'])
                need(ids,'当前聊天尚无任务')
                tid=ids[-1];n=s['tasks'][tid]['native']
            if text.strip() in ('进度','查收'):
                if s['tasks'][tid].get('team') and n['state']=='waiting':
                    from teamwork import detail
                    with w.change('原聊天查原件',tid) as current:
                        t=current['tasks'][tid]
                        w.access(current,a,tid,'query')
                        if text.strip()=='查收' and t['team']['state']=='rejected':
                            if t.get('collab'):return t['link']+' · 原件未通过核验，未重发。'+detail(t)
                            from teamwork import parse_answer
                            for part in t['team']['steps']:
                                if part['state']=='held' and part.get('raw'):
                                    try:parse_answer(part['raw'],t['event']['team']['material'],t['team']['steps'].index(part))
                                    except ValueError:return t['link']+' · 已复查原答，数值或格式不符。原件保留，不会重发。'+detail(t)
                        if text.strip()=='查收' and t['team']['state']=='waiting':
                            for part in t['team']['steps']:
                                if part['state']=='possible' and part.get('queried'):
                                    part.update(queried=False,next=time.time()+1)
                        return t['link']+' · '+detail(t)
                if s['tasks'][tid].get('writing') and n['state']=='waiting':
                    return '本次文字委托等待核对。请从工坊任务记录查看原单。'
                return answer(w,tid) if n['state']=='ready' else '已停止' if n['state']=='superseded' else '仍在核对原任务。'
            stop(w,tid)
            return '已停止旧版交付。'
        src=dict(scope=str(root),meta={k:meta[k] for k in ('threadId','sessionId','itemId','callId','x-codex-turn-metadata')})
        from collab import PREFIX,commission
        from flow import PREFIX as SMART
        if text.strip().startswith((PREFIX,SMART)):
            tid=commission(w,a,origin,turn,text,src)
            with w.change(None) as s:
                t=w.access(s,a,tid,'read')
                from roster import LABEL
                jobs='，'.join(p['model'].split('/')[-1]+'（'+LABEL[p['effort']['requested']]+'）'+p['role'] for p in t['team']['steps'])
                if t['event']['team'].get('flow'):
                    plan=t['event']['team']
                    names='、'.join(plan['context']['members'])
                    scope={'all':'各答一次，首位另做汇总，必要时追问一处再汇总','named':'仅指定搭档一答','demand':'首位规划，按需执行、核验，最多两轮退改'}[plan['mode']]
                    return t['link']+' · '+tid[:12]+' · WorkBuddy 免费套餐 · '+names+'。'+scope+'。只转交本次公开材料与必要同单原答，按步记账。'
                return t['link']+' · WorkBuddy 免费套餐，'+jobs+'。每人提交一次，网关可能重试。仅使用本次公开正文及同单执行稿。'
        if re.match(r'^(?:请)?(?:河狸)?工坊[，,:： \n]+',text.strip()):
            from writing import register
            tid=register(w,a,origin,turn,text,src)
            with w.change(None) as s:
                t=s['tasks'][tid]
                return t['link']+' · 已登记在「任务记录」。请核对本次接收方和正文，确认前不会发送。'
        remote=text.strip().startswith('免费协作 合成题 ')
        late=remote or text.strip().startswith('后台 ')
        tid=submit(w,origin,turn,text,effort=effort,late=late,source=src)
        if late:
            with w.change(None) as s:
                t=s['tasks'][tid]
                if remote:return t['link']+' · 仅把合成数字交给 WorkBuddy 免费套餐。DeepSeek 核算，智谱复查，工坊按原题验算后自动交回。每步提交一次，网关可能内部重试。'
                return t['link']+' · 已交给本机工坊。结果会更新在同一份文件中，无需再次交办。'
        return answer(w,tid)

def main():
    root=canonical(sys.argv[1]);data=canonical(sys.argv[2])
    for raw in sys.stdin.buffer:
        if len(raw)>131072:break
        x=json.loads(raw)
        if 'id' not in x:continue
        method=x.get('method')
        res=dict(id=x['id'],jsonrpc='2.0')
        if method=='initialize':
            res['result']=dict(protocolVersion=x['params']['protocolVersion'],capabilities={'tools':{}},
                               serverInfo={'name':'beaver','version':'0.2.0-dev.9'})
        elif method=='tools/list':
            res['result']={'tools':[dict(name='team',description=HELP+' 可用「查收」回看当前聊天的核准成品。',
                inputSchema=dict(type='object',properties={},additionalProperties=False),
                annotations=dict(readOnlyHint=False,destructiveHint=False,openWorldHint=False))]}
        elif method=='tools/call':
            try:
                body=run_tool(root,data,x['params'])
                res['result']=dict(content=[dict(type='text',text=body)])
            except Exception as exc:
                res['result']=dict(isError=True,content=[dict(type='text',text=str(exc) if isinstance(exc,Blocked) else '未能核对原始输入，已停止。')])
        elif method=='ping':res['result']={}
        else:res['error']={'code':-32601,'message':'未知请求'}
        print(json.dumps(res),flush=True)
if __name__=='__main__':main()
