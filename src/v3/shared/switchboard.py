"""Native workshop lifecycle and local, scope-bound free-plan permissions.

Only the desktop / installer calls control and confirm. The chat bridge receives
a guard, never an authorisation primitive. No transcript is copied into grants.
"""
import ctypes
import importlib.util
import json
import math
import os
import re
import sqlite3
import sys
import time
import work_intent as intent
from contextlib import closing, contextmanager
from pathlib import Path

import collab
from ledger import Blocked, LocalJournal, digest, encode, need
from workbench import canonical, opened


def _birth(pid):
    """A recycled pid cannot bring a closed workshop back to life."""
    if type(pid) is not int or pid <= 1:
        return None
    if os.name == 'nt':
        from ctypes import wintypes as wt
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = wt.HANDLE
        kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            times = [wt.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(wt.HANDLE(handle), *(ctypes.byref(t) for t in times)):
                return None
            if times[1].dwHighDateTime or times[1].dwLowDateTime:
                return None
            return [times[0].dwHighDateTime, times[0].dwLowDateTime]
        finally:
            kernel.CloseHandle(wt.HANDLE(handle))
    if sys.platform != 'darwin':
        return None
    # Darwin's proc_bsdinfo (sys/proc_info.h). No child process, shell or ps access.
    class BSDInfo(ctypes.Structure):
        _fields_ = [('flags',ctypes.c_uint32), ('status',ctypes.c_uint32),
                    ('xstatus',ctypes.c_uint32), ('pid',ctypes.c_uint32),
                    ('ids',ctypes.c_uint32*8), ('names',ctypes.c_char*48),
                    ('details',ctypes.c_uint32*6), ('sec',ctypes.c_uint64), ('usec',ctypes.c_uint64)]
    proc = ctypes.CDLL('/usr/lib/libproc.dylib').proc_pidinfo
    proc.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    info = BSDInfo()
    n = proc(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))  # PROC_PIDTBSDINFO
    if n == ctypes.sizeof(info) and info.pid == pid and info.sec and info.status != 5 and not info.flags & 4:
        return [info.sec, info.usec]
    return None


def alive(s):
    b = s.get('switch', {})
    return bool(b.get('birth') and not s['exited'] and _birth(b.get('pid')) == b['birth'])


def _view(s):
    on = alive(s)
    b = s.get('switch', {})
    return dict(enabled=on, paused=b.get('paused', not s['auto']), exited=not on,
                epoch=b.get('epoch', 0))


def _read(path, sql):
    need(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1, '本机记录不可核对')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=2)) as db:
        row = db.execute(sql).fetchone()
        need(row, '本机记录缺失')
        return json.loads(row[0])


def status(data, context=None):
    """No journal initialisation, host scan, account lookup or generation bump."""
    try:
        data = canonical(data)
        folder = canonical(data/'journal')
        s = _read(folder/'core.db', 'SELECT body FROM state WHERE id=1')
        lock = canonical(folder/'owner.lock')
        need(lock.is_file() and lock.stat().st_nlink == 1 and
             LocalJournal.file_id(lock.stat()) == s['lock'], '开关登记已变化')
        v = _view(s)
        if context and v['enabled']:
            t = s.get('nativeTurns', {}).get(_key(context), {})
            v.update(taskPaused=bool(t.get('paused')), waiting=bool(t and t['epoch'] != v['epoch']))
        return v
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return dict(enabled=False, exited=True, paused=False, epoch=0)


def _freeze(w, s, exiting):
    from teamwork import freeze
    s.pop('quickRequests',None)
    freeze(s, exiting)
    w.cancel(s)
    for c in s['chats'].values():
        c.update(previews={}, draft=None)
        if 'botPreview' in c or c.get('botInbox'):
            from bot_actions import invalidate
            invalidate(c)
    if exiting:
        for t in s['tasks'].values():
            if t.get('native', {}).get('state') not in ('ready', 'stopped', 'superseded'):
                t['resume'] = True
    # Only planned work is cancellable. A committed handoff always stays charged.
    s.get('nativePlans', {}).clear()


