"""Mac desktop history diagnostics. These records NEVER grant authority.

Internal callers supply an already selected local thread/turn/project. Inputs
here are not MCP parameters. An observed item is neither a live connection
nor a receipt for user-visible rendering. No chat, database or network writes.
"""
import json
import os
import re
import stat
from pathlib import Path
from ledger import Blocked, digest, need

_UUID = re.compile(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}')
_TERMINAL = ('task_complete', 'turn_complete', 'turn_aborted', 'turn_cancelled')
_INVALID = ('turn_rollback', 'thread_rolled_back', 'thread_rollback',
            'thread_reverted', 'context_compacted', 'compacted')


def _unique(pairs):
    obj = dict(pairs)
    need(len(obj) == len(pairs), '原件有重复字段')
    return obj


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


def _rows(home, thread, archive):
    # A historical source is never silently substituted for a live one.
    home = Path(home)
    need(home.is_absolute() and home.resolve(strict=True) == home, '聊天目录不是本机原目录')
    matches = list((home/'sessions').glob('????/??/??/rollout-*-' + thread + '.jsonl'))
    if archive:
        matches += list((home/'archived_sessions').glob('rollout-*-' + thread + '.jsonl'))
    need(len(matches) == 1, '找不到唯一的指定聊天')
    path = matches[0]
    need(path.resolve(strict=True) == path, '聊天路径发生重定向')
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_uid == os.getuid()
             and before.st_nlink == 1 and os.path.samestat(before, path.lstat()), '聊天原件身份异常')
        for index, line in enumerate(stream, 1):
            need(line.endswith(b'\n'), '聊天仍在写入，等待完整记录')
            record = json.loads(line, object_pairs_hook=_unique)
            yield index, record
        end = os.fstat(stream.fileno())
        need(os.path.samestat(before, path.lstat()) and end.st_nlink == 1
             and before.st_mtime_ns == end.st_mtime_ns and before.st_size == end.st_size == stream.tell(),
             '读取期间有新活动，请重读')


def _parts(msg, turn):
    md = msg.get('internal_chat_message_metadata_passthrough') or {}
    kinds = md.get('content_item_kinds', [])
    if not any(isinstance(k, str) and k.startswith('user.') for k in kinds):
        return None
    data, provenance = msg.get('content'), md.get('content_item_metadata')
    need(md.get('turn_id') == turn and isinstance(provenance, list) and isinstance(data, list)
         and len(kinds) == len(data) == len(provenance), '输入片段与来源数量不符')
    result = []
    for kind, part, source in zip(kinds, data, provenance):
        who = source.get('provenance', {}).get('type')
        if kind == 'images.wrapper' and who == 'harness' and part.get('type') == 'input_text':
            continue
        need(who == 'user', '混入非本人输入')
        if kind == 'user.text' and part.get('type') == 'input_text' and isinstance(part.get('text'), str):
            result.append(('text', part['text']))
        elif kind == 'user.image' and part.get('type') == 'input_image' and _valid_id(part.get('image_url')):
            # Do not open local paths or export embedded images. Bytes and file
            # version must be established separately before an attachment is used.
            result.append(('image', digest(part['image_url'])))
        else:
            raise Blocked('输入类型尚未核实')
    need(result, '无可匹配片段')
    return result


def _event(base, parts, item, pos):
    contents = item.get('content')
    need(isinstance(contents, list) and len(parts) == len(contents), '输入片段缺失')
    text, attachments = [], []
    for i, ((kind, value), actual) in enumerate(zip(parts, contents)):
        if kind == 'text':
            need(actual.get('type') == 'text' and value == actual.get('text'), '文字与原件不一致')
            text.append(value)
        else:
            ref = {'local_image': 'path', 'image': 'url'}.get(actual.get('type'))
            need(ref and _valid_id(actual.get(ref)), '图片引用缺失')
            attachments.append(dict(index=i, kind=actual['type'], inputDigest=value,
                                    referenceDigest=digest(actual[ref]), versionVerified=False))
    return dict(base, event=item['id'], text=''.join(text), parts=parts, attachments=attachments,
                position=pos, contentDigest=digest([parts, attachments]), revision=None,
                source='composer', account=None, instance=None, call=None, observedOnly=True)


