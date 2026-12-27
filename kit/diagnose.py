"""Read-only, offline check from an extracted installer. Never scan accounts, chats or machine logs."""
from pathlib import Path
import importlib.util, json, os, platform, re, sqlite3, sys
from contextlib import closing
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('installer',HERE/'install.py')
kit=importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)
def windows_dependencies():
    import winreg as win
    found=False
    for hive in (win.HKEY_CURRENT_USER,win.HKEY_LOCAL_MACHINE):
        for view in (win.KEY_WOW64_32KEY,win.KEY_WOW64_64KEY):
            try:
                with win.OpenKey(hive,r'SOFTWARE\Microsoft\EdgeUpdate\Clients',0,win.KEY_READ|view) as clients:
                    for i in range(win.QueryInfoKey(clients)[0]):
                        try:
                            with win.OpenKey(clients,win.EnumKey(clients,i),0,win.KEY_READ|view) as sub:
                                name=win.QueryValueEx(sub,'name')[0]
                                version=win.QueryValueEx(sub,'pv')[0]
                                if 'webview2' in name.lower() and version and version!='0.0.0.0':found=True
                        except OSError:continue
            except OSError:continue
    try:
        with win.OpenKey(win.HKEY_LOCAL_MACHINE,r'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full') as key:
            framework=win.QueryValueEx(key,'Release')[0]>=528040
    except OSError:framework=False
    return (('WebView2 运行库',found),('.NET Framework 4.8 或更新版本',framework))

def check(package, base=None):
    lines=['河狸工坊 · 离线诊断','平台 '+platform.system()+' '+platform.machine(),
           '随包 Python '+platform.python_version()+'，SQLite '+sqlite3.sqlite_version]
    failed=False
    if kit.WIN:
        for label,ok in windows_dependencies():
            lines.append(label+('已登记。' if ok else '未能核实。请通过微软官方安装器检查或修复。'))
            failed|=not ok
    def inspect(folder, label):
        nonlocal failed
        try:
            info=kit.inspect_tree(folder)
            lines.append(f"{label}通过，版本 {info['version']}，已核 {info['files']} 个程序文件")
            return info
        except Exception:
            failed=True
            lines.append(label+'未通过。请重新核对压缩包校验值，在新目录完整解压，保留原资料。')
    inspect(package,'安装包')
    if base is not None:
        try:
            kit.checked(base)
            marker=kit.checked(base/'.beaver-isolated')
            if marker.read_bytes()!=kit.TAG.encode():raise ValueError()
            index=kit.checked(base/kit.INDEX)
            state=json.loads(index.read_text(encoding='utf8'),object_pairs_hook=kit._unique)
            if state.get('schema')!=2 or not re.fullmatch(kit.ID,state['active']):raise ValueError()
            if state['pending']:
                failed=True
                lines.append('上次程序切换中断。请先正常退出，再使用「恢复切换」。')
            actual=inspect(base/'程序','当前安装')
            if actual and actual!=state['versions'][state['active']]['info']:
                failed=True
                lines.append('程序和索引记录不一致。请保留现有目录，勿覆盖安装。')
            root=kit.checked(base/'资料'/'工坊数据'/'协作')
            marker=kit.checked(root/'workshop.format')
            if not marker.exists():lines.append('未发现协作格式标记。首次启动前可以为空。')
            elif marker.read_bytes()==kit.LEGACY.encode():lines.append('旧资料只读，未恢复旧授权。')
            elif marker.read_bytes()!=kit.CURRENT.encode():raise ValueError()
            else:
                for name in ('core.db','channel.db'):
                    f=kit.checked(root/'journal'/name)
                    if not f.is_file():raise ValueError()
                    if any(os.path.lexists(str(f)+k) for k in ('-wal','-shm','-journal')):
                        failed=True
                        lines.append('账本在用或有未合并写入。请正常退出后重查，勿删除辅助文件。')
                        break
                    with closing(sqlite3.connect(f.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
                        if db.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:raise ValueError()
                else:lines.append('协作账本结构快检通过。未核业务内容或账号。')
        except Exception:
            failed=True
            lines.append('安装标记、版本索引或资料结构待核。请保留原目录，勿在原处重装。')
    lines.append('仅生成本机摘要，未联网，未读取聊天正文或登录信息。')
    return lines,failed
def main(args):
    if args==['--ask']:
        val=input('输入要检查的隔离安装目录，直接回车仅查本安装包。\n').strip().strip('"')
    elif len(args)<=1:val=args[0] if args else ''
    else:raise SystemExit(2)
    lines,bad=check(HERE,Path(val) if val else None)
    print('\n'.join(lines),flush=True)
    if args==['--ask'] and input('以上是导出预览。输入 Y 才会在解压目录新建诊断摘要，直接回车不保存。\n').strip().lower()=='y':
        try:
            with (HERE/'河狸工坊诊断摘要.txt').open('x',encoding='utf8') as fp:fp.write('\n'.join(lines)+'\n')
            print('已保存「河狸工坊诊断摘要.txt」。')
        except OSError:print('未保存文件。请检查目录写权限或是否已有同名摘要。')
    return int(bad)
if __name__=='__main__':sys.exit(main(sys.argv[1:]))
