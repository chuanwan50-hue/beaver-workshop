"""Pure-Python, IO-free dependency graph and row-ID checker for small text plans."""

from __future__ import annotations

from collections import deque
import heapq
import re

__all__ = ["build", "ready", "affected", "check_rows"]

_STEP_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_ROW_ID_RE = re.compile(r"[0-9]{2}")
_SPEC_KEYS = frozenset({"id", "ids", "needs", "category"})
_CATEGORIES = frozenset({"sort", "review", "merge"})
_COLLECTION_TYPES = (set, frozenset, list, tuple)


def _require(ok: bool, msg: str) -> None:
    if not ok:
        raise ValueError(msg)


def _parse_allowed(allowed) -> set[str]:
    _require(isinstance(allowed, _COLLECTION_TYPES), "准许编号集合必须是集合或序列")
    out: set[str] = set()
    for item in allowed:
        _require(
            isinstance(item, str) and _ROW_ID_RE.fullmatch(item) is not None,
            "准许编号必须是两位数字字符串",
        )
        out.add(str(item))
    _require(bool(out), "准许编号集合不能为空")
    return out


def _normalize_and_check_specs(
    specs, allowed_set: set[str] | None
) -> tuple[dict[str, dict], dict[str, list[str]]]:
    _require(isinstance(specs, list) and bool(specs), "步骤列表必须是非空列表")
    graph: dict[str, dict] = {}

    for raw in specs:
        _require(isinstance(raw, dict), "步骤定义必须是字典")
        unknown = [k for k in raw if k not in _SPEC_KEYS]
        _require(not unknown, "步骤包含未知字段")
        missing = [k for k in _SPEC_KEYS if k not in raw]
        _require(not missing, "步骤缺少必要字段")

        step_id = raw["id"]
        _require(
            isinstance(step_id, str) and _STEP_ID_RE.fullmatch(step_id) is not None,
            "步骤 id 必须是短英文数字、下划线或连字符",
        )
        s_id = str(step_id)
        _require(s_id not in graph, f"存在重复步骤: {s_id}")

        category = raw["category"]
        _require(
            isinstance(category, str) and category in _CATEGORIES,
            "步骤类别必须是 sort、review 或 merge",
        )
        s_cat = str(category)

        raw_ids = raw["ids"]
        _require(isinstance(raw_ids, list), "步骤 ids 必须是列表")
        ids: list[str] = []
        seen_ids: set[str] = set()
        for item in raw_ids:
            _require(
                isinstance(item, str) and _ROW_ID_RE.fullmatch(item) is not None,
                "步骤处理的编号必须是两位数字字符串",
            )
            s_item = str(item)
            _require(s_item not in seen_ids, f"步骤 {s_id} 包含重复编号: {s_item}")
            if allowed_set is not None:
                _require(s_item in allowed_set, f"步骤 {s_id} 包含越权编号: {s_item}")
            seen_ids.add(s_item)
            ids.append(s_item)

        raw_needs = raw["needs"]
        _require(isinstance(raw_needs, list), "步骤 needs 必须是列表")
        needs: list[str] = []
        seen_needs: set[str] = set()
        for dep in raw_needs:
            _require(
                isinstance(dep, str) and _STEP_ID_RE.fullmatch(dep) is not None,
                "依赖步骤 id 格式不合法",
            )
            s_dep = str(dep)
            if s_dep not in seen_needs:
                seen_needs.add(s_dep)
                needs.append(s_dep)

        if s_cat == "merge":
            _require(not ids, "merge 步骤的 ids 必须为空")
            _require(bool(needs), "merge 步骤必须有依赖")
        else:
            _require(bool(ids), "非 merge 步骤必须指定处理编号")

        graph[s_id] = {
            "id": s_id,
            "ids": ids,
            "needs": needs,
            "category": s_cat,
        }

    children: dict[str, list[str]] = {sid: [] for sid in graph}
    in_deg: dict[str, int] = {}
    for sid, spec in graph.items():
        for dep in spec["needs"]:
            _require(dep in graph, f"步骤 {sid} 引用了无效依赖: {dep}")
            children[dep].append(sid)
        in_deg[sid] = len(spec["needs"])

    queue = deque(sid for sid, deg in in_deg.items() if deg == 0)
    ancestors: dict[str, set[str]] = {sid: set() for sid in graph}
    visited = 0
    while queue:
        u = queue.popleft()
        visited += 1
        u_anc = ancestors[u]
        for v in children[u]:
            ancestors[v].add(u)
            ancestors[v].update(u_anc)
            in_deg[v] -= 1
            if in_deg[v] == 0:
                queue.append(v)
    _require(visited == len(graph), "步骤依赖存在循环")

    items = list(graph.values())
    id_sets = {s["id"]: set(s["ids"]) for s in items}
    for idx, left in enumerate(items):
        if not left["ids"]:
            continue
        lid = left["id"]
        lcat = left["category"]
        lset = id_sets[lid]
        lanc = ancestors[lid]
        for right in items[idx + 1 :]:
            if right["category"] != lcat or not right["ids"]:
                continue
            rid = right["id"]
            if lid in ancestors[rid] or rid in lanc:
                continue
            _require(
                lset.isdisjoint(id_sets[rid]),
                f"同类步骤 {lid} 与 {rid} 彼此不依赖但处理了重叠编号",
            )

    return graph, children


