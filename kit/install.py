"""Switch verified isolated programs only. Never restore a data or permission snapshot."""
from contextlib import contextmanager, ExitStack, closing
from pathlib import Path
import ast, ctypes, hashlib, json, os, re, shutil, sqlite3, stat, subprocess, sys, uuid

WIN = os.name == 'nt'
APP = 'BeaverWorkshop' if WIN else '河狸工坊.app'
TAG = 'BeaverWorkshop-isolated-v1'
INDEX = '.beaver-versions.json'
CURRENT = 'beaver-v3-vhkv-3'
LEGACY = 'beaver-v3-vhkv-2'
ID = r'v2-[0-9a-f]{32}'


def require(ok, why):
    if not ok:
        raise ValueError(why)


def checked(p):
    require(p.is_absolute() and p.resolve() == p and not p.is_symlink()
            and not str(p).startswith(('//', chr(92)*2)), '请选本机绝对路径，不支持链接或网络盘')
    if WIN:
        require(len(p.drive) == 2 and all(':' not in x and not x.endswith(('.', ' '))
                for x in p.parts[1:]), '不支持此安装路径')
    if os.path.lexists(p):
        st = p.lstat()
        require(not (getattr(st, 'st_file_attributes', 0) & 1024)
                and (stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)),
                '安装目录有链接或异常文件')
    return p


def _unique(pairs):
    d = dict(pairs)
    require(len(d) == len(pairs), '清单有重复项')
    return d


def inspect_tree(tree):
    root = checked(tree/APP)
    raw = checked(tree/'files.json').read_bytes()
    manifest = json.loads(raw.decode('utf8'), object_pairs_hook=_unique)
    require(root.is_dir() and type(manifest) is dict and manifest, '安装包不完整')
    actual = {}
    for p in root.rglob('*'):
        checked(p)
        if p.is_file():
            actual[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    require(actual == manifest, '内容或校验值有变化，保留原件')
    prefix = '' if WIN else 'Contents/Resources/'
    exe = 'BeaverWorkshop.exe' if WIN else 'Contents/MacOS/BeaverWorkshop'
    runtime = 'runtime/python.exe' if WIN else 'runtime/bin/python3.12'
    work = prefix+'v3/shared/workbench.py'
    common = ('v3/shared/ledger.py', 'v3/shared/switchboard.py', 'core/panel.py',
              'panel.html', 'bot-quick.html')
    system = (('BeaverWorkshop.dll', 'BeaverWorkshop.deps.json', 'BeaverWorkshop.runtimeconfig.json',
               'runtime/python3.dll', 'runtime/_sqlite3.pyd', 'runtime/sqlite3.dll') if WIN else
              ('runtime/lib/python3.12/sqlite3/__init__.py', 'v3/Mac/chat.py'))
    require(all(k in actual for k in (exe, prefix+runtime, work)) and
            all(prefix+k in actual for k in common+system), '缺少启动或协作组件')
    fields = {}
    for node in ast.parse((root/work).read_bytes()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ('VERSION', 'FORMAT'):
                require(name not in fields, '版本标识重复')
                fields[name] = ast.literal_eval(node.value)
    require(re.fullmatch(r'[0-9]+[.][0-9]+[.][0-9]+(?:[-.][a-zA-Z0-9]+)*', fields.get('VERSION', ''))
            and fields.get('FORMAT') in (CURRENT, LEGACY), '程序版本或资料格式无法核实')
    if fields['FORMAT'] == CURRENT:
        require(all(prefix+'v3/shared/'+k in actual for k in
                    ('work_orders.py', 'work_policy.py', 'legacy_history.py')), '缺少新账本或兼容读取组件')
    if not WIN:
        require(os.access(root/exe, os.X_OK) and os.access(root/prefix/runtime, os.X_OK), '启动文件没有执行权限')
        subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '--deep', root], check=True)
    return dict(version=fields['VERSION'], format=fields['FORMAT'],
                sha256=hashlib.sha256(raw).hexdigest(), files=len(actual))


def verify(tree):
    return inspect_tree(tree)['files']


