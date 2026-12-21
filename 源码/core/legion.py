"""河狸工坊：JSON in, JSON out. The SQLite lock never spans inference."""

import argparse, contextlib, contextvars, hashlib, json, os, re, sqlite3, sys, threading, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clients, quota, setup_flow, workshop

_ACTIVE_HOME = contextvars.ContextVar("_ACTIVE_HOME", default=None)
_ISOLATED_LOCK = threading.Lock()
_ISOLATED_RECEIVERS = {}


@contextlib.contextmanager
def use_home(path):
    token = _ACTIVE_HOME.set(Path(path))
    try:
        yield
    finally:
        _ACTIVE_HOME.reset(token)


def network():
    import providers

    return providers


def home():
    active_dir = _ACTIVE_HOME.get()
    if active_dir is not None:
        return Path(active_dir)
    base = (
        Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
        if os.name == "nt"
        else Path.home() / "Library/Application Support"
    )
    return Path(os.getenv("LEGION_HOME") or base / "LegionOpen")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def uid():
    return uuid.uuid4().hex


def family(model):
    s = model.lower().removeprefix("custom-local:").split("/")[-1]
    for f, rx in [
        ("gpt", "gpt|o[134]|codex"),
        ("claude", "claude"),
        ("gemini", "gemini"),
        ("glm", "glm|zhipu"),
        ("deepseek", "deepseek"),
        ("kimi", "kimi|moonshot"),
        ("qwen", "qwen"),
        ("grok", "grok"),
        ("minimax", "minimax"),
    ]:
        if re.match(r"^(?:" + rx + r")(?:[0-9_.:-]|$)", s):
            return f
    return "unknown"


def check_text(value, label, maximum=150):
    require(
        isinstance(value, str)
        and 0 < len(value.strip()) <= maximum
        and not any(ord(c) < 32 for c in value),
        label + "为空、过长或包含控制字符",
    )
    return value.strip()


def by(d, group, key):
    for x in d[group]:
        if x["id"] == key:
            return x
    raise ValueError("没有找到该成员、来源或任务，请刷新")


def visible(d, role):
    return [m for m in d["members"] if m["enabled"] and role in m["roles"]]


def bind_lead(d, launch=None, codex_sig=""):
    d.pop("leadLaunch", None)
    d.pop("leadRead", None)
    d.pop("codexLeadSig", None)
    d.pop("leadMode", None)
    d["leadEpoch"] = d.get("leadEpoch", 0) + 1
    if launch:
        d.update(leadLaunch=launch, leadMode="cli")
    elif codex_sig:
        d.update(leadMode="desktop", codexLeadSig=codex_sig)


def codex_lead_ready(d, member):
    source = by(d, "sources", member["source"])
    return (not clients.WIN and source["kind"] == "codex" and not member.get("fault") and quota.remaining(source) != 0
            and d.get("codexLeadSig") == setup_flow.fingerprint("codex", source["endpoint"]))


def desktop_ready(d, member):
    return d.get("leadMode") == "desktop" and not d.get("leadLaunch") and codex_lead_ready(d, member)


def _worker_model(source):
    dest = source.get("destination")
    if dest is None:
        return "localfixture/worker"  # In-process row callback, without a wire.
    require(isinstance(dest, dict) and set(dest) == {"url", "model"}
            and isinstance(dest["model"], str) and bool(dest["model"].strip()),
            "未指定接收连接或请求型号")
    from offline_wire import _parse_port
    _parse_port(dest["url"])
    return dest["model"]


def isolated_opencode_ready(d):
    if clients.WIN or d.get("leadMode") != "opencode_isolated" or d.get("leadLaunch"):
        return False
    iso = d.get("isolatedOpenCode")
    if not isinstance(iso, dict):
        return False
    try:
        root = Path(iso["root"])
        host_ep = Path(iso["hostEndpoint"])
        if (
            not root.is_absolute()
            or root.is_symlink()
            or not root.is_dir()
            or not host_ep.is_absolute()
            or host_ep.is_symlink()
            or not host_ep.is_file()
            or not os.access(host_ep, os.X_OK)
            or host_ep.name != "opencode"
        ):
            return False
        root_resolved = root.resolve()
        cur_home = home().resolve()
        if not cur_home.is_relative_to(root_resolved) or cur_home == root_resolved:
            return False
        if setup_flow.fingerprint("opencode", str(host_ep)) != iso.get("hostSig"):
            return False
        if d.get("lead") != iso.get("leadMember") or d.get("prefer") != iso.get("workerMember") or d["lead"] == d["prefer"]:
            return False
        lead = by(d, "members", d["lead"])
        lead_src = by(d, "sources", lead["source"])
        worker = by(d, "members", d["prefer"])
        work_src = by(d, "sources", worker["source"])
        expected_model = _worker_model(work_src)
    except (KeyError, ValueError, OSError):
        return False
    return bool(
        lead_src["id"] == iso.get("leadSource")
        and lead_src["kind"] == "opencode"
        and lead_src["endpoint"] == str(host_ep)
        and not lead_src.get("secret")
        and lead["model"] == "workbuddy/deepseek-v4.1-flash"
        and lead["enabled"] is True
        and "lead" in lead["roles"]
        and not lead.get("fault")
        and work_src["id"] == iso.get("workerSource")
        and work_src["kind"] == "local_sim"
        and work_src["endpoint"] == str(root_resolved)
        and work_src.get("isolatedSim") is True
        and not work_src.get("secret")
        and not work_src.get("refreshBlocked")
        and worker["model"] == expected_model
        and work_src.get("destination") == iso.get("destination")
        and worker["enabled"] is True
        and "work" in worker["roles"]
    )


def init_isolated_opencode(root, host_endpoint, receiver=None):
    require(not clients.WIN, "当前隔离 OpenCode 模式仅支持 Mac")
    raw_root = Path(root)
    require(raw_root.is_absolute() and not raw_root.is_symlink(), "单场隔离根须为非符号链接绝对路径")
    root_dir = raw_root.resolve()
    require(root_dir.is_dir(), "单场隔离根目录不存在")
    daily_home = Path.home().resolve()
    require(root_dir != Path("/") and root_dir != daily_home, "禁止使用用户主目录作为隔离单场根")
    cur_home = home().resolve()
    require(cur_home.is_relative_to(root_dir) and cur_home != root_dir, "隔离账本目录必须位于单场隔离根内部")
    ep_raw = Path(host_endpoint)
    require(
        ep_raw.is_absolute()
        and not ep_raw.is_symlink()
        and ep_raw.is_file()
        and os.access(ep_raw, os.X_OK)
        and ep_raw.name == "opencode",
        "请绑定项目既有真实 OpenCode 二进制",
    )
    ep = ep_raw.resolve()
    pkg_file = ep.parent.parent / "package.json"
    require(pkg_file.is_file() and not pkg_file.is_symlink(), "未找到 OpenCode 二进制版本清单")
    pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
    require(
        isinstance(pkg, dict) and pkg.get("version") == "1.19.6" and str(pkg.get("name", "")).startswith("opencode-"),
        "仅允许绑定项目既有 OpenCode 1.19.6 二进制",
    )
    require(receiver is None or callable(receiver), "模拟执行回调须为可调用对象")
    destination = dict(receiver.route) if hasattr(receiver, "send_text") else None
    if destination is not None:
        _worker_model({"destination": destination})
    def bind_receiver():
        if receiver is not None:
            with _ISOLATED_LOCK:
                _ISOLATED_RECEIVERS[str(root_dir)] = receiver
    with store() as d:
        host_sig = setup_flow.fingerprint("opencode", str(ep))
        sim_sig = setup_flow.fingerprint("local_sim", str(root_dir))
        require(bool(host_sig) and bool(sim_sig), "无法计算隔离宿主或模拟执行指纹")
        if "isolatedOpenCode" in d:
            iso = d["isolatedOpenCode"]
            require(
                isinstance(iso, dict) and iso.get("root") == str(root_dir) and iso.get("hostEndpoint") == str(ep),
                "该单场账本已绑定其他隔离根或宿主路径",
            )
            require(isolated_opencode_ready(d), "隔离账本既有成员或宿主校验未通过")
            require(receiver is None or iso.get("destination") == destination, "本场已采用其他连接，不能替换")
            bind_receiver()
            return dict(iso)
        require(
            not d["members"] and not d["sources"] and not d["jobs"] and not d.get("globalLink"),
            "禁止在已有正式成员或工单的账本上初始化隔离模拟",
        )
        now = time.time()
        lead_src = dict(
            id=str(uuid.uuid4()),
            name="OpenCode 1.19.6 · 本场指定主导",
            kind="opencode",
            endpoint=str(ep),
            limit=1,
            quota="现有套餐 · 扣减未知",
            checked=now,
            secret=False,
        )
        work_src = dict(
            id=str(uuid.uuid4()),
            name="本场指定执行",
            kind="local_sim",
            endpoint=str(root_dir),
            isolatedSim=True, destination=destination,
            limit=6,
            quota="现有套餐 · 扣减未知",
            checked=now,
            secret=False,
        )
        lead_member = dict(
            id=uid(),
            name="本场指定主导",
            model="workbuddy/deepseek-v4.1-flash",
            source=lead_src["id"],
            roles=["lead"],
            family="unknown",
            caps=["lead"],
            verified=False,
            enabled=True,
            lastProbe=now,
            probeSig=host_sig,
        )
        work_member = dict(
            id=uid(),
            name="本场指定执行",
            model=_worker_model(work_src),
            source=work_src["id"],
            roles=["work"],
            family="unknown",
            caps=["work"],
            verified=False,
            enabled=True,
            lastProbe=now,
            probeSig=sim_sig,
        )
        d["sources"].extend([lead_src, work_src])
        d["members"].extend([lead_member, work_member])
        iso = dict(
            root=str(root_dir),
            hostEndpoint=str(ep),
            hostVersion="1.19.6",
            hostSig=host_sig,
            leadSource=lead_src["id"],
            leadMember=lead_member["id"],
            workerSource=work_src["id"],
            workerMember=work_member["id"], destination=destination,
        )
        d["isolatedOpenCode"] = iso
        d.update(
            lead=lead_member["id"],
            prefer=work_member["id"],
            review="",
            leadMode="opencode_isolated",
            leadEpoch=d.get("leadEpoch", 0) + 1,
            lockedRoles=True,
            smartRoles={},
            locks=[True, True, False],
            policy="tested",
            selectionMeta=dict(
                basis="项目隔离模拟配置：真实 OpenCode 1.19.6 宿主搭配本场受限的主导与执行。",
                reasons=[
                    "本场指定主导 · OpenCode 1.19.6",
                    "本场指定执行 · 本机回环回调",
                    "暂不设评审 · 0元",
                ],
                policy="tested",
                profile="",
                ids=[lead_member["id"], work_member["id"], ""],
                locked=[True, True, False],
                adoptedAt=now,
            ),
        )
        require(isolated_opencode_ready(d), "离线实操初始化自检未通过")
        bind_receiver()
        return dict(iso)


