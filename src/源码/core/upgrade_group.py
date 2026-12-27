"""Offline group handoff. Keep claims, old plugins and credentials out of the active tree."""
import hashlib
import json
import os
import sqlite3
import shutil
from contextlib import closing
from pathlib import Path

from upgrade_v4 import DB, REVOKED, _file_id, _record, check, require

GROUPS = ('channels', 'video', 'media', 'rules', 'claims', 'bindings', 'plugins', 'recovery')
DATABASES = {'channels.sqlite3':'channels', 'video_jobs.sqlite3':'video', 'claims.sqlite3':'claims'}
CUSTOM = {'分享版.md':'rules', '自定义规则.md':'rules'}


def digest(p):
    with p.open('rb') as source:
        return hashlib.file_digest(source,'sha256').hexdigest()


def inventory(home):
    """Record exact relative names, physical file identities and contents, including unused groups."""
    report = {name:{} for name in GROUPS}
    for p in sorted(home.rglob('*')):
        rel = p.relative_to(home)
        require(p.resolve(strict=True) == p and not p.is_symlink(), '资料含链接或重定向')
        if p.is_dir():
            require(rel.parts[0] in ('videos','bindings','plugins','recovery'), '未识别的资料目录')
            continue
        if rel.as_posix() == DB:
            continue
        group = DATABASES.get(rel.as_posix()) or CUSTOM.get(rel.as_posix())
        if len(rel.parts)>1:
            group = {'videos':'media','bindings':'bindings','plugins':'plugins','recovery':'recovery'}.get(rel.parts[0])
        require(group, '未识别文件或存在未收妥的数据库日志')
        report[group][rel.as_posix()] = dict(identity=_file_id(p),sha256=digest(p),size=p.stat().st_size)
    return report


def preflight(home, expected, locks):
    require(isinstance(expected,dict) and set(expected)==set(GROUPS)
            and inventory(home)==expected, '整组清单缺失、换卷或实物已变')
    media=set()
    for name,group in DATABASES.items():
        if not expected[group]:
            continue
        path=home/name
        db=locks.enter_context(closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=.2)))
        db.execute('BEGIN IMMEDIATE')
        require(db.execute('PRAGMA integrity_check').fetchall()==[('ok',)], '附属资料库损坏')
        if group=='video':
            import video_jobs
            check(db,1)
            for jid,state,raw in db.execute('SELECT id,status,local_path FROM jobs'):
                require(state in ('denied','completed','failed','cancelled'), '视频任务尚未结清')
                if raw or state=='completed':
                    require(state=='completed' and raw and video_jobs._is_safe_saved_path(home,jid,raw),
                            '视频回片与原任务不符')
                    media.add(Path(raw).relative_to(home).as_posix())
        if group=='channels':
            import channel_book
            channel_book._verify_schema_tables(db)
        if group=='claims':
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            require({'projects','balance'}<=tables and not tables-{'projects','balance','origin_v1'},
                    '认领库格式不明，须先核对')
            require(not db.execute('SELECT 1 FROM balance WHERE "left" IS NULL OR "left"<0').fetchone(),
                    '共享次数待核')
    require(media == set(expected['media']), '回片索引和实物不一致')


