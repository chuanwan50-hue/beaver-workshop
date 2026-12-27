"""Restricted host executors. Only work_tools admits actions and supplies inputs."""
import difflib
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit

from ledger import Blocked, need


def sha(data):
    return hashlib.sha256(data).hexdigest()


def target(p):
    """One exact existing regular file in a dedicated, trusted local copy."""
    root, rel = Path(p.root), Path(p.source)
    need(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir()
         and not str(root).startswith(('//', '\\\\')) and not rel.anchor
         and rel.parts and not set(rel.parts) & {'.', '..'}
         and all(':' not in x and '\\' not in x and not x.endswith((' ', '.')) for x in rel.parts),
         '仅支持已授权独立副本内的普通文件')
    path = root.joinpath(rel)
    need(path.resolve(strict=True) == path and not path.is_symlink()
         and not any(getattr(d, 'is_junction', lambda: False)() for d in (path, *path.parents)),
         '副本不能穿过链接、联接或重定向')
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == root.stat().st_dev,
         '需要同卷、单链接的普通副本')
    return path, info


def read_file(p):
    try:
        return _read_file(p)
    except OSError:
        raise Blocked('已授权副本不存在、不再可读或路径已变化') from None


def _read_file(p):
    path, before = target(p)
    need(before.st_size <= p.byte_limit, '本机读入余量不足，原件保留')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
                 | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as stream:
        current = os.fstat(fd)
        need(os.path.samestat(current, before) and current.st_nlink == 1, '打开时副本已变化')
        data = stream.read(before.st_size + 1)
        need(len(data) == before.st_size and os.path.samestat(current, target(p)[1]),
             '读取中副本已变化')
    return data


def prepare_edit(p, raw):
    text = raw.decode('utf-8')
    need(p.old and text.count(p.old) == 1 and p.old != p.new, '修改须精确命中一处，且确有变化')
    changed = text.replace(p.old, p.new, 1)
    output = changed.encode('utf-8')
    need(len(output) <= p.byte_limit, '新副本超过可用余量')
    lines = difflib.unified_diff(text.splitlines(True), changed.splitlines(True),
                                 fromfile='before/'+p.source, tofile='after/'+p.source)
    diff = ''.join(line if line.endswith('\n') else line+'\n\\ No newline at end of file\n' for line in lines)
    return output, diff


def commit_edit(p, raw, output):
    """Only under the sole writer and host admission fence. Never follow a target link."""
    path, before = target(p)
    need(sha(raw) == p.sha256 and read_file(p) == raw, '文件基线已改变，未提交')
    token = '.beaver-'+secrets.token_hex(16)
    parent = path.parent
    # A temporary file can never be opened through a supplied name.
    directory = None
    if os.name == 'posix':
        directory = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    tmp = token if directory is not None else str(parent/token)
    dest = path.name if directory is not None else str(path)
    created = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0),
                     0o600, dir_fd=directory)
        created = True
        with os.fdopen(fd, 'wb') as f:
            f.write(output)
            f.flush()
            if directory is not None:
                os.fchmod(fd, before.st_mode & 0o700)
            os.fsync(fd)
            candidate = os.fstat(fd)
        need(os.path.samestat(os.stat(dest, dir_fd=directory, follow_symlinks=False), before)
             and os.path.samestat(os.stat(tmp, dir_fd=directory, follow_symlinks=False), candidate)
             and read_file(p) == raw, '提交前副本已变化，未替换')
        os.replace(tmp, dest, src_dir_fd=directory, dst_dir_fd=directory)
        created = False
        if directory is not None:
            os.fsync(directory)
        need(os.path.samestat(target(p)[1], candidate) and read_file(p) == output, '替换后回读不符，效果待核')
    finally:
        try:
            if created:
                os.unlink(tmp, dir_fd=directory)
        finally:
            if directory is not None:
                os.close(directory)


