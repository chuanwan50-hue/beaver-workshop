"""Opt-in Codex user scope. The panel owns grants; each job owns its return path."""
import json
from copy import deepcopy
import os
from pathlib import Path
import sys

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import chat_link
import coordination as C
import global_config as config

require = chat_link.require
GUIDE = (
    '小改和普通问答通常自己做。分工按用户现行要求决定。新聊天首次处理工作、分工不明或规则有变时，'
    '以及可独立交付的文字任务、审稿、双盲或挑刺前，'
    '无需点名工坊，先调用 team_guide 读取本轮现行规则和可用分工。遵从用户和项目限制，禁止外发时不传材料。'
    '重读后重新决定是否分工、交给谁、传什么。不要复制规则到任务正文，有冲突先停下。'
    '只发该单必要文字，不传整段聊天。重大方案先按规则准备双盲，先留主导稿，只给对方原需求。合稿挑刺要关联原单。'
    '核对具体答复后调用 team_assess 登记依据，验收后 team_deliver 取回。中断或 pending 时保留单号，稍后只用 team_result 查原单，不补发、不频繁轮询。'
)


def direct_work(link):
    return link.get('routine') is True and link.get('toolGrant') is True and not link.get('limit')


def profile():
    # The separate build must never register tools in the daily user profile.
    if (SCRIPT.parents[1] / 'test-channel').exists():
        import legion
        folder = legion.home().resolve() / 'Codex-Test'
        require(not folder.is_symlink(), '测试配置目录不能是符号链接。')
        return folder
    raw = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    require(raw.is_absolute() and not raw.is_symlink(), '请检查 Codex 用户配置目录。')
    return raw.resolve()


def _scope(L, d):
    ids = L.setup_flow.active(d)
    items = []
    for mid in ids:
        if not mid:
            items.append(None)
            continue
        m = L.by(d, 'members', mid)
        src = L.by(d, 'sources', m['source'])
        items.append([mid, m['model'], m['source'], src['kind'], src['endpoint'], m['enabled'], sorted(m['roles'])])
        if src.get("destination") is not None:
            items[-1].append(src["destination"])
    return L.digest(json.dumps([d.get('leadEpoch'), items], ensure_ascii=False))


def _ready(L, d, *, collecting=False):
    if d.get('leadMode') == 'opencode_isolated':
        require(L.isolated_opencode_ready(d), '请先核对隔离 OpenCode 主导与模拟执行配置。')
    else:
        require(d.get('lead') and L.desktop_ready(d, L.by(d, 'members', d['lead'])), '请先采用可用的 Codex 桌面主导。')
    require(d.get('prefer') and d['prefer'] != d['lead'], '请先设置独立执行成员。')
    worker = L.by(d, 'members', d['prefer'])
    require(worker in L.visible(d, 'work') and (collecting or not worker.get('fault')), '执行成员不可用。')


def _refresh_fingerprint(L, d):
    # Adding or removing the workshop block changes the config contents.
    # Refresh only a previously valid desktop lead after our checked write.
    if d.get('leadMode') == 'desktop' and d.get('lead'):
        m = L.by(d, 'members', d['lead'])
        src = L.by(d, 'sources', m['source'])
        d['codexLeadSig'] = L.setup_flow.fingerprint('codex', src['endpoint'])


def _valid(L, d, link, *, collecting=False):
    try:
        if not link.get('on') or d['paused'] or not link.get('enabled'):
            return False
        if link.get('isolatedMode') == 'opencode':
            _ready(L, d, collecting=collecting)
            return (L.isolated_opencode_ready(d)
                    and link.get('isolatedRoot') == d.get('isolatedOpenCode', {}).get('root')
                    and link['scope'] == _scope(L, d))
        if not link.get('record'):
            return False
        os.kill(link['pid'], 0)
        _ready(L, d, collecting=collecting)
        return (link['scope'] == _scope(L, d) and
                config.matches(Path(link['path']), link['record']))
    except (KeyError, ValueError, OSError):
        return False


