"""Select and verify the installed application before opening its own permission dialog."""
from pathlib import Path
import argparse,os,subprocess,sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import install,setup_wizard as ui

def run(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--base',type=Path)
    parser.add_argument('--check-only',action='store_true')
    args=parser.parse_args(argv)
    install.require(not args.check_only or args.base is not None,'只核验需要明确指定已安装目录')
    base=args.base if args.base is not None else ui.select_base('access')
    if base is None:return 0
    target=ui.verify(base)
    resources=target if install.WIN else target/'Contents/Resources'
    interpreter=install.checked(resources/('runtime/python.exe' if install.WIN else 'runtime/bin/python3.12'))
    script=install.checked(resources/'v3/shared/client_access.py')
    install.require(script.is_file() and interpreter.is_file(),'安装包缺少接入组件，请运行诊断。')
    if args.check_only:
        print('同版核验通过。没有登记或撤销。')
        return 0
    marker=install.checked(base/'资料/工坊数据/协作/workshop.format')
    install.require(marker.is_file() and marker.read_bytes()==install.CURRENT.encode(),'请先打开本版工坊一次，再从解压包重新进入。')
    if args.base is None and ui.dialog('choice',f'已核对当前安装\n{base}\n\n下一步由已安装的工坊在终端里办理接入或断开。请核对接收方和许可范围。','继续')!='primary':return 0
    return subprocess.call([interpreter,'-IB','-X','utf8',script],cwd=resources)

if __name__=='__main__':
    os.umask(0o077)
    try:sys.exit(run())
    except (OSError,ValueError,RuntimeError,subprocess.CalledProcessError) as exc:
        print(str(exc) if isinstance(exc,ValueError) else '无法核对安装位置，请保留原文件并用同包诊断。')
        sys.exit(1)
