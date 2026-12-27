"""Local desktop project picker. No permission operation is a chat tool."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))

import codex_project as projects
import collab
import switchboard as sw
from ledger import Blocked, digest, need
from workbench import canonical, opened


def installed_codex():
    if os.name != 'nt':
        return Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')
    system = ctypes.create_unicode_buffer(32768)
    need(0 < ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system)) < len(system), '无法核对系统目录')
    command = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
               "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation")
    path = subprocess.check_output([str(Path(system.value)/'WindowsPowerShell/v1.0/powershell.exe'),
        '-NoProfile','-NonInteractive','-Command',command], timeout=15, stderr=subprocess.DEVNULL)
    return (Path(path.decode('utf-8').strip())/'app/resources/codex.exe').resolve(strict=True)


def change(action, project, data, home, *, verified_host=None):
    root = canonical(data.parent)
    project = projects.directory(project)
    need(action in ('enable','disable'), '未知项目操作')
    need(project != Path.home() and project != home and project not in data.parents and
         data not in project.parents and project != data, '请选择单独的公开项目文件夹')
    with opened(data):
        pass
    if action == 'disable':
        cfg, record = projects._paths(project, root)
        if not os.path.lexists(record):
            projects.status(project, root)
            return '本项目没有工坊登记。'
        import json
        rec = json.loads(projects._read(record))
        need(Path(rec['data']) == data and Path(rec['project']) == project
             and Path(rec['root']) == root, '请从原安装位置撤销')
        previous = rec.get('origin')
        if previous:
            key = sw._key({'origin': previous}, 'project')
            with opened(data) as w, w.change('停用项目接入', key) as state:
                for grant_key, grant in state.get('nativeGrants', {}).items():
                    if key == grant_key or key == grant.get('projectKey'):
                        grant['revoked'] = True
                        sw._cancel(state,grant_key)
        try:
            removed = projects.disable(project, root)
        except (OSError, ValueError) as error:
            raise Blocked('已停用本项目新发。配置或指引尚未清理，请保留自写内容，核对冲突后再撤接。') from error
        if removed.get('notice'):
            return removed['notice']
        return '已撤销此项目接入，已交出的请求仍按原号保留。'
    ctx = dict(origin=projects.project_origin(project, home))
    need(sw.status(data)['enabled'], '请先打开工坊')
    registered = projects.enable(project, root, data, home, installed_codex(), Path(sys.executable))
    try:
        rec = projects.registration(project, root)
        if os.name == 'nt':
            from winlocal import enable_native
            enable_native(data)
        # This setup covers free public work only. A newly discovered paid route never inherits it.
        models = [k for k in collab.available(data) if collab.entry({},k).get('billing')=='free']
        if not models:
            return '已登记项目工具，当前可独做。无已核免费来源，尚未登记新的外发许可。'
        # A project path and local installation ID never establish a signed-in account.
        # Only a trusted desktop adapter may supply the active account at confirmation.
        if not verified_host:
            return '已登记项目工具，尚未核实 Codex 登录账号。可在原聊天独做，未授予外发许可。'
        observed = verified_host(project,rec['registration'])
        need(isinstance(observed,dict) and sw._subject(observed) and observed.get('instance')
             and all(observed.get('origin',{}).get(k)==v for k,v in ctx['origin'].items()),
             '未能确认本次原客户端、账号或项目')
        ctx['account'] = observed['account']
        source = digest(['desktop-public-v2', rec['registration'], ctx['origin'],sw._subject(ctx)])
        sw.confirm(data, ctx, members=models, scope='project', source=source, calls='unlimited',
                   expires='unlimited', public_input=True, revision=True, forward=True)
    except BaseException:
        if registered['changed']:
            projects.disable(project, root)
        raise
    return '项目工具和指引已登记。请在 Codex 打开这个项目，仅在确认信任该文件夹后同意客户端的信任提示。回到原聊天正常交办，首次接通后可在 Bot 名单查看。已打开的项目可能需要重新加载。'


if __name__ == '__main__':
    try:
        action, project, data = sys.argv[1:]
        home = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
        print(change(action, Path(project), Path(data), home))
    except Blocked as exc:
        print(str(exc))
        sys.exit(1)
    except Exception:
        print('未能完成登记，请核对 Codex 安装、资料目录和项目权限。')
        sys.exit(1)