def _inspect_graph(graph) -> tuple[dict[str, dict], dict[str, list[str]]]:
    _require(isinstance(graph, dict) and bool(graph), "依赖图必须是非空字典")
    specs: list[dict] = []
    for key, spec in graph.items():
        _require(isinstance(key, str) and isinstance(spec, dict), "依赖图条目格式不合法")
        _require(spec.get("id") == key, "依赖图步骤键与内部 id 不一致")
        specs.append(spec)
    return _normalize_and_check_specs(specs, allowed_set=None)


def build(specs, allowed) -> dict[str, dict]:
    """Validate and normalize plan step specs into an id-keyed JSON-ready graph."""
    allowed_set = _parse_allowed(allowed)
    graph, _ = _normalize_and_check_specs(specs, allowed_set)
    return graph


def ready(graph, accepted) -> list[str]:
    """Return unaccepted step ids whose dependencies are all accepted, in declared order."""
    norm_graph, _ = _inspect_graph(graph)
    _require(isinstance(accepted, _COLLECTION_TYPES), "已通过步骤集合必须是集合或序列")
    accepted_set: set[str] = set()
    for item in accepted:
        _require(
            isinstance(item, str) and item in norm_graph,
            "已通过集合包含无效或未知步骤 id",
        )
        accepted_set.add(item)
    return [
        sid
        for sid, spec in norm_graph.items()
        if sid not in accepted_set and all(dep in accepted_set for dep in spec["needs"])
    ]


def affected(graph, changed) -> list[str]:
    """Return changed step(s) and all transitive downstream step ids in stable order."""
    norm_graph, children = _inspect_graph(graph)
    seeds: set[str] = set()
    if isinstance(changed, str):
        _require(changed in norm_graph, "修订步骤 id 不在依赖图中")
        seeds.add(changed)
    elif isinstance(changed, _COLLECTION_TYPES):
        for item in changed:
            _require(
                isinstance(item, str) and item in norm_graph,
                "修订步骤集合包含无效或未知步骤 id",
            )
            seeds.add(item)
    else:
        raise ValueError("修订步骤必须是步骤 id 或步骤集合")

    if not seeds:
        return []

    hit = set(seeds)
    queue = deque(seeds)
    while queue:
        cur = queue.popleft()
        for nxt in children[cur]:
            if nxt not in hit:
                hit.add(nxt)
                queue.append(nxt)

    order = {sid: idx for idx, sid in enumerate(norm_graph)}
    sub_indeg = {
        sid: sum(1 for dep in norm_graph[sid]["needs"] if dep in hit) for sid in hit
    }
    heap = [order[sid] for sid, deg in sub_indeg.items() if deg == 0]
    heapq.heapify(heap)
    by_idx = list(norm_graph.keys())
    result: list[str] = []
    while heap:
        sid = by_idx[heapq.heappop(heap)]
        result.append(sid)
        for nxt in children[sid]:
            if nxt in sub_indeg:
                sub_indeg[nxt] -= 1
                if sub_indeg[nxt] == 0:
                    heapq.heappush(heap, order[nxt])
    return result


def check_rows(expected, rows) -> dict:
    """Verify returned (id, text) rows against expected 2-digit ids without leaking text."""
    _require(isinstance(expected, list) and bool(expected), "期望编号列表必须是非空列表")
    exp_list: list[str] = []
    exp_set: set[str] = set()
    for item in expected:
        _require(
            isinstance(item, str) and _ROW_ID_RE.fullmatch(item) is not None,
            "期望编号必须是两位数字字符串",
        )
        s_item = str(item)
        _require(s_item not in exp_set, f"期望编号列表包含重复项: {s_item}")
        exp_set.add(s_item)
        exp_list.append(s_item)

    if not isinstance(rows, list):
        return {
            "ok": False,
            "missing": list(exp_list),
            "duplicate": [],
            "extra": [],
            "invalid": True,
        }

    counts: dict[str, int] = {}
    invalid = False
    for row in rows:
        if not isinstance(row, dict):
            invalid = True
            continue
        rid = row.get("id")
        valid_id = isinstance(rid, str) and _ROW_ID_RE.fullmatch(rid) is not None
        if valid_id:
            s_rid = str(rid)
            counts[s_rid] = counts.get(s_rid, 0) + 1
        text = row.get("text")
        valid_row = (
            len(row) == 2
            and "id" in row
            and "text" in row
            and valid_id
            and isinstance(text, str)
            and bool(text.strip())
        )
        if not valid_row:
            invalid = True

    missing = [eid for eid in exp_list if eid not in counts]
    duplicate = [rid for rid, count in counts.items() if count > 1]
    extra = [rid for rid in counts if rid not in exp_set]
    ok = not (missing or duplicate or extra or invalid)
    return {
        "ok": ok,
        "missing": missing,
        "duplicate": duplicate,
        "extra": extra,
        "invalid": invalid,
    }
