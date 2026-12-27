"""Installation-local opt-in for text collaboration. Never accepts credentials on the wire."""
from contextlib import contextmanager
from pathlib import Path
import os, re, time
import collab, work_intent, switchboard as sw
from ledger import Blocked, need, digest
from workbench import opened

ACTIONS=('status','quick','work','dispatch','watch','collect','revise','bot','finish','close_bot')
GUIDE=('如果工具经过 functions.exec 调用，只写 text(await tools.mcp__beaver_workshop__collaborate({"action":"status"}))。其他动作替换为同格式的严格 JSON，不拼接变量。'
       '河狸工坊已由用户启用，当前聊天由你主导。普通用户无需点名工坊。有独立子项、明确多人要求、需要核算交叉检查或接续时，先用 status。'
       '简单题、只问意见或独做不调用搭档。用户要选人、打开工坊或 Bot 时用 quick。关闭临时搭档用 close_bot。'
       '用户已允许的公开文字可用 work 直接分工，members 只填 status 给出的实际成员代号数组，不要重抄题目。'
       '按需自己决定人选。全员只调用一次 work 不传 members。点名不换人。可拆不同子项时 dispatch 的 jobs 每项给 id、member、task，task 取用户原文连续片段。'
       'Bot 要在原聊天逐条展示已收到的成员真实型号和原话，切勿虚构或代答。pending 用 bot 和 operation，保留 notes，查在办用 collect 和原 task。'
       '用户要求等一下或先讨论就保留在办，不要 finish。接到定向改动先取原件，然后 revise 带原 task、id、sha，反馈可省略，默认取本轮原话。'
       '收件未明只 collect 原号，不能重发。核对原答后用 finish，summary 是最终文案，checks 每项含最新 id、sha 和具体 reason。'
       '最后在本聊天交付一份结果，勿改已核数字。工具没有实际成功时说明限制。不得把普通讨论当独立评审。')
PRIVATE=re.compile(r'不(?:得|能|可|准|要|许)?公开|勿公开|别公开|不允许分享|仅限(?:我|个人|内部)|不要外发|禁止外传|保密|私密|隐私|身份证|银行卡|密钥|访问令牌|验证码|客户名单|只给我看|仅供(?:本人|个人|自己)|不得外发|secret\s*[=:]|password\s*[=:]',re.I)


def directory(data):
    live=collab.available(data)
    return [collab.entry({},k) for k in live if k.startswith('ch_') and
            collab.entry({},k).get('billing')=='free' and collab.entry({},k).get('provider')=='workbuddy']


def configure(data,registration,members,*,revision=False,forward=False,limit=None,scope='public',app_input=False):
    need(scope in ('public','designated') and type(revision)==type(forward)==type(app_input)==bool,'请核对授权范围')
    need(limit is None or type(limit) is int and limit>0,'次数应为正整数')
    rows={r['id']:r for r in directory(data)}
    need(members and len(members)==len(set(members)) and all(k in rows for k in members),'请重新核对免费账号和型号')
    return dict(version=1,registration=registration,scope=scope,revision=revision,forward=forward,
                calls=limit or 'unlimited',app_input=app_input,
                routes={k:rows[k]['model'] for k in members})


def profile(host):
    if getattr(host,'project',False) is not None:return None
    rec=getattr(host,'record',{})
    opt=rec.get('collaboration')
    if not opt:return None
    need(opt.get('registration')==rec['registration'] and opt.get('version')==1 and opt.get('routes'),
         '协作授权已变化，请从安装目录重新核对')
    return opt


def printable(opt):
    return dict(scope=opt['scope'],revision=opt['revision'],forward=opt['forward'],
                calls=opt['calls'],channels=list(opt['routes'].values()))


def purge(w,registration):
    with w.change('断开原聊天协作') as s:
        grants=s.get('nativeGrants',{})
        for k,g in grants.items():
            if g.get('installation')==registration:
                g['revoked']=True
                sw._cancel(s,k)
        for chat in s['chats'].values():
            if chat.get('clientRegistration')==registration:
                import bot_actions
                bot_actions.invalidate(chat)
                chat.update(active=False,saved=None,synced=False)
        s.pop('quickRequests',None)


def attach(host,ctx,opt,recheck):
    """Use a verified local installation, never infer ownership from project or latest window."""
    need(ctx.get('event') and ctx.get('call') and ctx.get('position') and
         ctx.get('source') in ('composer','user','app_input') and not ctx.get('observedOnly'),
         '没有可验证的本次输入')
    need(ctx['source']!='app_input' or opt.get('app_input'),'未批准此客户端配置的直接输入')
    need(ctx.get('inputs') and all(x.get('id') for x in ctx['inputs']),'缺少实际输入事件标识')
    key=opt['registration']
    ctx.update(account=digest(['local-installation',host.record['origin'],key]),
               instance=digest(['registered-client',key,host.record['script']]),
               revision=digest(ctx['inputs']))
    @contextmanager
    def fence(c):
        # switchboard holds the journal owner lock through transport.submit().
        need(recheck(c) and profile(host)==opt,'提交前本机授权已失效')
        yield
    ctx['_commit_fence']=fence
    ctx['_registered_client']=key
    origin=ctx['origin']
    with opened(host.data) as w,w.change('核对安装授权',digest(origin)) as s:
        need(recheck(ctx) and sw.alive(s),'当前原窗或工坊已退出')
        ident=sw._subject(ctx)
        grant_key=sw._grant_key(sw._key(ctx,'chat'),ident)
        old=s.setdefault('nativeGrants',{}).get(grant_key)
        scope_key=sw._key(ctx,'chat')
        pool=digest(['client-budget',key])
        s.setdefault('nativePools',{}).setdefault(pool,dict(calls=opt['calls'],used=0))
        grant=dict(source=pool,scope='chat',subject=ident,scopeKey=scope_key,projectKey=sw._key(ctx,'project'),
                   models=opt['routes'],calls=opt['calls'],expires='unlimited',spans=[],
                   public_input=True,revision=opt['revision'],forward=opt['forward'],installation=key)
        need(not old or old==grant,'旧授权已更改或撤销，不能自动恢复')
        if not old:s['nativeGrants'][grant_key]=grant
    return ctx