def _report(L, d):
    link = d.get('globalLink', {})
    registered = bool(link.get('record'))
    ready = _valid(L, d, link)
    if d.get('chatLink', {}).get('block'):
        message = '旧项目入口仍在。请先结清旧单、断开旧入口，再决定是否全局启用。'
    elif d['paused']:
        message = '新派单已暂停，恢复后读取最新规则。'
    elif ready:
        message = '已有聊天接通。' if link.get('seen') else '已登记，等待聊天首次调用。'
        message += ' 若旧聊天用不了，请刷新工具连接或新开聊天。'
        if link.get('limit') == 'stop':
            message += ' 已禁止原聊天发新单，仍可核对已有结果。'
        elif link.get('limit') == 'confirm':
            message += ' 已收窄为逐单确认。'
        elif L.setup_flow.transfer_warning(d):
            message += ' 工作规则含转交限制，需逐单确认。'
        elif link.get('routine') and not direct_work(link):
            message += ' 原授权不包含 Codex 工具权限。如需减少询问，请移除后重新启用。'
    elif registered:
        message = '入口或分工已变化。请移除并重新启用。'
    else:
        message = '尚未启用全局协作。'
    return dict(folder='', code='', worker='', pending=registered, registered=registered,
                rev=d['rev'], roles=L.setup_flow.settings(d)['activeNames'],
                verified=bool(ready and link.get('seen')), allowed=ready, message=message,
                legacy=bool(d.get('chatLink', {}).get('block')),
                routine=direct_work(link) and not L.setup_flow.transfer_warning(d),
                isolated=(SCRIPT.parents[1] / 'test-channel').exists())


def panel(L, a):
    require(not L.clients.WIN and os.getenv('LEGION_PANEL_SESSION') and not os.getenv('LEGION_LAUNCH')
            and not os.getenv('LEGION_WORKER'), '请在 Mac 工坊面板操作。')
    op = a['op']
    if op == 'global_off':
        with L.store() as d:
            link = d.get('globalLink', {})
            link['on'] = False
            d.pop('extensionScope', None)
            if not a.get('quitting'):
                link['enabled'] = False
            d.pop('globalReads', None)
            d['tickets'] = [t for t in d['tickets'] if not t.get('globalOwner')]
        with L.store() as d:
            link = d.get('globalLink', {})
            require(not link.get('on'), '入口已变化，请重新检查。')
            if link.get('record'):
                was_ready = bool(d.get('lead') and L.desktop_ready(d, L.by(d, 'members', d['lead'])))
                require(Path(link['path']) == profile() / 'config.toml', '用户配置位置变化，已停用，请核对原配置。')
                config.remove(Path(link['path']), link['record'])
                link.pop('record')
                if was_ready:
                    _refresh_fingerprint(L, d)
            return _report(L, d)
    with L.store() as d:
        if op == 'global_state':
            return _report(L, d)
        require(op in ('global_on', 'global_resume'), '未知操作。')
        old = d.get('globalLink', {})
        resume = op == 'global_resume'
        if resume and not old.get('enabled'):
            return _report(L, d)
        require(not d['paused'] and not d.get('batch'), '请先恢复派单并等待配置完成。')
        require(not d.get('chatLink', {}).get('block'), '先断开旧项目入口，旧授权不会自动扩大。')
        if op=='global_on' and old.get('record') and old.get('coord') and a.get('coord') is not None:
            require(a.get('acknowledged') is True and a.get('rev')==d['rev'] and L.clients.panel_parent()
                    and direct_work(old) and _valid(L,d,old), '当前分工或授权已变化，请先核对原单。')
            C.enable(L,d,a['coord'])
            d.pop('globalReads',None)
            for plan in d.get('flows',{}).values():
                if plan['grant']==old['grant'] and plan['epoch']==d['leadEpoch']:
                    plan['scopeVersion']=old['scopeVersion']
                    plan['limit']=min(plan.get('limit',old['coord']['calls']),old['coord']['calls'])
            return _report(L,d)
        _ready(L, d)
        scope = _scope(L, d)
        path = profile() / 'config.toml'
        if resume:
            require(old.get('scope') == scope and old.get('path') == str(path), '分工或配置位置变化，请重新确认范围。')
            if old.get('record'):
                require(old.get('on') and config.matches(path, old['record']), '请先核对已有登记。')
                old.update(pid=os.getppid(), grant=L.uid(), seen=False)
                return _report(L, d)
        else:
            require(a.get('acknowledged') is True and a.get('rev') == d['rev'], '请核对最新分工和全局接入范围。')
            require(not any(L.busy(j) for j in d['jobs']), '请先等原工单收尾。')
        require(not old.get('record'), '请先移除原全局入口。')
        key = L.uid()
        entry = dict(command=sys.executable, args=['-IB', str(SCRIPT), str(L.home().resolve()), key],
                     startup_timeout_sec=15, tool_timeout_sec=L.clients.CHAT_WAIT)
        routine = old.get('routine') is True if resume else a.get('routine') is True
        # Existing grants only covered the workshop's own confirmation.
        tool_grant = direct_work(old) if resume else routine
        coord = old.get('coord') if resume else a.get('coord')
        if coord is not None:
            require(tool_grant and (resume or L.clients.panel_parent()), '仅限本人在工坊面板明确确认新范围。')
            C.scope(coord)
        if tool_grant:
            entry['tools'] = config.plan_tools() if coord is not None else config.routine_tools()
        record = config.install(path, entry)
        try:
            require(config.matches(path, record), '未能回读全局入口。')
            _refresh_fingerprint(L, d)
            d.pop('globalReads', None)
            d['globalLink'] = dict(on=True, enabled=True, key=key, grant=L.uid(), scope=scope,
                                   roles=L.setup_flow.active(d), epoch=d.get('leadEpoch'),
                                   pid=os.getppid(), path=str(path), record=record, seen=False,
                                   routine=routine, toolGrant=tool_grant, limit=old.get('limit', '') if resume else '')
            if coord is not None:
                C.enable(L,d,coord)
            report = _report(L, d)
            require(report['allowed'], '登记后检查未通过，已取消启用。')
            return report
        except Exception:
            config.remove(path, record)
            raise


