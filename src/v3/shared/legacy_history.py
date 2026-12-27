"""Read-only inventory for pre-order journals. No export of private content or credentials."""
from contextlib import closing
from pathlib import Path
import json, sqlite3
from ledger import need, LocalJournal, digest
from delivery import file_data

LEGACY = b'beaver-v3-vhkv-2'


def inventory(root):
    from workbench import canonical
    root = canonical(root)
    need(file_data(root/'workshop.format') == LEGACY, '旧资料格式不符')
    path = canonical(root/'journal'/'core.db')
    lock = canonical(root/'journal'/'owner.lock')
    need(path.is_file() and path.stat().st_nlink == 1 and lock.is_file() and lock.stat().st_nlink == 1,
         '原始资料不完整')
    for suffix in ('-wal','-journal'):
        side = canonical(Path(str(path)+suffix))
        need(not side.exists() or side.is_file() and side.stat().st_size==0, '旧资料仍有未合并记录，请从原版本退出后再查。未改动资料。')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True,timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        body, = db.execute('SELECT body FROM state WHERE id=1').fetchone()
        s = json.loads(body)
        need(s['lock']==LocalJournal.file_id(lock.stat()) and s['schema'] in (1,2,3,4),
             '旧库归属或格式无法核实')
    tasks = []
    for key,t in s.get('hostLead',{}).items():
        # Unknown and preflight-only states remain historical liabilities, never a new grant.
        rows = [dict(op=p['job']['op'],version=p['job']['version'],state=p['status'],
                     bodySaved=bool(p.get('result',{}).get('raw')),billed=bool(p.get('billOnly') or
                     p.get('result',{}).get('proof'))) for p in t['steps']]
        tasks.append(dict(ref=key,attempts=rows,finished=bool(t.get('finish'))))
    return dict(source='legacy',readOnly=True,send=False,resume=False,automaticMigration=False,
                tasks=tasks,localCount=len(s.get('tasks',{})),snapshot=digest(s),
                notice='旧版历史只读。未决工作仍归原号，未迁移授权或恢复旧队列。')
