"""Shared assignment policy v1. No product imports, ambient configuration or network.

Only adapters carrying independently verified host records may construct task,
candidate and permit. Never deserialize these from model text or tool arguments.
"""
import hashlib
import json
import time
from contextlib import closing
from pathlib import Path

VERSION = 1
ORIGIN = ('user', 'host', 'project', 'session', 'turn', 'request', 'part')
TARGET = ('software', 'source', 'account', 'model', 'version')
ROLES = ('lead', 'work', 'review', 'discuss')


def _id(v):
    return isinstance(v, str) and bool(v) and v.strip() == v and all(x.isprintable() for x in v)


def _fields(row, keys):
    if not isinstance(row, dict) or not all(_id(row.get(k)) for k in keys):
        raise ValueError('身份字段不完整，请核原始登记')
    return tuple(row[k] for k in keys)


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def part_key(origin):
    """Use original host facts. Never hash text, installation or destination into identity."""
    return _digest(('beaver-part-v1', _fields(origin, ORIGIN)))


def _family(name):
    if not _id(name) or name.casefold() in ('unknown', 'auto', 'unverified', '未知'):
        raise ValueError('家族未核实')
    # Only normalized, verified catalogue family IDs enter here. Never infer from a display name.
    aliases = {'openai': 'gpt', 'moonshot': 'kimi', 'anthropic': 'claude',
               'google': 'gemini', 'zhipu': 'glm', 'xai': 'grok'}
    return aliases.get(name.casefold(), name.casefold())


def _natural(v):
    return type(v) is int and v >= 0


def _strings(v):
    return isinstance(v, (tuple, list)) and all(_id(item) for item in v)


def choose(task, candidates):
    """Pure dry run. Call again from current evidence at the final outbound boundary."""
    rejected = []
    def result(status, reason, selected=None):
        return dict(version=VERSION, status=status, reason=reason, selected=selected, rejected=rejected)

    if not isinstance(task, dict) or task.get('role') not in ROLES:
        return result('unsupported', '岗位无效')
    role = task['role']
    mode = task.get('mode', 'auto')
    if mode not in ('auto', 'prefer', 'only_software', 'only_model'):
        return result('unsupported', '选择范围无效')
    try:
        if mode in ('prefer', 'only_software'):
            _fields(task, ('software',))
        exact = _fields(task, TARGET) if mode == 'only_model' else None
        avoid = set()
        if role == 'review':
            if not _strings(task.get('authors')) or task.get('authors_verified') is not True:
                return result('unavailable', '请先核对当前稿的作者和合并者')
            stage = task.get('stage', 'critic')
            if stage not in ('blind', 'critic', 'followup') or (not task['authors'] and stage != 'blind'):
                return result('unavailable', '挑刺和复核必须核到本版作者')
            avoid = {_family(name) for name in [task.get('lead_family'), *task['authors']]}
    except ValueError as err:
        return result('unavailable', str(err))
    effort = task.get('effort', 'default')
    need = task.get('capabilities', ['text'])
    if not _id(effort) or not _strings(need) or not need or not _natural(task.get('max_cost')):
        return result('unavailable', '任务能力、档位或预算未核')
    if not isinstance(candidates, (tuple, list)):
        return result('unavailable', '候选目录无效')
    eligible, seen, conflicts = [], {}, set()
    for c in candidates:
        try:
            target = _fields(c, TARGET)
        except ValueError:
            rejected.append(dict(reason='来源、账号引用或版本不完整'))
            continue
        if target in seen:
            if seen[target] != c:
                conflicts.add(target)
                rejected.append(dict(zip(TARGET, target), reason='本型号登记冲突，需刷新目录'))
            continue
        seen[target] = c
        reason = None
        if exact and exact != target or mode == 'only_software' and task['software'] != c['software']:
            reason = '超出指定范围'
        elif c.get('enabled') is not True or not _strings(c.get('roles')) or role not in c['roles']:
            reason = '未采用该型号岗位'
        elif c.get('verified') is not True or c.get('ready') is not True:
            reason = '来源、型号或可用性未核'
        elif c.get('authorized') is not True:
            reason = '本单材料或收件方未授权'
        elif not _strings(c.get('capabilities')) or not set(need).issubset(c['capabilities']):
            reason = '缺本单所需能力'
        elif not _strings(c.get('efforts')) or effort not in c['efforts']:
            reason = '指定档位不受支持'
        elif role == 'review' and not all(c.get(k) is True for k in ('formal', 'readonly', 'isolated')):
            reason = '缺正式评审、只读或隔离证据'
        elif c.get('no_fallback') is not True or not _natural(c.get('cost_bound')) or c['cost_bound'] > task['max_cost']:
            reason = '费用上限或不改投条件不满足'
        elif c['cost_bound'] and (c.get('pool_cap_verified') is not True
                                   or not _natural(c.get('pool_cap')) or c['pool_cap'] < c['cost_bound']):
            reason = '缺可执行的同池费用上限'
        elif not _id(c.get('pool')) or not _natural(c.get('remaining')) or not c['remaining'] or c.get('available') is not True:
            reason = '同池额度或未决状态不允许'
        elif not all(_natural(c.get(k, 0)) for k in ('priority', 'record', 'fit')):
            reason = '排序依据不完整'
        if not reason:
            try:
                if _family(c.get('family')) in avoid:
                    reason = '主导或作者家族回避'
            except ValueError as exc:
                reason = str(exc)
        if reason:
            rejected.append(dict(zip(TARGET, target), reason=reason))
            continue
        score = (mode == 'prefer' and c['software'] != task['software'], c.get('priority', 0),
                 -c.get('record', 0), -c.get('fit', 0), c['cost_bound'], -c['remaining'], target)
        selected = {k: c[k] for k in (*TARGET, 'family', 'pool', 'remaining', 'cost_bound')}
        selected.update(role=role, effort=effort)
        eligible.append((score, selected))
    eligible = [pair for pair in eligible if pair[0][-1] not in conflicts]
    if not eligible:
        return result('unavailable', '没有合格型号，未发送')
    selected = min(eligible)[1]
    return result('ready', '按有效偏好、同类实绩、任务适配、费用和余量选择', selected)