def gate(L, d, key, *, collecting=False):
    link = d.get('globalLink', {})
    require(key and link.get('key') == key and _valid(L, d, link, collecting=bool(collecting and link.get('coord'))), '全局协作已暂停或分工变化，请在工坊核对。')
    return link


def restrict(L, mode):
    """A local user may narrow the current grant. Only panel re-enrolment can widen it."""
    require(mode in ('confirm', 'stop') and not os.getenv('LEGION_LAUNCH')
            and not os.getenv('LEGION_WORKER'), '仅限本机用户收窄授权。')
    with L.store() as d:
        link = d.get('globalLink', {})
        require(link.get('enabled'), '尚未启用全局协作。')
        require(link.get('limit') != 'stop' or mode == 'stop', '已禁止派单，放宽需在面板重新授权。')
        link['limit'] = mode
        d.pop('extensionScope', None)
        d.pop('globalReads', None)
        d['tickets'] = [t for t in d['tickets'] if not t.get('globalOwner')]
        return dict(limit=mode, routine=False)


def validate_ticket(L, d, ticket):
    link = gate(L, d, ticket['globalKey'])
    require(link['grant'] == ticket['globalGrant'] and link.get('limit') != 'stop'
            and link.get('limit', '') == ticket.get('globalLimit', ''), '授权已变化，请重新核对。')
    require(ticket.get('toolMode') == tool_mode(link) and tools_ready(link, ticket.get('toolName')), '协作工具已变化，本次未发送。')
    if ticket.get('flow'):
        C.validate(L,d,ticket)
    else:
        require(d.get('globalReads',{}).get(ticket['globalTurn']) == [d['rev'],link['grant'],ticket['requestModel']], NOT_READY)
    require(not ticket.get('quick') or direct_work(link), '直接发送权限已撤回。')


