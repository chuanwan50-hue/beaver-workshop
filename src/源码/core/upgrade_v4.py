"""Offline rehearsal on a disposable, explicitly marked v3 copy. No automatic install or downgrade."""
import hashlib
import os
import uuid
import json
import tempfile
import sqlite3
from contextlib import closing, ExitStack
from pathlib import Path

DB = "legion.sqlite3"
RETIRED = 40004
REVOKED = ("nativeGrants", "beaverGrant", "chatLink", "globalLink", "leadLaunch", "leadRead", "plan",
           "scan", "extensionScope", "botBindings", "quickPolicy", "globalReads", "codexLeadSig")

def require(ok, reason):
    if not ok:
        raise ValueError(reason)

def check(db, version):
    require(db.execute("pragma integrity_check").fetchall() == [("ok",)] and
            db.execute("pragma user_version").fetchone() == (version,), "数据库损坏或代次不符")

def inactive_draft(data):
    """Recover a pre-panel selection without assigning a client or granting a new role."""
    import panel
    require(not data.get("until") and not data.get("previous"), "临时偏好须先核对")
    kinds = list(panel.KINDS)
    # Match the offline panel's catalogue and effort defaults. New roles start disabled.
    catalog = [
        ['gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6.1-sol', 'gpt-6-astra', 'gpt-6-sol', 'gpt-6-luna', 'gpt-5.6-sol', 'gpt-5.6-terra', 'gpt-5.6-luna', 'codex-auto-review'],
        ['gemini-4-neon', 'gemini-4-carbon', 'gemini-4-hydrogen'],
        ['claude-opus-5-5', 'claude-sonnet-4-6', 'claude-haiku-4-5'],
        ['workbuddy/deepseek-v4.1-flash', 'workbuddy/glm-5.3-flash'],
    ]
    slots = [[[([0, 1, 2, 0][j] if i == 1 else 0),
               3 if i == 3 or (i == 1 and j == 1) else 4] for j in range(4)] for i in range(4)]
    rows = [{name: [False]*5 for name in models} for models in catalog]
    roles = [[False]*3 for _ in kinds]
    enabled = [False]*4
    sources = {s["id"]: s["kind"] for s in data["sources"]}
    positions = {}
    for member in data["members"]:
        kind = sources.get(member["source"])
        require(kind in kinds, "旧来源不支持自动映射")
        i = kinds.index(kind)
        require(i not in positions.values() and member["id"] not in positions, "旧成员对应不唯一，请单独核对")
        positions[member["id"]] = i
        model = member["model"]
        if model not in catalog[i]:
            catalog[i].append(model)
        for slot in slots[i]:
            slot[0] = catalog[i].index(model)
        enabled[i] = member["enabled"]
        old_roles = [role in member["roles"] for role in ("lead", "work", "review")]
        rows[i][model] = [enabled[i], *old_roles, False]
        if enabled[i]:
            roles[i] = old_roles
    selected = [data.get(k) for k in ("lead", "prefer", "review")]
    require(all(not mid or mid in positions for mid in selected), "旧分工成员不完整")
    lead, work, review = [positions.get(mid, -1) for mid in selected]
    require(all(i == -1 or roles[i][r] for r, i in enumerate((lead, work, review))), "旧分工岗位不匹配")
    order = [work] if work >= 0 else []
    audits = [0, 0, 0, 1]
    if work < 0 or work == lead:
        work = next((i for i in range(4) if roles[i][1] and i != lead), -1)
    reviewer = review if review >= 0 else next(
        (i for i in range(4) if roles[i][2] and i != lead and audits[i] != 1), -1)
    return panel.checked(dict(kinds=kinds, r=[lead, work, reviewer], order=order, review=review,
                              term=0, old=0, until=0, previous=[], flags=[False]*6, enabled=enabled,
                              roles=roles, audits=audits, catalog=catalog, model=slots,
                              modelRoles=dict(version=1, sources=[""]*4, rows=rows)))