def reserve_once(db, origin, *, installation, permit, route, payload, schema='main'):
    """Inside the sender's existing SQLite transaction. Commit BEFORE any external I/O.

    The authority for this request must be resolved by the host, never by first arrival.
    Shared ledger contains only opaque hashes and counts. A duplicate never grants a send.
    """
    if schema not in ('main', 'claims') or not db.in_transaction:
        raise ValueError('需要同一登记库的写事务')
    key = part_key(origin)
    if not _id(installation) or not isinstance(payload, bytes) or not payload:
        raise ValueError('缺少安装或实际出站内容')
    target = _fields(route, (*TARGET, 'family', 'role', 'effort', 'pool'))
    seal = _digest((target, hashlib.sha256(payload).hexdigest()))
    if (not isinstance(permit, dict) or permit.get('verified') is not True
            or permit.get('sender') != installation or permit.get('part_key') != key
            or permit.get('target') != dict(zip((*TARGET, 'family', 'role', 'effort', 'pool'), target))
            or permit.get('payload_sha256') != hashlib.sha256(payload).hexdigest()
            or not _natural(permit.get('calls')) or not _id(permit.get('grant'))
            or not _natural(permit.get('max_cost')) or not _natural(route.get('cost_bound'))
            or route['cost_bound'] > permit['max_cost']):
        raise ValueError('原委托、发送权、目标、费用或实际材料不符')
    parts = schema + '.family_parts_v1'
    db.execute(f'''CREATE TABLE IF NOT EXISTS {parts}
        (part TEXT PRIMARY KEY, sender TEXT NOT NULL, seal TEXT NOT NULL,
         grant_id TEXT NOT NULL, pool TEXT NOT NULL, state TEXT NOT NULL)''')
    if db.execute(f'SELECT 1 FROM {parts} WHERE part=?', (key,)).fetchone():
        return False
    pool, grant = _digest(route['pool']), _digest(permit['grant'])
    db.execute(f'''CREATE TABLE IF NOT EXISTS {schema}.family_quota_v1
        (pool TEXT PRIMARY KEY, serial INTEGER NOT NULL, remaining INTEGER NOT NULL,
         observed_ns INTEGER NOT NULL, observation TEXT NOT NULL UNIQUE)''')
    fresh = db.execute(f'SELECT remaining,observed_ns FROM {schema}.family_quota_v1 WHERE pool=?',(pool,)).fetchone()
    if fresh and (not 0 <= time.time_ns()-fresh[1] <= 60_000_000_000 or fresh[0] <= 0):
        raise ValueError('同池余量已用完或需重新核实时效')
    if route['cost_bound'] > 0:
        # A local counter cannot bound other machines or unknown charges. Paid paths must
        # have a verified upstream cap for this exact pool and final payload.
        if (permit.get('pool_cap_verified') is not True or not _natural(permit.get('pool_cap'))
                or permit.get('cap_pool') != route['pool']):
            raise ValueError('缺可执行的同池费用上限')
        db.execute(f'''CREATE TABLE IF NOT EXISTS {schema}.family_cost_v1
                     (part TEXT PRIMARY KEY, pool TEXT NOT NULL, amount INTEGER NOT NULL)''')
        held = db.execute(f'SELECT COALESCE(SUM(amount),0) FROM {schema}.family_cost_v1 WHERE pool=?',
                          (pool,)).fetchone()[0]
        if held + route['cost_bound'] > permit['pool_cap']:
            raise ValueError('同池费用占用已达上限')
        spent = db.execute(f"""SELECT COALESCE(SUM(c.amount),0) FROM {schema}.family_cost_v1 c
                          JOIN {parts} p ON p.part=c.part WHERE p.grant_id=?""", (grant,)).fetchone()[0]
        if spent + route['cost_bound'] > permit['max_cost']:
            raise ValueError('本授权累计费用达到上限')
    used = db.execute(f'SELECT count(*) FROM {parts} WHERE grant_id=?', (grant,)).fetchone()[0]
    pending = db.execute(f"SELECT count(*) FROM {parts} WHERE pool=? AND state='possible'", (pool,)).fetchone()[0]
    if (used >= permit['calls'] or not _natural(route.get('remaining')) or pending >= route['remaining']
            or fresh and pending >= fresh[0]):
        raise ValueError('授权次数或同池余量不足')
    db.execute(f"INSERT INTO {parts} VALUES(?,?,?,?,?,'possible')", (key, _digest(installation), seal, grant, pool))
    if route['cost_bound'] > 0:
        db.execute(f'INSERT INTO {schema}.family_cost_v1 VALUES(?,?,?)',(key,pool,route['cost_bound']))
    return True


