"""Read-only Windows diagnostics. Nothing here grants, submits, transfers, or acknowledges."""
import ctypes
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from ledger import Blocked, digest, need

_UUID = re.compile(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}')
# Run in the MCP child, inspect its actual caller, never a PID supplied by the tool request.
_INSPECT = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$id=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$pkg=@(Get-AppxPackage -Name OpenAI.Codex)
if($pkg.Count -ne 1 -or $pkg[0].Status -ne 'Ok' -or $pkg[0].SignatureKind -ne 'Store' -or $pkg[0].PackageFamilyName -ne 'OpenAI.Codex_2p2nqsd0c76g0'){throw 'Package changed'}
$pkg=$pkg[0]
function Get-LocalCaller($n){
 $p=Get-CimInstance Win32_Process -Filter "ProcessId=$n"
 if(!$p -or $p.SessionId -ne (Get-Process -Id $PID).SessionId -or $p.SessionId -eq 0 -or (Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid).Sid -ne $id){throw 'Cannot identify owner/session'}
 return $p
}
function Confirm-Image($p,$relative){
 $path=Join-Path $pkg.InstallLocation $relative
 if($p.ExecutablePath -ne $path){return $false}
 $s=Get-AuthenticodeSignature -LiteralPath $path
 return ($s.Status -eq 'Valid' -and $s.SignerCertificate.GetNameInfo('SimpleName',$false) -eq 'OpenAI OpCo, LLC')
}
$tool=Get-LocalCaller __SELF__
$server=Get-LocalCaller $tool.ParentProcessId
if($server.CreationDate -gt $tool.CreationDate -or $server.ProcessId -ne __PARENT__ -or !(Confirm-Image $server 'app\resources\codex.exe') -or $server.CommandLine -notmatch '(?:^|\s)app-server(?:\s|$)'){throw 'No signed Codex parent'}
$launcher=Get-LocalCaller $server.ParentProcessId
$desktop=($launcher.CreationDate -le $server.CreationDate -and (Confirm-Image $launcher 'app\ChatGPT.exe'))
$again=Get-LocalCaller $server.ProcessId
if($again.CreationDate -ne $server.CreationDate -or $again.ExecutablePath -ne $server.ExecutablePath){throw 'Instance changed'}
[ordered]@{package=[string]$pkg.Version;sid=$id;desktopParent=$desktop;session=$server.SessionId;server=$server.ProcessId;started=$server.CreationDate.ToUniversalTime().Ticks;launcher=$launcher.ProcessId;launched=$launcher.CreationDate.ToUniversalTime().Ticks}|ConvertTo-Json -Compress
"""


def inspect_caller():
    """Windows process snapshot, not the signed-in Codex account or protected connection."""
    need(os.name == 'nt', '仅供 Windows 桌面诊断')
    pid, parent = os.getpid(), os.getppid()
    buf = ctypes.create_unicode_buffer(32768)
    need(0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf), '无法确认系统目录')
    exe = Path(buf.value)/'WindowsPowerShell/v1.0/powershell.exe'
    env = {k: os.environ[k] for k in ('SystemRoot','WINDIR','TEMP','TMP') if k in os.environ}
    env['PATH'] = buf.value
    script = _INSPECT.replace('__SELF__', str(pid)).replace('__PARENT__', str(parent))
    try:
        result = subprocess.run([str(exe), '-NoProfile', '-NonInteractive', '-Command', script],
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        row = json.loads(result.stdout.decode('utf-8-sig'))
        need(row['server'] == parent == os.getppid() and type(row['desktopParent']) is bool,
             '宿主进程已更换')
        return dict(observedOnly=True, signedServer=True, package=row['package'], session=row['session'],
                    desktopParent=row['desktopParent'], processRef=digest(['windows-process', row]),
                    account=None, instance=None, autonomous=False, displayed=None)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise Blocked('无法核对当前 Windows 桌面宿主') from exc


def _rows(home, thread):
    """Only the requested active thread. No fallback to another profile, archive, or session."""
    path = Path(home)
    need(os.name == 'nt' and path.is_absolute() and path.resolve(strict=True) == path, '仅核本机活动目录')
    directory = path/'sessions'
    paths = list(directory.glob('????/??/??/rollout-*-' + thread + '.jsonl'))
    need(len(paths) == 1, '活动原件缺失或不唯一')
    record = paths[0]
    need(record.resolve(strict=True) == record, '聊天原件已重定向')
    for ancestor in (record, *record.parents):
        attrs = ancestor.lstat().st_file_attributes
        need(not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT, '聊天目录含重解析点')
        if ancestor == path:
            break
    def unique(pairs):
        obj = dict(pairs)
        need(len(obj) == len(pairs), '聊天原件含重复字段')
        return obj
    with record.open('rb') as stream:
        before = os.fstat(stream.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and
             os.path.samestat(before, record.lstat()), '聊天原件异常')
        for index, line in enumerate(stream, 1):
            need(line.endswith(b'\n'), '等待完整聊天记录')
            yield index, json.loads(line, object_pairs_hook=unique)
        end = os.fstat(stream.fileno())
        need(os.path.samestat(before, record.lstat()) and end.st_nlink == 1 and
             before.st_mtime_ns == end.st_mtime_ns and before.st_size == end.st_size == stream.tell(),
             '聊天读取期间有更新')


def inspect_turn(home, thread, turn, project):
    """Share the desktop history parser. Observations must not be used as live identity."""
    need(all(isinstance(x, str) and _UUID.fullmatch(x) for x in (thread, turn)), '聊天编号异常')
    from mac_origin import inspect_rows
    try:
        return inspect_rows(_rows(home, thread), thread, turn, str(project))
    except (OSError, KeyError, TypeError, AttributeError, IndexError, UnicodeError, json.JSONDecodeError) as exc:
        raise Blocked('无法完整核对 Windows 聊天记录') from exc


def observe_call(history, event, call, request):
    """Cross-check historical references. Never set account, instance, revision or live permissions."""
    need(history.get('observedOnly') is True and history.get('trigger') == 'composer'
         and not history.get('barriers'), '来源历史不连续或非本人输入')
    inputs = [r for r in history['events'] if r['event'] == event]
    calls = [r for r in history['calls'] if r['call'] == call]
    need(len(inputs) == len(calls) == 1, '找不到唯一输入与工具回执')
    row, tool = inputs[0], calls[0]
    need(row['observedOnly'] is True and row['source'] == 'composer'
         and all(row[k] == history[k] for k in ('thread', 'turn', 'project', 'model'))
         and tool['status'] == 'completed' and tool['requestDigest'] == digest(request)
         and row['position'] < tool['position'] and tool['precedingEvents']
         and tool['precedingEvents'][-1] == event, '输入、调用或顺序不符')
    return dict(origin={'session':history['thread'],'project':history['project']},
                project=row['project'], thread=row['thread'], turn=row['turn'], model=row['model'],
                text=row['text'], account=None, instance=None, event=event, revision=None,
                position=row['position'], call=call, attachments=row['attachments'], source='composer',
                observedOnly=True, live=False, autonomous=False, displayed=None)