def context(L, p):
    m = p.get('_meta', {})
    turn = m.get('x-codex-turn-metadata', {})
    sid, tid = m.get('threadId'), turn.get('turn_id')
    require(isinstance(sid, str) and sid and sid == m.get('sessionId') == turn.get('thread_id') == turn.get('session_id')
            and isinstance(tid, str) and tid and m.get('callId'), '缺少当前聊天或回合信息，未派单。')
    # The host reports the requested model, not a provider attestation.
    model = turn.get('model')
    require(isinstance(model, str) and 0 < len(model) <= 180 and model.isascii()
            and all(c.isalnum() or c in '._-:/' for c in model) and L.family(model) == 'gpt', '无法核对当前 Codex 主导家族，未派单。')
    return L.digest(sid), L.digest(tid), model


def belongs_to(d, link, owner, model, job):
    # A worker model or author is not proof of which lead requested a historical job.
    return (job.get('globalOwner') == owner and job.get('globalGrant') == link['grant']
            and job.get('leadEpoch') == d.get('leadEpoch') and job.get('requestModel') == model)


def owned(L, d, link, owner, model, jid):
    job = L.by(d, 'jobs', jid)
    require(belongs_to(d, link, owner, model, job), '仅限原聊天、原请求型号和原授权下的工单。')
    return job


def response(L, job):
    require(job['status'] in L.workshop.RETURNED and job.get('receipt') == L.digest(job['answer']),
            '原单尚未完成或待核查，请勿补发。')
    basis = L.workshop.rule_basis(L, job)
    return dict(id=job['id'], receipt=job['receipt'], answer=job['answer'], phase=L.workshop.phase(job),
                basis=basis['state'], ruleDigest=job.get('ruleDigest', ''),
                totalPosition=job.get('totalPosition', ''),
                kind=job['kind'], status=job['status'], model=job['model'], rev=basis['rev'])


def call(L, key, p):
    result = _call(L, key, p)
    # A rejected stale request must commit only its bounded retry marker.
    if isinstance(result, ValueError):
        raise result
    return result