def check_native_release(root, plan, attempt, ticket):
    with _ISOLATED_LOCK:
        receiver = _ISOLATED_RECEIVERS.get(root)
    require(hasattr(receiver, "check_release"), "无法核对当前原生回合")
    receiver.check_release(plan, attempt, ticket)


def _call_isolated_sim(source, member, msg, *, before_send=None):
    require(not clients.WIN and source.get("kind") == "local_sim" and source.get("isolatedSim") is True, "非隔离模拟执行来源")
    root_key = str(Path(source["endpoint"]).resolve())
    with _ISOLATED_LOCK:
        receiver = _ISOLATED_RECEIVERS.get(root_key)
    require(callable(receiver), "当前进程未绑定本机模拟执行回调")
    if source.get("destination") is not None:
        # Use the approved snapshot, never a second lookup of the live URL.
        dest = dict(source["destination"])
        require(member["model"] == dest["model"] and hasattr(receiver, "send_text")
                and before_send is not None, "实际通道与工单不符")
        reply = receiver.send_text(msg, dest, before_send)
        return dict(answer=reply["answer"],served="",receiptId=reply.get("id",""))
    lines = msg.splitlines()
    require(bool(lines), "模拟执行任务正文为空")
    raw_rows = json.loads(lines[-1])
    require(
        isinstance(raw_rows, list)
        and bool(raw_rows)
        and all(
            isinstance(r, dict)
            and set(r) == {"id", "text"}
            and isinstance(r["id"], str)
            and isinstance(r["text"], str)
            for r in raw_rows
        ),
        "模拟执行输入条目格式无效",
    )
    outbound = [dict(id=r["id"], text=r["text"]) for r in raw_rows]
    if before_send is not None:
        before_send()
    returned = receiver(outbound)
    require(
        isinstance(returned, list)
        and all(
            isinstance(r, dict)
            and set(r) == {"id", "text"}
            and isinstance(r["id"], str)
            and isinstance(r["text"], str)
            for r in returned
        ),
        "模拟执行返回条目格式无效",
    )
    return dict(
        answer=json.dumps(returned, ensure_ascii=False),
        served=member["model"],
        receiptId="sim-" + uid(),
        usage={"input_tokens": 0, "output_tokens": 0},
    )


def expire_material(d, now):
    """Expire completed isolated text plans only. Keep a non-readable replay marker."""
    if not d.get('isolatedOpenCode'):return
    for key,f in list(d.get('flows',{}).items()):
        until=f.get('retainUntil')
        if until is None or until>now:continue
        jobs=[j for j in d['jobs'] if j.get('flow')==key]
        if any(j["id"] in d.get("sealedLegacyJobs", ()) for j in jobs):
            continue
        if any(busy(j) for j in jobs) or any(t.get('flow')==key for t in d['tickets']):
            f.update(withdrawn=True,stopped=True)
            continue
        ids={j['id'] for j in jobs}
        d['jobs']=[j for j in d['jobs'] if j['id'] not in ids]
        d.setdefault('clearedFlows',{})[key]='原件已清，无法复核'
        if f.get('nativeSource'):
            d.setdefault('clearedSources',{})[digest(json.dumps([f['owner'],f['nativeSource']]))]=True
        del d['flows'][key]


def expire(d):
    expire_material(d,time.time())
    if d["until"] and d["until"] <= time.time():
        d.update(prefer=d["previous"], previous="", days=0, until=0)
    for name, role in [
        ("lead", "lead"),
        ("prefer", "work"),
        ("review", "review"),
        ("previous", "work"),
    ]:
        if d[name] and d[name] not in [m["id"] for m in visible(d, role)]:
            d[name] = ""
            if name == "lead":
                bind_lead(d)
            if name == "prefer":
                d.update(previous="", days=0, until=0)
    now = time.time()
    d["tickets"] = [t for t in d["tickets"] if t["expires"] > now]
    for job in d["jobs"]:
        if job["status"] in ("运行中", "取消中") and now > job["deadline"]:
            job.update(
                status="待核查",
                answer="未收到完成回执。请核查实际结果后再决定是否重派。",
            )
    live = {"运行中", "取消中", "待核查"}
    referenced = {jid for j in d["jobs"] for jid in j.get("fromJobs", [])}
    referenced.update(d.get("sealedLegacyJobs", ()))
    d["jobs"] = [
        j
        for i, j in enumerate(d["jobs"])
        if i < 40
        or j["status"] in live
        or j.get("project") or j.get("flow")
        or j.get("retryOf")
        or j.get("retryJob")
        or j.get("replaces") or j.get("replacedBy") or j["id"] in referenced
        or workshop.phase(j) in ("待验收", "待返工", "待主导处理")
    ]


