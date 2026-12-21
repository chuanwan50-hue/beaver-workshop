"""Read an authorized historic answer without acquiring a send or first-claim right.

All context and the live evidence resolver belong to a verified host adapter.
A job number, copied database, new send grant or text in the conversation is insufficient.
"""
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from contextlib import closing

from beaver_register import identity, check
from dispatch_guard import system_user


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',',':')).encode()).hexdigest()


def capture(source, target, data):
    """Save only a hashed read scope and an expiry, never an active grant."""
    target.execute('''CREATE TABLE history_scope_v4(
      scope TEXT PRIMARY KEY, expires REAL NOT NULL, created REAL NOT NULL)''')
    target.execute('CREATE TABLE history_original_v4(job TEXT PRIMARY KEY, original TEXT NOT NULL)')
    tables={r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'beaver' not in tables:
        return
    for job,raw in source.execute('SELECT id,body FROM beaver'):
        row=json.loads(raw)
        if row.get('frozenV3') or row.get('botRoom') or row.get('status') not in ('received','manual','accepted','replaced','rejected'):
            continue
        target.execute('INSERT INTO history_original_v4 VALUES(?,?)',(job,fingerprint(row)))
    grants=list((data.get('nativeGrants') or {}).items())+[('opencode',data.get('beaverGrant'))]
    for host,g in grants:
        if (not g or not g.get('id') or g.get('revoked') or not g.get('allow_rules')
                or type(g.get('expires')) not in (int,float) or g['expires']<=time.time()):
            continue
        lead=g.get('lead',{})
        if not lead.get('provider') or not lead.get('model'):
            continue
        for project,info in g.get('projects',{}).items():
            if not isinstance(info.get('identity'),list) or len(info['identity'])!=2:
                continue
            scope=fingerprint([system_user(),host,g['id'],project,info['identity'],lead['provider']+'/'+lead['model']])
            target.execute('INSERT INTO history_scope_v4 VALUES(?,?,?)',(scope,g['expires'],g.get('created',0)))


def read(home, ctx, job, *, verify_current):
    """No fallback to current read/write services. Verify on every call including reopen."""
    home=Path(home)
    path=home/'legion.sqlite3'
    check(home.resolve()==home and path.is_file() and not path.is_symlink() and path.stat().st_nlink==1
          and (home/'.ready').is_file() and not (home/'.freeze').exists(),'历史库尚未完成切换')
    from upgrade_v4 import verify_ready
    verify_ready(home)
    required=('host','grant','project','model','sid','turn','cid','instance')
    check(all(isinstance(ctx.get(k),str) and ctx[k].strip() for k in required),'缺少当前宿主证据')
    scope=fingerprint([system_user(),ctx['host'],ctx['grant'],ctx['project'],identity(Path(ctx['project'])),ctx['model']])
    who=fingerprint([ctx['grant'],ctx['project'],ctx['sid'],ctx['model']])
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        check(db.execute('PRAGMA user_version').fetchone()==(4,),'历史库代次不符')
        grant=db.execute('SELECT expires,created FROM history_scope_v4 WHERE scope=?',(scope,)).fetchone()
        check(grant and grant[1]<=time.time()<grant[0],'历史读取范围不符或已过期')
        stored=db.execute('SELECT b.body,h.original FROM beaver b JOIN history_original_v4 h ON b.id=h.job WHERE b.id=?',(job,)).fetchone()
        check(stored is not None,'没有可核的原答')
        row=json.loads(stored[0])
        check(row.pop('frozenV3',None) is True and row.pop('legacyReadState',None)=='历史领取待核','旧单尚未核对')
        digest=row.pop('legacyReplySha256',None)
        check(row.get('id')==job and row.get('owner')==who and fingerprint(row)==stored[1],'原单归属或版本不符')
        reply=row['reply']
        check(reply.get('model')==row.get('model') and reply.get('model') and
              hashlib.sha256(reply['text'].encode()).hexdigest()==digest,'原件或型号不符')
        proof=verify_current(dict(ctx),job,stored[1])
        check(type(proof) is dict and proof.get('read_only') is True and proof.get('valid') is True
              and proof.get('scope')==scope and proof.get('owner')==who and proof.get('original')==stored[1]
              and proof.get('job')==job and proof.get('user')==system_user() and proof.get('action')=='read'
              and proof.get('host_call')==[ctx[k] for k in ('turn','cid','instance')]
              and type(proof.get('expires')) in (int,float) and time.time()<min(proof['expires'],grant[0]),
              '原读取权已撤销、过期或未核实')
        return dict(id=job,answer=reply['text'],model=row['model'],status=row['status'],
                    digest=fingerprint(reply['text']),historical=True,claim='历史领取待核')