def control_locked(w, s, command, *, pid=None, panel=False, paused=None):
    b = s.setdefault('switch', dict(epoch=0, rev=0, paused=not s['auto']))
    if command == 'open':
        pid = os.getpid() if pid is None else pid
        birth = _birth(pid)
        need(birth, '工坊进程无法核对')
        if alive(s):
            need((b['pid'], b['birth']) == (pid, birth), '本资料正在另一工坊使用')
            return _view(s)
        if panel and (b.get('pid'), b.get('birth')) == (pid, birth):
            raise Blocked('工坊已退出，请重新打开')
        if not b['epoch'] and paused is True:
            b['paused'] = True
        if b['epoch'] or s['tasks']:
            _freeze(w, s, True)
        b.update(pid=pid, birth=birth, epoch=b['epoch']+1, opened=time.time(), panel=panel)
        s.update(exited=False, auto=not b['paused'])
    elif command == 'exit':
        if pid is not None and b.get('pid'):
            need(b['pid'] == pid and b['birth'] == _birth(pid), '旧工坊不能关闭新实例')
        if not s['exited']:
            _freeze(w, s, True)
        s.update(exited=True, auto=False)
    else:
        need(command in ('pause', 'resume') and alive(s), '工坊尚未打开')
        if pid is not None:
            need(pid == b['pid'], '工坊进程已变化')
        b['paused'] = command == 'pause'
        s['auto'] = not b['paused']
        if b['paused']:
            _freeze(w, s, False)
    if s.get('workOrders', {}).get('orders'):
        from work_flow import control as note
        action = 'unpause' if command == 'resume' else command
        note(s, command, [dict(action=action, order='*')])
    b['rev'] += 1
    return _view(s)


def _identity(context, scope='task', task=None):
    origin = context.get('origin')
    need(isinstance(origin, dict) and scope in ('task','chat','project'), '缺少原授权范围')
    fields = ['user','host','project']
    if scope != 'project':
        fields.append('session')
        need(origin.get('session') == context.get('thread') and
             origin.get('project') == context.get('project'), '原窗或项目不符')
    ids = [origin.get(k) for k in fields]
    if scope == 'task':
        ids.append(context.get('turn') if task is None else task)
    need(all(type(x) is str and x.strip() for x in ids), '授权归属不完整')
    need(canonical(origin['project']).is_dir(), '原项目不可用')
    return [scope, *ids]


def _key(context, scope='task', task=None):
    return digest(_identity(context, scope, task))


def control(data, command, context=None, *, task=None, pid=None, panel=False, paused=None):
    with opened(data) as w, w.change('工坊开关 '+command) as s:
        if command in ('open','exit','pause','resume'):
            return control_locked(w, s, command, pid=pid, panel=panel, paused=paused)
        need(alive(s) and task and context and command in ('pause_task','resume_task','continue'),
             '需要原窗对应的任务')
        key = _key(context, task=task)
        t = s.get('nativeTurns', {}).get(key)
        need(t, '本窗未登记此任务')
        from work_origin import identity
        bound=s.get('hostPrincipals',{}).get(digest(context['origin']))
        need(not bound or bound==identity(context), '登录主体变化，不能控制原任务')
        if command == 'continue':
            t['epoch'] = s['switch']['epoch']
        else:
            t['paused'] = command == 'pause_task'
        from work_native import link
        from work_flow import control as note
        entry = link(s, context, task)
        if entry:
            if command in ('pause_task','resume_task'):
                from work_native import resolve_stop
                resolve_stop(s,entry,stopped=command=='pause_task')
            effect = {'pause_task':'stop','resume_task':'resume','continue':'continue'}[command]
            note(s, command, [dict(action=effect, order=entry['order'])])
        _cancel(s, key)
        return dict(_view(s), taskPaused=t['paused'], waiting=t['epoch'] != s['switch']['epoch'])


def _cancel(s, key):
    plans = s.get('nativePlans', {})
    for k in [k for k, p in plans.items() if p['turn'] == key or p['grant'] == key]:
        del plans[k]


def _subject(context):
    account = context.get('account')
    if type(account) is str and account.strip() and not context.get('observedOnly'):
        return digest(['native-account-v1',account])


def _grant_key(scope_key, subject):
    return digest(['grant-v2',scope_key,subject])


