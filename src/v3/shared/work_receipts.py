"""Trusted adapter receipts. Use inside LocalJournal.change, never on wire input.

The coordinator checks work_policy per action and work_orders.get for active
work. Only the original adapter can bind a route and reconcile late evidence.
This module never sends or changes a hold or the order state itself.
"""
import operator
import re
import unicodedata
from copy import deepcopy
from ledger import Blocked, digest, need


def _id(x):
    need(type(x) is str and x.isprintable() and x.strip() == x and x and x != '*',
         '缺少有效的原件标识')
    return x


def _positive(n):
    need(type(n) is int and n > 0, '版本或序号不符')
    return n


def _book(s):
    return s.setdefault('workOrders', {}).setdefault('receipts', {})


def _attempt(s, key):
    a = s.get('workOrders', {}).get('attempts', {}).get(_id(key))
    need(a and a['id'] == key, '原尝试不存在')
    return a


def _source(route):
    need(type(route) is dict and {'channel', 'account', 'model'} <= route.keys()
         and route.keys() <= {'channel', 'account', 'model', 'effort'}
         and all(_id(v) for v in route.values()), '缺少渠道、计费主体或型号')
    return route


def _binding(a):
    return digest([a[k] for k in ('id','order','step','member','version','request','event','op')])


def bind(s, attempt, route):
    """Bind expected source at reservation, before a channel can supply receipts."""
    a = _attempt(s, attempt)
    route = _source(route)
    rows = _book(s).setdefault('inbox', {})
    row = rows.get(attempt)
    if not row:
        need(a['state'] == 'reserved', '须在交出前绑定实际渠道与型号')
        rows[attempt] = dict(route=deepcopy(route), binding=_binding(a), refs={}, requests=[], bills={}, pieces={})
    else:
        need(row['route'] == route and row.get('binding') == _binding(a), '本次尝试或渠道绑定已变化')
    return attempt


def _inbox(s, attempt):
    a = _attempt(s, attempt)
    row = _book(s).get('inbox', {}).get(attempt)
    need(row and row.get('binding') == _binding(a), '交出前的原号或渠道绑定缺失或已变化')
    return a, row


def _status(a, row):
    parts = row['pieces']
    count = row.get('count')
    missing = []
    if count:
        # Inclusive ranges. A huge or sparse advertised count must not allocate that size.
        start = 1
        for i in sorted(map(int, parts)):
            if i > start:
                missing.append([start, i - 1])
            start = i + 1
        if start <= count:
            missing.append([start, count])
    return dict(attempt=a['id'], state=a['state'], complete='sha' in row,
                sha=row.get('sha'), count=count, missing=missing, pieces=len(parts),
                requests=list(row['requests']), bills=len(row['bills']),
                submitted='submission' in row, accepted='accepted' in row, stopped=row.get('stopped'),
                action='none', resend=False)