def default():
    if WIN:
        for d in ['D:/', 'E:/']:
            if ctypes.windll.kernel32.GetDriveTypeW(d) == 3 and os.access(d, os.W_OK):
                return Path(d)/'河狸工坊隔离版'
        return Path(os.environ['LOCALAPPDATA'])/'河狸工坊隔离版'
    return Path.home()/'Applications'/'河狸工坊隔离版'


@contextmanager
def lock(p, create=False):
    checked(p)
    if not create and not p.exists():
        yield
        return
    with p.open('a+b' if create else 'r+b') as f:
        if WIN:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(os.fstat(f.fileno()), checked(p).lstat()), '安装锁已变化')
        yield


def _idle_windows():
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenMutexW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    kernel.OpenMutexW.restype = wt.HANDLE
    handle = kernel.OpenMutexW(0x100000, False, r'Local\BeaverWorkshop.V3Preview')
    if handle:
        kernel.CloseHandle(wt.HANDLE(handle))
        raise ValueError('请先从侧栏退出候选工坊')
    require(ctypes.get_last_error() == 2, '无法核实候选工坊是否已退出')


@contextmanager
def _guard(base, create=False):
    checked(base)
    require(base.parent != base, '不能使用盘符根目录')
    require(not any(os.path.lexists(p/'.beaver-isolated') for p in base.parents),
            '不能在已有安装目录中嵌套安装')
    if WIN:
        require(ctypes.windll.kernel32.GetDriveTypeW(base.anchor) in (2, 3, 6), '只支持本机磁盘')
    marker = checked(base/'.beaver-isolated')
    if not marker.exists():
        require(create and (not base.exists() or not any(base.iterdir())), '目标不是空目录或本安装器的隔离目录')
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        with marker.open('xb') as f:
            f.write(TAG.encode())
            f.flush()
            os.fsync(f.fileno())
    require(marker.read_bytes() == TAG.encode(), '无法核验安装标记')
    data = checked(base/'资料')
    root = checked(data/'工坊数据'/'协作')
    with ExitStack() as stack:
        stack.enter_context(lock(base/'.install.lock', True))
        if WIN:
            _idle_windows()
        else:
            stack.enter_context(lock(data/'.v3-preview'))
        stack.enter_context(lock(root/'原聊天'/('instance.lock' if WIN else 'app.lock')))
        stack.enter_context(lock(root/'journal'/'owner.lock'))
        checked(base/'程序')
        checked(base/'保留版本').mkdir(exist_ok=True, mode=0o700)
        yield root


def _compatible(root, target):
    """Keep the one live data root, including late results and revocations, in place."""
    marker = checked(root/'workshop.format')
    require(not os.path.lexists(root.parent/'codex-client.json'), '原聊天仍已接入，请先用原版本断开，再切换程序。')
    projects = checked(root.parent/'codex-projects')
    require(not projects.exists() or projects.is_dir() and
            all(p.suffix == '.preserved' and checked(p).is_file() for p in projects.iterdir()),
            '请先从原版撤销项目接入并核对残留登记')
    if not marker.exists():
        require(not root.exists() or not any(root.iterdir()), '协作资料缺少格式标记，保留原件')
        require(not checked(root.parent/'legion.sqlite3').exists(), '旧设置归属待核，请使用独立新目录')
        return
    require(marker.read_bytes() == CURRENT.encode(), '旧库或未知格式只能核历史，请使用独立新目录')
    require(target['format'] == CURRENT, '旧程序不能接管新库，资料与历史均保留')
    journal = checked(root/'journal')
    owner = checked(journal/'owner.lock').stat()
    identity = [owner.st_dev, owner.st_ino, getattr(owner, 'st_birthtime_ns', 0) if WIN
                else getattr(owner, 'st_birthtime', 0)]
    for name in ('core.db', 'channel.db'):
        path = checked(journal/name)
        require(path.is_file() and not any(os.path.lexists(journal/(name+s))
                for s in ('-wal', '-shm', '-journal')), '账本缺件或仍有未完成写入')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
            require(db.execute('PRAGMA quick_check').fetchall() == [('ok',)], '账本损坏，保留原件')
            if name == 'core.db':
                state = json.loads(db.execute('SELECT body FROM state WHERE id=1').fetchone()[0])
                require(state['lock'] == identity and state['schema'] in (1, 2, 3, 4), '账本归属或版本待核')
                require(not state.get('switch') or state.get('exited') is True, '请先正常退出候选工坊')
                require(all(v.get('revoked') is True for v in state.get('nativeGrants', {}).values()),
                        '旧接入许可尚未撤销，未切换程序')
            else:
                db.execute('SELECT kind,ref,body FROM trace LIMIT 0')