def public_url(url):
    u = urlsplit(url)
    need(url.isascii() and u.scheme == 'https' and u.hostname
         and re.fullmatch(r'[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', u.hostname)
         and re.fullmatch(r'/[a-zA-Z0-9._~/-]*', u.path)
         and not {'..', '.'}.intersection(u.path.split('/'))
         and url == 'https://'+u.hostname+u.path, '只查受信入口逐字指定的公开 HTTPS 静态地址')
    return u


def public_get(p, gate, check):
    """No cookies, credentials, plugins, proxy discovery, redirects or third-party assets."""
    u = public_url(p.source)
    with gate():
        choices = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    need(choices, '未找到公开站点')
    ips = [ipaddress.ip_address(row[4][0]) for row in choices]
    for ip in ips:
        # An enterprise TLS tunnel may synthesize a benchmark-range IP.
        # Never infer this permission from DNS. Bind one trusted host and exact route.
        relay = (ip.version == 4 and ip in ipaddress.ip_network('198.18.0.0/15')
                 and str(ip) == p.relay)
        need(relay or (ip.is_global and not ip.is_multicast and not ip.is_reserved
                       and not getattr(ip, 'ipv4_mapped', None)), '解析含未获准的非公网地址')
    ip = str(ips[0])
    conn = http.client.HTTPSConnection(u.hostname, timeout=p.timeout, context=ssl.create_default_context())
    conn._create_connection = lambda address, timeout, *args: socket.create_connection((ip,443),timeout)
    try:
        with gate():
            conn.connect()
            peer = conn.sock.getpeername()[0]
            need(peer == ip, '实际站点与已核地址不符')
            cert = sha(conn.sock.getpeercert(binary_form=True))
        with gate():
            conn.request('GET', u.path, headers={'Accept':'text/plain, text/html',
                                                'Accept-Encoding':'identity','Connection':'close'})
        response = conn.getresponse()
        need(response.status == 200 and response.headers.get_content_type() in ('text/plain', 'text/html')
             and response.getheader('Content-Encoding','identity') == 'identity',
             '站点未直接返回可核的公开文本，未跟随重定向')
        expected = response.length
        need(expected is None or expected <= p.byte_limit, '公开资料超出当前本机余量')
        data = bytearray()
        while True:
            check()
            chunk = response.read(min(65536, p.byte_limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            need(len(data) <= p.byte_limit, '公开资料超出当前本机余量')
        need(expected is None or expected == len(data), '公开资料未收齐')
        raw = bytes(data)
        return raw, raw.decode('utf-8-sig'), dict(status=response.status, tlsCertSha256=cert,
                                                endpoint=peer, mediaType=response.headers.get_content_type())
    finally:
        conn.close()


# Untrusted programs never run as ordinary Python. Validate and rewrite an
# integer-only Python subset in an isolated interpreter with no import, attribute,
# subscript, string, function, reflection, network, process or filesystem syntax.
_RUN = r"""
import ast, sys, operator, os, threading
# Enforce the trusted worker lifetime even if the parent exits unexpectedly.
watchdog = threading.Timer(float(sys.argv[1]), os._exit, args=(124,))
watchdog.daemon = True
watchdog.start()
ops = {'Add':operator.add, 'Sub':operator.sub, 'Mult':operator.mul,
       'FloorDiv':operator.floordiv, 'Mod':operator.mod}
def calc(a, op, b):
    v = ops[op](a,b)
    if v.bit_length() > sys.int_info.default_max_str_digits * 3:
        raise OverflowError()
    return v
class Integers(ast.NodeTransformer):
    def generic_visit(self, n):
        if type(n) not in (ast.Module,ast.Assign,ast.Name,ast.Store,ast.Load,ast.Constant,
                           ast.UnaryOp,ast.USub,ast.UAdd,ast.While,ast.Compare,ast.Lt,ast.Gt,
                           ast.Eq,ast.NotEq,ast.LtE,ast.GtE,ast.Pass,ast.If,ast.Expr):
            raise ValueError()
        if isinstance(n,ast.Name) and (n.id.startswith('_') or n.id=='print'):
            raise ValueError()
        if isinstance(n,ast.Constant) and type(n.value) not in (int,bool):
            raise ValueError()
        return super().generic_visit(n)
    def visit_BinOp(self,n):
        sign = type(n.op).__name__
        if sign not in ops:
            raise ValueError()
        return ast.Call(ast.Name('_calc',ast.Load()),[self.visit(n.left),ast.Constant(sign),self.visit(n.right)],[])
try:
    tree = ast.parse(sys.stdin.buffer.read().decode('utf-8'),'<authorized-copy>','exec')
    last = tree.body.pop()
    if not (isinstance(last,ast.Expr) and isinstance(last.value,ast.Call) and
            isinstance(last.value.func,ast.Name) and last.value.func.id=='print'
            and len(last.value.args)==1 and not last.value.keywords):
        raise ValueError()
    tree = Integers().visit(tree)
    result = Integers().visit(last.value.args[0])
    tree.body.append(ast.Assign([ast.Name('_out',ast.Store())],result))
    ns = {'__builtins__':{},'_calc':calc}
    exec(compile(ast.fix_missing_locations(tree),'<authorized-copy>','exec'),ns)
    print(ns['_out'])
except BaseException:
    sys.exit(2)
"""
_VISION = r"""
ObjC.import("Foundation")
ObjC.import("Vision")
function run() {
    let data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
    let handler = $.VNImageRequestHandler.alloc.initWithDataOptions(data, $({}))
    let req = $.VNRecognizeTextRequest.alloc.init
    req.recognitionLevel = 0
    req.usesLanguageCorrection = false
    let err = Ref()
    if (!handler.performRequestsError($.NSArray.arrayWithObject(req),err)) throw new Error("OCR failed")
    let out = []
    for (let i=0;i<req.results.count;i++) {
        let candidate = req.results.objectAtIndex(i).topCandidates(1).firstObject
        out.push(ObjC.unwrap(candidate.string))
    }
    return JSON.stringify(out)
}
"""


def start_worker(kind, timeout):
    if kind == 'image':
        need(sys.platform == 'darwin', '本平台尚无已核的本机图像识别执行端')
        argv = ['/usr/bin/osascript', '-l', 'JavaScript', '-e', _VISION]
    else:
        need(kind == 'python' and not getattr(sys, 'frozen', False), '缺少独立 Python 解释器')
        argv = [sys.executable, '-I', '-B', '-S', '-c', _RUN, str(timeout)]
    return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env={k:os.environ[k] for k in ('SystemRoot',)
                                                           if k in os.environ},
                            cwd=Path(sys.executable).anchor, close_fds=True, start_new_session=os.name=='posix')


def run_worker(child, p, raw, check):
    start = time.monotonic()
    payload = raw
    try:
        while True:
            check()
            remaining = p.timeout - (time.monotonic()-start)
            need(remaining > 0, '已到本次允许的执行时限')
            try:
                out, _ = child.communicate(input=payload, timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                payload = None
        need(child.returncode == 0, '执行失败或超出受限代码、图片识别能力')
        if p.kind == 'image':
            text = '\n'.join(json.loads(out))
        else:
            text = out.decode('ascii').strip()
        need(text.strip(), '没有可核对的执行结果')
        return text, dict(pid=child.pid, exitCode=child.returncode,
                          engine='Apple Vision' if p.kind=='image' else 'restricted CPython')
    finally:
        if child.poll() is None:
            try:
                if os.name == 'posix':
                    os.killpg(child.pid, signal.SIGKILL)
                else:
                    child.kill()
            except ProcessLookupError:
                pass
        child.wait()
        child.stdin.close()
        child.stdout.close()
