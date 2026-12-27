"""Mac MCP child only. Check the actual process ancestry, never grant an account or a commit fence."""
import ctypes
import os
import re
import subprocess
import sys
from pathlib import Path

from ledger import Blocked, digest, need


class _BsdInfo(ctypes.Structure):
    # Darwin sys/proc_info.h, PROC_PIDTBSDINFO. Require the full native record.
    _fields_ = [('flags',ctypes.c_uint32*3),('pid',ctypes.c_uint32),
                ('ppid',ctypes.c_uint32),('uid',ctypes.c_uint32),
                ('ids',ctypes.c_uint32*6),('names',ctypes.c_char*48),
                ('groups',ctypes.c_uint32*6),('sec',ctypes.c_uint64),('us',ctypes.c_uint64)]


def _process(pid):
    need(type(pid) is int and pid > 1, '宿主已退出')
    info = _BsdInfo()
    buf = ctypes.create_string_buffer(4096)
    lib = ctypes.CDLL(None)
    n = lib.proc_pidinfo(pid,3,ctypes.c_uint64(0),ctypes.byref(info),ctypes.sizeof(info))
    need(n == ctypes.sizeof(info) and info.pid == pid and info.uid == os.getuid()
         and lib.proc_pidpath(pid,buf,len(buf)) > 0, '宿主身份或进程位置不符')
    return dict(pid=pid,parent=info.ppid,start=[info.sec,info.us],path=os.fsdecode(buf.value))


def _signature(path, identifier):
    rule='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2" and identifier "'+identifier+'"'
    subprocess.run(['/usr/bin/codesign','--verify','--strict','-R='+rule,str(path)],check=True,timeout=20,
                   env={'PATH':'/usr/bin:/bin'},stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def inspect_caller():
    """A directly launched signed app-server is distinguishable from the desktop parent."""
    from codex_project import signed
    from codex_origin import _parent
    need(sys.platform == 'darwin', '仅核 Mac 客户端')
    try:
        pid = os.getppid()
        exe = _parent(pid)
        expected = '/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
        need(str(exe).endswith(expected), '非内置 Codex')
        app = Path(str(exe)[:-len(expected)])
        need(app.suffix == '.app' and app.resolve(strict=True) == app, '客户端位置不符')
        ident = signed(exe)
        chain = [_process(pid)]
        need(chain[0]['path'] == str(exe), '宿主程序已变化')
        desktop = False
        if chain[0]['parent'] > 1:
            launcher = _process(chain[0]['parent'])
            pattern = (re.escape(str(app)) + r'/Contents/Frameworks/Codex Framework\.framework/Versions/[^/]+/'
                       r'Helpers/Codex \(Aperitif\)\.app/Contents/MacOS/Codex \(Aperitif\)')
            if re.fullmatch(pattern, launcher['path']):
                gui = _process(launcher['parent'])
                need(gui['path'] == str(app/'Contents/MacOS/ChatGPT'), '桌面父进程来源不符')
                _signature(launcher['path'], 'com.openai.codex.helper')
                _signature(app, 'com.openai.codex')
                chain.extend((launcher,gui))
                desktop = True
        need(pid == os.getppid() and _parent(pid) == exe and all(_process(p['pid']) == p for p in chain),
             '宿主进程已变化')
        return dict(signedServer=True, desktopParent=desktop, processRef=digest([ident,chain]),
                    observedOnly=True, account=None, instance=None, autonomous=False, displayed=None)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise Blocked('无法核实 Mac 宿主进程') from exc