def _sync(folder):
    if not WIN:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _move(src, dst):
    checked(src)
    require(not os.path.lexists(checked(dst)), '切换位置被占用，保留现场')
    if sys.platform == 'darwin':
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renamex_np(os.fsencode(src), os.fsencode(dst), 4):  # RENAME_EXCL
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(dst))
    else:
        src.rename(dst)  # Windows fails on an existing destination.
    _sync(src.parent)
    _sync(dst.parent)


def _save(base, state):
    tmp = base/('.index-'+uuid.uuid4().hex)
    with tmp.open('x', encoding='utf8') as f:
        json.dump(state, f, ensure_ascii=False, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, checked(base/INDEX))
    _sync(base)


def _read(base):
    path = checked(base/INDEX)
    if not path.exists():
        require(not (base/'.beaver-indexed').exists() and not any((base/'保留版本').glob('v2-*')),
                '版本索引缺失，请保留原件')
        # A pre-index installation has no trustworthy chain of historical revisions.
        # Retain unregistered v1 backups untouched; never infer rollback order from timestamps.
        state = dict(schema=2, active=None, versions={}, pending=None)
        if (base/'程序').exists():
            key = 'v2-'+uuid.uuid4().hex
            state['active'] = key
            state['versions'][key] = dict(info=inspect_tree(base/'程序'), parent=None)
        else:
            require(not any((base/'保留版本').iterdir()) and not (base/'资料').exists(),
                    '当前程序缺失，请保留历史和资料')
        return state
    s = json.loads(path.read_text(encoding='utf8'), object_pairs_hook=_unique)
    versions = s['versions']
    require(s['schema'] == 2 and type(versions) is dict and all(re.fullmatch(ID, k) for k in versions)
            and (s['active'] in versions or s['active'] is None)
            and (s['pending'] is None or s['pending'] in versions and s['pending'] != s['active']),
            '版本索引损坏')
    seen = set()
    for key in versions:
        chain = set()
        while key is not None and key not in seen:
            require(key in versions and key not in chain, '历史顺序不明')
            chain.add(key)
            key = versions[key]['parent']
        seen.update(chain)
    require(s['active'] or s['pending'] or not versions, '当前版本不明')
    return s


def _match(path, row):
    require(checked(path).is_dir(), '版本缺件，请保留历史和资料')
    require(inspect_tree(path) == row['info'], '程序与原安装清单不符，未切换')


def _recover(base, s):
    """Reconcile recorded intent with both physical names; never replay an install."""
    old, new, rows = s['active'], s['pending'], s['versions']
    current = base/'程序'
    history = base/'保留版本'
    require(new, '没有待恢复的切换')
    target = checked(history/new)
    previous = checked(history/old) if old else None
    effective = old if old and target.exists() else new
    _compatible(base/'资料'/'工坊数据'/'协作', rows[effective]['info'])
    if target.exists():
        _match(target, rows[new])
        if old:
            require(current.exists() != previous.exists(), '切换现场不明，保留原件')
            _match(current if current.exists() else previous, rows[old])
            if not current.exists():
                _move(previous, current)
        else:
            require(not current.exists(), '发现未知程序，请保留现场')
            _move(target, current)
            s['active'] = new
    else:
        _match(current, rows[new])
        if old:
            _match(previous, rows[old])
        s['active'] = new
    s['pending'] = None
    _save(base, s)
    print('已核实当前程序', rows[s['active']]['info']['version'], s['active'], '，未恢复任何资料快照。')