def _creation(item, pos):
    result = item.get('result') or {}
    if item.get('status') != 'completed' or result.get('isError') is not False:
        return None
    parts = result.get('content')
    need(isinstance(parts, list) and len(parts) == 1 and parts[0].get('type') == 'text', '建窗回执不唯一')
    out = json.loads(parts[0]['text'], object_pairs_hook=_unique)
    arg = item['arguments']
    need(_valid_id(arg.get('prompt')), '缺建窗原文')
    return dict(call=item['id'], host=out.get('hostId'), thread=out.get('threadId'),
                outputDir=out.get('projectlessOutputDirectory'), target=arg.get('target'),
                promptDigest=digest(arg['prompt']), position=pos)


def inspect_turn(home, thread, turn, project, *, archive=False):
    """Return non-authorizing observations. Explicit archive opt-in for history."""
    need(all(isinstance(x, str) and _UUID.fullmatch(x) for x in (thread, turn)), '聊天或回合编号异常')
    try:
        return inspect_rows(_rows(home, thread, archive), thread, turn, str(project))
    except (OSError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, json.JSONDecodeError) as exc:
        raise Blocked('无法完整核对原生聊天记录') from exc


def inspect_rows(rows, thread, turn, project, *, wanted=None):
    base = dict(thread=thread, turn=turn, project=project, origin=dict(project=project, session=thread))
    out = dict(base, observedOnly=True, events=[], calls=[], creations=[], finals=[], delegation=None,
               ended=None, laterTurns=False, barriers=[])
    header = active = context = found = False
    seen, request, delegated = set(), None, None
    count = 0
    target = None
    completed_calls = set()
    for pos, row in rows:
        kind, p = row['type'], row.get('payload')
        if not isinstance(p, dict):
            continue
        typ = p.get('type')
        if kind == 'session_meta':
            need(pos == 1 and not header and p['id'] == p['session_id'] == thread
                 and p['cwd'] == project and p.get('source') == 'vscode'
                 and p.get('originator') == 'Codex Desktop' and not any(p.get(k) for k in
                 ('parent_id','parent_thread_id','agent_id','forked_from_id')), '非指定桌面原聊天')
            header = True
            out.update(cli=p.get('cli_version'), accountScoped=p.get('account_scoped'),
                       threadSource=p.get('thread_source'))
            continue
        if kind == 'event_msg' and typ == 'task_started':
            count += 1
            if found:
                need(p['turn_id'] != turn, '原回合重复')
                out['laterTurns'] = True
                active = False
            if p['turn_id'] != turn:
                continue
            a = p['turn_attribution']
            need(header and a['turn_id'] == turn and not a.get('initiating_agent_path')
                 and p['root_turn_id'] == a['root_turn_id'], '回合来源不符')
            root = a['root_turn_id']
            trigger, parent = a.get('turn_trigger'), a.get('parent_turn_id')
            direct = trigger == 'composer' and not parent and root == turn
            child = (trigger == 'app_tool_create_thread' and _valid_id(parent)
                     and parent == root and root != turn and count == 1
                     and out['threadSource'] == 'agent_created_thread')
            need(direct or child, '非输入框本人回合或可比对的直接委派首轮')
            out.update(trigger=trigger, parentTurn=parent, rootTurn=root, start=pos, startedAt=p.get("started_at"))
            found = active = True
            continue
        if found and (kind in _INVALID or kind == 'event_msg' and typ in _INVALID):
            out['barriers'].append(dict(position=pos, type=typ or kind))
        if not active:
            continue
        if kind == 'turn_context':
            need(p['turn_id'] == turn and p.get('root_turn_id', root) == root
                 and p['cwd'] == project and _valid_id(p['model']), '回合项目或型号不符')
            if context:
                out['barriers'].append(dict(position=pos, type='context_changed'))
            context = True
            base.update(model=p['model'], effort=p.get('effort'))
            out.update(model=p['model'])
        elif wanted and kind == 'response_item' and typ in ('function_call','custom_tool_call'):
            if p.get('id') == wanted['item']:
                need(context and target is None and request is None and _valid_id(p.get('call_id'))
                     and p.get('thread_id', thread) == thread and p.get('turn_id', turn) == turn,
                     '活动工具项不唯一或来源不符')
                need(direct and out['events'] or child and out['delegation'], '调用之前没有输入来源')
                target = (pos,p)
            elif target:
                need(p.get('call_id') != target[1].get('call_id'), '外层调用重复')
        elif wanted and kind == 'response_item' and typ in ('function_call_output','custom_tool_call_output') and p.get('call_id'):
            completed_calls.add(p['call_id'])
        elif kind == 'response_item' and typ == 'message' and p.get('role') == 'user':
            parts = _parts(p, turn)
            if parts:
                need(context and direct and request is None, '本人消息未配对或来源不符')
                request = parts
        elif (kind == 'response_item' and typ == 'function_call_output'
              and (p.get('namespace'), p.get('name')) == ('codex_app', 'create_thread')):
            need(child and context and delegated is None and not out['delegation']
                 and p['internal_chat_message_metadata_passthrough']['turn_id'] == turn, '委派记录不一致')
            delegated = (p['id'], p['output'])
        elif kind == 'event_msg' and typ in _TERMINAL:
            need(p['turn_id'] == turn, '结束回合不一致')
            out['ended'] = typ
            active = False
        elif kind == 'event_msg' and typ == 'item_completed':
            item = p['item']
            tag = item.get('type')
            if tag not in ('UserMessage','McpToolCall','AgentMessage','FunctionCallOutput'):
                continue
            ident = item.get('id')
            need(context and p['thread_id'] == thread and p['turn_id'] == turn
                 and _valid_id(ident) and ident not in seen, '目标活动项错窗或重复')
            seen.add(ident)
            if tag == 'UserMessage':
                need(direct and request is not None, '不能用单边记录证明输入')
                out['events'].append(_event(base, request, item, pos))
                request = None
            elif tag == 'FunctionCallOutput' and item.get('kind') == 'delegation':
                need(child and (item.get('namespace'),item.get('name')) == ('codex_app','create_thread')
                     and delegated == (ident,item.get('output')) and not out['delegation'], '派生来源不符')
                doc = re.fullmatch(r'<codex_delegation>\n  <source_thread_id>([^<]+)</source_thread_id>\n  <input>(.*)</input>\n</codex_delegation>', item['output'], re.S)
                need(doc and _UUID.fullmatch(doc[1]), '无法确认来源窗')
                out['delegation'] = dict(id=ident, source=doc[1], promptDigest=digest(doc[2]), position=pos)
                delegated = None
            elif tag == 'McpToolCall':
                pair = (item.get('server'),item.get('tool'))
                if pair == ('codex_app','create_thread'):
                    created = _creation(item, pos)
                    if created:
                        out['creations'].append(created)
                elif pair == ('beaver_workshop','collaborate'):
                    need(request is None, '尚有本人输入未配对')
                    out['calls'].append(dict(call=ident, position=pos, status=item.get('status'),
                        requestDigest=digest(item.get('arguments')),
                        precedingEvents=[e['event'] for e in out['events']], live=False))
            elif tag == 'AgentMessage' and item.get('phase') == 'final_answer':
                parts = item['content']
                need(parts and all(c.get('type') == 'Text' and isinstance(c.get('text'),str)
                                   for c in parts), '最终答复含未核实片段')
                out['finals'].append(dict(message=ident, position=pos,
                                          textDigest=digest(''.join(c['text'] for c in parts))))
    need(header and found and context and request is None and delegated is None, '回合记录不完整')
    need(out['events'] if direct else out['delegation'], '缺本人消息或委派原件')
    if wanted:
        from codex_origin import _literal
        need(target and not out['ended'] and not out['laterTurns'] and not out['barriers']
             and target[1]['call_id'] not in completed_calls and wanted['call'] not in seen,
             '当前工具已完成、来源不明或上下文发生变化')
        need(not out['events'] or out['events'][-1]['position'] < target[0], '开始调用后又收到本人输入，先核新要求')
        _literal(target[1], wanted['call'], wanted['item'], wanted['request'])
        out['activeObservation'] = dict(call=wanted['call'],item=wanted['item'],position=target[0],
                                        observedOnly=True,automaticCommit=False)
    return out


