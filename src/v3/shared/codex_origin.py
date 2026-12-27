"""Match one live Codex tool invocation to the original local human turn."""
import ctypes
import json
import os
import re
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from codex_project import directory, identity, project_origin, registration, signed
from ledger import Blocked, digest, encode, need
from workbench import canonical

UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
TOOL = 'mcp__beaver_workshop__collaborate'
_ACTIVE = {}


def parse_json(value):
    def unique(pairs):
        result = dict(pairs)
        need(len(pairs) == len(result) and '__proto__' not in result, '工具请求中存在重复或不允许的字段')
        return result
    return json.loads(value, object_pairs_hook=unique)


def _parent(pid):
    need(pid > 1 and pid == os.getppid(), '宿主进程已更换')
    if sys.platform == 'darwin':
        buf = ctypes.create_string_buffer(4096)
        need(ctypes.CDLL(None).proc_pidpath(pid, buf, len(buf)) > 0, '无法核对宿主进程')
        return canonical(os.fsdecode(buf.value))
    if os.name == 'nt':
        from ctypes import wintypes as wt
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = wt.HANDLE
        handle = kernel.OpenProcess(0x1000, False, pid)
        need(handle, '无法核对宿主进程')
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wt.DWORD(len(buf))
            need(kernel.QueryFullProcessImageNameW(wt.HANDLE(handle), 0, buf, ctypes.byref(size)),
                 '无法核对宿主位置')
            return canonical(Path(buf.value).resolve(strict=True))
        finally:
            kernel.CloseHandle(wt.HANDLE(handle))
    raise Blocked('当前宿主暂不支持')


class Host:
    def __init__(self, project, root, token):
        self.project, self.root = directory(project), directory(root)
        self.record = registration(self.project, self.root, token)
        self.home, self.data = map(directory, (self.record['home'], self.record['data']))
        self.pid, self.exe = os.getppid(), Path(self.record['codex'])
        need(_parent(self.pid) == self.exe and Path(sys.executable) == Path(self.record['python'])
             and Path(__file__).resolve().with_name('codex_native.py') == Path(self.record['script']),
             '请从登记的 Codex 原聊天启动工坊工具')
        self.install = signed(self.exe)
        self.check()

    def check(self):
        rec = registration(self.project, self.root, self.record['registration'])
        need(rec == self.record and _parent(self.pid) == self.exe and identity(self.exe) == self.install
             and project_origin(self.project, self.home) == rec['origin'] and directory(self.data) == self.data,
             '宿主或项目接入已改变')


class ClientHost:
    project=None
    def __init__(self,root,token):
        import client_access
        self.root=directory(root)
        raw=client_access.project._read(self.root/'codex-client.json')
        need(raw,'此客户端接入已撤下')
        self.home=directory(Path(parse_json(raw)['home']))
        self.record=client_access.get(self.home,self.root,token)
        self.data=directory(self.record['data'])
        self.pid,self.exe=os.getppid(),Path(self.record['codex'])
        need(_parent(self.pid)==self.exe and Path(sys.executable)==Path(self.record['python'])
             and Path(__file__).resolve().with_name('codex_native.py')==Path(self.record['script']),
             '请从已登记的客户端调用本机工具')
        self.install=signed(self.exe)
        self.check()

    def check(self):
        import client_access
        need(client_access.get(self.home,self.root,self.record['registration'])==self.record
             and _parent(self.pid)==self.exe and identity(self.exe)==self.install
             and directory(self.data)==self.data,'当前客户端接入已改变')