def confirm(data, context, *, members, source, calls, expires, scope='task', materials=(),
            public_input=False, revision=False, forward=False):
    """Import one complete local decision. Source IDs also identify shared call pools."""
    scope_key = _key(context, scope)
    subject = _subject(context)
    key = _grant_key(scope_key, subject)
    if type(members) in (list,tuple) and any(isinstance(k,str) and k.startswith('ch_') for k in members):
        live = collab.available(data)
        need(all(k in live for k in members if isinstance(k,str) and k.startswith('ch_')),'该账号或型号已变化')
    need(type(source) is str and source.strip() and type(members) in (list, tuple) and members and
         all(type(k) is str and k in collab.IDS for k in members) and len(set(members)) == len(members),
         '许可来源或免费型号无效')
    need(calls == 'unlimited' or type(calls) is int and calls >= 0, '次数上限不明')
    need(expires == 'unlimited' or type(expires) in (int,float) and math.isfinite(expires) and expires > 0,
         '许可期限不明')
    need(all(type(flag) is bool for flag in (public_input, revision, forward)) and
         type(materials) in (list,tuple), '材料许可字段无效')
    grant = dict(source=digest(['pool-subject',subject,source]), scope=scope, subject=subject, scopeKey=scope_key, projectKey=_key(context,"project"), models={k:collab.IDS[k] for k in members},
                 calls=calls, expires=expires, spans=sorted({digest(intent.public(m)) for m in materials}),
                 public_input=public_input, revision=revision, forward=forward)
    with opened(data) as w, w.change('沿用本机许可', key) as s:
        grants = s.setdefault('nativeGrants', {})
        pool = s.setdefault('nativePools', {}).setdefault(grant['source'], dict(calls=calls, used=0))
        need(pool['calls'] == calls, '同一来源的次数上限不一致')
        old = grants.get(key)
        if old and old['source'] == grant['source']:
            need(old == grant, '原许可已撤销或范围变化，请核新决定')
            return key
        _cancel(s, key)
        grants[key] = grant
        return key


def revoke(data, context, *, scope='task'):
    subject = _subject(context)
    need(subject, '请在原登录账号下核对许可')
    key = _grant_key(_key(context, scope), subject)
    with opened(data) as w, w.change('撤销原生派单许可', key) as s:
        g = s.get('nativeGrants', {}).get(key)
        need(g, '此范围没有已登记许可')
        g['revoked'] = True
        _cancel(s, key)


def _grant(s, context, task):
    return _bound_grant(s, context, task, _subject(context))


def _bound_grant(s, context, task, subject):
    if not subject:
        return None, None
    for scope in ('task', 'chat', 'project'):
        scope_key = _key(context, scope, task)
        key = _grant_key(scope_key, subject)
        g = s.get('nativeGrants', {}).get(key)
        if g is not None:
            if g.get('subject') != subject or g.get('scopeKey') != scope_key:
                return key, None
            if g.get('revoked') or g['expires'] != 'unlimited' and g['expires'] <= time.time():
                return key, None
            return key, g
    return None, None


# Reuse the panel's parser for adopted rules; never read a draft or the user's global files.
_CORE = Path(__file__).resolve().parents[2]/'core'
if not _CORE.is_dir():
    _CORE = _CORE.parent/'源码'/'core'