def preserve(home,dest,expected):
    """Save an exact private backup. Never activate legacy integrations or grants."""
    backup=dest.parent/'group.snapshot'
    backup.mkdir(mode=0o700)
    for group,records in expected.items():
        for rel,entry in records.items():
            original=home/rel
            saved=backup/rel
            saved.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            shutil.copyfile(original,saved)
            saved.chmod(0o600)
            require(digest(saved)==entry['sha256'] and _file_id(original)==entry['identity'], '附属备份不一致')
            if group not in ('rules','media','channels','video'):
                continue
            target=dest/rel
            target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            shutil.copyfile(saved,target)
            target.chmod(0o600)
            if group in ('channels','video'):
                with closing(sqlite3.connect(target)) as db, db:
                    db.execute('UPDATE channels SET enabled=0')
                    if group=='video':
                        db.execute("UPDATE settings SET default_channel=''")
                        for jid,raw in db.execute("SELECT id,local_path FROM jobs WHERE local_path!=''").fetchall():
                            db.execute('UPDATE jobs SET local_path=? WHERE id=?',(str(dest/'videos'/Path(raw).name),jid))
                    require(db.execute('PRAGMA integrity_check').fetchall()==[('ok',)], '附属目标库未通过校验')
    require(inventory(home)==expected, '旧资料已变化，未切换')
    summary=dict(original=expected, backup=inventory(backup),target=inventory_payload(dest))
    path=dest.parent/'group.json'
    with path.open('x',encoding='utf-8') as f:
        json.dump(summary,f,ensure_ascii=False,sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    return digest(path)


def inventory_payload(home):
    result={}
    for p in home.rglob('*'):
        require(not p.is_symlink() and p.resolve(strict=True)==p,'目标资料含链接')
        if p.is_file() and p.name not in (DB,'.freeze','.ready'):
            result[p.relative_to(home).as_posix()]=dict(identity=_file_id(p),sha256=digest(p))
    return result


def validate(lab,state):
    if not state.get('group'):
        return
    path=lab/'v4/group.json'
    _file_id(path)
    require(digest(path)==state['group'], '整组交接清单异常')
    manifest=json.loads(path.read_text(encoding='utf-8'))
    require(inventory(lab/'v3/工坊数据')==manifest['original'] and
            inventory(lab/'v4/group.snapshot')==manifest['backup'] and
            inventory_payload(lab/'v4/工坊数据')==manifest['target'], '关联资料已分叉，暂停恢复')


def restore_paused(lab,transaction,*,clear):
    """Rollback an unchanged isolated switch. Never reactivate the retired DB or install a plugin."""
    lab=Path(lab)
    require(lab.is_absolute() and lab.resolve()==lab and lab.name.startswith('v4-rehearsal-')
            and (lab/'OFFLINE').read_bytes()==b'synthetic-only' and clear is True,'须由原隔离入口核清占用')
    journal=lab/'v4/switch.json'
    _file_id(journal)
    state=json.loads(journal.read_text(encoding='utf-8'))
    require(state['phase']=='complete' and state['id']==transaction and state.get('group')
            and len(transaction)==32 and all(c in '0123456789abcdef' for c in transaction),'切换归属不符')
    old=lab/'v3/工坊数据'/DB
    active=lab/'v4/工坊数据'
    saved=lab/'v4/offline.snapshot'
    require(_file_id(old)==state['old'] and _file_id(active/DB)==state['new'] and
            _file_id(saved) and digest(saved)==state['source'],'旧库、目标或快照已变化')
    validate(lab,state)
    output=lab/('recovered-'+transaction)
    require(not output.exists() and not output.is_symlink(), '已有恢复结果，不覆盖')
    with closing(sqlite3.connect((active/DB).as_uri()+'?mode=rw',uri=True,timeout=.2)) as db:
        db.execute('BEGIN IMMEDIATE')
        check(db,4)
        require(digest(active/DB)==state['destination'] and (active/'.ready').is_file()
                and not (active/'.freeze').exists(), '新库有新增记录，须先对账')
        output.mkdir(mode=0o700)
        root=output/'工坊数据'
        root.mkdir(mode=0o700)
        (root/'.freeze').write_text('只供核对，不自动启用旧入口',encoding='utf-8')
        shutil.copyfile(saved,root/DB)
        with closing(sqlite3.connect(root/DB)) as target,target:
            check(target,3)
            data=json.loads(target.execute('SELECT body FROM team WHERE id=1').fetchone()[0])
            for k in REVOKED:
                data.pop(k,None)
            data.update(paused=True,lead='',tickets=[])
            target.execute('UPDATE team SET body=? WHERE id=1',(json.dumps(data,ensure_ascii=False),))
        shutil.copytree(lab/'v4/group.snapshot',output/'附属原件')
        result=inventory(output/'附属原件')
        ref=inventory(lab/'v4/group.snapshot')
        for group,records in ref.items():
            require(set(records)==set(result[group]) and
                    all(result[group][k]['sha256']==v['sha256'] for k,v in records.items()), '整组回退不一致')
        validate(lab,state)
        _record(lab,dict(state,phase='rolled-back'))
        (active/'.ready').rename(active/'.freeze')
        (output/'已恢复待核').write_text(transaction,encoding='utf-8')
    return output
