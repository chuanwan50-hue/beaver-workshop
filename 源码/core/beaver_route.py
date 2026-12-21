"""河狸工坊 V3 分工纯函数路由。

仅使用 Python 3.12 标准库，不产生 I/O、不读取系统时钟、不修改输入。
"""

from __future__ import annotations

from collections.abc import Iterable
import re
from typing import Any

KINDS: tuple[str, ...] = ('codex', 'agy', 'claude', 'codebuddy')
_KIND_TO_INDEX: dict[str, int] = {kind: idx for idx, kind in enumerate(KINDS)}
LEV: tuple[str, ...] = ('default', 'low', 'medium', 'high', 'xhigh', 'max')
_MODEL_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._:/+@-]{0,159}$')
_EFFORT_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$')
_MAX_CATALOG_MODELS = 96
_EFFORT_CONTAINERS = (list, tuple, set, frozenset)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _in_range(value: Any, stop: int, start: int = 0) -> bool:
    return type(value) is int and start <= value < stop


def _norm_family(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ''


def _norm_source(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ''


def _validate_team(team: Any) -> None:
    _require(isinstance(team, dict), 'team 必须是字典')
    kinds = team.get('kinds')
    _require(
        isinstance(kinds, list) and kinds == list(KINDS),
        'team 必须是有效的 V3 分工配置：kinds 不匹配',
    )

    r = team.get('r')
    _require(
        isinstance(r, list) and len(r) == 3 and all(_in_range(v, 4, -1) for v in r),
        'team.r 必须是长度为 3 且元素在 -1..3 内的整数列表',
    )

    enabled = team.get('enabled')
    _require(
        isinstance(enabled, list) and len(enabled) == 4 and all(type(v) is bool for v in enabled),
        'team.enabled 必须是长度为 4 的布尔列表',
    )

    roles = team.get('roles')
    _require(
        isinstance(roles, list)
        and len(roles) == 4
        and all(
            isinstance(row, list) and len(row) == 3 and all(type(v) is bool for v in row)
            for row in roles
        ),
        'team.roles 必须是 4x3 的布尔列表',
    )

    audits = team.get('audits')
    _require(
        isinstance(audits, list) and len(audits) == 4 and all(_in_range(v, 3) for v in audits),
        'team.audits 必须是长度为 4 且元素在 0..2 内的整数列表',
    )

    flags = team.get('flags')
    _require(
        isinstance(flags, list) and len(flags) == 6 and all(type(v) is bool for v in flags),
        'team.flags 必须是长度为 6 的布尔列表',
    )

    order = team.get('order')
    _require(
        isinstance(order, list)
        and all(_in_range(v, 4) for v in order)
        and len(order) == len(set(order)),
        'team.order 必须是无重复且元素在 0..3 内的整数列表',
    )

    _require(_in_range(team.get('review'), 4, -1), 'team.review 必须是 -1..3 内的整数')

    catalog = team.get('catalog')
    _require(
        isinstance(catalog, list)
        and len(catalog) == 4
        and all(isinstance(row, list) and len(row) <= _MAX_CATALOG_MODELS for row in catalog),
        f'team.catalog 必须是长度为 4 且单项不超过 {_MAX_CATALOG_MODELS} 个型号的列表',
    )

    model = team.get('model')
    _require(
        isinstance(model, list) and len(model) == 4 and all(isinstance(row, list) for row in model),
        'team.model 必须是长度为 4 的列表',
    )


def _scan_connections(connections: Any) -> set[str]:
    _require(isinstance(connections, dict), 'connections 必须是字典')
    exhausted_sources: set[str] = set()
    for kind, conn in connections.items():
        _require(isinstance(kind, str) and kind != '', 'connections 的键必须是非空字符串')
        _require(isinstance(conn, dict), f'连接 {kind} 必须是字典')

        remaining = conn.get('remaining')
        if remaining is not None:
            _require(
                type(remaining) is int and remaining >= 0,
                f'连接 {kind} 的 remaining 必须是非负整数或 None',
            )

        if 'allow_unknown' in conn and conn['allow_unknown'] is not None:
            _require(
                type(conn['allow_unknown']) is bool,
                f'连接 {kind} 的 allow_unknown 必须是布尔值',
            )

        source = conn.get('source')
        if source is not None:
            _require(isinstance(source, str), f'连接 {kind} 的 source 必须是字符串')
            source_name = source.strip()
            if source_name and remaining == 0:
                exhausted_sources.add(source_name)

        family = conn.get('family')
        if family is not None:
            _require(isinstance(family, str), f'连接 {kind} 的 family 必须是字符串')

        url = conn.get('url')
        if url is not None:
            _require(isinstance(url, str), f'连接 {kind} 的 url 必须是字符串')

    return exhausted_sources


def _parse_exclude(exclude: Iterable[str]) -> tuple[str, ...]:
    _require(
        not isinstance(exclude, (str, bytes)),
        'exclude 不能是字符串或字节串，请传入可迭代集合',
    )
    try:
        items = list(exclude)
    except TypeError as exc:
        raise ValueError('exclude 必须是可迭代集合') from exc

    cleaned: list[str] = []
    for item in items:
        _require(isinstance(item, str) and item.strip() != '', 'exclude 中的每一项必须是非空字符串')
        cleaned.append(item.strip())
    return tuple(cleaned)


def _require_known_family(connections: dict[str, dict[str, Any]], kind: str, label: str) -> str:
    conn = connections.get(kind)
    _require(conn is not None, f'正式评审缺少{label} {kind} 的连接信息，无法确认其家族')
    family = _norm_family(conn.get('family'))
    _require(family != '', f'正式评审无法确认{label} {kind} 的家族，禁止派审')
    return family


def _resolve_preset(team: dict[str, Any], idx: int, slot: int) -> tuple[str, str]:
    kind = KINDS[idx]
    models_cat = team['catalog'][idx]
    _require(0 < len(models_cat) <= _MAX_CATALOG_MODELS, f'成员 {kind} 的型号目录为空')

    slots = team['model'][idx]
    _require(len(slots) == 4, f'成员 {kind} 的模型槽位配置长度必须为 4')
    row = slots[slot]
    _require(
        isinstance(row, list) and len(row) in (2, 3),
        f'成员 {kind} 在槽位 {slot} 的模型配置格式无效',
    )

    m_idx, e_idx = row[0], row[1]
    _require(_in_range(m_idx, len(models_cat)), f'成员 {kind} 在槽位 {slot} 的型号索引越界')
    _require(_in_range(e_idx, len(LEV)), f'成员 {kind} 在槽位 {slot} 的思考档索引越界')

    model_name = models_cat[m_idx]
    _require(
        isinstance(model_name, str) and _MODEL_RE.fullmatch(model_name) is not None,
        f'成员 {kind} 的型号格式无效',
    )

    effort = LEV[e_idx]
    if len(row) == 3 and row[2] is not None:
        _require(isinstance(row[2], str), f'成员 {kind} 的自定义思考档必须是字符串')
        custom = row[2].strip()
        if custom:
            _require(
                _EFFORT_RE.fullmatch(custom) is not None,
                f'成员 {kind} 的自定义思考档格式无效',
            )
            effort = custom

    return model_name, effort


def _check_model_effort(
    kind: str, conn: dict[str, Any], model_name: str, effort: str
) -> str | None:
    models_map = conn.get('models')
    if models_map is None:
        return f'{kind}：未提供可用型号列表'
    _require(isinstance(models_map, dict), f'连接 {kind} 的 models 必须是字典')
    if model_name not in models_map:
        return f'{kind}：不支持型号 {model_name}'

    supported_efforts = models_map[model_name]
    _require(
        isinstance(supported_efforts, _EFFORT_CONTAINERS),
        f'连接 {kind} 型号 {model_name} 的支持档位必须是列表或集合',
    )
    _require(
        all(isinstance(item, str) for item in supported_efforts),
        f'连接 {kind} 型号 {model_name} 的支持档位项必须是字符串',
    )
    if effort not in supported_efforts:
        return f'{kind}：型号 {model_name} 不支持思考档 {effort}（不得降档）'
    return None


def _exhausted_reason(kind: str, conn: dict[str, Any], exhausted_sources: set[str]) -> str | None:
    source = _norm_source(conn.get('source'))
    if source and source in exhausted_sources:
        return f'{kind}：共享来源 {source} 已有条目耗尽，整源禁发'
    if conn.get('remaining') == 0:
        return f'{kind}：额度已耗尽'
    return None


def _build_result(
    kind: str, conn: dict[str, Any], model_name: str, effort: str
) -> dict[str, Any]:
    out = dict(conn)
    out['kind'] = kind
    out['model'] = model_name
    out['effort'] = effort
    return out


def choose(
    team: dict[str, Any],
    connections: dict[str, dict[str, Any]],
    slot: int,
    *,
    exclude: Iterable[str] = (),
    pinned: str | None = None,
    discussion: bool = False,
    target: str | None = None,
) -> dict[str, Any]:
    """按已采用的 V3 分工与连接状态选出本次派发目标。

    返回所选连接的浅拷贝，并写入 kind/model/effort 三键；不修改任何输入。
    无法选派或参数不合法时抛出带中文原因的 ValueError。
    """
    import model_posts as posts
    from beaver_assignment import _family
    _validate_team(team)
    scoped='modelRoles' in team
    if scoped:posts.checked(team)
    _require(not discussion or slot!=3,'讨论不能作为正式评审')
    _require(_in_range(slot, 4), 'slot 必须是 0（日常）、1（重）、2（轻）或 3（正式评审）')
    exhausted_sources = _scan_connections(connections)
    exclude_items = _parse_exclude(exclude)

    pinned_idx: int | None = None
    if pinned is not None:
        _require(isinstance(pinned, str), 'pinned 必须是成员 kind 字符串或 None')
        if pinned != '':
            _require(pinned in _KIND_TO_INDEX, f'pinned 指定的成员不在 V3 分工中：{pinned}')
            pinned_idx = _KIND_TO_INDEX[pinned]

    lead_idx = team['r'][0]
    lead_kind = KINDS[lead_idx] if lead_idx >= 0 else None
    is_formal_review = slot == 3
    role_idx = 2 if is_formal_review else 1

    excluded_kinds: set[str] = set()
    banned_families: set[str] = set()
    if is_formal_review:
        if lead_kind is not None:
            if scoped:
                from onboarding import family as actual_family
                lead_family=actual_family(posts.lead_model(team,lead_idx))
                _require(bool(lead_family),'主导家族未知，禁止派审')
                banned_families.add(lead_family)
            else:
                excluded_kinds.add(lead_kind)
                banned_families.add(_require_known_family(connections, lead_kind, '主导'))
        for item in exclude_items:
            if item in connections:
                excluded_kinds.add(item)
                banned_families.add(_require_known_family(connections, item, '排除成员'))
            elif item in _KIND_TO_INDEX:
                raise ValueError(f'正式评审缺少排除成员 {item} 的连接信息，无法确认其家族')
            else:
                banned_families.add(item.casefold())
    else:
        excluded_kinds.update(exclude_items)

    if target:
        _require(scoped,'请先采用按型号分工')
        matches=[i for i,k in enumerate(KINDS) if target in connections.get(k,{}).get('models',{})
                 and target in team['catalog'][i]]
        _require(len(matches)==1,'点名型号无唯一来源，不换人')
        _require(pinned_idx in (None,matches[0]),'原单与点名不一致')
        pinned_idx=matches[0]
    if pinned_idx is not None:
        raw_candidates = [pinned_idx]
        target_label = '固定原人'
    elif is_formal_review and team['review'] >= 0:
        raw_candidates = [team['review']]
        target_label = '固定评审'
    elif is_formal_review:
        raw_candidates = list(range(len(KINDS)))
        target_label = '首选'
    else:
        raw_candidates = list(team['order'])
        order_set = set(team['order'])
        raw_candidates.extend(i for i in range(len(KINDS)) if i not in order_set)
        target_label = '首选'

    usable: list[tuple[str, dict[str, Any], str, str]] = []
    reasons: list[str] = []
    role_name = '正式评审' if is_formal_review else '执行'

    for idx in raw_candidates:
        kind = KINDS[idx]
        if idx == lead_idx and not scoped:
            reasons.append(f'{kind}：为当前主导，已排除')
            continue
        if not team['enabled'][idx]:
            reasons.append(f'{kind}：未启用')
            continue
        if not (discussion and scoped) and not team['roles'][idx][role_idx]:
            reasons.append(f'{kind}：未开启{role_name}岗位')
            continue
        if is_formal_review and team['audits'][idx] == 1:
            reasons.append(f'{kind}：仅限轻审，不能参加正式评审')
            continue
        if kind in excluded_kinds:
            reasons.append(f'{kind}：在排除范围内')
            continue

        conn = connections.get(kind)
        if conn is None:
            reasons.append(f'{kind}：缺少连接（来源不可用）')
            continue

        model_name, effort = _resolve_preset(team, idx, slot)
        if scoped and is_formal_review and not target:
            # Inspect every adopted model in the approved connection before moving on.
            from onboarding import family as identify_family
            choices=[]
            for name in team['catalog'][idx]:
                if posts.self_target(team,idx,name) or not posts.allows(team,idx,name,posts.REVIEW):
                    continue
                fam=identify_family(name)
                if not fam or conn.get('family') not in (None,'unknown',fam):
                    continue
                if _family(fam) in {_family(v) for v in banned_families}:
                    continue
                if _check_model_effort(kind,conn,name,effort) is None:
                    choices.append(name)
            if not choices:
                reasons.append(f'{kind}：没有同时满足岗位、家族回避和档位的型号')
                continue
            model_name=min(choices,key=lambda name:(name!=model_name,name))
        if scoped and not is_formal_review and not target:
            choices=[name for name in team['catalog'][idx] if not posts.self_target(team,idx,name)
                     and posts.allows(team,idx,name,posts.BOT if discussion else posts.WORK)
                     and _check_model_effort(kind,conn,name,effort) is None]
            if choices:
                model_name=min(choices,key=lambda name:(name!=model_name,name))
        if target:model_name=target
        if scoped:
            if posts.self_target(team,idx,model_name) or not posts.allows(team,idx,model_name,posts.BOT if discussion else role_idx):
                reasons.append(f'{kind}：型号无对应岗位或为本次主导')
                continue
            from onboarding import family as actual_family
            known=actual_family(model_name)
            if known and conn.get('family') not in (None,'unknown',known):
                reasons.append(f'{kind}：型号与登记家族冲突')
                continue
            conn=dict(conn,family=known or 'unknown')
        if is_formal_review:
            family = _norm_family(conn.get('family'))
            if not family or family=='unknown':
                reasons.append(f'{kind}：家族未知，正式评审禁用')
                continue
            if _family(family) in {_family(v) for v in banned_families}:
                reasons.append(f'{kind}：属于回避家族，正式评审禁用')
                continue

        support_err = _check_model_effort(kind, conn, model_name, effort)
        if support_err is not None:
            reasons.append(support_err)
            continue

        usable.append((kind, conn, model_name, effort))

    if not usable:
        detail = '；'.join(reasons) if reasons else '无合格候选成员'
        prefix = f'{target_label}不可用（禁止自动切换）：' if target_label != '首选' else '无法选派可用成员：'
        raise ValueError(f'{prefix}{detail}')

    if not team['flags'][3]:
        kind, conn, model_name, effort = usable[0]
        err = _exhausted_reason(kind, conn, exhausted_sources)
        if err is not None:
            if target_label == '首选':
                raise ValueError(f'首选 {err}；智能额度已关闭，不自动改派')
            raise ValueError(f'{target_label} {err}，禁止自动改派')
        return _build_result(kind, conn, model_name, effort)

    unknown_allowed: tuple[str, dict[str, Any], str, str] | None = None
    for item in usable:
        kind, conn, model_name, effort = item
        err = _exhausted_reason(kind, conn, exhausted_sources)
        if err is not None:
            reasons.append(err)
            continue
        if conn.get('remaining') is not None:
            return _build_result(kind, conn, model_name, effort)
        if conn.get('allow_unknown') is True:
            if unknown_allowed is None:
                unknown_allowed = item
        else:
            reasons.append(f'{kind}：余量未知且未明确允许')

    if unknown_allowed is not None:
        return _build_result(*unknown_allowed)

    detail = '；'.join(reasons) if reasons else '无可用候选成员'
    prefix = f'{target_label}不可用（禁止自动切换）：' if target_label != '首选' else '无法选派可用成员：'
    raise ValueError(f'{prefix}{detail}')