def migrate_copy(lab, checkpoint=lambda stage: None, *, snapshot_sha256=None, group_manifest=None):
    """Use only a disposable v3 copy. A de-authorized snapshot needs a separate, pinned input."""
    lab = Path(lab)
    marker = lab / "OFFLINE"
    pinned = snapshot_sha256 is not None
    require(lab.is_absolute() and lab.resolve(strict=True) == lab and lab.name.startswith("v4-rehearsal-")
            and marker.is_file() and not marker.is_symlink()
            and marker.read_bytes() == (b"deauthorized-copy-v3" if pinned else b"synthetic-only"),
            "仅限隔离演练目录")
    old = lab / "v3" / "工坊数据" / DB
    dest = lab / "v4" / "工坊数据"
    require(old.resolve(strict=True) == old and old.stat().st_nlink == 1 and old.is_file(),
            "来源或目标不唯一")
    require(not dest.parent.exists() and not dest.parent.is_symlink(), "已有目标，禁止重复迁移")
    if pinned:
        require(set(old.parent.iterdir()) == {old}, "还有关联文件，请先核实")
    require(group_manifest is not None or not any(f.is_symlink() or f.name not in (DB, DB+"-wal", DB+"-shm", DB+"-journal")
                    for f in old.parent.iterdir()), "存在其他库或资料，先核可兼容的写入者")
    with ExitStack() as locks, closing(sqlite3.connect(old.as_uri()+"?mode=rw", uri=True, timeout=.2, isolation_level=None)) as source:
        import upgrade_group
        group_digest=None
        if group_manifest is not None:
            require(not pinned, "须先按完整资料核准来源")
            upgrade_group.preflight(old.parent, group_manifest, locks)
        source.execute("BEGIN IMMEDIATE")
        check(source, 3)
        require(not source.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone(),
                "未知写入者，停止迁移")
        data = json.loads(source.execute("SELECT body FROM team WHERE id=1").fetchone()[0])
        require(not data.get("batch") and not data.get("unresolved") and
                not any(j.get("status") in ("运行中","取消中","待核查") for j in data["jobs"]),
                "仍有旧入口工作，保留原库，待结清")
        if group_manifest is not None:
            require(data.get("paused") is True and not data.get("tickets"), "旧入口尚未暂停或有待办")
            for g in [*(data.get("nativeGrants") or {}).values(), data.get("beaverGrant")]:
                if g:
                    require(type(g.get("used")) is int and type(g.get("calls")) is int
                            and 0 <= g["used"] <= g["calls"], "旧授权次数冲突")
        if pinned:
            require(hashlib.sha256(source.serialize()).hexdigest() == snapshot_sha256, "副本摘要不符")
            require(source.execute("SELECT name,type FROM sqlite_master").fetchall() == [("team","table")]
                    and source.execute("SELECT id FROM team").fetchall() == [(1,)], "仅允许已核对的单主表")
            require(data.get("paused") is True and not data.get("tickets")
                    and all(j.get("status") == "已完成" and j.get("acceptedAt") for j in data["jobs"]),
                    "旧入口未暂停或工单未结清")
            require(not any(data.get(k) for k in (*REVOKED, "panelActive"))
                    and not any(s.get("secret") for s in data["sources"]), "请先隔离旧授权")
        tables={r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "beaver" in tables:
            for jid,raw in source.execute('SELECT id,body FROM beaver'):
                j=json.loads(raw)
                require(j.get("id")==jid and j.get("status") in ("received","accepted","rejected","replaced","manual"),
                        "旧单状态或占用待核，停止转换")
                require(isinstance(j.get("reply"),dict) and isinstance(j["reply"].get("text"),str)
                        and j["reply"]["text"].strip(), "原答不完整，停止转换")
        if "dispatch_v4" in tables:
            require(not source.execute("SELECT 1 FROM dispatch_v4 WHERE phase IS NULL OR phase!='received' LIMIT 1").fetchone(),
                    "有未决外部交出记录")
        # Keep the original jobs intact. The projection and legacy state command enforce the seal.
        data["sealedLegacyJobs"] = [j["id"] for j in data["jobs"]]
        data["priorSelection"] = {k: data.get(k) for k in ("lead", "prefer", "review", "locks")}
        active = data.pop("panelActive", None)
        # Independent read-only snapshots. Never infer new grants from a stale selection.
        if active is not None:
            data["retiredPanelActive"] = active
        if not data.get("panelDraft"):
            if active:
                data["panelDraft"] = active
            elif data["members"]:
                data["panelDraft"] = inactive_draft(data)
        # Publish the freeze marker and incompatible placeholder together. No v3 at the new path.
        stage = Path(tempfile.mkdtemp(dir=lab, prefix="staging-"))
        root = stage / dest.name
        root.mkdir(mode=0o700)
        (root / ".freeze").write_text("未完成，保留两侧，禁止另建空库")
        with closing(sqlite3.connect(root / DB)) as blocker:
            blocker.execute(f"PRAGMA user_version={RETIRED}")
            check(blocker, RETIRED)
        stage.rename(dest.parent)
        pending = dest / ".freeze"
        backup = lab / "v4" / "offline.snapshot"
        with closing(sqlite3.connect(old.as_uri()+"?mode=ro", uri=True)) as reader, \
             closing(sqlite3.connect(backup)) as copy, closing(sqlite3.connect(":memory:")) as target:
            reader.backup(copy)
            check(copy, 3)
            copy.backup(target)
            check(target, 3)
            require(list(reader.iterdump()) == list(copy.iterdump()) == list(target.iterdump()), "整库恢复演练不一致")
            transaction=uuid.uuid4().hex
            backup_hash=hashlib.sha256(backup.read_bytes()).hexdigest()
            if group_manifest is not None:
                group_digest=upgrade_group.preserve(old.parent,dest,group_manifest)
            def mark(phase):
                _record(lab,dict(id=transaction,phase=phase,group=group_digest,old=_file_id(old),new=_file_id(dest/DB),
                                 source=backup_hash,destination=hashlib.sha256((dest/DB).read_bytes()).hexdigest()))
                checkpoint(phase)
            mark("backup")
            import history_v4
            history_v4.capture(reader,target,data)
            target.commit()
            # Keep receipts, projects, reservations, grant usage and custom rules. Never reactivate grants.
            old_grants=list((data.get("nativeGrants") or {}).values()) + [data.get("beaverGrant")]
            data["retiredUsage"]=[{"used":g.get("used"), "limit":g.get("calls")} for g in old_grants if g]
            data.update(paused=True, lead="", tickets=[], rev=data["rev"]+1, leadEpoch=data.get("leadEpoch", 0)+1)
            data["accessRev"] = data["rev"]
            for name in REVOKED:
                data.pop(name, None)
            with target:
                target.execute("UPDATE team SET body=? WHERE id=1", (json.dumps(data,ensure_ascii=False,separators=(",",":")),))
                target.execute("PRAGMA user_version=4")
                tables = {r[0] for r in target.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "bot_rooms" in tables:
                    target.execute("UPDATE bot_rooms SET active=0,epoch=epoch+1")
                if "bot_panel" in tables:
                    target.execute("DELETE FROM bot_panel")
                if "beaver" in tables:
                    for key, raw in target.execute("SELECT id,body FROM beaver").fetchall():
                        j=json.loads(raw)
                        j["frozenV3"]=True
                        j["legacyReadState"]="历史领取待核"
                        j["legacyReplySha256"]=hashlib.sha256(j["reply"]["text"].encode()).hexdigest()
                        target.execute("UPDATE beaver SET body=? WHERE id=?", (json.dumps(j,ensure_ascii=False),key))
            check(target,4)
            with closing(sqlite3.connect(dest/DB)) as written:
                check(written, RETIRED)
                target.backup(written)
                check(written, 4)
                require(list(written.iterdump()) == list(target.iterdump()), "新库与内存转换不一致")
            mark("prepared")
        if group_digest:
            upgrade_group.validate(lab,dict(group=group_digest))
        # Stale connections to the OLD inode cannot write, even if they skip the version check.
        for idx,(table,) in enumerate(source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()):
            for verb in ("INSERT","UPDATE","DELETE"):
                source.execute(f'CREATE TRIGGER retired_{idx}_{verb} BEFORE {verb} ON "{table.replace(chr(34),chr(34)*2)}" '
                               "BEGIN SELECT RAISE(ABORT,'retired'); END")
        source.execute(f"PRAGMA user_version={RETIRED}")
        source.commit()
        mark("retired")
        with closing(sqlite3.connect((dest/DB).as_uri()+"?mode=ro",uri=True)) as db:
            check(db,4)
            require(json.loads(db.execute("SELECT body FROM team WHERE id=1").fetchone()[0]) == data,
                    "落盘复核不一致")
        _record(lab,dict(id=transaction,phase="complete",group=group_digest,old=_file_id(old),new=_file_id(dest/DB),
                         source=backup_hash,destination=hashlib.sha256((dest/DB).read_bytes()).hexdigest()))
        pending.rename(dest/".ready")
        return hashlib.sha256(backup.read_bytes()).hexdigest()

def _file_id(path):
    require(path.is_file() and path.resolve()==path and path.stat().st_nlink==1,"资料文件不唯一")
    info=path.stat()
    return [str(info.st_dev),str(info.st_ino)]


def _record(lab, record):
    path=lab/"v4"/"switch.json"
    tmp=path.with_name(record["id"]+"."+uuid.uuid4().hex+".tmp")
    with tmp.open("x",encoding="utf-8") as f:
        json.dump(record,f,ensure_ascii=False,sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp,path)


def resume_copy(lab, transaction, *, clear):
    """Resume a verified, offline handoff. Never overwrite either side or reinstate permissions."""
    lab=Path(lab)
    require(lab.is_absolute() and lab.resolve()==lab and lab.name.startswith("v4-rehearsal-")
            and (lab/"OFFLINE").read_bytes()==b"synthetic-only","只接受原隔离演练位置")
    old=lab/"v3"/"工坊数据"/DB
    dest=lab/"v4"/"工坊数据"
    backup=lab/"v4"/"offline.snapshot"
    journal=lab/"v4"/"switch.json"
    _file_id(journal)
    state=json.loads(journal.read_text())
    require(isinstance(transaction,str) and transaction==state["id"] and len(transaction)==32,"切换编号不符")
    require(state["old"]==_file_id(old) and state["new"]==_file_id(dest/DB),"原件或所在磁盘已变")
    _file_id(backup)
    require(hashlib.sha256(backup.read_bytes()).hexdigest()==state["source"],"备份已变")
    import upgrade_group
    upgrade_group.validate(lab,state)
    recovery=lab/("recovered-"+transaction)
    require(state["phase"]!="rolled-back" and not recovery.exists() and not recovery.is_symlink(),
            "已发起整组回退，不得重新启用新端")
    if state["phase"]=="complete":
        if (dest/".freeze").is_file() and not (dest/".ready").exists():
            require(clear is True and hashlib.sha256((dest/DB).read_bytes()).hexdigest()==state["destination"],
                    "未能核对登记提交后的断点")
            (dest/".freeze").rename(dest/".ready")
        verify_ready(dest)
        return "already-complete"
    require((dest/".freeze").is_file() and not (dest/".ready").exists(),"冻结记录不完整")
    require(clear is True,"尚有迟件、占用或撤权待核")
    with closing(sqlite3.connect(old.as_uri()+"?mode=rw",uri=True,timeout=.2)) as source, \
         closing(sqlite3.connect(backup.as_uri()+"?mode=ro",uri=True)) as saved, \
         closing(sqlite3.connect((dest/DB).as_uri()+"?mode=rw",uri=True,timeout=.2)) as target:
        source.execute("BEGIN IMMEDIATE")
        target.execute("BEGIN IMMEDIATE")
        check(saved,3)
        require(hashlib.sha256((dest/DB).read_bytes()).hexdigest()==state["destination"],"新库有变化，禁止回退或覆盖")
        version=source.execute("PRAGMA user_version").fetchone()[0]
        if state["phase"] in ("backup","prepared") and version==3:
            check(source,3)
            require(list(source.iterdump())==list(saved.iterdump()),"两侧已分叉，先核原单")
            # Roll back only the unpublished stage. Retain it and the original backup for audit.
            require(json.loads(source.execute("SELECT body FROM team WHERE id=1").fetchone()[0]).get("paused") is True,
                    "旧入口未暂停")
            disposition="keep-source"
        else:
            require(version==RETIRED and state["phase"] in ("prepared","retired"),"切换阶段不匹配")
            check(source,RETIRED)
            check(target,4)
            require(json.loads(target.execute("SELECT body FROM team WHERE id=1").fetchone()[0]).get("paused") is True,
                    "新入口未暂停")
            for table, in saved.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                ident='"'+table.replace('"','""')+'"'
                require(source.execute("SELECT * FROM "+ident).fetchall()==saved.execute("SELECT * FROM "+ident).fetchall(),
                        "旧库有新增记录，先核原单")
            disposition="resume-target"
        if disposition=="resume-target":
            _record(lab,dict(state,phase="complete"))
            (dest/".freeze").rename(dest/".ready")
    if disposition=="keep-source":
        (lab/"v4").rename(lab/("unpublished-"+transaction))
    return disposition


def verify_ready(home):
    """All migrated writers must see the original completed handoff, even after a restart."""
    home=Path(home)
    journal=home.parent/'switch.json'
    _file_id(journal)
    _file_id(home/'.ready')
    state=json.loads(journal.read_text(encoding='utf-8'))
    tx=state.get('id')
    require(isinstance(tx,str) and len(tx)==32 and all(c in '0123456789abcdef' for c in tx), '切换编号异常')
    recovery=home.parent.parent/('recovered-'+tx)
    require(not recovery.exists() and not recovery.is_symlink(), '本次切换已回退，禁止启用新端')
    require(state.get('phase')=='complete' and state.get('new')==_file_id(home/DB)
            and not (home/'.freeze').exists(), '切换登记与当前库不符')


def upgrade_public(home):
    """First desktop read only. Back up a closed public ledger, then convert in one transaction."""
    from registry_host import _unique
    import history_v4
    path = home / DB
    if not os.path.lexists(path):
        return
    require(home.name == '工坊数据' and not os.path.lexists(home/'.freeze'), '旧资料切换未完成')
    ident = _file_id(path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=5, isolation_level=None)) as db:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 4:
            return
        require(version in (1,2,3), '不支持的旧资料代次，保留原库')
        db.execute('BEGIN IMMEDIATE')
        check(db, version)
        require(not os.path.lexists(home/'.ready') and not os.path.lexists(home.parent/'受管安装')
                and not db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone(),
                '旧资料存在其他管理记录，请核准原安装')
        rows = db.execute('SELECT id,body FROM team').fetchall()
        require(len(rows)==1 and rows[0][0]==1, '无法核对原团队，未转换')
        data = json.loads(rows[0][1], object_pairs_hook=_unique)
        require(isinstance(data,dict) and type(data.get('rev')) is int and data['rev']>=0 and
                all(isinstance(data.get(k),list) for k in ('members','sources','jobs','tickets')),
                '旧团队结构不完整，未转换')
        require(not data.get('batch') and not data.get('unresolved') and not data.get('isolatedOpenCode')
                and not any(j['status'] in ('运行中','取消中','待核查') for j in data['jobs']),
                '请先在原程序结清待核任务')
        grants = list((data.get('nativeGrants') or {}).values()) + [data.get('beaverGrant')]
        for g in filter(None,grants):
            require('familyPort' not in g and type(g.get('used')) is int and type(g.get('calls')) is int
                    and 0<=g['used']<=g['calls'], '原登记或次数需要单独核对')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require(not tables.intersection({'managed_draft_v1','history_scope_v4','history_original_v4'}),
                '旧库已包含新版记录，禁止重复转换')
        if 'dispatch_v4' in tables:
            require(not db.execute("SELECT 1 FROM dispatch_v4 WHERE phase IS NULL OR phase!='received' LIMIT 1").fetchone(),
                    '旧委托有未核回件')
        history = []
        if 'beaver' in tables:
            for jid, raw in db.execute('SELECT id,body FROM beaver'):
                j = json.loads(raw,object_pairs_hook=_unique)
                require(j['id']==jid and j['status'] in ('received','accepted','rejected','replaced','manual')
                        and isinstance(j.get('reply'),dict) and isinstance(j['reply'].get('text'),str)
                        and j['reply']['text'].strip(), '旧单状态或原答待核，未转换')
                j.update(frozenV3=True, legacyReadState='历史领取待核',
                         legacyReplySha256=hashlib.sha256(j['reply']['text'].encode()).hexdigest())
                history.append((json.dumps(j,ensure_ascii=False),jid))
        # Other data (media, rules and channels) stays at its original location.
        video = home / 'video_jobs.sqlite3'
        if os.path.lexists(video):
            _file_id(video)
            with closing(sqlite3.connect(video.as_uri()+'?mode=ro',uri=True)) as v:
                require(not v.execute("SELECT 1 FROM jobs WHERE status IS NULL OR status NOT IN ('denied','completed','failed','cancelled') LIMIT 1").fetchone(),
                        '视频任务尚未结清，保留原资料')
        backup = home / ('pre-v4-'+uuid.uuid4().hex+'.backup')
        os.close(os.open(backup,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(backup)) as saved:
            source.backup(saved)
            check(saved,version)
            require(_file_id(path)==ident and list(saved.iterdump())==list(source.iterdump()),'原资料备份未通过')
            history_v4.capture(source,db,data)
        data['sealedLegacyJobs'] = [j['id'] for j in data['jobs']]
        data['priorSelection'] = {k:data.get(k) for k in ('lead','prefer','review','locks')}
        active = data.pop('panelActive',None)
        if active:
            data['retiredPanelActive'] = active
            if not data.get('panelDraft'):
                data['panelDraft'] = active
        elif not data.get('panelDraft') and data['members']:
            try:
                data['panelDraft'] = inactive_draft(data)
            except (ValueError,KeyError,TypeError,IndexError):
                # Keep unmatched sources and assignments for manual review, never select a substitute.
                data['notice'] = '已保留旧成员和历史，请重新选择分工。'
        data['retiredUsage'] = [dict(used=g['used'],limit=g['calls']) for g in grants if g]
        for name in (*REVOKED,'leadMode','coveragePlans'):
            data.pop(name,None)
        for m in data['members']:
            for key in ('probeSig','lastProbe','session'):
                m.pop(key,None)
        data.update(paused=True,lead='',tickets=[],rev=data['rev']+1,leadEpoch=data.get('leadEpoch',0)+1,
                    accessRev=data['rev']+1,upgradeBackup=backup.name)
        if history:
            db.executemany('UPDATE beaver SET body=? WHERE id=?',history)
        if 'bot_rooms' in tables:
            db.execute('UPDATE bot_rooms SET active=0,epoch=epoch+1')
        if 'bot_panel' in tables:
            db.execute('DELETE FROM bot_panel')
        db.execute('UPDATE team SET body=? WHERE id=1',(json.dumps(data,ensure_ascii=False,separators=(',',':')),))
        db.execute('PRAGMA user_version=4')
        check(db,4)
        require(_file_id(path)==ident and json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0])==data,
                '迁移后复核失败，保留原资料')
        db.commit()
