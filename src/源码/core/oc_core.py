"""Isolated OpenCode core adapter using legion.store and coordination.register/handle."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import coordination as C  # noqa: E402
import global_link as G  # noqa: E402
import legion as L  # noqa: E402

__all__ = ["Core", "DEFAULT_SCOPE"]

SESSION_MODEL = "workbuddy/deepseek-v4.1-flash"

DEFAULT_SCOPE = {
    "other": False,
    "mode": "split",
    "sort": "workshop",
    "review": "local",
    "only": "workshop",
    "parts": 1,
    "parallel": 1,
    "calls": 1,
    "repair": False,
    "extend": False,
}

_REQUIRED_EVENT_FIELDS = ("sid", "turn", "source", "model", "cid", "name", "args", "project", "grant")
_STEP_FIELDS = frozenset({"plan", "action", "rev", "step", "receipt", "evidence"})
_EXTERNAL_STATES = frozenset({"sent", "declined", "unsent", "pending"})


def _locate_opencode_binary(r: Path) -> Path:
    bundled=HERE.parents[1]/'宿主/bin/opencode' if HERE.parent.name=='源码' else HERE.parent/'原窗套件/宿主/bin/opencode'
    if bundled.is_file() and not bundled.is_symlink():return bundled.resolve()
    raise ValueError("未找到随包 OpenCode 1.19.6 二进制文件")


def _check_project(raw_project) -> str:
    L.require(isinstance(raw_project, str) and bool(raw_project.strip()), "请提供宿主真实项目路径。")
    p = Path(raw_project)
    L.require(p.is_absolute() and not p.is_symlink(), "宿主项目路径须为非符号链接绝对路径。")
    return str(p.resolve())


def _check_event(e, expected_name: str) -> str:
    L.require(isinstance(e, dict), "事件参数须为字典。")
    L.require(set(_REQUIRED_EVENT_FIELDS).issubset(e.keys()), "事件缺少必要身份或授权字段。")
    for field in ("sid", "turn", "source", "model", "cid", "name", "project", "grant"):
        val = e[field]
        L.require(isinstance(val, str) and bool(val.strip()), f"事件字段 {field} 须为非空字符串。")
    L.require(e["name"] == expected_name, "工具名称与调用入口不匹配。")
    L.require(e["model"] == SESSION_MODEL, "当前仅核准本场请求型号 workbuddy/deepseek-v4.1-flash。")
    project_canon = _check_project(e["project"])
    args = e["args"]
    L.require(isinstance(args, dict), "工具参数 args 须为字典。")
    if expected_name == "team_guide":
        L.require(args == {}, "team_guide 不接受额外参数。")
    else:
        L.require(
            set(args.keys()) == _STEP_FIELDS and all(isinstance(v, str) for v in args.values()),
            "team_steps 须严格包含六个字符串参数。",
        )
    return project_canon


def _check_rows(rows) -> list[str]:
    L.require(isinstance(rows, list) and 0 < len(rows) <= 99, "材料列表须为 1 到 99 条记录。")
    seen_ids = set()
    shared_ids = []
    for item in rows:
        L.require(
            isinstance(item, dict)
            and {"id", "text", "share"}.issubset(item.keys())
            and isinstance(item["id"], str)
            and re.fullmatch(r"[0-9]{2}", item["id"]) is not None
            and isinstance(item["text"], str)
            and type(item["share"]) is bool,
            "材料记录须包含两位数字 id、字符串 text 与布尔值 share。",
        )
        rid = item["id"]
        L.require(rid not in seen_ids, "材料编号不能重复。")
        seen_ids.add(rid)
        if item["share"] is True:
            L.check_text(item["text"], "编号文字", 2000)
            shared_ids.append(rid)
    L.require(bool(shared_ids), "没有获准交接的编号材料。")
    return shared_ids


def _owner_id(root: Path, sid: str, project_canon: str) -> str:
    return L.digest(json.dumps(["opencode-1.19.6", str(root), sid, project_canon], ensure_ascii=False))


def _consume_call_id(d: dict, sid: str, cid: str) -> None:
    token = L.digest(json.dumps([sid, cid], ensure_ascii=False))
    used = d.setdefault("usedCallIds", [])
    L.require(token not in used, "工具调用号重复，已拒绝重放。")
    used.append(token)
    if len(used) > 2048:
        del used[:-2048]


class Core:
    """Isolated single-trial workshop core backed by legion.store and coordination."""

    DEFAULT_SCOPE = dict(DEFAULT_SCOPE)

    def __init__(self, r, receiver=None):
        L.require(not os.getenv("LEGION_WORKER") and not os.getenv("LEGION_LAUNCH"), "受限子会话不能初始化核心。")
        L.require(isinstance(r, (str, os.PathLike)), "单场路径 r 无效。")
        raw_r = Path(r)
        L.require(raw_r.is_absolute() and not raw_r.is_symlink(), "单场路径 r 须为非符号链接绝对路径。")
        raw_r.mkdir(parents=True, exist_ok=True)
        self.r = raw_r.resolve()
        L.require(receiver is None or callable(receiver), "receiver 须为可调用函数。")

        env_home = os.getenv("LEGION_HOME", "").strip()
        chosen_home = None
        if env_home:
            cand = Path(env_home)
            if cand.is_absolute() and not cand.is_symlink():
                resolved_cand = cand.resolve()
                if resolved_cand.is_relative_to(self.r) and resolved_cand != self.r:
                    chosen_home = resolved_cand
        self.legion_home = chosen_home or (self.r / "workshop")
        L.require(not self.legion_home.is_symlink(), "账本目录不能是符号链接。")

        self.oc_bin = _locate_opencode_binary(self.r)
        with L.use_home(self.legion_home):
            L.init_isolated_opencode(self.r, self.oc_bin, receiver)

    def _check_caller(self) -> None:
        L.require(not os.getenv("LEGION_WORKER") and not os.getenv("LEGION_LAUNCH"), "执行端或受管子会话不能操作核心。")

    def status(self) -> dict:
        with L.use_home(self.legion_home), L.store() as d:
            link = d.get("globalLink", {})
            coord = link.get("coord")
            has_scope = isinstance(coord, dict) and bool(coord)
            enabled = bool(has_scope and G.direct_work(link) and G._valid(L, d, link))
            grant = L.digest(link["grant"]) if enabled and link.get("grant") else ""
            scope_out = dict(coord) if has_scope else {}

            flows = d.get("flows", {})
            jobs_out = []
            for j in d["jobs"]:
                plan_id = j.get("flow", "")
                flow = flows.get(plan_id, {})
                att = next((a for a in flow.get("attempts", []) if a.get("job") == j["id"]), {})
                ph = L.workshop.phase(j)
                if flow.get("withdrawn") and ph == "待验收":
                    ph = "已撤权"
                jobs_out.append(
                    {
                        "id": j["id"],
                        "plan": plan_id,
                        "sid": flow.get("nativeSid", ""),
                        "turn": att.get("turn") or flow.get("lastTurn", ""),
                        "phase": ph,
                        "receipt": j.get("receipt", ""),
                        "ids": list(att.get("ids", [])),
                        "destination": j.get("destination"),
                    }
                )

            pending = sum(1 for item in jobs_out if item["phase"] in ("待验收", "待核查"))
            inflight = sum(1 for j in d["jobs"] if j["status"] in ("运行中", "取消中"))
            tickets = len(d["tickets"])
            return {
                "enabled": enabled,
                "grant": grant,
                "scope": scope_out,
                "destination": link.get("destination"),
                "jobs": jobs_out,
                "pending": pending,
                "inflight": inflight,
                "tickets": tickets,
            }

    def confirm(self, scope=None) -> dict:
        self._check_caller()
        raw_scope = dict(DEFAULT_SCOPE) if scope is None else scope
        validated_scope = C.scope(raw_scope)
        with L.use_home(self.legion_home), L.store() as d:
            L.require(L.isolated_opencode_ready(d), "隔离 OpenCode 宿主或模拟执行成员未就绪。")
            L.require(not d["paused"] and not d.get("batch"), "请先恢复派单并等待配置完成。")
            L.require(not d.get("chatLink", {}).get("block"), "先断开旧项目入口，旧授权不会自动扩大。")
            old = d.get("globalLink", {})
            if old.get("on") and old.get("coord") and G.direct_work(old) and G._valid(L, d, old):
                C.enable(L, d, validated_scope)
                d.pop("globalReads", None)
                for plan in d.get("flows", {}).values():
                    if plan["grant"] == old["grant"] and plan["epoch"] == d["leadEpoch"] and not plan.get("withdrawn"):
                        plan["scopeVersion"] = old["scopeVersion"]
                        plan["limit"] = min(plan.get("limit", old["coord"]["calls"]), old["coord"]["calls"])
            else:
                L.require(not any(L.busy(j) for j in d["jobs"]), "请先等原工单收尾。")
                d.pop("globalReads", None)
                d["globalLink"] = {
                    "on": True,
                    "enabled": True,
                    "isolatedMode": "opencode",
                    "isolatedRoot": str(self.r),
                    "key": L.uid(),
                    "grant": L.uid(),
                    "scope": G._scope(L, d),
                    "roles": L.setup_flow.active(d),
                    "epoch": d.get("leadEpoch"),
                    "seen": False,
                    "routine": True,
                    "toolGrant": True,
                    "limit": "",
                }
                C.enable(L, d, validated_scope)
                L.require(G._valid(L, d, d["globalLink"]), "启用后状态核查未通过，已取消启用。")
        return self.status()

    def off(self) -> dict:
        self._check_caller()
        with L.use_home(self.legion_home), L.store() as d:
            link = d.get("globalLink", {})
            old_grant = link.get("grant", "")
            link["on"] = False
            link["enabled"] = False
            d.pop("extensionScope", None)
            d.pop("globalReads", None)
            d["tickets"] = [t for t in d["tickets"] if not t.get("globalOwner")]
            for p in d.get("flows", {}).values():
                if not old_grant or p.get("grant") == old_grant:
                    p["withdrawn"] = True
            for j in d["jobs"]:
                if j.get("globalOwner") and j["status"] == "运行中" and j.get("releasedAt"):
                    j["status"] = "取消中"
        return self.status()

    def retain_until(self, plan, deadline):
        """Local controller only. No destructive operation on a live or unresolved plan."""
        import math
        self._check_caller()
        L.require(type(deadline) in (int,float) and math.isfinite(deadline),"保留期限无效")
        with L.use_home(self.legion_home), L.store() as d:
            f=d["flows"][plan]
            L.require(bool(f.get("nativeSid")) and bool(f.get('delivered')),"仅能处理已完成的本机隔离单")
            f["retainUntil"]=min(deadline,f.get("retainUntil",deadline))

    def project_policy(self, project, *, send=True, isolated=True, cost_unknown=False, allow_unknown=False, hard_limit=False):
        """Host-only trial control. Never accepted from model tool arguments."""
        self._check_caller()
        cfg=dict(send=send,isolated=isolated,costUnknown=cost_unknown,allowUnknown=allow_unknown,hardLimit=hard_limit)
        L.require(all(type(v) is bool for v in cfg.values()),"无效的范围")
        project_key=L.digest(_check_project(os.fspath(project)))
        with L.use_home(self.legion_home), L.store() as d:
            d.setdefault('projectPolicy',{})[project_key]=cfg
            for f in d.get('flows',{}).values():
                if f['project']==project_key:
                    f['stopped']=True
                    for stamp in f.get('stampTurns',{}):
                        d.get('globalReads',{}).pop(stamp,None)

    def guide(self, e, rows, external=None, *, category="sort") -> dict:
        self._check_caller()
        project_canon = _check_event(e, "team_guide")
        L.require(external is None or external in _EXTERNAL_STATES, "旧工具状态 external 无效。")
        L.require(category in ("sort","review"), "不支持此项分工")
        shared_ids = _check_rows(rows)
        specs = [
            {"id": "single", "ids": shared_ids, "needs": [], "category": category},
            {"id": "merge", "ids": [], "needs": ["single"], "category": "merge"},
        ]
        ext_arg = None if external is None else {"single": external}
        records = [{"id": r["id"], "text": r["text"], "share": r["share"]} for r in rows]

        with L.use_home(self.legion_home), L.store() as d:
            link = d.get("globalLink", {})
            L.require(
                link.get("on") and link.get("coord") and G.direct_work(link) and G._valid(L, d, link, collecting=True),
                "尚未在面板确认启用协作，或当前许可已撤销。",
            )
            L.require(e["grant"] == L.digest(link["grant"]), "授权摘要不匹配或已过期。")
            L.require(G.tools_ready(link), G.NOT_READY)
            _consume_call_id(d, e["sid"], e["cid"])

            owner = _owner_id(self.r, e["sid"], project_canon)
            L.require(L.digest(json.dumps([owner,e["source"]])) not in d.get('clearedSources',{}),"原件已清，无法复核。")
            event_key = L.digest(json.dumps(["source", link["grant"], e["source"]], ensure_ascii=False))
            cap = {
                "version": "opencode-1.19.6-isolated",
                "brief": True,
                "tools": True,
                "isolated": True,
                "wake": False,
            }
            plan_id = C.register(
                L,
                d,
                owner,
                e["model"],
                project_canon,
                event_key,
                records,
                specs,
                external=ext_arg,
                capability=cap,
            )
            p = d["flows"][plan_id]
            L.require(
                p.setdefault("nativeSid", e["sid"]) == e["sid"]
                and p.setdefault("nativeProject", project_canon) == project_canon
                and p.setdefault("nativeSource", e["source"]) == e["source"],
                "原单会话、项目或材料来源冲突。",
            )
            p['blockedRepeat']=any(f.get('withdrawn') and f['owner']==owner
                and f.get('nativeSource')==e['source']
                and any(a.get('state')=='sent' and (not a.get('ids') or set(a['ids']).intersection(p['rows']))
                        for a in f['attempts']) for f in d['flows'].values())
            stamp = L.digest(owner + e["turn"])
            p.setdefault("stampTurns", {})[stamp] = e["turn"]
            p["lastTurn"] = e["turn"]
            link["seen"] = True

            reads = d.setdefault("globalReads", {})
            reads[stamp] = [d["rev"], link["grant"], e["model"]]
            if len(reads) > 128:
                del reads[next(iter(reads))]

            can_send = bool(
                G.direct_work(link)
                and G.tools_ready(link)
                and G._valid(L, d, link)
                and C.can_send(L, d, p)
            )
            return {"plan": plan_id, "rev": str(d["rev"]), "canSend": can_send}

    def steps(self, e) -> dict:
        self._check_caller()
        project_canon = _check_event(e, "team_steps")
        args = dict(e["args"])
        op = args["action"]
        collecting = op in ("read", "stop", "pause")
        owner = _owner_id(self.r, e["sid"], project_canon)
        stamp = L.digest(owner + e["turn"])

        with L.use_home(self.legion_home), L.store() as d:
            link = d.get("globalLink", {})
            L.require(
                link.get("on")
                and link.get("coord")
                and G.direct_work(link)
                and G._valid(L, d, link, collecting=collecting),
                "尚未在面板确认启用协作，或当前许可已撤销。",
            )
            L.require(e["grant"] == L.digest(link["grant"]), "授权摘要不匹配或已过期。")
            key = link["key"]
            _consume_call_id(d, e["sid"], e["cid"])
            p = C.owned(L, d, link, owner, e["model"], args["plan"])
            L.require(
                p.get("nativeSid") == e["sid"]
                and p.get("nativeProject") == project_canon
                and p.get("nativeSource") == e["source"],
                "仅限原聊天、原项目与原材料消息核对本单。",
            )
            p.setdefault("stampTurns", {})[stamp] = e["turn"]
            p["lastTurn"] = e["turn"]
            if op == "run" and link.get("destination"):
                p.setdefault("runCalls", {})[stamp] = e["cid"]

        with L.use_home(self.legion_home):
            snap = C.handle(L, key, owner, e["turn"], e["model"], e["cid"], args)

        with L.use_home(self.legion_home), L.store() as d:
            link = d.get("globalLink", {})
            L.require(
                link.get("on") and e["grant"] == L.digest(link.get("grant", "")),
                "协作许可已撤销，未交回本轮结果。",
            )
        return snap

    def reference(self, proof, grant, plan, *, original=False, evidence=False):
        """Check the delivered version without issuing a tool or creating a plan."""
        import time
        self._check_caller()
        project = _check_project(proof['project'])
        owner = _owner_id(self.r, proof['sid'], project)
        with L.use_home(self.legion_home), L.store() as d:
            link = d['globalLink']
            L.require(G._valid(L, d, link, collecting=True) and grant == L.digest(link['grant']), '原授权已失效')
            p = C.owned(L, d, link, owner, proof['model'], plan)
            C.check_project(d, L.digest(project))
            L.require((p['nativeSid'], p['nativeProject'], p['nativeSource']) ==
                      (proof['sid'], project, proof['source']), '原单归属不符')
            L.require(not p['stopped'] and p['scopeVersion'] == link['scopeVersion']
                      and (not p['deadline'] or p['deadline'] > time.time()), '原单已停或范围变化')
            delivery = p.get('delivered')
            a = p['accepted'].get('single')
            L.require(delivery and delivery['version'] == p['revision'] and a
                      and delivery['sources']['single'] == a and a['rule'] == d['rev']
                      and a['job'] == p['current']['single'] and a['version'] == p['versions']['single'],
                      '当前版本尚未交付')
            if not original and not evidence:
                return dict(plan=plan, rev=str(d['rev']))
            job, rows, check = C.inspect(L, d, p, 'single')
            L.require(check['ok'] and job['receipt'] == a['receipt'] and job['flow'] == plan
                      and sorted(rows, key=lambda row: row['id']) == delivery['rows']['single'], '原件与交付不符')
            if evidence:
                L.require(job.get('decision') == 'accept' and job.get('evidence'), '无已验收依据')
                return job['evidence']
            return job['answer']
