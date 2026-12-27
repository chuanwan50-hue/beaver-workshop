"""Single machine offline journal. No provider, key store or host integration."""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager, closing
from pathlib import Path
from part_identity import _digest as digest


class Blocked(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Blocked(reason)


def natural(v):
    return type(v) is int and v >= 0


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def initial(catalog, limit, calls, slots):
    need(all(natural(i) for i in (limit, calls, slots)), '额度无上界')
    return dict(schema=1, generation=0, chats={}, settings=1, catalog=catalog, tasks={}, attempts={},
                auto=True, exited=False, guarded=True, compatible=True, bills={}, history={}, confirmations={},
                suspended=[], events=[], pool=dict(limit=limit, calls=calls, slots=slots, balance=limit,
                used=0, serial=0, unit='合成点', name='local'))


class LocalJournal:
    """Lifetime OS lock plus in-process serialization. Commit possible before handoff."""
    def __init__(self, folder, *, catalog=None, limit=100, calls=100, slots=20):

        self.mutex = threading.RLock()
        self.pid = os.getpid()
        self.folder = Path(folder)
        new = catalog is not None
        if new:
            self.folder.mkdir(mode=0o700)
        need(self.folder.is_dir() and not self.folder.is_symlink(), '需要独立本机目录')
        self.lock = self.folder / 'owner.lock'
        need(not self.lock.is_symlink(), '锁文件不能是链接')
        self.fd = os.open(self.lock, os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) |
                          (os.O_CREAT | os.O_EXCL if new else 0), 0o600)
        try:
            if os.name=='nt':
                import msvcrt
                try:
                    msvcrt.locking(self.fd,msvcrt.LK_NBLCK,1)
                except OSError as e:
                    raise BlockingIOError('已有收件进程') from e
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            need(os.fstat(self.fd).st_nlink==1, '锁文件被替换')
            self.identity = self.file_id(os.fstat(self.fd))
            need(self.identity==self.file_id(self.lock.lstat()), '锁身份不一致')
            for name in ['core.db', 'channel.db']:
                p = self.folder / name
                need(not p.is_symlink() and (not p.exists() if new else p.is_file() and p.stat().st_nlink==1), '账本不全')
            if new:
                s = initial(catalog, limit, calls, slots)
                s['lock'] = self.identity
                with self.db() as db:
                    db.execute('CREATE TABLE state(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)')
                    db.execute('INSERT INTO state VALUES(1,?)', (encode(s),))
                with self.db('channel.db') as db:
                    # No unique constraint on sends or posts: a double handoff must be observable.
                    db.execute('CREATE TABLE trace(kind TEXT, ref TEXT, body TEXT)')
            with self.change('启动' if new else '重开') as s:
                s['generation'] += 1
                self.generation = s['generation']
        except BaseException:
            self.close()
            raise

    @staticmethod
    def file_id(st):
        return [st.st_dev, st.st_ino, getattr(st, 'st_birthtime_ns', 0) if os.name=='nt' else getattr(st, 'st_birthtime', 0)]

    def live(self):
        need(self.fd is not None and self.pid == os.getpid(), '出口已关闭或进程不符')
        need(self.file_id(self.lock.lstat()) == self.identity, '锁已变化')

    @contextmanager
    def db(self, name='core.db'):
        self.live()
        with closing(sqlite3.connect(self.folder / name)) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            yield db

    @contextmanager
    def change(self, label, ref=None):
        with self.mutex, self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            s = json.loads(db.execute('SELECT body FROM state WHERE id=1').fetchone()[0])
            need(s['lock'] == self.identity and s['schema'] in (1,2,3,4), '不兼容或锁身份已变')
            need(s['generation'] == getattr(self, 'generation', s['generation']), '旧出口')
            yield s
            self.live()
            if label:
                if label!='重开':s['events'].append([label, ref, s['generation']])
                db.execute('UPDATE state SET body=? WHERE id=1', (encode(s),))

    def close(self):
        with self.mutex:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None

    def _emit(self, kind, ref, data):
        with self.db('channel.db') as db:
            db.execute('INSERT INTO trace VALUES(?,?,?)', (kind, ref, encode(data)))

    def _trace(self, kind, ref=None):
        with self.db('channel.db') as db:
            return [json.loads(r[0]) for r in db.execute(
                'SELECT body FROM trace WHERE kind=? AND (? IS NULL OR ref=?) ORDER BY rowid',
                (kind, ref, ref))]

    @staticmethod
    def outstanding(s):
        return {k:v['bound'] for k,v in s['attempts'].items()
                if v['state'] != 'cancelled' and 'bill' not in v}

    def budget(self):
        with self.change(None) as s:
            p = s['pool']
            pending = self.outstanding(s)
            return dict(p, pending=pending, available=max(0, min(p['limit']-p['used'], p['balance'])
                                                        - sum(pending.values())))

    def settle(self, actor, bill, balance):
        with self.change('结算', bill.get('id')) as s:
            k, ident = bill.get('ref'), bill.get('id')
            item = s['attempts'].get(k)
            need(item and item['state'] not in ('held','cancelled'), '原单不明')
            self.access(s, actor, item['task'], 'query')
            need(type(ident) is str and ident, '结算编号缺失')
            if ident in s['bills']:
                need(s['bills'][ident] == bill, '同号异账')
                return False
            pool = s['pool']
            need('bill' not in item and bill.get('final') is True and
                 bill.get('pool') == balance.get('pool') == pool['name'] and
                 bill.get('unit') == balance.get('unit') == pool['unit'] and
                 bill.get('attempt') == item['number'] and
                 natural(bill.get('cost')) and bill['cost'] <= item['bound'], '未匹配终账')
            others = self.outstanding(s)
            del others[k]
            need(balance.get('includes') == ident and balance.get('pending') == others and
                 natural(balance.get('remaining')) and natural(balance.get('serial')) and
                 natural(bill.get('serial')) and balance['serial'] >= bill['serial'] > pool['serial'],
                 '余额、未结明细或时序不足')
            pool.update(used=pool['used']+bill['cost'], balance=balance['remaining'], serial=balance['serial'])
            s['bills'][ident] = bill
            item['bill'] = ident
            return True