def _call(L, key, p):
    require(not os.getenv('LEGION_WORKER') and not os.getenv('LEGION_LAUNCH'), '执行端或独立主导不能转派。')
    name, args = p.get('name'), p.get('arguments', {})
    spec = next((s for s in TOOLS if s['name'] == name), None)
    if spec and name in ('team_send', 'team_work') and isinstance(args, dict):
        tier = args.get('tier', 'normal')
        require(tier in ('normal', 'light', 'heavy'), '请明确任务档位。')
        args = {k: v for k, v in args.items() if k != 'tier'}
    require(spec and isinstance(args, dict) and set(args) == set(spec['inputSchema']['required'])
            and all(isinstance(v, str) for v in args.values()), '工坊操作或参数不符。')
    owner, turn, model = context(L, p)
    stamp = L.digest(owner + turn)
    if name == 'team_steps':
        return C.handle(L,key,owner,turn,model,p['_meta']['callId'],args)
    with L.store() as d:
        link = gate(L, d, key, collecting=name == 'team_guide')
        link['seen'] = True
        if link.get('coord') and name != 'team_guide':
            raise ValueError('已按编号授权，请查本窗计划。不能通过旧入口重派或传入额外文字。')
        if name in ('team_work', 'team_send'):
            require(link.get('limit') != 'stop', '已禁止本入口派新单，未发送。')
        if name == 'team_work':
            require(direct_work(link), '本次未授权直接执行日常文字单。')
            args = dict(args, kind='work', draft='', parent='')
        warning = L.setup_flow.transfer_warning(d)
        if name == 'team_work' and warning:
            raise ValueError('规则含转交限制，未发送。禁止外发的任务自己处理，其他任务用 team_send 逐单确认。')
        if name == 'team_guide':
            if link.get('limit') == 'stop':
                return dict(rev=d['rev'], canSend=False, routine=False, usage='已禁止新单，只可核对原单。')
            reads = d.setdefault('globalReads', {})
            ready = tools_ready(link)
            if ready:
                reads[stamp] = [d['rev'], link['grant'], model]
            else:
                reads.pop(stamp, None)
            if len(reads) > 128:
                del reads[next(iter(reads))]
            current = L.setup_flow.settings(d)
            if link.get('coord'):
                plans=[dict(id=f['id'],revision=f['revision'],stopped=f['stopped']) for f in d.get('flows',{}).values()
                       if f['owner']==owner and f['grant']==link['grant'] and not f['withdrawn'] and f['model']==model]
                for plan in plans:
                    plan['canSend'] = ready and C.can_send(L,d,d['flows'][plan['id']])
                return dict(rev=d['rev'],plans=plans,scope=link['coord'],roles=current['activeNames'],
                            rules={g['id']:g['text'] for g in current['groups']},
                            usage=C.BRIEF if ready else NOT_READY,
                            canSend=any(x['canSend'] for x in plans) and direct_work(link) and _valid(L,d,link))
            if not ready:
                return dict(rev=d['rev'], canSend=False, routine=False, usage=NOT_READY)
            return dict(rev=d['rev'], rules={g['id']:g['text'] for g in current['groups']},
                        roles=current['activeNames'], routine=direct_work(link) and not warning,
                        canSend=True, ruleRevisions=d.get('ruleRevisions', {}),
                        usage=GUIDE + (' 规则含转交限制。禁止外发的任务自己处理，其他任务用 team_send 逐单确认。' if warning else
                                       ' 普通文字执行只用 team_work；评审、独立出稿和挑刺用 team_send。'
                                       if direct_work(link) else ' 发送前用 team_send，按提示确认。'))
        if name in ('team_result', 'team_assess', 'team_deliver'):
            jid = args['job']
            if name == 'team_result' and not jid:
                pending = [j for j in d['jobs'] if belongs_to(d, link, owner, model, j) and not j.get('flow')
                           and L.workshop.phase(j) in ('待验收', '待核查', '已请求', '已接单')]
                require(len(pending) == 1, '没有唯一待取回的原单，请在工坊核对单号。')
                jid = pending[0]['id']
            job = owned(L, d, link, owner, model, jid)
            require(not job.get('flow'), '请按本窗计划核对当前版本。')
            if name == 'team_result' and job['status'] in ('运行中', '取消中'):
                return chat_link.pending(L, job)
            result = response(L, job)
            if name == 'team_result':
                return result
            require(args['receipt'] == job['receipt'], '请先核对本单回执。')
            if name == 'team_assess':
                require(args['decision'] in ('accept','rework'), '请明确验收或退回。')
                require(result['basis'] == 'verified' or args['decision'] == 'rework',
                        '历史工单缺少原规则，请在本机人工核对后验收。')
                return L.workshop.action(L, d, dict(op='assess', id=job['id'], decision=args['decision'],
                                                    receipt=args['receipt'], evidence=args['evidence']))
            require(result['phase'] == '已验收', '请先验收并填写依据。')
            return result
        kind = args['kind']
        require(kind in ('work','review','blind','critic'), '只支持文字任务。')
        require(kind == 'work' or tier == 'normal', '只有普通执行工单可指定任务档位。')
        if tier != 'normal':
            args = dict(args, tier=tier)
        sig = L.digest(json.dumps(args, sort_keys=True, ensure_ascii=False))
        for existing in d['jobs'] + d['tickets']:
            if existing.get('globalTurn') == stamp:
                require(existing.get('globalRequest') == sig, '本回合已有工单，请用 team_result 查原单，不能改写后重发。')
                require('status' in existing, '原单等待确认，请勿重发。')
                original = owned(L, d, link, owner, model, existing['id'])
                if original['status'] in ('运行中', '取消中'):
                    return chat_link.pending(L, original)
                return response(L, original)
        require(stamp not in d.get('globalDispatched', []), '此回合已有工单，已归档，请勿重派。')
        reads = d.get('globalReads', {}).get(stamp)
        retries = link.setdefault('stale', {})
        previous = retries.get(stamp, {})
        require(previous.get('count', 0) < 2, '本回合规则再次冲突，已暂停，请核对后在下一回合处理。')
        body = L.digest(args['text'].strip())
        if reads and reads[1:] != [link['grant'], model]:
            raise ValueError('授权或主导型号变化，请重新核对。')
        if args['rev'] != str(d['rev']):
            rev = args['rev']
            require(rev.isascii() and rev.isdecimal() and len(rev) <= 18 and int(rev) < d['rev'],
                    '提交的版本无效，请用 team_guide 读取本轮最新规则。')
            changed = [g['title'] for g in L.setup_flow.RULES['groups']
                       if d.get('ruleRevisions', {}).get(g['id'], -1) > int(rev)]
            retries[stamp] = dict(count=previous.get('count', 0) + 1, body=body)
            if len(retries) > 128:
                del retries[next(iter(retries))]
            d.get('globalReads', {}).pop(stamp, None)
            if previous:
                return ValueError('规则再次冲突，本回合暂停。未发送，请核对后在下一回合处理。')
            return ValueError('版本已过期，变更范围为' + ('、'.join(changed) or '协作设置')
                              + '。未发送。用 team_guide 读取本轮最新规则，重新判断是否派单、接收方和正文，不要只改版号。')
        if not tools_ready(link, name):
            d.get('globalReads',{}).pop(stamp,None)
            return ValueError(NOT_READY)
        require(reads == [d['rev'], link['grant'], model], '本轮尚未读取。先用 team_guide 读取本轮最新规则。')
        require(previous.get('body') != body, '不能只换版号重发旧正文。请按当前规则重拟必要内容，仍有冲突就暂停。')
        a = dict(kind=kind, prompt=args['text'], author=model, tier=tier)
        if kind in ('blind','work'):
            a['member'] = d['prefer']
        else:
            require(d.get('review'), '尚未配置评审，不会改派其他成员。')
            a['member'] = d['review']
        if kind == 'blind':
            require(args['draft'].strip(), '先保存主导独立稿。')
            a['leadDraft'] = args['draft']
        else:
            require(not args['draft'], '此操作不接收主导草稿。')
        if kind == 'critic':
            src = owned(L, d, link, owner, model, args['parent'])
            require(src['kind'] == 'blind' and L.workshop.phase(src) == '已验收', '请先核对并验收独立稿。')
            a['fromJobs'] = [src['id']]
        else:
            require(not args['parent'], '仅合稿挑刺可以关联来源。')
        if kind == 'work':
            a['prompt'] = L.setup_flow.work_request(d, args['text'])
        info = L.preview(d, a)
        t = L.by(d, 'tickets', info['ticket'])
        t.update(toolMode=tool_mode(link), toolName=name, globalOwner=owner, globalTurn=stamp, globalGrant=link['grant'], globalKey=key, globalRequest=sig)
        member = L.by(d, 'members', t['member'])
        src = L.by(d, 'sources', member['source'])
        t['requestModel'] = model
        t['globalLimit'] = link.get('limit', '')
        automatic = kind == 'work' and direct_work(link) and info['configured'] and not warning
        t['quick'] = automatic
        t['binding'] = L.approval_digest(d, t, member, src, L.outgoing(d, kind, t['prompt']))
        # The native sheet must show the actual host-reported request as well as the configured lead.
        summary = ('规则含转交限制。请核实本单是否允许发给该成员。\n' if warning else '')
        summary += '当前聊天请求型号：' + model + '（服务实际型号未核实）\n' + info['summary']
    try:
        require(name != 'team_work' or automatic, '不符合已授权的普通文字单条件，未发送。')
        require(automatic or L.clients.confirm(summary), '本单没有获准，未发送。')
        chat_link.run_once(L, info['ticket'])
    except Exception:
        with L.store() as d:
            d['tickets'] = [q for q in d['tickets'] if q['id'] != info['ticket']]
        raise
    with L.store() as d:
        job = owned(L, d, gate(L, d, key), owner, model, info['ticket'])
        if job['status'] in ('运行中', '取消中'):
            return chat_link.pending(L, job)
        return response(L, job)