def record(s, attempt, receipt):
    """Record one attested adapter event. Never infer a service bill from a text."""
    a, row = _inbox(s, attempt)
    need(a['state'] in ('possible', 'unknown', 'accepted', 'received'), '原号尚未交出或已证未发')
    r = receipt
    need(type(r) is dict and r.get('attempt') == attempt and r.get('member') == a['member']
         and _positive(r.get('version')) == a['version'] and r.get('request') == a['request']
         and _source(r.get('route')) == row['route'], '原号、收件人、版本、材料、渠道或型号不符')
    kind, ref = r.get('kind'), _id(r.get('ref'))
    fields = dict(submitted=set(), accepted=set(), bill={'bill'}, piece={'index','count','text','sha'})
    need(type(kind) is str and kind in fields and
         set(r) - {'attempt','member','version','request','route','ref','kind','service','response'}
         == fields[kind], '回执类型或字段不符')
    try:
        seal = digest(r)
    except (ValueError, TypeError, OverflowError):
        raise Blocked('回执不能存档') from None
    stamp = digest([kind, ref])
    if stamp in row['refs']:
        need(row['refs'][stamp] == seal, '同一回执内容不同')
        return _status(a, row)
    route = row['route']
    idx = _book(s).setdefault('external', {})
    mappings = []
    for name in ('service', 'response'):
        if name in r:
            key = digest([route['channel'], route['account'], name, _id(r[name])])
            need(idx.get(key, attempt) == attempt, '外部编号已属于另一原号')
            mappings.append(key)
    if 'response' in r:
        need(row.get('response', r['response']) == r['response'], '账单与原答标识不一致')
    if kind == 'piece':
        i, n, text = _positive(r['index']), _positive(r['count']), r['text']
        need(i <= n and type(text) is str and text and _id(r['sha'])
             and n == row.get('count', n) and row.get('expected', r['sha']) == r['sha']
             and row['pieces'].get(str(i), text) == text, '原答片段、顺序或版本冲突')
        if len(row['pieces']) + (str(i) not in row['pieces']) == n:
            body = ''.join(text if j == i else row['pieces'][str(j)] for j in range(1, n + 1))
            need(body.strip() and digest(body) == r['sha'], '原答截断或整稿校验不符')
            row['sha'] = r['sha']
        row.update(count=n, expected=r['sha'])
        row['pieces'][str(i)] = text
    elif kind == 'bill':
        b = r['bill']
        need(type(b) is dict and b.get('attempt') == attempt and type(b.get('amount')) is int
             and b['amount'] >= 0 and type(b.get('final')) is bool, '用量与原号不符')
        key = digest([_id(b.get(k)) for k in ('pool','unit','id')])
        need(idx.get(key, attempt) == attempt and row['bills'].get(key, b) == b, '同号异账')
        mappings.append(key)
        row['bills'][key] = deepcopy(b)
    elif kind == 'submitted':
        need(row.get('submission', ref) == ref, '同一尝试提交证据不一致')
        row['submission'] = ref
    else:
        need(row.get('accepted',ref)==ref,'同一尝试受理证据不一致')
        row['accepted']=ref
    for key in mappings:
        idx[key] = attempt
    if 'response' in r:
        row['response'] = r['response']
    if 'service' in r and r['service'] not in row['requests']:
        row['requests'].append(r['service'])
    row['refs'][stamp] = seal
    row.setdefault('events', []).append({k: v for k, v in r.items()
                                         if k in ('kind','ref','service','response','index')})
    return _status(a, row)


def ensure_unsubmitted(s, attempt):
    """Additional veto before release. This cannot establish non-delivery by itself."""
    _attempt(s, attempt)
    row = _book(s).get('inbox', {}).get(attempt)
    need(not row or not row['refs'], '原号已有提交、受理、用量或原答凭据，禁止按未发释放')


def recover(s, attempt, *, lookup=None, progress=None, stop=None, resume=None):
    """Report the next allowed investigation, never a new send or a release.

    A progress token represents a NEW externally verified checkpoint. Polls,
    clocks, negative lookups and retries are not checkpoints.
    """
    a, row = _inbox(s, attempt)
    need(lookup in (None, 'service', 'attempt') and not (stop and resume), '查收方式不明')
    seen = row.setdefault('progress', [])
    if stop is not None:
        row['stopped'] = _id(stop)
    if resume is not None:
        need(row.get('stopped') and _id(resume) not in seen and resume == progress
             and (lookup is not None or 'sha' in row),
             '须凭新证据恢复查收')
        del row['stopped']
    result = _status(a, row)
    if result['stopped'] or a['state'] in ('unsent', 'reserved'):
        return result
    if result['complete']:
        return result if a['state'] == 'received' else dict(result, action='reconcile')
    if result['accepted'] and a['state'] in ('possible','unknown'):
        return dict(result, action='reconcile_accepted')
    if lookup is not None:
        if (lookup == 'service' and not row['requests']) or not progress:
            row['stopped'] = '缺少查收入口或进度依据'
        elif _id(progress) not in seen:
            seen.append(progress)
            return dict(result, action='query', lookup=lookup)
        else:
            row['stopped'] = '未见新进度'
    return _status(a, row)


def original(s, attempt):
    """Coordinator MUST check read on this exact attempt immediately beforehand."""
    a, row = _inbox(s, attempt)
    need(row.get('sha'), '尚未收齐原件')
    pieces, count = row.get('pieces'), row.get('count')
    need(type(pieces) is dict and type(count) is int and count > 0 and len(pieces)==count
         and all(type(pieces.get(str(i))) is str and pieces[str(i)] for i in range(1, count + 1)),
         '原件缺片或编号不完整，保留原号待核')
    body = ''.join(pieces[str(i)] for i in range(1, count + 1))
    need(digest(body) == row['sha'], '原件校验不符')
    return dict(attempt=attempt, step=a['step'], member=a['member'], version=a['version'],
                sha=row['sha'], text=body)