def observe_active(host, meta, request):
    """Correlate a registered Mac stdio caller. Never pass this to invoke() as a permit."""
    from codex_origin import _meta
    host.check()
    thread, turn, call, item, x = _meta(meta)
    need(x['turn_trigger'] == 'composer' and (not x.get('cwd') or x['cwd'] == str(host.project)),
         '只接受本项目原生输入框调用')
    try:
        obs = inspect_rows(_rows(host.home, thread, False),thread,turn,str(host.project),
                           wanted=dict(call=call,item=item,request=request))
        ms = x.get('turn_started_at_unix_ms')
        need(obs['trigger'] == x['turn_trigger'] and obs['threadSource'] == x['thread_source']
             and obs['model'] == x['model'] and type(ms) is int and ms > 0 and ms//1000 == obs['startedAt'],
             '原生调用来源、时间或型号与当前活动不一致')
        host.check()
        return obs
    except (OSError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, json.JSONDecodeError) as exc:
        raise Blocked('无法核实桌面工具活动') from exc


def match_delegation(parent, child, event, call):
    """Correlate host history only. Actual transfer is separately granted in the journal."""
    d = child.get('delegation')
    need(parent['trigger'] == 'composer' and d and d['source'] == parent['thread']
         and parent['turn'] == child['parentTurn'] == child['rootTurn']
         and parent['thread'] != child['thread'] and not parent['barriers'] and not child['barriers'],
         '接任链或上下文不完整')
    origins = [v for v in parent['events'] if v['event'] == event]
    targets = [v for v in parent['creations'] if v['thread'] == child['thread']]
    need(len(origins) == len(targets) == 1, '来源事件或目标建窗记录不唯一')
    entry = targets[0]
    need(entry['call'] == call and origins[0]['position'] < entry['position']
         and entry['host'] == 'local' and entry['promptDigest'] == d['promptDigest']
         and entry['outputDir'] == str(Path(child['project'])/'outputs')
         and entry['target'] == dict(type='projectless',directoryName=Path(child['project']).name),
         '建窗回执与目标不符')
    return dict(source=parent['thread'], event=event, target=child['thread'], turn=child['turn'],
                call=call, delegation=d['id'], observedOnly=True, authorityTransferred=False)


def match_history(observed, thread, turn, message, text):
    """Compare an independently read final answer, without inferring display."""
    need(thread == observed['thread'] and turn == observed['turn'] and not observed['barriers']
         and observed['ended'] == 'task_complete' and isinstance(text,str) and text.strip(),
         '目标、回合或历史状态不符')
    matches = [f for f in observed['finals'] if f['message'] == message and f['textDigest'] == digest(text)]
    need(len(matches) == 1, '终稿编号或正文不符')
    return dict(thread=thread, turn=turn, message=message, historyMatched=True, displayed=None,
                account=None, audience=None, version=None, attachmentsVerified=False, observedOnly=True)