def reserve_selected(db, origin, *, installation, permit, task, candidates, planned, payload, schema='main'):
    """Re-evaluate live adapter evidence under the same write lock. Never silently reroute."""
    route = choose(task, candidates)['selected']
    if not route or route != planned:
        raise ValueError('拟派条件已变化，未改投')
    return reserve_once(db, origin, installation=installation, permit=permit,
                        route=route, payload=payload, schema=schema)


def _read_scope(origin, access):
    # access is reconstructed from the current host and a non-reusable original read grant.
    if (not isinstance(access, dict) or access.get('verified') is not True
            or access.get('valid') is not True or access.get('part_key') != part_key(origin)
            or _fields(access, ORIGIN[:4]) != _fields(origin, ORIGIN[:4])):
        raise ValueError('原聊天或读取权限不符')
    return _digest((_fields(origin, ORIGIN[:4]), _fields(access, ('grant','revision','lead'))))


def store_reply(db, origin, *, access, attempt, route, receipt):
    """Private product DB only. The adapter verifies provider evidence before calling."""
    if not db.in_transaction or not _id(attempt):
        raise ValueError('需在收件事务内匹配原尝试')
    key = part_key(origin)
    scope = _read_scope(origin, access)
    if (not isinstance(receipt, dict) or receipt.get('verified') is not True
            or receipt.get('complete') is not True or receipt.get('part_key') != key
            or receipt.get('attempt') != attempt or not _id(receipt.get('id'))
            or _fields(receipt, (*TARGET,'family')) != _fields(route, (*TARGET,'family'))
            or not isinstance(receipt.get('text'), str) or not receipt['text'].strip()
            or receipt.get('sha256') != hashlib.sha256(receipt['text'].encode()).hexdigest()):
        raise ValueError('回件未核实或不完整，保留原件待核')
    db.execute('''CREATE TABLE IF NOT EXISTS family_reply_v1
        (part TEXT PRIMARY KEY, scope TEXT NOT NULL, proof TEXT NOT NULL,
         body TEXT NOT NULL, sha TEXT NOT NULL, claimed INTEGER NOT NULL DEFAULT 0)''')
    proof = _digest((attempt, receipt['id'], _fields(route, (*TARGET,'family')), receipt['sha256']))
    old = db.execute('SELECT scope,proof FROM family_reply_v1 WHERE part=?',(key,)).fetchone()
    if old:
        if tuple(old) != (scope,proof):
            raise ValueError('已有不同原件，不覆盖')
        return False
    db.execute('INSERT INTO family_reply_v1(part,scope,proof,body,sha) VALUES(?,?,?,?,?)',
               (key,scope,proof,receipt['text'],receipt['sha256']))
    return True