def _list(base, s):
    require(not s['pending'], '切换未完成，请先运行 --recover 核对实际版本')
    current = s['active']
    for key, row in s['versions'].items():
        info = row['info']
        path = base/'程序' if key == current else base/'保留版本'/key
        try:
            require(checked(path).is_dir() and checked(path/APP).is_dir(), '缺件')
            ok = hashlib.sha256(checked(path/'files.json').read_bytes()).hexdigest() == info['sha256']
        except (ValueError, OSError):
            ok = False
        print('当前' if key == current else '历史', info['version'], key, info['sha256'][:12],
              '选中后逐件核验' if ok else '缺件或清单已变，不能切换')
    known = set(s['versions'])
    for p in (base/'保留版本').iterdir():
        if p.name not in known:
            print('索引外，保留待核', p.name)
    if current:
        print('上一个版本', s['versions'][current]['parent'] or '无')


def activate(base, src=None, *, selection=None, action=None):
    if src is not None:
        checked(src)
        require(src not in base.parents and base != src and base not in src.parents, '程序来源和安装位置必须分开')
        info = inspect_tree(src)
    with _guard(base, src is not None) as root:
        s = _read(base)
        old, rows = s['active'], s['versions']
        current, history = base/'程序', base/'保留版本'
        if action == 'recover':
            return _recover(base, s)
        require(not s['pending'], '切换未完成，请先运行 --recover 核对实际版本')
        if action in ('list', 'choose'):
            _list(base, s)
            if action == 'list':
                return
            selection = input('输入要切换的历史编号，直接回车取消 ').strip()
            if not selection:
                print('已取消')
                return
        if old:
            _match(current, rows[old])
            require(not os.path.lexists(history/old), '当前版本的保留位置已被占用')
        else:
            require(not current.exists() and not (base/'资料').exists(), '当前程序缺失，请保留现场')
        if src is not None:
            key = 'v2-'+uuid.uuid4().hex
            _compatible(root, info)
            # Persist the previous ancestry before copying. A partial copy is never a rollback target.
            if not (base/INDEX).exists():
                _save(base, s)
                checked(base/'.beaver-indexed').touch(exist_ok=True)
            target = history/key
            target.mkdir(mode=0o700)
            shutil.copytree(src/APP, target/APP, symlinks=True)
            shutil.copyfile(src/'files.json', target/'files.json')
            rows[key] = dict(parent=old, info=info)
        else:
            key = selection if selection is not None else (rows[old]['parent'] if old else None)
            require(key and key in rows and key != old, '没有保留版本或历史编号不符，请用 --list 查看')
            target = history/key
        _match(target, rows[key])
        _compatible(root, rows[key]['info'])
        s['pending'] = key
        _save(base, s)
        try:
            if old:
                _move(current, history/old)
            _move(target, current)
            _match(current, rows[key])
            _compatible(root, rows[key]['info'])
        except BaseException:
            _recover(base, s)
            raise
        s.update(active=key, pending=None)
        _save(base, s)
        print('已切换并核验', rows[key]['info']['version'], key, '。程序在', current/APP,
              '。原资料留在', base/'资料', '。未恢复旧授权。')
        return key


def main(args):
    os.umask(0o077)
    value = args[0] if args else '-'
    if value == '--ask':
        if WIN:
            if '--recover' in args:pass
            elif '--choose' in args or '--rollback' in args:
                print('请退出候选工坊和独立聊天，输入原隔离安装目录。回车使用默认位置。')
            else:
                print('河狸工坊 · 隔离安装或升级')
                print('请退出候选工坊和独立聊天。回车优先选 D、E 盘，其次是本机用户资料目录。')
                print('也可以输入空文件夹或原隔离安装目录的完整路径。')
        value = input('安装位置 ').strip().strip('"')
    if '--recover' in args and not value:return
    base = Path(value) if value and value != '-' else default()
    options = args[1:]
    if not options:
        return activate(base, Path(__file__).resolve().parent)
    if options[0] == '--rollback' and len(options) <= 2:
        return activate(base, selection=options[1] if len(options) == 2 else None)
    require(len(options) == 1 and options[0] in ('--list', '--choose', '--recover'), '未知操作')
    return activate(base, action=options[0][2:])


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception as e:
        print('安装未完成。请退出候选工坊与独立原聊天，保留原文件。', e)
        sys.exit(1)