def tool(name, desc, fields, readonly=False):
    obj = chat_link.schema(name, desc, fields, readonly)
    obj['annotations']['openWorldHint'] = name in ('team_send', 'team_work')
    if obj['annotations']['openWorldHint']:
        obj['inputSchema']['properties']['tier'] = dict(type='string', enum=['light','normal','heavy'],
            description='仅执行单可选。默认普通，明确复杂时用 heavy。等待中只用 team_result 取原单，勿重发。')
    return obj


TOOLS = [
    tool('team_guide', GUIDE, [], True),
    tool('team_work', '仅用于已授权的普通文字单。先读 team_guide，text 填必要文字，rev 填本轮规则版本字符串。只发给指定执行成员一次。', ['text','rev']),
    tool('team_send', '本回合先读规则。普通文字优先用 team_work。此处 kind 为 review 普通审阅、blind 独立稿、critic 合稿挑刺，未启用快捷授权时用 work 执行。text 填本单必要文字。rev 填规则版本字符串。仅 blind 的 draft 填主导稿；仅 critic 的 parent 填已验收的独立稿单号。未用字段传空字符串。一次一单，禁止重发。', ['kind','text','rev','draft','parent']),
    tool('team_result', '只查本聊天已发工单的答复。中断且没有单号时 job 传空字符串，仅查唯一待取原单，不重新发单。', ['job'], True),
    tool('team_assess', '按原单要求逐项核对。basis 为 legacy 时旧规则不全，需人工核对，不能当成已验证。格式有误要退回。decision 为 accept 或 rework，evidence 写具体依据。', ['job','receipt','decision','evidence']),
    tool('team_deliver', '取回本聊天已验收的结果。', ['job','receipt'], True),
]