def _active(s, order, version, owner, epoch):
    o = s.get('workOrders', {}).get('orders', {}).get(_id(order))
    need(o and o['id'] == order and o['owner'] == _id(owner) and o['epoch'] == _positive(epoch)
         and not o.get('frozen') and o['version'] == _positive(version), '办理者、代次或委托版本已变化')
    return o


def _parts(parts):
    need(type(parts) is list and parts, '缺少实际成品')
    names, body = set(), []
    for p in parts:
        need(type(p) is dict and _id(p.get('id')) not in names, '组成项编号无效或重复')
        names.add(p['id'])
        if p.get('kind') == 'text':
            need(set(p) == {'id','kind','text'} and type(p['text']) is str and p['text'], '正文缺失')
            body.append(p['text'])
        else:
            need(p.get('kind') in ('file', 'link') and set(p) == {'id','kind','sha','entry','usage'}
                 and all(_id(p[k]) for k in ('sha','entry','usage')), '缺附件原件、入口或打开要求')
    need(''.join(body).strip(), '缺少可核对的主导成品正文')
    return ''.join(body)


def _calc_text(value):
    text = re.sub(r'\s+', '', unicodedata.normalize('NFKC', value)).strip('。！？?!')
    text = text.translate(str.maketrans('零一二三四五六七八九两', '01234567892'))
    for src, dst in (('加上','+'), ('加','+'), ('减去','-'), ('减','-'), ('乘以','*'), ('乘','*'),
                     ('×','*'), ('等于','='), ('为','='), ('是','=')):
        text = text.replace(src, dst)
    return text


def calculation(task, raw, summary, reason, *, adopt=True):
    """A narrowly scoped exact verifier. None means unsupported, never 'passed'."""
    need(all(type(x) is str and x.strip() for x in (task, raw, summary, reason)), '缺少原文或验收依据')
    parsed = re.fullmatch(r'(?:请|帮我|核算|复算|计算|核对|检查|公开|算式|算一下|算|求|一下|[:，,])*'
                          r'([0-9]+)([+*-])([0-9]+)(?:=?多少|=|的结果)?', _calc_text(task))
    if not parsed:
        from local_tasks import parse
        from quote import compute, render
        if '运费' not in task and '比价' not in task:
            return None
        try:
            material = parse(task)
        except Blocked:
            return None
        if 'offers' not in material:
            return None
        result = compute(material)
        left,right = result['totals']
        difference = result['difference']
        winner = ('两份同价','第一份便宜','第二份便宜')[result['best']]
        def quote_matches(value):
            if value.strip()==render(material,result).strip():
                return True
            clean=re.sub(r'\s+', '',value).strip('。')
            verdict=winner+(str(difference)+'元' if difference else '')
            return bool(re.fullmatch(r'第一份(?:到手价?|合计)?'+str(left)+r'元[,，；;]第二份(?:到手价?|合计)?'
                        +str(right)+r'元[,，；;]'+verdict,clean))
        need(quote_matches(summary),'报价总价、便宜的一方或差额与本机复算不符，请逐项列出')
        need(quote_matches(raw)==adopt,'原报价与本机复算不符，请先退改或注明未采用')
        normalized=_calc_text(reason)
        need(all(str(n) in normalized for n in (max(left,right),min(left,right),difference))
             and (not difference or _calc_text(winner) in normalized),'核验依据缺少总价、便宜方或差额')
        return dict(offers=result)
    left, op, right = parsed.groups()
    try:
        answer = str({'+':operator.add, '-':operator.sub, '*':operator.mul}[op](int(left), int(right)))
    except ValueError:
        raise Blocked('原算式须另行复核') from None
    expr = left + op + right
    def agrees(value):
        # Full answer, not substring search. Appending a false verdict must fail.
        return bool(re.fullmatch(r'(?:主导|独立|逐项|复算|计算|核算|核对|结论|合计|答案|结果|得出|[:，,=])*'
                                 + r'(?:' + re.escape(expr) + r'=)?' + re.escape(answer), _calc_text(value)))
    need(agrees(summary), '主导成品与原题复算不符或结论不明确')
    need(agrees(raw) == adopt, '原件与复算或采用决定不符')
    equation = re.escape(expr + '=' + answer)
    need(re.search(r'(?<![0-9.])' + equation + r'(?![0-9.])', _calc_text(reason)),
         '验收须列出原题、复算及结果')
    return dict(expression=expr, answer=answer)