def read_reply(db, origin, *, access, claim=False):
    """Read is side effect free. Only an explicit, verified original-host claim may write."""
    scope = _read_scope(origin, access)
    key = part_key(origin)
    row = db.execute('SELECT body,sha,claimed FROM family_reply_v1 WHERE part=? AND scope=?',
                     (key,scope)).fetchone()
    if not row or hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
        raise ValueError('原件缺失、权限已变或内容不符')
    if claim is not False:
        if claim is not True or not db.in_transaction or access.get('claim_verified') is not True:
            raise ValueError('未核实原聊天主动领取')
        db.execute('UPDATE family_reply_v1 SET claimed=1 WHERE part=? AND scope=? AND sha=? AND claimed=0',
                   (key,scope,row[1]))
    return row[0]


def registry_identity(directory, registered_id=None):
    """Recheck a previously pinned volume/file pair. Never enroll a replacement on open."""
    root = Path(directory)
    path = root / 'family-parts-v1.sqlite3'
    st = path.stat(follow_symlinks=False)
    identity = (st.st_dev, st.st_ino)
    if (not root.is_absolute() or root.resolve(strict=True) != root or not path.is_file()
            or path.is_symlink() or st.st_nlink != 1 or not st.st_ino
            or (registered_id is not None and identity != registered_id)):
        raise ValueError('登记库文件身份已变，停止提交')
    return identity


def open_registry(directory, *, create=False, registered_id=None):
    """Open the shared non-content ledger at the same OS-user root in every adapter.

    Resolve directory from the OS account, never from a job or installation. Only
    the designated first-run owner may initialize. Missing old data must stop sends.
    """
    import os
    import sqlite3
    from pathlib import Path
    root = Path(directory)
    if not root.is_absolute() or root.is_symlink() or root.resolve() != root:
        raise ValueError('登记目录不唯一')
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    if not root.is_dir() or (os.name != 'nt' and (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077)):
        raise ValueError('当前用户的独占登记目录不可用')
    path = root / 'family-parts-v1.sqlite3'
    if create:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError('共用登记库不可用，未另建')
    if os.name != 'nt' and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077):
        raise ValueError('共用登记库权限异常')
    identity = registry_identity(root, registered_id)
    binding = _digest((str(root), identity))
    db = sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=5)
    try:
        if create:
            db.execute('CREATE TABLE family_registry_v1 (id INTEGER PRIMARY KEY CHECK(id=1))')
            db.execute('INSERT INTO family_registry_v1 VALUES(1)')
            db.execute('CREATE TABLE family_registry_file_v1 (binding TEXT PRIMARY KEY)')
            db.execute('INSERT INTO family_registry_file_v1 VALUES(?)', (binding,))
            db.commit()
        registry_identity(root, identity)
        has_binding = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='family_registry_file_v1'").fetchone()
        if has_binding:
            if db.execute('SELECT binding FROM family_registry_file_v1').fetchall() != [(binding,)]:
                raise ValueError('登记库来自其他文件，拒绝使用副本')
        elif registered_id is None:
            raise ValueError('旧登记库需由受信宿主核对原文件身份')
        if db.execute('SELECT id FROM family_registry_v1').fetchall() != [(1,)]:
            raise ValueError('无法确认共享登记代次')
        return db
    except BaseException:
        db.close()
        raise