STEP = tool('team_steps','仅限本窗已登记计划。先读 team_guide。action 取 run 派就绪项、read 查原单、accept 或 rework 按 step 和 receipt 写 evidence 验收或退回、deliver 核对后汇总、summary 只改顺序、urgency 改指定项分类、pause 暂停新单、stop 叫停。未用字段填空串。不得另传原文。',['plan','action','rev','step','receipt','evidence'])
STEP['annotations']['openWorldHint']=True
TOOLS.append(STEP)


# Local connector contract only. This does not attest what a remote model received.
NOT_READY = '本轮协作工具尚未就绪，未发送。请核对后在原聊天继续。'
_CONTRACT = {t['name']:deepcopy(t['inputSchema']) for t in TOOLS}


def tool_mode(link):
    return 'plan' if link.get('coord') else 'routine' if direct_work(link) else 'confirm'


def tools_ready(link, requested=None):
    mode = tool_mode(link)
    send = 'team_work' if mode == 'routine' else 'team_send'
    required = {'team_guide','team_steps'} if mode == 'plan' else {
        'team_guide',send,'team_result','team_assess','team_deliver'}
    offered = available(link)
    if not isinstance(offered,list):return False
    seen = set()
    for t in offered:
        if not isinstance(t,dict):return False
        name=t.get('name')
        if not isinstance(name,str) or name in seen or name not in _CONTRACT:return False
        if (mode=='plan' and name not in required) or (mode!='plan' and name=='team_steps'):return False
        if mode=='confirm' and name=='team_work':return False
        if not config._toml_equal(t.get('inputSchema'),_CONTRACT[name]):return False
        if name=='team_guide' and t.get('description')!=(C.BRIEF if mode=='plan' else GUIDE):return False
        seen.add(name)
    return required <= seen and (requested is None or requested in seen)


def available(link):
    if link.get('coord'):
        return [dict(TOOLS[0],description=C.BRIEF), STEP]
    return [t for t in TOOLS if t is not STEP and (t['name']!='team_work' or direct_work(link))]


if __name__ == '__main__':
    chat_link.serve(global_mode=True)