def _meta(meta, direct=False):
    need(type(meta) is dict, '缺少原聊天元数据')
    x = meta.get('x-codex-turn-metadata')
    need(type(x) is dict, '不是原聊天发起的工具调用')
    sid, tid = meta.get('threadId'), x.get('turn_id')
    cid, item = meta.get('callId'), meta.get('itemId')
    need(all(isinstance(v, str) and re.fullmatch(UUID, v) for v in (sid, tid))
         and sid == meta.get('sessionId') == x.get('thread_id') == x.get('session_id'),
         '聊天或回合身份不符')
    need(all(isinstance(v, str) and re.fullmatch(r'[\w.:-]{1,256}', v, re.ASCII)
             for v in (cid, item, x.get('model'))), '没有可核实的当前工具、活动项或型号')
    need(not meta.get('subagent') and not any(x.get(k) for k in
         ('agent_id', 'parent_thread_id', 'parent_turn_id', 'initiating_agent_path'))
         and (x.get('thread_source') in ('user', 'agent_created_thread') or direct and x.get('thread_source') is None)
         and (x.get('turn_trigger') in ('composer', 'user') or direct and x.get('turn_trigger') is None), '仅接收本人在当前聊天的交办')
    if cid.startswith('exec-'):
        need(re.fullmatch('exec-' + UUID, cid) and re.fullmatch(sid + r':[0-9]+', meta.get('windowId') or '')
             and type(x.get('turn_started_at_unix_ms')) is int, '脚本调用未匹配当前聊天窗口')
    return sid, tid, cid, item, x


def _file(home, sid):
    folder = directory(home/'sessions')
    matches = list(folder.glob('????/??/??/rollout-*-' + sid + '.jsonl'))
    need(len(matches) == 1, '未找到当前聊天唯一的活动记录')
    path = canonical(matches[0])
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and (os.name == 'nt' or s.st_uid == os.getuid()),
         '当前聊天记录不是本机原件')
    return path


def _rows(path, tid):
    # Ignore content before this turn except the session header. Real long chats
    # can easily exceed 16 MiB. Never load the full history into memory.
    active = False
    with path.open('rb') as f:
        s = os.fstat(f.fileno())
        need(os.path.samestat(s, path.lstat()) and s.st_nlink == 1, '聊天原件已更换')
        for line in f:
            if not active and b'"session_meta"' not in line and b'"task_started"' not in line:
                continue
            need(line.endswith(b'\n'), '当前聊天记录仍在写入')
            row = json.loads(line)
            kind, p = row.get('type'), row.get('payload')
            if not isinstance(p, dict):
                continue
            if kind == 'event_msg' and p.get('type') == 'task_started' and p.get('turn_id') == tid:
                active = True
            if active or kind == 'session_meta':
                yield kind, p
        need(os.path.samestat(s, path.lstat()) and f.tell() == os.fstat(f.fileno()).st_size, '聊天原件已变化')


def _one(seq):
    need(isinstance(seq, list) and len(seq) == 1, '需要唯一的本人文字交办和当前活动项')
    return seq[0]


def _literal(call, cid, item, request):
    need(call.get('id') == item, '活动项与宿主不符')
    if cid.startswith('exec-'):
        need(call['type'] == 'custom_tool_call' and call.get('name') == 'exec'
             and call.get('namespace') in (None, 'functions') and call.get('call_id') != cid,
             '未找到对应的原聊天工具调用')
        source = call.get('input', '')
        match = re.fullmatch(r'\s*text\s*\(\s*await\s+tools\.' + TOOL +
                             r'\s*\(\s*(\{.*\})\s*\)\s*\)\s*;?\s*', source, re.S | re.ASCII)
        if not match:
            match = re.fullmatch(r'\s*text\s*\(\s*\(\s*await\s+tools\.' + TOOL +
                                 r'\s*\(\s*(\{.*\})\s*\)\s*\)\.content\s*\)\s*;?\s*',source,re.S|re.ASCII)
        need(match, '请在 functions.exec 单独用 text(await tools.mcp__beaver_workshop__collaborate(一个 JSON 对象)) 调用')
        raw = match[1]
        # Decode a single, literal JS object. No expressions, computed keys, comments or interpolation.
        if re.fullmatch(r'\{\s*action\s*:\s*"[a-z_]+"\s*\}',raw):
            raw=re.sub(r'^\{\s*action', '{"action"',raw)
    else:
        need(call['type'] == 'function_call' and call.get('call_id') == cid and
             ((call.get('namespace') == 'mcp__beaver_workshop' and call.get('name') == 'collaborate')
              or (not call.get('namespace') and call.get('name') == TOOL)), '工具名称或调用号不符')
        raw = call.get('arguments')
    need(encode(parse_json(raw)) == encode(request), '工具参数与原聊天请求不符')