_WINDOW_NS = 60_000_000_000
_ROUTE = (*TARGET, 'family', 'role', 'effort', 'pool')


def _quota_snapshot(quota, pool, *, part=None, receipt=None):
    """Read a live service balance AFTER receipt lookup. No caller-supplied balance."""
    if not callable(quota) or not _id(pool):
        raise ValueError('缺少独立余量查询')
    started = time.time_ns()
    tick = time.monotonic_ns()
    value = quota(pool)
    now = time.time_ns()
    if (not isinstance(value, dict) or value.get('verified') is not True
            or value.get('pool') != pool or value.get('status') != 'current'
            or not _id(value.get('observation'))
            or not all(_natural(value.get(k)) and value[k] < 2**63
                       for k in ('serial', 'remaining', 'observed_ns'))
            or not started <= value['observed_ns'] <= now
            or now - started > _WINDOW_NS or time.monotonic_ns() - tick > _WINDOW_NS
            or part is not None and (value.get('accounted_part') != part
                                      or value.get('accounted_receipt') != receipt)):
        raise ValueError('最新余量未核准或尚未计入该单，保留占用')
    return dict(value)


def _record_quota(db, value):
    pool = _digest(value['pool'])
    old = db.execute('SELECT serial,observed_ns FROM family_quota_v1 WHERE pool=?', (pool,)).fetchone()
    if (not 0 <= time.time_ns() - value['observed_ns'] <= _WINDOW_NS
            or old and (value['serial'] <= old[0] or value['observed_ns'] <= old[1])):
        raise ValueError('同池快照已过期或未更新')
    observation = _digest((pool, value['observation']))
    db.execute('CREATE TABLE IF NOT EXISTS family_observation_v1 (id TEXT PRIMARY KEY)')
    if (db.execute('SELECT 1 FROM family_quota_v1 WHERE observation=?', (observation,)).fetchone()
            or db.execute('INSERT OR IGNORE INTO family_observation_v1 VALUES(?)', (observation,)).rowcount != 1):
        raise ValueError('重复余量凭据')
    db.execute("""INSERT INTO family_quota_v1 VALUES(?,?,?,?,?)
                ON CONFLICT(pool) DO UPDATE SET serial=excluded.serial,remaining=excluded.remaining,
                observed_ns=excluded.observed_ns,observation=excluded.observation""",
               (pool, value['serial'], value['remaining'], value['observed_ns'], observation))


def refresh_quota(registry, *, pool, quota, registered_id=None):
    """Refresh only an existing pool. This cannot settle, cancel or change any part."""
    identity = registry_identity(registry, registered_id)
    with closing(open_registry(registry, registered_id=registered_id)) as db:
        if not db.execute('SELECT 1 FROM family_parts_v1 WHERE pool=?', (_digest(pool),)).fetchone():
            raise ValueError('无该池原始记录')
        value = _quota_snapshot(quota, pool)
        with db:
            db.execute('BEGIN IMMEDIATE')
            registry_identity(registry, identity)
            _record_quota(db, value)
            registry_identity(registry, identity)