def joint_calculation(rows, summary):
    # Distinct pure arithmetic steps require each correct equation exactly
    # once. Do not treat adjoining free-form claims as additional evidence.
    if len(rows)<2 or len({x[0] for x in rows})==1:
        return {}
    proofs={}
    for subject,raw,why,key in rows:
        fact=calculation(subject,raw,raw,why)
        if fact:
            proofs[key]=fact
    if not proofs:
        return {}
    sentences=[_calc_text(x) for x in re.split(r'[，,。；;\n]',summary) if x.strip()]
    equations={v['expression']+'='+v['answer'] for v in proofs.values()}
    need(equations.issubset(sentences), '多项复算须逐项列出正确的算式和结果')
    if len(proofs)==len(rows):
        need(len(sentences)==len(equations) and set(sentences)==equations,'合并结论包含重复或矛盾的数字')
    return proofs


def _sources(s, o, checks):
    need(type(checks) is list and checks, '缺少逐项验收')
    found = {}
    for c in checks:
        need(type(c) is dict and _id(c.get('id')) not in found
             and c.keys() <= {'id','attempt','sha','reason','adopt'}
             and type(c.get('adopt', True)) is bool and type(c.get('reason')) is str
             and c['reason'].strip() and c['reason'].strip(' 。.!！') not in ('好','通过','正确','同意','已核'),
             '验收需逐项列明证据及采用或退回理由')
        key = c['id']
        step = o['steps'].get(key)
        need(key not in o.get('blockedSteps', []), '交接中该项尚未隔离')
        need(step and step['attempt'] == c.get('attempt') and step['state'] == 'received',
             '原步骤未收齐或验收引用旧尝试')
        a = _attempt(s, c['attempt'])
        need(a['order'] == o['id'] and a['step'] == key and a['state'] == 'received'
             and a['version'] == step['version'] and a['member'] == step['member']
             and a['request'] == digest([step['task'], step['materials']])
             and a['depends'] == {k: o['steps'][k]['version'] for k in step['depends']},
             '原件的对象、材料、版本或依赖已变化')
        raw = original(s, c['attempt'])
        need(raw['sha'] == c.get('sha'), '实际原件与验收引用不符')
        found[key] = dict(raw, task=step['task'], event=step['event'], request=a['request'])
    need(all(set(o['steps'][k]['depends']) <= found.keys() for k in found), '未核完前序依据')
    return found


def verify(s, order, version, *, owner, epoch, checks, parts, reviewer=None, partial=False):
    """Bind exact originals to the actual multipart final. No model-supplied 'pass'.

    reviewer is a trusted, deterministic local evidence reader. It receives
    detached inputs, returns its independent manifest and evidence, never runs
    a network call under the journal lock.
    """
    o = _active(s, order, version, owner, epoch)
    need('verify' in o.get('transferRights', ['verify']), '超出接任核验范围')
    originals = _sources(s, o, checks)
    summary = _parts(parts)
    missing = sorted(o['steps'].keys() - originals.keys())
    need(type(partial) is bool and partial == bool(missing), '未收齐的工作只能明确标为部分成果')
    proof = {}
    for c in checks:
        src = originals[c['id']]
        if len(checks) == 1 or len({x['task'] for x in originals.values()}) == 1:
            result = calculation(src['task'], src['text'], summary, c['reason'], adopt=c.get('adopt', True))
            if result:
                proof[c['id']] = result
    if not proof:
        proof = joint_calculation([(originals[c['id']]['task'],originals[c['id']]['text'],c['reason'],c['id'])
                                   for c in checks],summary)
    basis = dict(order=order, version=version, originals=originals, missing=missing, checks=checks)
    if len(proof) != len(checks) or missing or any(p['kind'] != 'text' for p in parts):
        need(callable(reviewer), '没有能独立核对本成品的复算或验收依据，待核')
        evidence = reviewer(deepcopy(basis), deepcopy(parts))
        need(type(evidence) is dict and _id(evidence.get('judge')) and _id(evidence.get('ref'))
             and evidence.get('basis') == digest(basis) and evidence.get('expected') == parts
             and evidence.get('accepted') is True and type(evidence.get('detail')) is str
             and evidence['detail'].strip() not in ('','好','通过','正确'), '验收证据与实际成品不符')
        proof = dict(reviewer=evidence['judge'], ref=evidence['ref'], detail=evidence['detail'], computed=proof)
    key = digest(['work-verification', order, version, digest(parts)])
    rec = dict(id=key, order=order, version=version, basis=digest(basis), checks=deepcopy(checks),
               sources=[x['attempt'] for x in originals.values()], proof=proof, missing=missing,
               parts=digest(parts), summary=digest(summary), complete=not missing)
    saved = _book(s).setdefault('verified', {})
    need(saved.get(key, rec) == rec, '同一成品的验收依据有变')
    saved[key] = deepcopy(rec)
    _book(s).setdefault('products', {})[key] = deepcopy(parts)
    return rec