def _resolve(host, meta, request):
    direct=bool((host.record.get('collaboration') or {}).get('app_input'))
    sid, tid, cid, item, x = _meta(meta,direct)
    project = host.project
    if project is None:
        # Use only the unique, locally verified session's own working directory.
        header=next((p for kind,p in _rows(_file(host.home,sid),tid) if kind=='session_meta'),None)
        need(header and header.get('id')==sid and header.get('cwd'),'缺少本次聊天的实际工作目录')
        project=directory(Path(header['cwd']))
    if x.get('cwd'):
        need(directory(x['cwd']) == project, '工具请求来自其他项目')
    header = start = ctx = None
    people, texts, pending, seen = [], [], {}, set()
    events, chunks, attachments = [], [], []
    compacted = False
    for position, (kind, p) in enumerate(_rows(_file(host.home, sid), tid), 1):
        typ = p.get('type')
        if kind == 'session_meta':
            need(not header and p.get('id') == p.get('session_id') == sid and directory(p['cwd']) == project
                 and p.get('source') in ('vscode', 'cli') and p.get('model_provider') not in (None, '', 'localtest')
                 and p.get('thread_source', x.get('thread_source')) == x.get('thread_source')
                 and not any(p.get(k) for k in ('parent_id', 'parent_thread_id', 'agent_id', 'forked_from_id')),
                 '请使用登记项目中的原生聊天')
            header = p
        elif kind == 'event_msg' and typ == 'task_started':
            a = p.get('turn_attribution') or {}
            trigger = x.get('turn_trigger')
            need(header and not start and tid == p['turn_id'] == a.get('turn_id') == a.get('root_turn_id')
                 and not a.get('parent_turn_id') and not a.get('initiating_agent_path')
                 and a.get('turn_trigger') == trigger and
                 ((trigger == 'composer' and header['source'] == 'vscode') or
                  (trigger is None and direct and header['source']=='vscode') or
                  (trigger == 'user' and header['source'] == 'cli' and header.get('originator') == 'codex-tui')),
                 '仅限当前原窗本人回合，不能由代理、后续回合或自动化代发')
            start = p.get('started_at')
            ms = x.get('turn_started_at_unix_ms')
            need(type(start) is int and start > 0 and (ms is None or type(ms) is int and ms // 1000 == start),
                 '回合开始时间不符')
        elif kind in ('compacted', 'turn_rollback') or (kind == 'event_msg' and typ in
                ('context_compacted', 'thread_rolled_back', 'thread_rollback')):
            need(kind == 'compacted' or typ == 'context_compacted', '回合已回滚，请以最新原件为准')
            need(not any(c.get('id') == item for c in pending.values()), '压缩期间不能沿用旧调用')
            compacted = True
        elif kind == 'turn_context':
            need(start and not ctx and tid == p['turn_id'] and p['model'] == x['model']
                 and directory(p['cwd']) == project, '回合项目或型号不符')
            ctx = p
        elif kind == 'event_msg' and typ in ('task_complete', 'turn_aborted', 'turn_complete', 'turn_cancelled'):
            raise Blocked('原回合已经结束')
        elif kind == 'event_msg' and typ == 'item_completed':
            obj = p.get('item') or {}
            if obj.get('type') == 'UserMessage':
                from mac_origin import _event
                need(ctx and not any(c.get('id') == item for c in pending.values()) and
                     p['turn_id'] == tid and p['thread_id'] == sid and len(chunks) == len(people)+1,
                     '未找到匹配的本人输入原件')
                event = obj.get('id')
                need(not event or type(event) is str and event not in [i['id'] for i in events],
                     '发言位置重复')
                observed = _event({},chunks[-1],dict(obj,id=event),position)
                people.append(observed['text'])
                attachments.extend(dict(a,event=event) for a in observed['attachments'])
                events.append(dict(id=event,position=position,parts=observed['contentDigest'],
                                   attachments=observed['attachments']))
            elif obj.get('type') == 'McpToolCall':
                need(obj.get('id') not in (cid, item),
                     '当前工具调用已经结束')
        elif kind == 'response_item':
            if typ == 'message' and p.get('role') == 'user':
                from mac_origin import _parts
                parts = _parts(p,tid)
                if parts:
                    need(ctx and not any(c.get('id') == item for c in pending.values()),
                         '发言晚于本次调用，请重新核对')
                    chunks.append(parts)
                    texts.append(''.join(v for kind,v in parts if kind=='text'))
            if typ in ('custom_tool_call', 'function_call'):
                outer = p.get('call_id')
                need(outer and outer not in seen and (not cid.startswith('exec-') or outer != cid),
                     '当前调用不唯一')
                if p.get('id') == item:
                    need(ctx and people and texts and p.get('thread_id', sid) == sid
                         and p.get('turn_id', tid) == tid and item not in seen, '活动项归属不符')
                    seen.add(item)
                seen.add(outer)
                pending[outer] = p
            elif typ in ('custom_tool_call_output', 'function_call_output'):
                call = pending.pop(p.get('call_id'), None)
                need(call and typ == call['type'] + '_output', '工具回执无法匹配')
    need(start and ctx and header and texts == people, '未能核对原聊天交办')
    need(people and all(t.strip() or e['attachments'] for t,e in zip(people,events)), '本人发言为空')
    text = '\n'.join(people)
    call = _one([c for c in pending.values() if c.get('id') == item])
    _literal(call, cid, item, request)
    origin = dict(host.record['origin'], session=sid,project=str(project))
    if host.record.get('collaboration'):
        origin['host']=digest([origin['host'],host.record['registration']])
    return dict(thread=sid, turn=tid, project=str(project), model=x['model'], text=text,
                event=events[-1]['id'], position=events[-1]['position'], source=x.get('turn_trigger') or 'app_input',
                attachments=attachments, compacted=compacted,
                inputs=[dict(e, sha=digest(t), length=len(t)) for e, t in zip(events, people)],
                effort=ctx.get('effort'), call=cid, item=item, host=origin['host'], origin=origin,
                started=start, started_ms=x.get('turn_started_at_unix_ms'))


@contextmanager
def active(host, meta, request):
    _meta(meta,bool((host.record.get('collaboration') or {}).get('app_input')))
    host.check()
    end = time.monotonic() + 2.5
    while True:
        try:
            context = _resolve(host, meta, request)
            break
        except (Blocked, OSError, json.JSONDecodeError):
            if time.monotonic() >= end:
                raise
            time.sleep(.08)
    proof = digest([context, request, host.record['registration']])
    need(proof not in _ACTIVE, '该工具调用仍在进行')
    context['proof'] = proof
    _ACTIVE[proof] = (host, meta, request)
    try:
        yield context
    finally:
        _ACTIVE.pop(proof, None)


def recheck(context):
    """No journal locks here. The caller may already hold the delivery lock."""
    try:
        proof = context.get('proof')
        need(proof in _ACTIVE, '原聊天工具调用已结束')
        host, meta, request = _ACTIVE[proof]
        host.check()
        fresh = _resolve(host, meta, request)
        need(all(context.get(k) == v for k, v in fresh.items()) and
             digest([fresh, request, host.record['registration']]) == proof, '原聊天、宿主或本次交办已改变')
        return True
    except Blocked:
        raise
    except Exception:
        raise Blocked('无法重新核实当前原聊天') from None