def reconcile(registry, private, origin, *, access, installation, grant, route, payload,
              lookup, quota, attempt=None, registered_id=None):
    """Match a committed private answer, a final service record and an independent balance.

    Both capabilities belong to the trusted transport, never the model or tool payload.
    A repeated call can refresh the balance but cannot restore calls, cost or send rights.
    """
    key = part_key(origin)
    attempt = key if attempt is None else attempt
    target = _fields(route, _ROUTE)
    if (not all(_id(x) for x in (attempt, installation, grant)) or not callable(lookup)
            or not callable(quota) or lookup is quota or not isinstance(payload, bytes)
            or not payload or private.in_transaction):
        raise ValueError('需已提交的原件、真实发送方和独立服务核对入口')
    payload_sha = hashlib.sha256(payload).hexdigest()
    pool = target[-1]
    bound = (_digest(installation), _digest((target, payload_sha)), _digest(grant), _digest(pool))

    def reservation(db):
        row = db.execute('SELECT sender,seal,grant_id,pool,state FROM family_parts_v1 WHERE part=?', (key,)).fetchone()
        if not row or tuple(row[:4]) != bound or row[4] not in ('possible', 'settled'):
            raise ValueError('发送方、授权或原单不符')
        return row[4]

    def original():
        scope = _read_scope(origin, access)
        row = private.execute('SELECT scope,proof,body,sha FROM family_reply_v1 WHERE part=?', (key,)).fetchone()
        if (not row or row[0] != scope or not isinstance(row[2], str)
                or hashlib.sha256(row[2].encode()).hexdigest() != row[3]):
            raise ValueError('未找到已核实的私有原件')
        return row[1], row[3], scope

    identity = registry_identity(registry, registered_id)
    proof, reply_sha, scope = original()
    with closing(open_registry(registry, registered_id=registered_id)) as db:
        reservation(db)
        live = lookup(key)
        if (not isinstance(live, dict) or live.get('verified') is not True
                or live.get('status') != 'completed' or live.get('complete') is not True
                or live.get('part_key') != key or live.get('attempt') != attempt
                or live.get('target') != dict(zip(_ROUTE, target))
                or live.get('pool') != pool or live.get('payload_sha256') != payload_sha
                or live.get('reply_sha256') != reply_sha or not _id(live.get('receipt_id'))
                or _digest((attempt, live['receipt_id'], target[:6], reply_sha)) != proof):
            raise ValueError('未核到服务原单和完整回件，保留占用')
        receipt_id = live['receipt_id']
        value = _quota_snapshot(quota, pool, part=key, receipt=receipt_id)
        with db:
            db.execute('BEGIN IMMEDIATE')
            registry_identity(registry, identity)
            state = reservation(db)
            if private.in_transaction or original() != (proof, reply_sha, scope):
                raise ValueError('原件或授权已变化，保留占用')
            db.execute("""CREATE TABLE IF NOT EXISTS family_settlement_v1
                (part TEXT PRIMARY KEY, proof TEXT NOT NULL, receipt TEXT UNIQUE NOT NULL)""")
            receipt = _digest((target[:3], receipt_id))
            if state == 'settled':
                old = db.execute('SELECT proof,receipt FROM family_settlement_v1 WHERE part=?', (key,)).fetchone()
                if not old or tuple(old) != (proof, receipt):
                    raise ValueError('已结算原件不匹配')
            else:
                if db.execute('SELECT 1 FROM family_settlement_v1 WHERE receipt=?', (receipt,)).fetchone():
                    raise ValueError('同一服务回执已用于其他分项')
                db.execute('INSERT INTO family_settlement_v1 VALUES(?,?,?)', (key, proof, receipt))
                if db.execute("UPDATE family_parts_v1 SET state='settled' WHERE part=? AND state='possible'",
                              (key,)).rowcount != 1:
                    raise ValueError('原单状态已变')
            _record_quota(db, value)
            registry_identity(registry, identity)
            return state == 'possible'