def product(s, verification, *, owner, epoch, check):
    "Returns the same final after a restart. The caller supplies the live policy reader."
    book = _book(s)
    v = book.get('verified', {}).get(_id(verification))
    need(v and callable(check), '缺验收记录或当前读权检查')
    o = _active(s, v['order'], v['version'], owner, epoch)
    need('read' in o.get('transferRights', ['read']), '交接未授权读取')
    need(v['sources'] == [c['attempt'] for c in v['checks']], '验收依据与来源不一致')
    for key in v['sources']:
        a = _attempt(s, key)
        need(a['order'] == o['id'] and a['step'] not in o.get('blockedSteps', []),
             '该项尚未移交')
        check(s, o['id'], a['member'], 'read', attempt=key, step=a['step'])
    _validate_basis(s, o, v)
    parts = book.get('products', {}).get(verification)
    need(parts and digest(parts) == v['parts'], '已核验成品缺失或发生变更')
    return deepcopy(parts)


def _audience(scope):
    need(type(scope) is dict and set(scope) == {'account','organization','project','thread','audience','shared'}
         and type(scope['shared']) is bool and all(_id(scope[k]) for k in scope if k != 'shared'),
         '登录主体、组织、实际可见范围或共享状态未证实')
    return scope


def _delivery_status(d):
    visible, waiting, broken, ready = [], [], [], []
    for key in d['sequence']:
        part = d['items'][key]
        {'visible':visible, 'possible':waiting, 'damaged':broken, 'ready':ready}[part['state']].append(key)
    positions = [d['items'][k]['position'] for k in visible]
    ordered = positions == sorted(set(positions))
    complete = len(visible) == len(d['items']) and ordered and not d['missing']
    return dict(id=d['id'], order=d['order'], version=d['version'], visible=visible, pending=waiting,
                damaged=broken, ready=ready, ordered=ordered, missing=list(d['missing']), complete=complete,
                state='visible' if complete else 'partial' if visible or broken else 'awaiting_host')


def _current(s, d, owner, epoch, scope):
    o = _active(s, d['order'], d['version'], owner, epoch)
    need('display' in o.get('transferRights', ['display']), '超出接任展示范围')
    need(o['target'] == d['target'] and _audience(scope) == d['scope'], '交付位置或可见范围改变')
    v = _book(s)['verified'][d['verification']]
    _validate_basis(s, o, v)


def _validate_basis(s, o, v):
    originals = _sources(s, o, v['checks'])
    basis = dict(order=o['id'], version=o['version'], originals=originals,
                 missing=v['missing'], checks=v['checks'])
    need(digest(basis) == v['basis'] and v['sources'] == [x['attempt'] for x in originals.values()],
         '原件或来源已变化，须重新核验')


def sources(s, order, version, parts):
    # Metadata only. Check these exact attempts before stage/issue, including partial work.
    ref = digest(['work-verification', _id(order), _positive(version), digest(parts)])
    v = _book(s).get('verified', {}).get(ref)
    need(v and v['parts'] == digest(parts) and v['sources'] == [c['attempt'] for c in v['checks']],
         '缺少与成品对应的已核原件')
    return list(v['sources'])


def stage(s, order, version, target, parts, *, owner, epoch, scope):
    """Stage only. Persist issue() at the serialized exit before any actual post."""
    o = _active(s, order, version, owner, epoch)
    need(o['target'] == _id(target), '只能交到授权目标')
    _parts(parts)
    ref = digest(['work-verification', order, version, digest(parts)])
    book = _book(s)
    v = book.get('verified', {}).get(ref)
    need(v and v['parts'] == digest(parts), '投递成品与已核验版本不符')
    key = digest(['work-delivery', order, version, target])
    deliveries = book.setdefault('deliveries', {})
    d = deliveries.get(key)
    if not d:
        d = dict(id=key, order=order, version=version, target=target, scope=deepcopy(_audience(scope)),
                 sequence=[], items={}, verification=ref, missing=list(v['missing']))
    _current(s, d, owner, epoch, scope)
    if d['verification'] != ref:
        need(d['missing'] and set(v['missing']) < set(d['missing']) and
             [p['id'] for p in parts[:len(d['sequence'])]] == d['sequence']
             and len(parts) > len(d['sequence']), '只能在同一成品后补已核实的缺项')
        _current(s, dict(d, verification=ref), owner, epoch, scope)
    for p in parts:
        if p['id'] in d['items']:
            need(d['items'][p['id']]['seal'] == digest(p), '既有组成项不得替换')
    for p in parts[len(d['sequence']):]:
        d['sequence'].append(p['id'])
        d['items'][p['id']] = dict(seal=digest(p), state='ready', history=[])
    d.update(verification=ref, missing=list(v['missing']))
    deliveries[key] = d
    return _delivery_status(d)