def _public(ctx,opt):
    need(len(ctx.get('inputs',[]))==1 and not ctx.get('attachments') and not ctx.get('compacted'),
         '多段、附件或压缩后的输入请先核对，只处理本次单条公开文字')
    text=work_intent.public(ctx['text'])
    need(not PRIVATE.search(text),'本次含隐私或保密要求，未发给搭档')
    need(opt['scope']=='public' or re.search(r'(?:可公开|公开(?:资料|文字|题|示例|样例|任务)|允许分享|可以外发)',text),
         '本配置只允许明确指定可公开的文字')
    work_intent.check(work_intent.analyze(text))
    return text


def status(data,ctx,info,opt):
    catalog={r['id']:r for r in directory(data)}
    members=[k for k in info.get('members',[]) if k in catalog and k in opt['routes']]
    result={k:info[k] for k in ('state','task','mode','target','can_send','paused','notice','botEnabled','operation',
            'inProgress','stoppedOrders','pendingScope','reason','delivery') if k in info}
    result['members']=[dict(id=k,model=opt['routes'][k],level=info.get('levels',{}).get(k)) for k in members]
    result['notes']=[dict(action=x['action'],quote=x['quote'],question=x.get('question','')) for x in info.get('notes',[])]
    result['pending']=[{k:p[k] for k in ('state','operation','action','targets','lookupOnly','turn','notice') if k in p} for p in info.get('pending',[])]
    try:_public(ctx,opt)
    except Blocked as e:result.update(can_send=False,notice=str(e))
    if not members:result['can_send']=False
    return result


def invoke(host,ctx,req,*,recheck):
    import native_bridge as bridge, roster, bot_actions
    opt=profile(host)
    need(opt and req.get('action') in ACTIONS,'当前接入未授权此操作')
    attach(host,ctx,opt,recheck)
    def call(r):return bridge.invoke_verified(host.root,host.data,ctx,r,recheck=recheck)
    action=req['action']
    if action in ('quick','close_bot'):
        need(set(req)=={'action'},'请只指定一个动作')
        if action=='quick':return call(req)
        need(re.search(r'(?:关闭|关掉|退出|结束|不用|取消|停用)\s*(?:bot|临时搭档|搭档模式)',ctx['text'],re.I)
             and not re.search('不要|别关|怎么|如何|解释|介绍|举例|不关',ctx['text']),'没有明确的关闭要求')
        view=bot_actions.bind(host.data,ctx)
        if view['enabled']:
            v=roster.panel(host.data,dict(cmd='off',code=view['code'],stamp=view['stamp'],
                operation=digest([ctx['origin'],ctx['event'],'off'])[:32]))
            need(not v['enabled'],'关闭未确认，请查原记录')
        return dict(state='bot_off',notice='仅关闭本聊天搭档，普通协作保留')
    if action=='status':
        need(set(req)=={'action'},'状态只查本聊天')
        return status(host.data,ctx,call(req),opt)
    if action in ('work','dispatch','revise','bot'):
        info=call(dict(action='status'))
        text=_public(ctx,opt)
        need(info.get('can_send'),info.get('notice') or '当前未开放协作')
        if action=='work':
            need(set(req)<={'action','members','early'},'只按当前用户原话和准许的名单交办')
            chosen=req.get('members',[])
            need('members' not in req or type(chosen) is list and chosen,'空名单不代表全部成员')
            if not chosen and info['mode'] in ('all','named'):chosen=info['members']
            need(type(chosen) is list and chosen and all(type(k) is str for k in chosen) and len(chosen)==len(set(chosen)) and
                 all(k in info['members'] and k in opt['routes'] for k in chosen),'请核对本次实际接收人')
            need(len({opt['routes'][k].casefold() for k in chosen})==len(chosen),'同一型号只可代表一位搭档，请核对来源')
            req=dict(action='dispatch',jobs=[dict(id='member_'+digest(k)[:18],member=k,task=text) for k in chosen],
                     early=req.get('early',len(chosen)>1))
        elif action=='dispatch':
            pairs=[(opt['routes'].get(j.get('member'),'').casefold(),work_intent.fold(j.get('task',''))) for j in req.get('jobs',[]) if isinstance(j,dict)]
            need(len(pairs)==len(set(pairs)),'同一型号不能用多个账号重复领取同一项')
            need(all(isinstance(j,dict) and type(j.get('task')) is str and j['task'].strip() and
                     j['task'].strip() in text for j in req.get('jobs',[])),'只交出本次公开原文的连续片段')
        elif action=='revise':
            need(opt['revision'],'这次登记没有批准返工')
            req=dict(req);req.setdefault('feedback',text)
            need(req['feedback'] in text or req['feedback'] in ('复算','检查遗漏','按要求修改','核对事实'),
                 '反馈必须来自本次原文或已核准的短语')
    result=call(req)
    if action in ('work','dispatch','collect','revise','bot','finish'):
        # Do not expose registration IDs, email addresses, credential or raw transport metadata.
        result={k:v for k,v in result.items() if k in ('task','lead','state','summary','operation','notice','verification','delivery','missing','original','steps')}
        for p in result.get('steps',[]):
            for k in ('op','response','versions','materialPlan','partial'):p.pop(k,None)
    return result