def _rules(data, s):
    db = data.parent/'legion.sqlite3'
    d = {'rev': 0}
    try:
        if db.exists() or s['switch'].get('panel'):
            need(not (data.parent/'.freeze').exists(), '工坊配置正在切换')
            d = _read(db, 'SELECT body FROM team WHERE id=1')
            need(type(d.get('paused')) is bool and d['paused'] == s['switch']['paused'],
                 '工坊开关尚未同步，请从主窗核对')
        groups = json.loads((_CORE/'rules.json').read_text(encoding='utf8'))['groups']
        spec = importlib.util.spec_from_file_location('rule_view', _CORE/'rule_view.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        view = module.snapshot(d, groups)
        view['state'] = 'adopted' if any(x['origin']=='user' for x in view['groups']) else 'empty'
        return view
    except (ValueError, TypeError, OSError, KeyError, sqlite3.Error, ImportError, AttributeError, SyntaxError) as exc:
        raise Blocked('已采用规则或工坊开关未能核实，暂停新发') from exc


PREFIXES = ('独立解答','独立核对','检查遗漏','复算','复核','审查代码','提出改进建议','按要求修改',
            '核对事实','列出分歧','独立评审','撰写初稿','检查边界条件','给出测试用例','提供另一种思路')


def _once(text):
    return intent.once(text)


def _instructions(q):
    return intent.instructions(q)


def _adopted(rules):
    decision = intent.check(intent.analyze('核对', rules))
    return 'forward' not in decision['restrictions']


def _input(context, g, mode, target, rules=None):
    decision = intent.check(intent.analyze(context['text'], rules))
    if mode == 'named' and target:
        intent.bind(intent.resolve_names(decision, [target]), [target], context.get('intentScope'), preview=True)
    return decision


def _allowed(text, context, g, feedback=False, *, member=None, decision=None):
    decision = decision or intent.analyze(context['text'])
    return intent.allowed(text, context, g, member, decision, PREFIXES, feedback)


def _job(s, context, info, g, job, bot, turn):
    mid = job.get('member')
    need(mid in info['members'] and info['levels'].get(mid) in collab.LEVELS[mid], '本次对象或档位不在许可内')
    i, version, text = job.get('id'), job.get('version', 1), job.get('task')
    need(type(i) is str and re.fullmatch('[a-zA-Z][a-zA-Z0-9_-]{0,31}', i) and
         type(version) is int and version > 0 and type(text) is str, '步骤或版本无效')
    decision = info.get('intent') or intent.analyze(context.get('text') or '核对')
    intent.action(decision, 'revise' if version > 1 and not job.get('toolReply') else 'send')
    need(mid not in decision['exclude'] and (not decision['only'] or mid in decision['only']),
         '实际收件人与本人要求不符')
    if job.get('toolReply'):
        need(not bot and version==2 and info['forward'] and not info['once'],'工具结果没有本次回传权限')
        prev=s.get('nativeSent',{}).get(digest([turn,i,version-1]))
        need(prev and prev['member']==mid and prev['grant']==digest(g) and not prev['operation']
             and prev['op']==digest(job['toolReply']['op']),'工具调用与原授权不符')
        _allowed(job['original'],context,g,member=mid,decision=decision)
        intent.action(decision,'forward')
    elif bot and version>1:
        need(mid in bot['targets'] and bot['levels'][mid]==info['levels'][mid] and
             bot['action']=='discuss' and not bot.get('source') and g['revision'] and not info['once'],
             '退改须沿用原讨论、原对象和原授权')
        prev=s.get('nativeSent',{}).get(digest([turn,i,version-1]))
        original=bot.get('tasks',{}).get(mid,bot['task'])
        need(prev and prev['operation']==bot['operation'] and prev['member']==mid and prev['grant']==digest(g)
             and prev['original']==digest(original) and original==job['original'], '退改原稿或授权已变')
        intent.action(bot['intent'],'revise')
        intent.public(job['draft'])
        _allowed(job['feedback'], context, g, True, member=mid, decision=decision)
        need(text==encode(dict(task=original,draft=job['draft'],feedback=job['feedback'])), '退改内容变化')
    elif bot:
        expected = bot.get('tasks', {}).get(mid, bot['task'])
        need(version == 1 and text == expected and mid in bot['targets'] and
             info['levels'][mid] == bot['levels'][mid], 'Bot 实发与本人预览范围不符')
        need(not bot.get('source') or info['forward'], '没有本次转交权')
        intent.action(decision, bot['action'])
        if bot['action'] == 'revise':
            need(g['revision'] and not info.get('once') and bot.get('source'),
                 '定向退改须有原稿、返工权且不在一次例外内')
        intent.public(text)
        need(g.get('public_input') or digest(text) in g.get('spans', ()),
             '本次材料许可没有覆盖这份临时交办，请仅补该段依据')
        if decision['local'] or decision['parts']:
            need(not bot.get('source') and text == intent.task_for(context['text'], decision, mid),
                 '预览与当前原文的获准片段不符，未扩大范围')
    elif version == 1:
        if text in context['text'] or digest(text) in g['spans']:
            _allowed(text, context, g, member=mid, decision=decision)
        else:
            from work_native import link,review_sources
            entry = link(s,context,info['task'])
            if entry:
                from work_orders import get
                row=get(s,entry['owner'],entry['order'],entry['epoch'])['steps'].get(i)
            else:
                row=None
            if row and row.get('depends'):
                need(info['forward'] and not decision['parts'] and not decision['local'], '当前不可转交材料')
                intent.action(decision,'forward')
                need(review_sources(s,context,entry,mid,text,g)==sorted(row['depends']),'前稿来源或版本变化')
            else:
                _allowed(text, context, g, member=mid, decision=decision)
    else:
        need(g['revision'] and not info.get('once'), '本单不允许追加返工')
        prev = s.get('nativeSent', {}).get(digest([turn, i, version-1]))
        need(prev and prev['member'] == mid and prev['original'] == digest(job.get('original'))
             and prev['grant'] == digest(g) and prev['operation'] is None, '返工需保留原作者、原题和授权')
        original, draft, feedback = job['original'], job.get('draft'), job.get('feedback')
        if info['task']==context['turn']:
            _allowed(original, context, g, member=mid, decision=decision)
        else:
            need(not decision['local'] and not decision['parts'] and not context.get('attachments'),
                 '跨轮材料范围已变化，请重新核对')
            intent.public(original)
        intent.public(draft)
        _allowed(feedback, context, g, True, member=mid, decision=decision)
        need(text == encode(dict(task=original, draft=draft, feedback=feedback)), '返工正文不符')
    return digest([turn, i, version])


def _roster(s, c, g, live, bot, once):
    saved = c.get('saved') if c.get('active') else None
    pref = saved
    ids = (pref or {}).get('members', live)
    mode, target = (saved['mode'], saved['target']) if saved else ('demand', None)
    if bot:
        ids, mode = bot['targets'], bot['mode']
        target = ids[0] if mode == 'named' else None
    elif once:
        ids, mode, target = [once], 'named', once
    elif target:
        ids = [target]
    members, levels = [], {}
    for k in ids:
        if k not in live or k not in collab.IDS or k in s['suspended'] or not g or g['models'].get(k) != collab.IDS[k]:
            continue
        level = (pref or {}).get('exceptions', {}).get(k, (pref or {}).get('common', 'daily'))
        if level == 'daily':
            level = collab.entry(s, k)['daily']
        if level in collab.LEVELS[k]:
            members.append(k)
            levels[k] = level
    if mode == 'all' and (len(members) < 2 or members != ids):
        members, levels = [], {}
    return members, levels, mode, target


def _inspect(s, data, context, phase, task, live, operation):
    view = _view(s)
    need(view['enabled'], '工坊未打开或已退出')
    need(all(type(context.get(k)) is str and context[k].strip() for k in ('thread','turn','project','model','text')),
         '无法核对本轮原聊天')
    key = _key(context, task=task)
    c = s['chats'].get(digest(context['origin']))
    if c is not None:
        need(c['origin'] == context['origin'] and 'read' in c['rights'], '原窗读权已撤销')
        if phase == 'read':
            need({'query','claim'} <= set(c['rights']), '本窗没有查收权')
        if phase == 'finish':
            need({'check','present'} <= set(c['rights']), '本窗没有验收或呈现权')
    c = c or {}
    gkey, g = _grant(s, context, task)
    turns = s.setdefault('nativeTurns', {})
    if phase == 'status':
        from work_native import stop_requested
        view['stoppedOrders'] = stop_requested(s, context)
        if context.get('source')=='composer':
            view['amendment'] = intent.amend_limits(s, context)
    if phase in ('plan', 'send', 'status') and task == context['turn']:
        epoch = view['epoch']
        if epoch > 1:
            started = context.get('started')
            ms = context.get('started_ms')
            if ms is not None:
                need(type(ms) is int and type(started) in (int,float) and ms//1000 == int(started),
                     '原回合时间未能核对')
                started = ms/1000
            # Integer timestamps from older clients cannot prove order within the same second.
            if started is not None:
                need(type(started) in (int,float) and math.isfinite(started), '原回合时间不符')
            if (started is None and s['switch'].get('panel') or
                    started is not None and started <= s['switch']['opened']):
                epoch -= 1
        t = turns.setdefault(key, dict(epoch=epoch, paused=False, text=digest(context['text'])))
        need(t['text'] == digest(context['text']), '同一回合的原文已变化')
    t = turns.get(key, {})
    bot = None
    if operation and phase not in ('read','finish'):
        from bot_actions import recheck_locked
        bot = recheck_locked(s, context, operation, live=live, original_turn=task)
    once = _once(context['text']) if view['paused'] and not operation else None
    if once:
        named = intent.resolve_names(intent.analyze(context['text']),live)
        once = named['only'][0] if named['only'] else None
    members, levels, mode, target = _roster(s, c, g, live, bot, once)
    if not bot and not once and c.get('active') and c.get('saved'):
        # An explicit temporary recipient may override yesterday's saved
        # selection, only inside the current live grant. Never write it back.
        current = intent.analyze(context['text'])
        if current['only'] and current['kind']=='work':
            members, levels, mode, target = _roster(s, {}, g, live, None, None)
            for k in members:
                choice = c['saved']
                effort = choice.get('exceptions',{}).get(k, choice.get('common','daily'))
                if effort != 'daily':
                    levels[k] = effort
    good = not c or (c['ready'] and c['synced'] and 'send' in c['rights'])
    forward = bool(g and g['forward'] and good and (not c or 'forward' in c['rights']))
    reason, rules, decision, pending = '', {}, None, ''
    try:
        rules = _rules(data, s)
        granted_forward, forward = forward, False
        forward = _adopted(rules) and granted_forward
        need(s['guarded'] and s['compatible'] and good, '工坊状态、当前办理者或新发权未核准')
        need(g, '未找到覆盖本次的有效许可，未派单')
        need(t.get('epoch', view['epoch']) == view['epoch'], '退出前的原单仍待明确继续')
        need(not t.get('paused'), '本任务已单独暂停')
        need(s['auto'] and not view['paused'] or once, '自动协作已暂停，本轮未指定工坊单次办理')
        if once:
            need(not any(p['turn'] == key for p in s.get('nativeSent', {}).values()),
                 '本轮单次请求已交出，请查原号')
        need(members, '没有同时可用、已启用且在许可内的免费搭档')
        need(g['calls'] == 'unlimited' or s['nativePools'][g['source']]['used'] < g['calls'], '已准次数已用尽')
        decision = _input(context, g, mode, target, rules)
        decision = intent.effective(decision, t, rules)
        decision = intent.resolve_names(decision, members)
        scope = dict(context.get('intentScope', {}))
        saved = c.get('saved') if c.get('active') else None
        if saved and not bot:
            if saved['mode'] == 'all':
                scope.setdefault('group', saved['members'])
            if len(saved['members']) == 2:
                scope.setdefault('pair', saved['members'])
            if saved['mode'] == 'named':
                scope.setdefault('selected', [saved['target']])
        if bot:
            request = intent.resolve_names(intent.analyze(bot['question'], rules), members)
            intent.check(request)
            decision = intent.combine(decision, request)
            scope = bot.get('scope') or scope
        members, pending = intent.bind(decision, members, scope)
        levels = {k:levels[k] for k in members}
        need(all(levels[k] in collab.LEVELS[k] for k in members), '所选档位不可用，不自动降档')
        if len(members) == 1 and decision['only']:
            mode, target = 'named', members[0]
        forward = forward and 'forward' not in decision['restrictions'] and not (
                  decision['only'] or decision['exclude'] or decision['parts'] or decision['local'])
        if phase in ('plan','send'):
            if task==context['turn']:
                intent.remember_limits(s, context, key, decision)
                t.setdefault('originalRestrictions',decision['restrictions'])
            else:
                need(t and _grant(s,context,context['turn']) in ((None,None),(gkey,g)),
                     '当前回合另有受限许可，未扩大原任务范围')
                decision['restrictions'] = sorted(set(decision['restrictions']+t.get('originalRestrictions',[])))
                prior = {} if t.get('limitsRemoved') else t.get('requestedLimits',{})
                for field in ('total','perPerson'):
                    decision[field]=min((v for v in (decision.get(field),prior.get(field)) if v is not None),default=None)
                for k,n in prior.get('memberCaps',{}).items():
                    decision['memberCaps'][k]=min(n,decision['memberCaps'].get(k,n))
        if context.get('source') in ('composer','user','app_input'):
            from work_origin import capability
            missing = capability(context)['missing']
            if missing:
                forward = False
            need(not missing, '当前宿主未能核实' + '、'.join(missing) + '。可独做或查原单，未自动交出')
    except Blocked as exc:
        if phase in ('plan','send'):
            raise
        reason = str(exc)
        if not g or not good or not rules:
            forward = False
    if phase in ('finish','read'):
        # Read/finish has no new route. Use the original, stored permissions.
        forward = bool(forward and rules and g and not t.get('forwardRestricted',True)
                       and not t.get('paused') and not view['paused'])
    # Deliberately omit call IDs, clock, generation and number of consumed calls.
    flags = [c.get(k) for k in ('revision','auth','rights','room','version','active')]
    stamp = digest([key, gkey, g, flags, s['switch']['rev'], s['settings'], s.get('defaultRev'),
                    members, levels, mode, target, rules.get('sha256'), operation, once, decision, pending])
    view.update(members=members, levels=levels, mode=mode, target=target, stamp=stamp, rules=rules,
                forward=forward and (phase in ('finish','read') or not reason), reason=reason, can_send=not reason, once=once, task=task,
                intent=decision, pendingScope=pending,
                taskPaused=bool(t.get('paused')), waiting=t.get('epoch', view['epoch']) != view['epoch'])
    if reason:
        view['notice'] = reason
    elif pending:
        view['notice'] = pending
    elif once:
        view['notice'] = '仍处于暂停，本轮只能向所指搭档交出一次，不能追加或重试。'
    elif phase == 'status':
        view['notice'] = '按实际名单逐人交出获准片段。限本地的资料、未授权用途和新费用留待核对。'
        if decision and decision['restrictions']:
            view['notice'] += ' 本轮限制见 intent.restrictions。'
    return view, key, gkey, g, bot


def _batch(s, context, info, turn, gkey, g, bot, operation, jobs, sending):
    work_ctx = context if info['task']==context['turn'] else dict(context, turn=info['task'])
    if work_ctx is not context:
        need(all(j.get('version',0)>1 for j in jobs), '跨轮只允许原件退改')
    bound = s.get('hostBotTurns', {}).get(digest([context['origin'], info['task']]))
    need(bound is None or bound == operation, '本回合已认领其他 Bot 操作，请核对原号')
    need(type(jobs) is list and jobs and (not sending or len(jobs) == 1)
         and all(type(j) is dict for j in jobs), '派单数量不符')
    members = [j.get('member') for j in jobs]
    if operation:
        need(not any((j.get('member'),j.get('id')) in context.get('_worker_tools',{}) or j.get('toolReply')
                     for j in jobs),'临时邀请不能附带未预览的工具或图片')
    need(not operation or len(members) == len(set(members)), '同一邀请不能重复消费')
    completed = []
    retry = not sending and all(j.get('retryOf') for j in jobs)
    if retry:
        from work_native import link
        from work_orders import get
        from work_policy import check as permit
        entry = link(s,work_ctx,info['task'])
        need(entry and entry['operation']==operation and entry['key']==turn, '不能借其他委托补件')
        order = get(s,entry['owner'],entry['order'],entry['epoch'])
        for row in order['steps'].values():
            if row['state']!='received' or any(j['id']==row['id'] for j in jobs):
                continue
            actual = s.get('nativeSent',{}).get(digest([turn,row['id'],row['version']]))
            need(actual and actual['attempt']==row['attempt'] and actual['grant']==digest(g)
                 and actual['operation']==operation, '已收原件与当前授权不符')
            permit(s,entry['order'],row['member'],'read',step=row['id'],attempt=row['attempt'])
            completed.append(row['member'])
    if info['mode'] == 'all' and not sending and all(j.get('version',1)==1 for j in jobs):
        need(set(members+completed) == set(info['members']), '全员未到齐，整批未交出')
    if info['once']:
        need(len(jobs) == 1 and jobs[0]['version'] == 1, '暂停期间只准指定的一项')
    pool = s['nativePools'][g['source']]
    plans, sent = s.setdefault('nativePlans', {}), s.setdefault('nativeSent', {})
    ops = s.setdefault('nativeOps', {})
    # An unconsumed plan cannot have reached submit. Expiration never removes an attempted send.
    for key in [k for k,p in plans.items() if p['deadline'] <= time.time()]:
        del plans[key]
    if s.get('nativeTurns',{}).get(turn,{}).get('deferNext') and not sending:
        need(all(digest([turn,j['id'],j.get('version',1)]) in plans for j in jobs),
             '当前已核步骤可继续，下一阶段等待本人确认')
    decision = info.get('intent') or intent.analyze(context['text'])
    intent.check_batch(decision, jobs, info['members'], sent, plans, turn, sending, completed=completed)
    if info['once'] or info['mode'] == 'all' and not sending and not retry and all(j.get('version',1)==1 for j in jobs):
        need(not any(p['turn'] == turn for p in sent.values()), '本轮只办一次，不能重复交出')
    from work_native import plan as work_plan, possible as work_possible
    if not sending:
        work_plan(s, work_ctx, turn, jobs, g, operation, info['once'])
    for job in jobs:
        key = _job(s, context, info, g, job, bot, turn)
        op = job.get('op')
        need(type(op) is str and op.strip() and key not in sent and digest(op) not in ops,
             '操作可能已经交出，请查原号')
        sig = digest([info['stamp'], job, operation])
        plan = plans.get(key)
        if sending:
            need(plan and plan['sig'] == sig, '预检过期、名单、材料、规则或许可发生变化')
            original = job['original'] if job.get('version', 1) > 1 else job['task']
            sent[key] = dict(turn=turn, member=job['member'], original=digest(original),
                             grant=digest(g), operation=operation, op=digest(op), sig=sig)
            sent[key]['attempt'] = work_possible(s, work_ctx, job, g, operation)
            ops[digest(op)] = key
            pool['used'] += 1
            del plans[key]
        else:
            need(not plan or plan['sig'] == sig, '此步骤已有不同预检')
            need(not any(k != key and (p['op'] == digest(op) or info['once'] and p['turn'] == turn)
                         for k,p in plans.items()), '同一操作已有待办')
            plans[key] = dict(turn=turn, member=job['member'], grant=gkey, source=g['source'], op=digest(op),
                              sig=sig, deadline=time.time()+120)
    if g['calls'] != 'unlimited':
        held = sum(p['source'] == g['source'] for p in plans.values())
        need(pool['used'] + held <= g['calls'], '本批所需次数超过原许可余量，未交出')


def guard(data, *, recheck, live=None, operation=None):
    """The outer owner lock survives the commit and ends immediately after submit."""
    data = canonical(data)
    def get_live():
        if live is not None:
            return live()
        if os.name == 'nt':
            import winlocal
            return winlocal.available(data) if winlocal.selected(data) else []
        return collab.available(data)

    @contextmanager
    def enter(phase, context, request, jobs):
        need(phase in ('status','plan','send','read','finish'), '未知原聊天动作')
        need(status(data)['enabled'], '工坊未打开或已退出')
        live_ids = list(get_live()) if phase in ('status','plan','send') else []
        sending = phase == 'send'
        label = {'send':'原生操作可能已发', 'plan':'核对原生派单', 'status':'核对原聊天状态'}.get(phase)
        from contextlib import nullcontext
        fence = context.get('_commit_fence') if sending else None
        with opened(data) as w, (fence(context) if fence else nullcontext()):
            with w.change(label) as s:
                task = request.get('task', context['turn']) if phase == 'read' or request.get('action')=='revise' else context['turn']
                info, key, gkey, g, bot = _inspect(s, data, context, phase, task, live_ids, operation)
                if phase in ('plan','send'):
                    _batch(s, context, info, key, gkey, g, bot, operation, jobs, sending)
                need(recheck(context) is True, '原聊天现场未核准')
                if sending:
                    need(alive(s) and (g['expires'] == 'unlimited' or time.time() < g['expires']),
                         '工坊已关闭或许可已到期')
            yield info

    def checked(phase, context, request, jobs):
        if phase == 'send':
            return enter(phase, context, request, jobs)
        with enter(phase, context, request, jobs) as info:
            return info
    return checked


def check(data, context, action, *, task=None, member=None, material=None, bot=False):
    """Read-only local preflight. The transport must use guard for actual handoff."""
    need(action in ('send','query','read','forward','present') and not bot, '临时邀请请使用已确认的操作号')
    task = context['turn'] if task is None else task
    sending = action == 'send'
    need(not sending or task == context['turn'], '只能在当前原回合新发')
    live = collab.available(data) if sending else []
    with opened(data) as w, w.change(None) as s:
        phase = 'plan' if sending else 'finish' if action == 'present' else 'read'
        info, _, _, g, _ = _inspect(s, data, context, phase, task, live, None)
        if sending:
            need(member in info['members'], '接收方未核准')
            _allowed(material, context, g, member=member, decision=info['intent'])
        if action == 'forward':
            need(info['forward'], '转交权未核准')
        return info