def _item(s, delivery, part):
    d = _book(s).get('deliveries', {}).get(_id(delivery))
    need(d and _id(part) in d['items'], '未找到交付项')
    return d, d['items'][part]


def issue(s, delivery, part, *, owner, epoch, scope):
    """One-shot exit transition. Never return this right for an ambiguous prior post."""
    need(type(part) is dict, '缺交付项')
    d, row = _item(s, delivery, part.get('id'))
    _current(s, d, owner, epoch, scope)
    from work_policy import check
    from work_transfer import guard
    for ref in _book(s)['verified'][d['verification']]['sources']:
        a = s['workOrders']['attempts'][ref]
        guard(s, d['order'], owner, epoch, 'display', step=a['step'])
        check(s, d['order'], a['member'], 'display', step=a['step'], attempt=ref)
    need(row['seal'] == digest(part) and row['state'] == 'ready', '已投、可能已投或内容变化')
    before = d['sequence'][:d['sequence'].index(part['id'])]
    need(all(d['items'][k]['state'] == 'visible' for k in before), '须先核实前序内容')
    positions = [d['items'][k]['position'] for k in before]
    need(positions == sorted(set(positions)), '前序原件的可见顺序异常')
    token = digest([delivery, part['id'], len(row['history'])])
    row.update(state='possible', token=token)
    row['history'].append(dict(token=token, state='possible'))
    return token


def observe(s, delivery, part, evidence):
    """Only the trusted host supplies a read-back. A panel id cannot prove visibility."""
    d, row = _item(s, delivery, part)
    e = evidence
    need(type(e) is dict and e.get('source') == 'host' and e.get('target') == d['target']
         and _audience(e.get('scope')) == d['scope'] and e.get('order') == d['order']
         and _positive(e.get('version')) == d['version'] and e.get('token') == row.get('token')
         and row.get('token') and e.get('part') == part and _id(e.get('ref')),
         '未获原交付、目标聊天及可见范围的对应宿主证据')
    stamp = digest(e)
    if row.get('last') == stamp:
        return _delivery_status(d)
    need(row['state'] in ('possible','visible','damaged') and _positive(e.get('revision')) >
         row.get('revision', 0), '显示证据已过期或尚未投递')
    if e.get('absent') is True:
        need(e.get('fenced') is True and e.get('cleared') is True and row['state'] in ('possible','damaged')
             and not any(k in e for k in ('message','visible','readable','content','position','opened')),
             '不能证明未投或旧投递已失效')
        row.update(state='ready')
        row.pop('message', None)
        row.pop('position', None)
    else:
        need(_id(e.get('message')) and _positive(e.get('position'))
             and type(e.get('visible')) is bool and type(e.get('readable')) is bool
             and type(e.get('content')) is dict, '缺少宿主展示、打开结果或实际原件')
        intact = e['visible'] and e['readable'] and digest(e['content']) == row['seal']
        need(intact or row.get('message') == e.get('message'),
             '未曾核实该条宿主消息或实际内容不一致')
        slot = _id(e['slot']) if 'slot' in e else 'message'
        message = digest([d['target'], e['message'], slot])
        seen = _book(s).setdefault('messages', {})
        need(seen.get(message, [delivery, part]) == [delivery, part] and
             row.get('message', e['message']) == e['message'], '宿主消息已关联其他交付或发生替换')
        if intact and e['content']['kind'] in ('file','link'):
            need(type(e.get('opened')) is bool, '未核验实际打开结果')
            intact = e['opened']
        seen[message] = [delivery, part]
        row.update(state='visible' if intact else 'damaged',
                   message=e['message'], position=e['position'])
    row.update(last=stamp, revision=e['revision'])
    row['history'].append(dict(ref=e['ref'], state=row['state'], seal=stamp, revision=e['revision']))
    return _delivery_status(d)