@contextlib.contextmanager
def store(*, with_db=False):
    root = home()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not (root / ".freeze").exists(), "切换未完成，禁止新建或写入")
    require(not (root / ".ready").exists() or (root / "legion.sqlite3").is_file(), "迁移库缺失，禁止新建")
    if (root/".ready").exists():
        import upgrade_v4
        upgrade_v4.verify_ready(root)
    db = sqlite3.connect(root / "legion.sqlite3", timeout=6, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        require(
            version == 4 or (version == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone()),
            "数据代次不兼容，请保留原库并先做隔离迁移",
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS team(id INTEGER PRIMARY KEY, body TEXT NOT NULL)"
        )
        row = db.execute("SELECT body FROM team WHERE id=1").fetchone()
        require(version == 0 or row is not None, "主记录缺失，不自动初始化")
        if row:
            d = json.loads(row[0])
        else:
            db.execute("PRAGMA user_version=4")
            d = dict(
                members=[],
                sources=[],
                lead="",
                prefer="",
                review="",
                previous="",
                days=0,
                until=0,
                jobs=[],
                tickets=[],
                panelBook=0,  # Only new teams default to the bundled handbook.
                rev=0,
            )
        d.setdefault("paused", False)
        d.setdefault("projects", [])
        if d.get("workshopVersion", 0) < 2:
            d["workshopVersion"] = 2
            if d.pop("leadLaunch", None):
                d["notice"] = "分工与历史已保留。请重新选择主导，加载本版协作指令。"
            d.pop("leadRead", None)
            d.pop("plan", None)
            d["tickets"].clear()
        setup_flow.recover(sys.modules[__name__], d)
        was = (d["prefer"], d["until"])
        expire(d)
        if was != (d["prefer"], d["until"]):
            setup_flow.invalidate(d)
        yield (d, db) if with_db else d
        body = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
        require(db.execute("pragma user_version").fetchone() == (4,), "写入时库代次已变")
        if not row or body != row[0]:
            db.execute("REPLACE INTO team VALUES (1,?)", (body,))
        db.commit()
    finally:
        db.close()


def endpoint(a):
    k = a.get("kind")
    if k in clients.TOOLS:
        return clients.executable(k, a.get("endpoint") or clients.search(k))
    require(k in ("openai", "ollama"), "不支持该来源")
    return network().validate(k, a.get("endpoint", "").strip())


def read_key(s):
    return network().vault_get(s["id"]) if s.get("secret") else ""


def discover(a):
    if a.get("source"):
        with store() as d:
            s = by(d, "sources", a["source"])
        k, p, key = s["kind"], s["endpoint"], read_key(s)
    else:
        k, p, key = a["kind"], endpoint(a), a.get("key", "")
    models = (
        clients.discover(k, p) if k in clients.TOOLS else network().discover(k, p, key)
    )
    return dict(
        models=sorted(
            set(m for m in models if isinstance(m, str) and 0 < len(m) < 181)
        )[:1500]
    )


def target(source, model):
    canonical = (
        model.removeprefix("custom-local:") if source["kind"] == "codebuddy" else model
    )
    return (source["id"], canonical)


def add(d, a):
    model = check_text(a.get("model"), "模型原名", 180)
    name = check_text((a.get("name") or "").strip() or model, "成员名", 180)
    key = a.get("key", "")
    if a.get("source"):
        s = by(d, "sources", a["source"])
        require(not key, "不能覆盖已有连接的密钥")
    else:
        p = endpoint(a)
        k = a["kind"]
        s = next(
            (s for s in d["sources"] if s["kind"] == k and s["endpoint"] == p), None
        )
        # A new credential gets a separate vault reference. Reuse requires source id.
        if s and k == "openai" and key:
            s = None
        if s and k == "openai" and s.get("secret"):
            raise ValueError("该地址已绑定账号，请选择已有连接或填写新凭据")
        if not s:
            title = (
                clients.TOOLS[k][0]
                if k in clients.TOOLS
                else ("Ollama" if k == "ollama" else "API")
                + " · "
                + p.split("://")[-1].split("/")[0]
            )
            s = dict(
                id=str(uuid.uuid4()),
                name=title,
                kind=k,
                endpoint=p,
                limit=limit(a.get("limit", 3)),
                quota="未知",
                secret=bool(key),
            )
            require(not key or k == "openai", "只有兼容接口需要填写密钥")
            if k == "openai":
                existing = {r["name"] for r in d["sources"]}
                index = 2
                while s["name"] in existing:
                    s["name"] = f"{title} · 账号 {index}"
                    index += 1
            d["sources"].append(s)
            if key:
                network().vault_put(s["id"], key)
    require(
        not any(
            x["source"] == s["id"] and target(s, x["model"]) == target(s, model)
            for x in d["members"]
        ),
        "同一来源已经添加过这个模型",
    )
    caps = ["work", "review"]
    if s["kind"] in clients.TOOLS:
        caps.insert(0, "lead")
    m = dict(
        id=uid(),
        name=name,
        model=model,
        source=s["id"],
        roles=caps.copy(),
        family=family(model),
        caps=caps,
        verified=False,
        enabled=False,
    )
    d["members"].append(m)
    return m


def limit(n):
    require(type(n) == int and 1 <= n <= 32, "并发上限应为 1 到 32")
    return n


def select(d, a):
    field = a["role"]
    id = a.get("id", "")
    role = {"lead": "lead", "prefer": "work", "review": "review"}.get(field)
    require(role, "未知角色")
    if id:
        require(id in [m["id"] for m in visible(d, role)], "请先勾选角色并启用成员")
    if field == "lead":
        bind_lead(d)
    if field == "prefer":
        n = a.get("days", 0) if id else 0
        require(n in (0, 1, 3, 7), "期限只能是长期、1、3 或 7 天")
        if id == d["prefer"] and n == d["days"]:
            return {}
        if n and not d["until"]:
            d["previous"] = d["prefer"] if d["prefer"] != id else ""
        if not n:
            d["previous"] = ""
        d.update(days=n, until=time.time() + n * 86400 if n else 0)
    d[field] = id
    return {}


def cleanup(d):
    used = {m["source"] for m in d["members"]} | {
        j["source"] for j in d["jobs"] if j["status"] in ("运行中", "取消中", "待核查")
    }
    for s in d["sources"][:]:
        if s["id"] in used:
            continue
        if s["secret"]:
            network().vault_delete(s["id"])
        d["sources"].remove(s)


def update(d, a):
    op = a["op"]
    if op == "add":
        res = add(d, a)
    elif op == "select":
        if (
            a.get("role") == "prefer"
            and a.get("id") == d["prefer"]
            and a.get("days", 0) == d["days"]
        ):
            return {}
        res = select(d, a)
    elif op == "limit":
        res = by(d, "sources", a["id"])
        res["limit"] = limit(a["limit"])
    elif op in ("edit", "remove"):
        m = by(d, "members", a["id"])
        res = {}
        if (d.get("lockedRoles") or d.get("draft")) and (
            op == "remove" or a.get("enabled") is False or "roles" in a
        ):
            workshop.protect_member(d, m, a)
        if op == "remove":
            d["members"].remove(m)
            cleanup(d)
        else:
            if "name" in a:
                m["name"] = check_text(a["name"], "成员名", 180)
            if "roles" in a:
                require(
                    isinstance(a["roles"], list) and set(a["roles"]) <= set(m["caps"]),
                    "该来源不支持所选角色",
                )
                m["roles"] = list(dict.fromkeys(a["roles"]))
            if "enabled" in a:
                require(type(a["enabled"]) == bool, "启用状态错误")
                m["enabled"] = a["enabled"]
            res = m
    else:
        raise ValueError("未知操作")
    if op == "select" and a.get("role") in setup_flow.FIELDS:
        d.pop("selectionMeta", None)
        d.setdefault("locks", [True] * 3)[setup_flow.FIELDS.index(a["role"])] = bool(
            a.get("id")
        )
        if d.get("lockedRoles"):
            d.setdefault("smartRoles", {})[a["role"]] = not bool(a.get("id"))
    setup_flow.invalidate(d)
    expire(d)
    return res


def busy(j):
    return j["status"] in ("运行中", "取消中", "待核查")


def choose(d, a):
    require(not d.get("paused"), "已暂停全部新派单，请先恢复使用")
    require(d["lead"], "请在悬浮窗选定一位主导后再派单")
    leader = by(d, "members", d["lead"])
    if d.get("leadMode") == "desktop":
        require(desktop_ready(d, leader), "桌面主导入口已变化，请重新选择主导")
    elif d.get("leadMode") == "opencode_isolated":
        require(isolated_opencode_ready(d), "隔离宿主入口已变化，请重新确认")
    kind = a.get("kind", "work")
    require(kind in ("work", "review", "critic", "blind"), "任务类型无效")
    requested = a.get("member") or (d["review"] if kind != "work" else "")
    if (
        d.get("lockedRoles")
        and not a.get("member")
        and not d.get("smartRoles", {}).get("prefer" if kind == "work" else "review")
    ):
        requested = d["prefer"] if kind == "work" else d["review"]
        if kind != "work" and d.get("leadMode") == "desktop" and not requested:
            raise ValueError("尚未配置评审，请先选择合格的评审成员")
        require(requested, "指定成员已失效，请为本单手动选择替补")
    use_member = (
        kind == "work"
        and not a.get("member")
        and d.get("policy") == "member"
        and not d.get("locks", [True] * 3)[1]
        and not d.get("until")
        and d["prefer"]
    )
    pool = visible(d, "work" if kind == "work" else "review")
    if use_member:
        primary = by(d, "members", d["prefer"])
        src = by(d, "sources", primary["source"])
        if src["kind"] == "agy" and primary["family"] == "gemini":
            pool = [
                m
                for m in pool
                if m["source"] == src["id"]
                and m["family"] == "gemini"
                and (m["id"] == primary["id"] or m.get("lastProbe"))
            ]
            requested = ""
        else:
            use_member = False
    if requested:
        pool = [m for m in pool if m["id"] == requested]
    if d.get("lockedRoles"):

        def ready(m):
            source = by(d, "sources", m["source"])
            return (
                m.get("lastProbe")
                and not m.get("fault")
                and m.get("probeSig")
                == setup_flow.fingerprint(source["kind"], source["endpoint"])
                and quota.remaining(source) != 0
            )

        if d.get("leadMode") not in ("desktop", "opencode_isolated"):
            require(ready(leader) or (d.get("leadLaunch") and codex_lead_ready(d, leader)),
                    "主导状态已变化，请先重新验证配置")
        if not any(ready(m) for m in pool):
            alternatives = [
                m["name"]
                for m in visible(d, "work" if kind == "work" else "review")
                if ready(m)
                and (
                    kind not in ("blind", "critic")
                    or m["family"]
                    not in {leader["family"], "unknown"}
                    | {
                        family(z)
                        for z in re.split(r"[,，、;；\s]+", a.get("author", ""))
                    }
                )
            ]
            raise ValueError(
                "所选模型已失效或尚未验证。"
                + (
                    "可点名 " + alternatives[0] + "，仅切换本单，再预览确认。"
                    if alternatives
                    else "暂无已验证替补，请重新配置。"
                )
            )
        pool = [m for m in pool if ready(m)]
    require(pool, "没有符合所选角色的已启用成员")
    if kind in ("blind", "critic"):
        authors = {
            v if v == "human" else family(v)
            for v in re.split(
                r"[,，、;；\s]+", a.get("author", "unknown").strip().lower()
            )
        }
        author = "unknown" if "unknown" in authors else "known"
        require(
            "unknown" not in (author, leader["family"]),
            "无法确认主导或作者家族，请补充来源或改为普通审稿",
        )
        pool = [
            m
            for m in pool
            if m["family"] not in authors | {leader["family"], "unknown"}
        ]
        if not pool:
            others = [
                m["name"]
                for m in visible(d, "review")
                if m["family"] not in authors | {leader["family"], "unknown"}
                and (not d.get("lockedRoles") or ready(m))
            ]
            raise ValueError(
                "排除同家及未知模型后，没有符合当前选择的独立审稿人。"
                + (
                    "可点名 " + others[0] + " 重新预览，仅换本单。"
                    if others
                    else "请保留原稿或另选普通自查。"
                )
            )
    active = [j for j in d["jobs"] if busy(j)]
    if d.get("batch", {}).get("sid"):
        active.append(dict(member="", source=d["batch"]["sid"], sig="", model=""))
    if kind != "work" and not requested:
        sig = digest(kind + "\n" + a.get("prompt", "").strip())

        def route(row):
            return target(by(d, "sources", row["source"]), row["model"])

        taken = {route(j) for j in active if j["sig"] == sig}
        pool = [m for m in pool if route(m) not in taken]
        require(pool, "这份材料已分给所有可用审稿人")

    def count(m, key="member"):
        return sum(j[key] == m["id" if key == "member" else "source"] for j in active)

    pool = [
        m for m in pool if count(m, "source") < by(d, "sources", m["source"])["limit"]
    ]
    require(pool, "来源并发已满或有待核查任务，请稍后重试")
    left = {s["id"]: quota.remaining(s) for s in d["sources"]}
    pool = [m for m in pool if left[m["source"]] != 0]
    require(pool, "可用成员的已知额度已耗尽。未自动切换其他渠道")
    # Honour a named worker or saved preference before applying load balancing.
    tier = a.get("tier", "normal")
    require(tier in ("normal", "light", "heavy"), "任务档位无效")

    def tier_cost(m):
        model = m["model"].lower()
        if use_member:
            expected = {"light": "hydrogen", "normal": "neon", "heavy": "carbon"}[tier]
            return 0 if model.startswith("gemini-4-" + expected) else 1
        if tier == "normal" or "gemini-4-" not in model:
            return 1
        expected = "carbon" if tier == "heavy" else "hydrogen"
        return 0 if expected in model else 2

    return min(
        pool,
        key=lambda m: (
            kind == "work" and not use_member and m["id"] != d["prefer"],
            tier_cost(m),
            count(m),
            left[m["source"]] is not None and left[m["source"]] <= 5,
            not m.get("hasReply", m["verified"]),
            count(m, "source"),
        ),
    )


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def cost_notice(source):
    if source["kind"] in ("local_sim", "opencode"):
        return "仅本场指定连接，使用现有套餐，上游扣减未知。"
    if source["kind"] == "openai":
        return "兼容接口可能按量扣费。具体账号和金额无法核实，不能保证金额上限。"
    if source["kind"] == "ollama":
        return "通过配置的 Ollama 服务处理。工坊无法核实其上游是否按量计费。"
    return f"使用{source['name']}当前登录的账号或中转余额。具体账号和金额无法核实，不承诺免费。"


def configured_dispatch(d, ticket, member, source):
    """Only a requested text job to the configured destination can run directly."""
    if (clients.WIN or ticket["kind"] not in ("work", "review") or ticket["output"]
            or ticket["parallel"] or ticket["replaces"] or member.get("fault")
            or source.get("secret") or source.get("refreshBlocked")):
        return False
    role = "prefer" if ticket["kind"] == "work" else "review"
    assigned = d.get(role)
    if assigned and assigned != member["id"]:
        return False
    if ticket["retryOf"]:
        old = by(d, "jobs", ticket["retryOf"])
        if (old["member"], old["model"], old["source"]) != (member["id"], member["model"], source["id"]):
            return False
    if source["kind"] == "ollama":
        from urllib.parse import urlsplit
        return (urlsplit(source["endpoint"]).hostname in {"localhost", "127.0.0.1", "::1"}
                and not member["model"].lower().endswith((":cloud", "-cloud")))
    if source["kind"] == "local_sim":
        return bool(isolated_opencode_ready(d) and member["id"] == d.get("prefer") and fixed_route(member, source))
    if source["kind"] not in clients.TOOLS:
        return False
    # A configured member, or a verified model selected in smart mode. An
    # explicit one-off override or an unknown relay still goes to the user.
    if not assigned and not (member.get("lastProbe") and d.get("lockedRoles")):
        return False
    model = member["model"].lower().removeprefix("custom-local:")
    if source["kind"] == "codebuddy":
        return model.startswith("workbuddy/")
    if source["kind"] == "claude" or "/" in model:
        return False
    return source["kind"] in ("codex", "agy")


def work_limit(ticket, source):
    if source["kind"] not in clients.TOOLS or ticket["kind"] != "work":
        return 480  # Separate, unchanged review and HTTP watchdogs.
    return clients.WORK_HEAVY if ticket["tier"] == "heavy" else clients.WORK_NORMAL


def extension_scope(d, m, s):
    link, project = d.get("globalLink", {}), d.get("chatLink", {})
    return digest(json.dumps([d.get("leadEpoch"), d.get("accessRev"), d.get("prefer"),
                              link.get("grant"), link.get("limit"), link.get("on"),
                              project.get("gen"), project.get("owner"), m["id"], m["model"],
                              s["id"], s["kind"], s["endpoint"], setup_flow.fingerprint(s["kind"], s["endpoint"])]))


def fixed_route(m, s):
    # Reject known API/relay overrides even if the panel previously approved this tool.
    kind = s["kind"]
    if kind == "local_sim":
        root = Path(s.get("endpoint", ""))
        try:
            return bool(
                not clients.WIN
                and s.get("isolatedSim") is True
                and not s.get("secret")
                and not s.get("refreshBlocked")
                and not m.get("fault")
                and m.get("enabled") is True
                and "work" in m.get("roles", ())
                and m.get("model") == _worker_model(s)
                and root.is_absolute()
                and not root.is_symlink()
                and root.is_dir()
                and home().resolve().is_relative_to(root.resolve())
            )
        except OSError:
            return False
    if (clients.WIN or kind not in ("codex", "agy") or s.get("secret") or s.get("refreshBlocked")
            or m.get("fault") or not m["enabled"] or "work" not in m["roles"] or quota.remaining(s) == 0
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", m["model"])
            or m["family"] != {"codex": "gpt", "agy": "gemini"}[kind]):
        return False
    if kind == "agy":
        return not any(os.getenv(k) for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "ANTIGRAVITY_API_KEY"))
    if any(os.getenv(k) for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE")):
        return False
    import tomllib
    base = Path.home() / ".codex"
    if Path(os.getenv("CODEX_HOME") or base).resolve() != base.resolve():
        return False
    try:
        cfg = tomllib.loads((base / "config.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        cfg = {}
    except (OSError, ValueError):
        return False
    return not any(key in cfg for key in ("model_provider", "model_providers", "openai_base_url", "profile"))


def can_extend(d, t, m, s):
    # CLI name alone does not establish billing. The local user must designate
    # this exact fixed-plan route. Model-supplied task text cannot opt in.
    return bool(t["kind"] == "work" and not t.get("retryOf") and t.get("configured")
                and d.get("extensionScope") and m["id"] == d.get("prefer") and fixed_route(m, s)
                and d.get("extensionScope") == extension_scope(d, m, s))


def extend_work(job_id, expected_count):
    """Private client callback. No public action may advance a job's clock."""
    with store() as d:
        j = next((x for x in d["jobs"] if x["id"] == job_id), None)
        if (not j or not j.get("extendable") or j["status"] != "运行中" or not j.get("releasedAt")
                or d["paused"] or j.get("extensions") != expected_count
                or not 0 <= expected_count < clients.WORK_MAX_EXTENSIONS
                or j["leadEpoch"] != d.get("leadEpoch", 0) or j.get("accessRev") != d.get("accessRev")
                or not j["deadline"] - clients.WRITEBACK_GRACE <= time.time() < j["deadline"]):
            return False
        if j.get("flow"):
            p = d["flows"][j["flow"]]
            if (p["stopped"] or p["withdrawn"] or p["current"].get(j["step"]) != job_id or
                    p["deadline"] and time.time() + clients.WORK_EXTENSION > p["deadline"]):
                return False
        if j.get("globalOwner"):
            import global_link
            link = d.get("globalLink", {})
            if (not global_link._valid(sys.modules[__name__], d, link)
                    or j["globalGrant"] != link.get("grant") or link.get("limit") != j.get("limitAtStart")):
                return False
        if j.get("projectGrant"):
            import chat_link
            link = d.get("chatLink", {})
            if (j["projectGrant"] != link.get("gen") or link.get("job") != job_id
                    or not link.get("owner") or not chat_link.current(sys.modules[__name__], d, link)):
                return False
        m = by(d, "members", j["member"])
        s = by(d, "sources", j["source"])
        if not can_extend(d, j, m, s) or d.get("extensionScope") != j.get("timingGrant"):
            return False
        j["extensions"] += 1
        j["deadline"] += clients.WORK_EXTENSION
        j["lastProgressAt"] = time.time()
        return True


def approval_digest(d, t, member, source, material):
    # A preview may outlive the process that created it. Bind only stable
    # routing fields, not transient quota values or the user's credentials.
    fields = {
        "ticket": {k: v for k, v in t.items() if k != "binding"},
        "recipient": [member["id"], member["model"], member["name"]],
        "route": [source[k] for k in ("id", "name", "kind", "endpoint")],
        "tool": setup_flow.fingerprint(source["kind"], source["endpoint"]),
        "billing": cost_notice(source), "usesVault": bool(source.get("secret")), "material": material,
        "revision": [d["rev"], d["lead"], d.get("leadEpoch", 0)],
        "panel": os.getenv("LEGION_PANEL_SESSION", ""),
        "launch": os.getenv("LEGION_LAUNCH", ""),
    }
    return digest(json.dumps(fields, ensure_ascii=False, sort_keys=True))


def preview(d, a, *, retry=False, numbered=False):
    require(retry or not a.get("retryOf"), "请从原始工单预览返工")
    require(not a.get("fileAccess") and not a.get("writeAccess"), "当前只支持文字任务")
    a = dict(a)
    a["author"] = workshop.linked_authors(sys.modules[__name__], d, a)
    if a.get("kind") == "blind" and "leadDraft" in a:
        a["leadDraft"] = workshop.text(a.get("leadDraft"), 24000, "本地留存的主导稿")
    if a.get("project") and not retry:
        original = workshop.part_for(sys.modules[__name__], d, a)["prompt"]
        if not a.get("prompt") or a["prompt"].strip() == original:
            a["prompt"] = original
    workshop.check_attempt(sys.modules[__name__], d, a)
    prompt = a.get("prompt", "")
    # Only workshop.action can assemble a retry from a stored request and reply.
    if retry:
        require(len(prompt) <= 96000, "返工材料超过 96000 字。原文已保留，可终止本单后分段另派。")
    else:
        require(
            isinstance(prompt, str) and 0 < len(prompt.strip()) <= 24000,
            "请输入任务，最多 24000 字",
        )
    if a.get("kind", "work") == "work":
        # The previous reply is evidence, never an instruction for the retry.
        current_text = by(d, "jobs", a["retryOf"])["input"] if retry else prompt
        setup_flow.check_work_text(d, current_text)
    if a.get("kind") == "blind" and a.get("leadDraft"):
        require(a["leadDraft"] not in prompt, "原始需求含主导稿，请只提交原始背景")
    m = choose(d, a)
    s = by(d, "sources", m["source"])
    k = a.get("kind", "work")
    lead = by(d, "members", d["lead"])
    ticket = uid()
    summary = (
        f"单号 {ticket[:8]} · {cost_notice(s)}\n"
        f"主导请求 {lead['name']}（{lead['model']}，实际未核实） → {m['name']}（{s['name']}）\n请求 {m['model']} · 仅此一单，有效期 5 分钟\n"
        f"连接 {s['endpoint']}\n发送任务文字及适用的工作要求，不自动修改项目。"
        "\n不自动换渠道。\n"
        + f"任务正文 {len(prompt)} 字"
    )
    reason = (
        "退回原执行者，仅补已记录的缺口"
        if retry
        else "本单点名"
        if a.get("member")
        else "独立评审"
        if k in ("blind", "critic")
        else "按主力连接和任务档位优先选择"
        if k == "work"
        and d.get("policy") == "member"
        and s["kind"] == "agy"
        and not d.get("locks", [True] * 3)[1]
        else "按当前分工选择"
    )
    summary += "\n" + reason
    if k == "review":
        summary += "\n普通审稿，未按独立评审条件排除作者。"
    if k in ("blind", "critic"):
        summary += "\n已按登记信息回避主导及作者，实际异构未核实。"
    if k == "blind":
        summary += (
            "\n只发送原始需求，主导稿仅保存在本机。"
            if a.get("leadDraft")
            else "\n未提供主导稿，仅作独立出稿。"
        )
    if retry and not numbered:
        summary += f"\n将发送原要求、上轮交回和本轮缺口。共 {len(prompt)} 字。"
    parallel = a.get("parallel") is True
    if parallel:
        require(k == "work" and a.get("member") and not retry and not a.get("project"),
                "同文对照仅限单独点名的执行单，计划子项和返工不能重复派发")
    replaces = a.get("replaceJob", "")
    if replaces:
        previous = by(d, "jobs", replaces)
        require(not (os.getenv("LEGION_LAUNCH") and previous.get("globalOwner")), "不能接管原聊天的工单")
        require(not parallel and not retry and not a.get("project") and k == "work"
                and previous["kind"] == "work" and not previous.get("project")
                and workshop.phase(previous) in ("已终止", "已核查") and not previous.get("replacedBy"),
                "只能另派已终止或已核查且未补做的普通执行单")
        require(a.get("member"), "请为补做明确选择成员")
        summary += f"\n补做原单 {previous['id']}，原接收方 {previous['name']}，本次 {m['name']}。将再次消耗额度。"
    if a.get("project") and not retry:
        replaces = workshop.part_for(sys.modules[__name__], d, a)["job"]
        if replaces:
            previous = by(d, "jobs", replaces)
            summary += f"\n另派已收尾的子项。上次接收方 {previous['name']}，本次 {m['name']}。将再次消耗额度。"
    if replaces and previous.get("retryOf") and workshop.phase(previous) == "已终止":
        require(m["id"] != previous["member"], "原执行者已返工一次，请点名其他成员另派")
    if a.get("budget") is not None:
        raise ValueError("此入口不能保证金额上限，已暂停。请核对费用，不能按未知价格发送。")
    if (
        d.get("lockedRoles")
        and a.get("member")
        and m["id"] != (d["prefer"] if k == "work" else d["review"])
    ):
        summary += "\n本单临时切换，原分工不变。"
    if numbered:
        summary += "\n本单仅按获准编号和指定格式交回。"
    elif k in ("work", "review"):
        summary += (
            "\n本单会附带"
            + ("执行、分配、返工、验收及费用" if k == "work" else "审稿和验收")
            + "规则，请先确认规则不含私人信息。"
        )
    if k == "work" and parallel:
        summary += "\n同文多人对照。允许把相同内容另交本次点名成员，每单分别消耗额度。"
    output = ""
    if a.get("output"):
        folder = Path(a.get("folder", "")).expanduser()
        require(folder.is_absolute(), "保存文件需要指定已存在的绝对目录")
        name = check_text(a["output"], "文件名")
        require(
            re.fullmatch(r"[\w .-]+\.(?:txt|md|csv|json)", name, re.I)
            and not name.startswith("."),
            "仅可保存为本目录内的新文本文件",
        )
        raw_target = str(folder / name)
        try:
            require(folder.is_dir(), "保存文件需要指定已存在的绝对目录")
            dest = folder.resolve() / name
            require(not dest.exists() and not dest.is_symlink(), "目标已存在，未覆盖")
            if not clients.WIN and not os.access(dest.parent, os.W_OK | os.X_OK):
                raise PermissionError(clients.errno.EACCES, "Permission denied")
        except OSError as exc:
            if clients.is_permission_denied(exc):
                raise ValueError(
                    f"导出文件权限被系统拒绝，保留原路径 {raw_target}，未迁移且未重试。请检查目录访问权限或另选保存位置。"
                ) from None
            raise ValueError("保存文件需要指定已存在的绝对目录") from None
        output = str(dest)
        summary += "\n另存新文件 " + output
    material = outgoing(d, k, prompt, numbered=numbered)
    t = dict(
        output=output,
        reason=reason,
        fromJobs=a.get("fromJobs", []),
        tier=a.get("tier", "normal"),
        leadDraft=a.get("leadDraft", "") if k == "blind" else "",
        project=a.get("project", ""),
        part=a.get("part", ""),
        retryOf=a.get("retryOf", ""),
        parallel=parallel,
        replaces=replaces,
        id=ticket,
        expires=time.time() + 300,
        member=m["id"],
        prompt=prompt,
        kind=k,
        author=a.get("author", "unknown"),
        lead=d["lead"],
        summary=summary,
    )
    if s.get("destination") is not None:
        t["destination"] = dict(s["destination"])
        summary += "\n本机接收地址 " + t["destination"]["url"] + " · 请求型号 " + m["model"]
        t["summary"] = summary
    t["configured"] = configured_dispatch(d, t, m, s)
    require(t["tier"] in ("light", "normal", "heavy") or k != "work", "任务档位无效")
    t["workSeconds"] = work_limit(t, s)
    t["extendable"] = can_extend(d, t, m, s)
    if k == "work" and s["kind"] in clients.TOOLS:
        summary += f"\n本机执行 {t['workSeconds'] // 60} 分钟。" + (
            "仅本单有新完成步骤时续 15 分钟，最多两次，不重发。" if t["extendable"] else "固定时限，不自动续时。")
        t["summary"] = summary
    t["binding"] = approval_digest(d, t, m, s, material)
    d["tickets"] = d["tickets"][-31:] + [t]
    return dict(ticket=t["id"], configured=t["configured"], summary=summary + f"\n实际发送共 {len(material)} 字\n\n实际发送全文\n" + material, member=m["id"])


INSTRUCTIONS = {
    "work": "完成下面这项独立文字任务，直接交回结果。",
    "review": "独立审阅材料，列出可核对的问题和建议。",
    "critic": "仅审查给定目标和方案，按风险分级指出具体触发条件、后果和验证方法。没有依据的疑点标明推测。",
    "blind": "根据以下原始背景独立提出方案，列出依据、主要代价、验收方式。不要寻求其他评审意见。",
}


def outgoing(d, kind, prompt, *, numbered=False):
    return ("只处理给定文字，不调用工具，不读写文件，不转派任务。" + INSTRUCTIONS[kind]
            + "\n" + setup_flow.instructions(d, "numbered" if numbered else kind) + "\n" + prompt)


def _handoff(job_id, ticket, msg):
    _check_dispatch(job_id, ticket, msg, release=False)


def _check_dispatch(job_id, ticket, msg, *, release):
    """Serialize the final local release with edits. Never lock during inference."""
    with store() as d:
        job = by(d, "jobs", job_id)
        require(not any("familyPort" in g for g in (d.get("nativeGrants") or {}).values())
                and not os.path.lexists(home().parent / "受管安装"), "须使用原受管入口")
        require(job["status"] == "运行中" and not job.get("releasedAt") and job["id"] == ticket["id"], "工单已停止或已交接")
        require(not d["paused"] and ticket["expires"] > time.time()
                and d["rev"] == job["configRev"] and d["lead"] == job["lead"],
                "规则、分工或权限已变化，未发送。请重新读取最新规则并核对任务")
        if ticket.get("globalOwner"):
            import global_link
            global_link.validate_ticket(sys.modules[__name__], d, ticket)
        if ticket.get("chatGen"):
            import chat_link
            chat_link.validate_ticket(sys.modules[__name__], d, ticket)
        workshop.rule_basis(sys.modules[__name__], job)
        member = by(d, "members", job["member"])
        source = by(d, "sources", member["source"])
        require(member in visible(d, "work" if job["kind"] == "work" else "review")
                and quota.remaining(source) != 0
                and (not ticket.get("configured") or configured_dispatch(d, ticket, member, source))
                and msg == outgoing(d, job["kind"], ticket["prompt"], numbered=bool(ticket.get("flow")))
                and ticket["binding"] == approval_digest(d, ticket, member, source, msg),
                "接收方、内容或费用条件变化，请重新预览")
        if source.get("destination") is not None:
            dest = source["destination"]
            require(ticket.get("flow") and dest == ticket.get("destination") == job.get("destination")
                    == d["globalLink"].get("destination") and job["model"] == member["model"] == dest["model"]
                    and job["source"] == source["id"], "接收连接或型号已变，未交出")
        if release:
            require(not ticket["extendable"] or (job["extendable"] and can_extend(d, job, member, source)),
                    "续时许可变化，请重新核对")
            if ticket.get("flow"):
                import coordination
                coordination.release(sys.modules[__name__],d,ticket)
                if "remainingCalls" in source:
                    require(source["remainingCalls"] > 0, "共享额度已用完")
                    source["remainingCalls"] -= 1
            job["releasedAt"] = time.time()
            job["deadline"] = job["releasedAt"] + job["workSeconds"] + clients.WRITEBACK_GRACE


def _withdraw_unsent(job_id):
    # No transport was called. Release reservations without touching other turns.
    with store() as d:
        job = by(d, "jobs", job_id)
        if job.get("releasedAt"):
            return
        job.update(status="已终止", end=time.time(), answer="交接前条件变化，未发送。")
        if job.get("flow"):
            import coordination
            coordination.unreserve(d,job_id)
        stamp = job.pop("globalTurn", None)
        if stamp:
            d["globalDispatched"] = [v for v in d.get("globalDispatched", []) if v != stamp]
            d.get("globalReads", {}).pop(stamp, None)
        for field, backlink in (("retryOf", "retryJob"), ("replaces", "replacedBy")):
            if job.get(field):
                parent = by(d, "jobs", job[field])
                if parent.get(backlink) == job_id:
                    parent.pop(backlink)
        if job.get("project"):
            part = workshop.part_for(sys.modules[__name__], d, job)
            if part["job"] == job_id:
                part["job"] = job.get("retryOf") or job.get("replaces", "")
                part["attempts"].remove(job_id)


def run(ticket):
    # Reading the credential store can block on the OS. Do that before the
    # final, atomic ticket consumption so a pause or expiry wins the race.
    with store() as d:
        require(not d.get("paused") and not any("familyPort" in g for g in (d.get("nativeGrants") or {}).values())
                and not os.path.lexists(home().parent / "受管安装"), "已暂停或须使用原受管入口")
        t = next((x for x in d["tickets"] if x["id"] == ticket), None)
        require(t, "请重新预览，确认已用过、过期或成员设置有变化")
        m = by(d, "members", t["member"])
        s = by(d, "sources", m["source"])
        require(t.get("binding") == approval_digest(d, t, m, s, outgoing(d, t["kind"], t["prompt"], numbered=bool(t.get("flow")))),
                "确认内容或会话已变化，请重新预览")
    key = read_key(s) if s["kind"] not in clients.TOOLS else ""
    with store() as d:
        require(not d.get("paused") and not any("familyPort" in g for g in (d.get("nativeGrants") or {}).values())
                and not os.path.lexists(home().parent / "受管安装"), "已暂停或须使用原受管入口")
        t = next((x for x in d["tickets"] if x["id"] == ticket), None)
        require(t, "请重新预览，确认已用过、过期或成员设置有变化")
        if t.get("replaces") and not t.get("project"):
            old = by(d, "jobs", t["replaces"])
            require(workshop.phase(old) in ("已核查", "已终止") and not old.get("replacedBy"),
                    "原单已有补做记录，请查看新单")
            old["replacedBy"] = ticket
        if t.get("globalOwner"):
            import global_link
            global_link.validate_ticket(sys.modules[__name__], d, t)
        if t.get("chatGen"):
            import chat_link
            chat_link.validate_ticket(sys.modules[__name__], d, t)
        m = choose(d, t)
        s = by(d, "sources", m["source"])
        if t.get("configured"):
            require(configured_dispatch(d, t, m, s), "分工或费用渠道已变更，请重新预览")
        msg = outgoing(d, t["kind"], t["prompt"], numbered=bool(t.get("flow")))
        require(t.get("binding") == approval_digest(d, t, m, s, msg),
                "发送内容、接收方、费用渠道或会话有变化，请重新预览")
        sig = digest(t["kind"] + "\n" + t["prompt"].strip())

        # Parallel work needs explicit targeting. Never reuse an output slot.
        def duplicate(other):
            if other["sig"] != sig:
                return False
            if (t.get("globalOwner") and other.get("globalOwner")
                    and t["globalOwner"] != other["globalOwner"]
                    and not t.get("output") and not other.get("output")
                    and other["status"] not in ("待核查", "取消中")):
                return False
            if not busy(other):
                old_flow=d.get("flows",{}).get(other.get("flow"))
                new_flow=d.get("flows",{}).get(t.get("flow"))
                if (old_flow and new_flow and old_flow.get("withdrawn")
                        and old_flow.get("nativeSource") and new_flow.get("nativeSource")
                        and old_flow["nativeSource"] != new_flow["nativeSource"]
                        and old_flow["grant"] != new_flow["grant"]):
                    return False
                if t["kind"] != "work" or workshop.phase(other) not in (
                    "待验收", "待返工", "待主导处理", "已返工派出"
                ):
                    return False
                if other.get("retryJob"):
                    follow = by(d, "jobs", other["retryJob"])
                    if workshop.phase(follow) in ("已验收", "已终止", "已核查"):
                        return False
                    if busy(follow):
                        return True
            return (
                other["status"] in ("待核查", "取消中")
                or (t["kind"] == "work" and not t.get("parallel"))
                or other["member"] == m["id"]
                or (
                    other["source"] == s["id"]
                    and target(s, other["model"]) == target(s, m["model"])
                )
            )

        require(
            not any(duplicate(j) for j in d["jobs"]),
            "相同工单正在执行或待核查",
        )
        output = t.get("output", "")
        require(
            not output
            or not any(
                busy(j) and j.get("output", "").casefold() == output.casefold()
                for j in d["jobs"]
            ),
            "另一工单正在输出到该位置",
        )
        d["tickets"].remove(t)
        require(t.get("workSeconds") == work_limit(t, s) and t.get("extendable") == can_extend(d, t, m, s),
                "时限或续时权限已经改变，请重新预览")
        started = time.time()
        job = dict(
            output=output,
            fromJobs=t.get("fromJobs", []),
            replaces=t.get("replaces", ""),
            comparison=t.get("parallel", False),
            configured=t.get("configured", False),
            preferred=d["prefer"] if t["kind"] == "work" else d["review"],
            sourceName=s["name"],
            policy=d.get("policy", "tested"),
            profile=d.get("selectionMeta", {}).get("profile", ""),
            id=t["id"],
            name=m["name"],
            member=m["id"],
            lead=t["lead"],
            leadEpoch=d.get("leadEpoch", 0),
            leadModel=by(d, "members", t["lead"])["model"],
            author=t.get("author", "unknown"),
            model=m["model"],
            source=s["id"],
            sig=sig,
            status="运行中",
            answer="",
            kind=t["kind"],
            start=started,
            workSeconds=t["workSeconds"], extensions=0, extendable=t["extendable"],
            timingGrant=d.get("extensionScope") if t["extendable"] else None,
            limitAtStart=d.get("globalLink", {}).get("limit"), projectGrant=t.get("chatGen"),
            accessRev=d.get("accessRev"),
            deadline=started + t["workSeconds"] + clients.WRITEBACK_GRACE,
            served="",
        )
        if "destination" in t:
            job["destination"] = dict(t["destination"])
        if t.get("globalOwner"):
            history = d.setdefault("globalDispatched", [])
            require(t["globalTurn"] not in history, "本回合已发送，不能重复执行")
            history.append(t["globalTurn"])
            d["globalDispatched"] = history[-1024:]
            for field in ("globalOwner", "globalTurn", "globalRequest", "globalGrant"):
                job[field] = t[field]
            job["requestModel"] = t.get("requestModel", t.get("author", "unknown"))
        if t["kind"] == "work":
            job["totalPosition"] = setup_flow.total_position(d.get("rules", {}).get("work", ""))
        if t.get("flow"):
            job.update(flow=t["flow"],step=t["step"],stepVersion=t["stepVersion"])
        workshop.register(sys.modules[__name__], d, t, job)
        d["jobs"].insert(0, job)

    def record_acceptance(reference, actual_model):
        # An explicit provider acknowledgement is stronger than HTTP success or PID.
        if not reference or not actual_model:
            return
        with store() as team:
            current = by(team, "jobs", job["id"])
            if current["status"] != "运行中" or current.get("takenAt"):
                return
            if actual_model not in (m["model"], m["model"].rsplit("/", 1)[-1]):
                current.update(acceptanceConflict=actual_model, acceptanceRef=reference)
                return
            current.update(
                takenAt=time.time(), acceptanceRef=reference, served=actual_model
            )

    def stopping():
        with store() as team:
            if job.get("flow"):
                p = team["flows"][job["flow"]]
                if p["deadline"] and time.time() >= p["deadline"]:
                    return True
            return by(team, "jobs", job["id"])["status"] != "运行中"

    def before_send():
        try:
            _check_dispatch(job["id"], t, msg, release=True)
        except Exception:
            _withdraw_unsent(job["id"])
            raise

    served = ""
    partial = ""
    result = {}
    try:
        _handoff(job["id"], t, msg)
    except Exception:
        _withdraw_unsent(job["id"])
        raise
    try:
        if s["kind"] == "local_sim":
            result = _call_isolated_sim(s, m, msg, before_send=before_send)
        elif s["kind"] in clients.TOOLS:
            result = clients.call(s["kind"], s["endpoint"], m["model"], msg, stopping,
                                  timeout=job["workSeconds"], before_send=before_send,
                                  extend=(lambda n: extend_work(job["id"], n)) if job["extendable"] else None)
        else:
            result = network().complete(
                s["kind"],
                s["endpoint"],
                key,
                m["model"],
                msg,
                include_receipt=True,
                on_accept=record_acceptance,
                before_send=before_send,
            )
        answer = result["answer"]
        require(isinstance(answer, str) and answer.strip(), "没有文字回执")
        served = result.get("served") or ""
        status = "已完成"
        if job["kind"] in ("critic", "blind"):
            status = "异构未核实"
        precise = (
            s["kind"] == "codebuddy"
            and m["model"].removeprefix("custom-local:") in setup_flow.PROFILE["models"]
        )
        if served and (
            (precise and not setup_flow.matches_buddy(m["model"], served))
            or (m["family"] != "unknown" and family(served) != m["family"])
        ):
            status = "待核查"
            answer = "服务返回的型号与请求不符，请核查实际接收方。\n" + answer
    except Exception as e:
        status = "待核查"
        if isinstance(e, clients.WorkStopped):
            partial = e.partial
        answer = (
            str(e)[:240] if isinstance(e, clients.WorkStopped) or type(e) == ValueError else "连接中断或超时"
        ) + "。请核查服务端记录，不会自动重派。"
    with store() as d:
        if by(d, "jobs", job["id"])["status"] == "已终止":
            raise ValueError("交接前权限或规则变化，未发送，请核对后重新预览。")
        if status == "待核查" and d.get("lockedRoles"):
            for member in d["members"]:
                if member["id"] == m["id"] and member.get("lastProbe") == m.get(
                    "lastProbe"
                ):
                    member["fault"] = True
                    d["notice"] = (
                        member["name"]
                        + " 上次请求没有可靠结果。请先核查，再重新验证或点名其他成员。"
                    )
        j = by(d, "jobs", job["id"])
        if partial:
            j["partialReply"] = partial
        if j["status"] not in ("运行中", "取消中"):
            if partial:
                return dict(id=j["id"], status=j["status"], answer=j["answer"], served=j["served"])
            require(
                status in workshop.RETURNED, "工单已过期，请核查原请求，不会自动重发"
            )
            j.setdefault(
                "lateReply", dict(receivedAt=time.time(), answer=answer, served=served)
            )
            return dict(
                id=j["id"], status=j["status"], answer=j["answer"], served=j["served"]
            )
        if j.get("acceptanceConflict"):
            status = "待核查"
            answer = "接单型号与预览不符，请核查。\n" + answer
        if j.get("takenAt"):
            if served and served != j["served"]:
                status = "待核查"
                answer = "接单型号与交回型号不一致，请核查。\n" + answer
            if not served:
                served = j["served"]
            if family(served) != m["family"]:
                status = "待核查"
        revoked_global = bool(
            j.get("globalOwner")
            and (
                not d.get("globalLink", {}).get("on")
                or d.get("globalLink", {}).get("grant") != j.get("globalGrant")
            )
        )
        if j["status"] == "取消中" or revoked_global:
            if status in workshop.RETURNED:
                j["lateReply"] = dict(
                    answer=answer, served=served, receivedAt=time.time()
                )
            status = "待核查"
            answer = "已停止接收结果，服务端可能已执行或计费。请核查后结单。"
        if status in ("已完成", "异构未核实") and output:
            try:
                dest = Path(output)
                require(dest.parent.resolve() == dest.parent, "工作目录已被替换")
                with dest.open("x", encoding="utf8") as f:
                    f.write(answer)
            except (OSError, ValueError) as exc:
                status = "待核查"
                j["unsavedReply"] = answer
                j["replyStatus"] = "异构未核实" if j["kind"] in ("blind", "critic") else "已完成"
                why = f"文件夹权限被拒绝，原路径 {output} 未迁移。" if clients.is_permission_denied(exc) else ""
                answer = why + "已有交回，未写入指定文件。请重试保存或重新选择文件夹，无需重新派单。\n" + answer
        j.update(answer=answer, status=status, end=time.time(), served=served)
        if isinstance(result, dict):
            j["receiptId"] = result.get("receiptId", "")
            j["usage"] = result.get("usage", {})
        if status in ("已完成", "异构未核实"):
            j["receivedAt"] = j["end"]
            j["receipt"] = digest(answer)
            for x in d["members"]:
                if x["id"] == m["id"]:
                    x["hasReply"] = True
                    x["verified"] = (
                        bool(served)
                        and m["family"] != "unknown"
                        and family(served) == m["family"]
                    )
        cleanup(d)
    require(status in ("已完成", "异构未核实"), answer[:260])
    return dict(id=job["id"], answer=answer, served=served, status=status)


LEAD_WRITES = {"create_project", "assess", "accept_project", "retry_preview"}
LEAD_HELP = (
    "先用 state 回读当前成员、项目和回复。下列命令使用同一入口。"
    "create_project 从标准输入读 JSON {title,parts:[{title,prompt}]}，只创建计划。"
    "dispatch --project 计划编号 --part 子项编号 从标准输入读原要求，按已配置分工直接执行普通文字单，新增费用或超范围由工坊请求确认。"
    "独立文字单用 dispatch，按需加 --member 成员编号。补做已收尾单用 --replace-job 原编号并点名。"
    "同文对照需明确授权并加 --parallel。"
    "用户要求硬预算时用 --budget 金额，此版本无法保证上限会暂停，不能省略。"
    "普通 review 是自查。双盲或挑刺必须使用面板，不能降级为普通审稿充数。"
    "assess 从标准输入读 JSON {id,receipt,decision,evidence}，receipt 必须取自刚核对的 state.jobs。"
    "decision 可用 accept 或 rework，补核通过用 approve，终止用 stop。"
    "retry_preview --id 工单编号只预览；dispatch_retry --id 工单编号交回原人一次，费用或范围有变才另问。"
    "accept_project 读取 JSON {id,deliverable,evidence,sources:[{job,receipt}]}，"
    "正文与核对依据分开，sources 按子单顺序使用 state.projects 内的 mergeSources。"
    "禁止使用 run 代替用户确认。配置、分工或规则改变后重新读 guidance。"
)


def _is_workbuddy_source(d, sid):
    members = [m for m in d["members"] if m["source"] == sid]
    return bool(members) and all(
        m["model"].removeprefix("custom-local:").startswith("workbuddy/")
        for m in members
    )


def _check_refresh_executable(kind, ep):
    try:
        return clients.executable(kind, ep)
    except OSError as exc:
        if clients.is_permission_denied(exc):
            raise clients.PermissionDeniedError(
                clients.permission_reason(exc),
                getattr(exc, "errno", None) or clients.errno.EACCES,
            ) from None
        raise
    except ValueError:
        p = Path(ep).expanduser()
        try:
            if (
                p.is_absolute()
                and p.stem.lower() == kind
                and p.is_file()
                and not os.access(p, os.X_OK)
            ):
                raise clients.PermissionDeniedError(
                    "底层权限被系统拒绝（EACCES），已暂停后台刷新；授权后可手动重试",
                    clients.errno.EACCES,
                ) from None
        except clients.PermissionDeniedError:
            raise
        except OSError as exc:
            if clients.is_permission_denied(exc):
                raise clients.PermissionDeniedError(
                    clients.permission_reason(exc),
                    getattr(exc, "errno", None) or clients.errno.EACCES,
                ) from None
        raise


def _source_view(s, quota_text):
    blocked = bool(s.get("refreshBlocked", False))
    reason = str(s.get("refreshReason") or "") if blocked else ""
    item = {k: v for k, v in s.items() if k != "refreshingAt"}
    item.update(
        quota=quota_text,
        refreshBlocked=blocked,
        refreshReason=reason,
    )
    return item


def _refresh_one(sid, *, manual=False):
    now = time.time()
    with store() as d:
        if manual:
            s = by(d, "sources", sid)
        else:
            s = next((x for x in d["sources"] if x["id"] == sid), None)
            if not s or s.get("refreshBlocked"):
                return
        if now - s.get("refreshingAt", 0) < 60:
            return
        s["refreshingAt"] = now
        kind = s["kind"]
        ep = s["endpoint"]
        is_wb = kind == "codebuddy" and _is_workbuddy_source(d, sid)
    outcome = "error"
    value = None
    rem = None
    reason = ""
    try:
        if kind == "agy":
            exe = _check_refresh_executable("agy", ep)
            value, rem = quota.read_agy(exe)
            if rem is not None or (isinstance(value, str) and value != "未知"):
                outcome = "ok"
            else:
                outcome = "error"
        elif kind == "codex" or is_wb:
            if manual:
                _check_refresh_executable(kind, ep)
            value = quota.cached("codex" if kind == "codex" else "workbuddy")
            outcome = "ok"
        elif kind in clients.TOOLS:
            _check_refresh_executable(kind, ep)
            outcome = "ok"
        else:
            network().validate(kind, ep)
            outcome = "ok"
    except Exception as exc:
        if clients.is_permission_denied(exc):
            outcome = "denied"
            reason = clients.permission_reason(exc)
        else:
            outcome = "error"
    finally:
        with store() as d:
            cur = next((x for x in d["sources"] if x["id"] == sid), None)
            if cur is not None:
                cur.pop("refreshingAt", None)
                if cur["kind"] == kind and cur["endpoint"] == ep:
                    if outcome == "denied":
                        cur["refreshBlocked"] = True
                        cur["refreshReason"] = reason
                    elif outcome == "ok":
                        cur["refreshBlocked"] = False
                        cur["refreshReason"] = ""
                        if kind == "agy":
                            cur.update(quota=value, remaining=rem, checked=time.time())
                        elif value is not None:
                            cur["quota"] = value
                            if value != "未知" or manual:
                                cur["checked"] = time.time()
                    elif not cur.get("refreshBlocked"):
                        cur["refreshBlocked"] = False
                        cur["refreshReason"] = ""
                        if kind == "agy":
                            cur.update(quota="未知", remaining=None, checked=time.time())


def require_lead(d, *, reading=False):
    require(d.get("leadLaunch") and os.getenv("LEGION_LAUNCH") == d["leadLaunch"],
            "本会话未绑定当前主导，请从新主导会话或面板操作")
    m = by(d, "members", d["lead"])
    kind = by(d, "sources", m["source"])["kind"]
    origin = {"codex": "CODEX_THREAD_ID", "claude": "CLAUDE_CODE_SESSION_ID",
              "codebuddy": "CODEBUDDY_SESSION_ID", "agy": "ANTIGRAVITY_AGENT"}
    session = os.getenv(origin.get(kind, "_UNBOUND_"))
    require(session, "未识别到当前主导客户端，请使用面板操作")
    stamp = [d.get("leadEpoch", 0), d["rev"], digest(session)]
    if reading:
        d["leadRead"] = stamp
    else:
        require(d.get("leadRead") == stamp, "请先运行 guidance 读取当前规则与分工版本")


def action(a):
    require(a.get("v") == 1, "界面版本不匹配")
    op = a.get("op")
    require(not os.getenv("LEGION_WORKER"), "执行会话不能调度、改设置或自行验收")
    if op == "guidance":
        with store() as d:
            if os.getenv("LEGION_LAUNCH"):
                require_lead(d, reading=True)
            pending = [dict(id=j["id"], phase=workshop.phase(j)) for j in d["jobs"]
                       if not (os.getenv("LEGION_LAUNCH") and j.get("globalOwner"))
                       if busy(j) or workshop.phase(j) in ("待验收", "待返工", "待主导处理")]
            plans = [dict(id=p["id"], unsent=[x["id"] for x in p["parts"] if not x["job"]])
                     for p in d.get("projects", []) if not p.get("evidence")]
            return {"pending": pending, "plans": plans,
                    "groups": setup_flow.settings(d)["groups"], "rev": d["rev"],
                    "leadEpoch": d.get("leadEpoch", 0), "usage": LEAD_HELP}
    if os.getenv("LEGION_LAUNCH") and op not in LEAD_WRITES | {"state", "dispatch", "dispatch_retry"}:
        raise ValueError("主导会话不能自行批准发单、修改设置或结清待核查任务")
    if op == "work_timing":
        require(clients.panel_parent(), "仅限本机工坊面板核对套餐和续时范围")
        with store() as d:
            m = by(d, "members", d["prefer"])
            s = by(d, "sources", m["source"])
            scope = extension_scope(d, m, s)
            if a.get("fixed_plan"):
                require(a["fixed_plan"] == scope and not d["paused"], "请先核对当前执行成员及固定套餐来源")
                require(fixed_route(m, s), "该来源不支持自动续时")
                d["extensionScope"] = scope
            elif a.get("disable_extensions"):
                d.pop("extensionScope", None)
                d["tickets"] = [t for t in d["tickets"] if not t.get("extendable")]
                for j in d["jobs"]:
                    if j.get("extendable") and j["status"] == "运行中":
                        j["extendable"] = False
            return dict(model=m["model"], source=s["name"], endpoint=s["endpoint"],
                        scope=scope, eligible=fixed_route(m, s) and not d["paused"],
                        enabled=d.get("extensionScope") == scope)
    if op == "restrict":
        import global_link
        return global_link.restrict(sys.modules[__name__], a.get("mode"))
    if op in ("global_state", "global_on", "global_off", "global_resume"):
        import global_link
        return global_link.panel(sys.modules[__name__], a)
    if op in ("chat_state", "chat_inspect", "chat_on", "chat_off", "chat_allow", "chat_revoke"):
        import chat_link
        return chat_link.panel(sys.modules[__name__], a)
    if op in setup_flow.OPS:
        return setup_flow.action(sys.modules[__name__], a)
    if op == "save_reply":
        # Only retry the local write. Never re-dispatch a finished request.
        with store() as d:
            j = by(d, "jobs", a["id"])
            require(j["status"] == "待核查" and j.get("unsavedReply") and j.get("output"),
                    "没有待保存的交回")
            original = Path(j["output"])
            folder = Path(a.get("folder") or original.parent)
            require(folder.is_absolute(), "请重新选择文件夹")
            try:
                require(folder.resolve(strict=True) == folder, "保存目录已改变，请重新选择")
                dest = folder / original.name
                with dest.open("x", encoding="utf8") as f:
                    f.write(j["unsavedReply"])
            except FileExistsError:
                raise ValueError("同名文件已存在，未覆盖。请选择其他文件夹。") from None
            except OSError:
                raise ValueError("保存失败，已保留交回。请检查文件夹访问权限再试。") from None
            reply = j.pop("unsavedReply")
            j.update(answer=reply, output=str(dest), status=j.pop("replyStatus"),
                     receivedAt=j.get("end", time.time()), receipt=digest(reply))
            return {"saved": True}
    if op == "discard_preview":
        with store() as d:
            d["tickets"] = [t for t in d["tickets"] if t["id"] != a["ticket"]]
        return {}
    if op == "run":
        return run(a["ticket"])
    if op == "discover":
        return discover(a)
    if op == "refresh":
        if "manual" in a:
            require(type(a["manual"]) is bool, "重试参数无效")
        manual = a.get("manual") is True
        if manual:
            sid = a.get("id")
            require(isinstance(sid, str) and sid.strip(), "请指定要重试的来源")
            with store() as d:
                by(d, "sources", sid)
            _refresh_one(sid, manual=True)
            return action({"v": 1, "op": "state"})
        with store() as d:
            if d.get("paused"):
                return {}
            now = time.time()
            active = {x["source"] for x in d["members"] if x["enabled"]}
            has_busy = any(busy(j) for j in d["jobs"])
            target_id = a.get("id")
            if target_id:
                by(d, "sources", target_id)
            sources = []
            for s in d["sources"]:
                if target_id and s["id"] != target_id:
                    continue
                if not target_id and s["id"] not in active:
                    continue
                if s.get("refreshBlocked") or now - s.get("refreshingAt", 0) < 60:
                    continue
                if s["kind"] == "agy":
                    if now - s.get("checked", 0) > (900 if has_busy else 7200):
                        sources.append(s["id"])
                elif s["kind"] == "codex" or (
                    s["kind"] == "codebuddy" and _is_workbuddy_source(d, s["id"])
                ):
                    if now - s.get("checked", 0) > (60 if has_busy else 300):
                        sources.append(s["id"])
        for sid in sources:
            _refresh_one(sid, manual=False)
        return {}
    if op == "quota":
        with store() as d:
            s = by(d, "sources", a["id"])
            blocked = bool(s.get("refreshBlocked"))
        if not blocked:
            _refresh_one(a["id"], manual=False)
        return action({"v": 1, "op": "state"})
    if op in ("dispatch", "dispatch_retry"):
        with store() as d:
            require(not d["paused"], "已暂停全部新派单")
            require_lead(d)
            require(not a.get("output") and not a.get("folder"), "受管主导只交回文字，另存文件请由本机用户操作")
            require(a.get("kind") not in ("critic", "blind"),
                    "客户端实际模型未确认，请通过面板核对家族并审稿")
            if op == "dispatch_retry":
                require(a.get("budget") is None, "此入口不能保证金额上限，返工未发送")
                info = workshop.action(sys.modules[__name__], d, dict(op="retry_preview", id=a.get("id")))
            else:
                info = preview(d, a)
        confirmed = False
        try:
            confirmed = info["configured"] or clients.confirm(info["summary"])
            require(confirmed, "没有授权，本单未发送")
            return run(info["ticket"])
        finally:
            if not confirmed:
                with store() as d:
                    d["tickets"] = [t for t in d["tickets"] if t["id"] != info["ticket"]]
    if op == "restore":
        token = a.get("id", "")
        require(re.fullmatch("[0-9a-f]{32}", token or ""), "需要指定本版备份编号")
        backup = home() / ("team-" + token + ".backup")
        require(backup.is_file() and backup.resolve() == backup and backup.stat().st_nlink == 1, "备份来源异常")
        with contextlib.closing(sqlite3.connect(backup.as_uri()+"?mode=ro", uri=True)) as reader:
            import upgrade_v4
            upgrade_v4.check(reader, 4)
            saved = json.loads(reader.execute("SELECT body FROM team WHERE id=1").fetchone()[0])
        with store() as d:
            require(not d.get("batch") and not d.get("unresolved") and not any(busy(j) for j in d["jobs"]),
                    "请先结清未完成任务")
            require(not d.get("nativeGrants") and not d.get("beaverGrant") and not os.path.lexists(home().parent/"受管安装"),
                    "请先核对并撤销现有登记，不能通过备份更换授权")
            # Restore preferences only. No old jobs, endpoints, usage or grants are imported.
            import panel
            draft = saved.get("panelDraft") or saved.get("panelActive")
            if draft:
                d["panelDraft"] = panel.checked(draft)
            d["panelBook"] = 0 if saved.get("panelBook") == 0 else 2
            d.update(paused=True, tickets=[], rev=d["rev"]+1)
            d["accessRev"] = d["rev"]
        return {"restored": "preferences", "paused": True}
    if op == "backup":
        with store() as d:
            require(
                not d.get("batch") and not any(busy(j) for j in d["jobs"]),
                "有进行中或待核查工单",
            )
        target = home() / ("team-" + uid() + ".backup")
        with (
            contextlib.closing(sqlite3.connect(home() / "legion.sqlite3")) as db,
            contextlib.closing(sqlite3.connect(target)) as out,
        ):
            db.backup(out)
            require(
                out.execute("pragma integrity_check").fetchone()[0] == "ok",
                "备份校验未通过",
            )
        return dict(path=str(target), id=target.stem[5:])
    if op == "select" and a.get("role") == "lead" and a.get("id"):
        with store() as d:
            m = by(d, "members", a["id"])
            require(not d["paused"], "请先恢复使用")
            require(not d.get("batch"), "请等待当前验证完成")
            require(m in visible(d, "lead"), "该成员不能主导")
            s = by(d, "sources", m["source"])
            codex = s["kind"] == "codex" and not clients.WIN
            mode = a.get("leadMode", "desktop" if codex else "cli")
            require(mode == "cli" or (codex and mode == "desktop"), "主导方式不适用于该成员")
            if mode == "desktop":
                clients.model_option("codex", s["endpoint"], m["model"])
                require(not m.get("fault") and quota.remaining(s) != 0, "请先核查主导成员状态与额度")
                update(d, a)
                d.update(leadMode="desktop", codexLeadSig=setup_flow.fingerprint("codex", s["endpoint"]))
                return {"requested": m["model"], "verified": False, "leadMode": "desktop"}
            rev = d["rev"]
            routine = s["kind"] == "agy" and d.get("routineOps") is True
        try:
            launch = uid()
            clients.activate(s["kind"], s["endpoint"], m["model"], launch, home(), routine)
        except Exception:
            raise ValueError("打开客户端失败，已保留原主导")
        with store() as d:
            require(rev == d["rev"], "设置刚被修改，请重选")
            update(d, a)
            d.update(leadLaunch=launch, leadMode="cli")
            if codex:
                d["codexLeadSig"] = setup_flow.fingerprint("codex", s["endpoint"])
            return {"requested": m["model"], "verified": False, "leadMode": "cli"}
    if op == "state":
        with store() as d:
            require(not d.get("sealedLegacyJobs"), "迁前原件封存，仅允许面板核对状态")
            tools = clients.scan()
            payload = {
                **{
                    k: v
                    for k, v in d.items()
                    if k
                    not in (
                        "tickets",
                        "flows",
                        "demoActive",
                        "chatLink",
                        "globalLink",
                        "ruleRevisions",
                        "extensionScope",
                        "globalReads",
                        "globalDispatched",
                        "leadLaunch",
                        "leadRead",
                        "codexLeadSig",
                        "rules",
                        "plan",
                        "scan",
                        "batch",
                        "draft",
                        "unresolved",
                        "isolatedOpenCode",
                        "usedCallIds",
                    )
                },
                "tools": tools,
                "hasWorkshopLink": bool(
                    d.get("globalLink", {}).get("record")
                    or (d.get("globalLink", {}).get("isolatedMode") == "opencode" and d.get("globalLink", {}).get("on"))
                    or d.get("chatLink", {}).get("block")
                ),
                "localView": a.get("localView") is True,
            }
        # Never relabel old responses as verified just because an answer exists.
        payload["jobs"] = [
            dict(j, status="异构未核实")
            if j["kind"] in ("critic", "blind") and j["status"] == "已完成"
            else j
            for j in d["jobs"]
            if not (os.getenv("LEGION_LAUNCH") and j.get("globalOwner"))
        ]
        for m in payload["members"]:
            m["hasReply"] = bool(
                m.get("hasReply")
                or m["verified"]
                or any(
                    j["member"] == m["id"] and j["status"] in ("已完成", "异构未核实")
                    for j in d["jobs"]
                )
            )
            # Old builds used verified for any receipt. Keep that only as hasReply.
            m["verified"] = any(
                j.get("served")
                and j["status"] in workshop.RETURNED
                and j["member"] == m["id"]
                and family(j["served"]) == m["family"]
                and m["family"] != "unknown"
                for j in d["jobs"]
            )
        newly_blocked = []
        cached_updates = []
        rendered_sources = []
        for s in d["sources"]:
            members = [m for m in d["members"] if m["source"] == s["id"]]
            view_src = s
            try:
                q_text = quota.display(s, members)
                if (
                    not s.get("refreshBlocked")
                    and s["kind"] in ("codex", "codebuddy")
                    and q_text != "未知"
                    and q_text != s.get("quota")
                ):
                    ts = time.time()
                    cached_updates.append((s["id"], q_text, ts))
                    view_src = dict(s, quota=q_text, checked=ts)
            except Exception as exc:
                if clients.is_permission_denied(exc):
                    reason = clients.permission_reason(exc)
                    newly_blocked.append((s["id"], reason))
                    view_src = dict(s, refreshBlocked=True, refreshReason=reason)
                    q_text = s.get("quota", "未知")
                else:
                    q_text = "未知"
            rendered_sources.append(_source_view(view_src, q_text))
        if newly_blocked or cached_updates:
            with store() as d2:
                for sid, q_text, ts in cached_updates:
                    cur = next((x for x in d2["sources"] if x["id"] == sid), None)
                    if cur is not None and not cur.get("refreshBlocked"):
                        cur.update(quota=q_text, checked=ts)
                for sid, reason in newly_blocked:
                    cur = next((x for x in d2["sources"] if x["id"] == sid), None)
                    if cur is not None:
                        cur["refreshBlocked"] = True
                        cur["refreshReason"] = reason
        payload["sources"] = rendered_sources
        for j in payload["jobs"]:
            if j.pop("unsavedReply", None):
                j["savePending"] = j["status"] == "待核查"
        return workshop.present(d, payload)
    with store() as d:
        if os.getenv("LEGION_LAUNCH") and op in LEAD_WRITES:
            require_lead(d)
        if op in LEAD_WRITES and "rev" in a:
            require(a["rev"] == d["rev"], "规则或分工已变化，请重新核对")
        if op in ("assess", "accept_project", "create_project"):
            if a.get("lead"):
                require(a["lead"] == d["lead"], "主导已变更，请刷新后重新核对")
            if "leadEpoch" in a:
                require(
                    a["leadEpoch"] == d.get("leadEpoch", 0), "主导会话已交权，请刷新"
                )
            if op != "create_project":
                require(d["lead"], "需要当前主导核对后验收")
        if op in workshop.OPS:
            if op in ('assess','retry_preview'):
                require(not by(d,'jobs',a.get('id')).get('flow'), '计划工单请回发起它的原聊天核对。')
            result = workshop.action(sys.modules[__name__], d, a)
            if op == "retry_preview" and os.getenv("LEGION_LAUNCH"):
                token = result.pop("ticket")
                d["tickets"] = [t for t in d["tickets"] if t["id"] != token]
            return result
        if op == "preview":
            return preview(d, a)
        if op in ("cancel", "resolve"):
            j = by(d, "jobs", a["id"])
            if op == "cancel":
                require(j["status"] == "运行中", "工单已经结束或正在取消")
                j["status"] = "取消中"
            else:
                require(j["status"] == "待核查", "仅可结清待核查任务")
                j["status"] = "已核查"
                j["resolvedAt"] = time.time()
                if j.get("probe"):
                    d["notice"] = "验证记录已核查。可重新预览，未自动重试。"
                cleanup(d)
            return {}
        require(not d.get("batch"), "验证中，请稍后更改成员")
        return update(d, a)


def read_request():
    # 100 parts, including non-BMP characters encoded as JSON surrogate pairs.
    limit = 32 * 1024 * 1024
    text = sys.stdin.read(limit + 1)
    require(len(text) <= limit, "请求过长，请拆分后重试")
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError("请求格式不完整，请核对 JSON 内容") from None


def cli():
    ap = argparse.ArgumentParser(
        description="河狸工坊 · 无参数时从标准输入读取一条 JSON"
    )
    ap.add_argument(
        "op",
        choices=[
            "state",
            "guidance",
            "restrict",
            "preview",
            "run",
            "cancel",
            "resolve",
            "backup",
            "dispatch",
            "dispatch_retry",
            *sorted(LEAD_WRITES),
            "quota",
            "restore",
        ],
    )
    ap.add_argument("--mode", choices=("confirm", "stop"), help="restrict 仅收窄原聊天派单权限")
    ap.add_argument("--kind", default="work", choices=INSTRUCTIONS)
    ap.add_argument("--output", default="")
    ap.add_argument("--folder", default="")
    ap.add_argument("--author", default="unknown")
    ap.add_argument("--tier", choices=["normal", "light", "heavy"], default="normal")
    ap.add_argument("--member", default="")
    ap.add_argument("--project", default="")
    ap.add_argument("--part", default="")
    ap.add_argument(
        "--parallel", action="store_true", help="明确点名其他成员并行处理相同文字"
    )
    ap.add_argument("--replace-job", dest="replaceJob", default="", help="已核查或已终止的独立执行单编号")
    ap.add_argument("--budget", help="要求硬预算时暂停，不向费用未知的入口发送")
    ap.add_argument("--ticket")
    ap.add_argument("--id")
    args = vars(ap.parse_args())
    if args["op"] in LEAD_WRITES | {"dispatch_retry"}:
        require(os.getenv("LEGION_LAUNCH"), "此命令需要绑定的主导窗口")
    if args["op"] in ("create_project", "assess", "accept_project"):
        body = read_request()
        require(isinstance(body, dict), "请用 JSON 对象提交")
        return dict(body, op=args["op"], v=1)
    if args["op"] in ("preview", "dispatch"):
        args["prompt"] = sys.stdin.read(24001)
    return dict(v=1, **args)


def main():
    if os.name != "nt":
        os.umask(0o077)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8-sig")
    try:
        q = cli() if len(sys.argv) > 1 else read_request()
        data = action(q)
        print(json.dumps(dict(ok=True, data=data), ensure_ascii=False))
    except Exception as exc:
        reason = (
            exc.reason
            if isinstance(exc, clients.PermissionDeniedError)
            else str(exc)
            if type(exc) == ValueError
            else "请求失败，请核对工具、文件权限或连接配置"
        )
        print(json.dumps(dict(ok=False, error=reason[:480]), ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
