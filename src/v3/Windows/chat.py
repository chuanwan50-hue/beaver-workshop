"""Isolated graphical and terminal launchers for the installed Codex client on Windows."""
from pathlib import Path
import subprocess,sys,os,time,tomllib
from types import SimpleNamespace
import msvcrt,json,re,ctypes
rootbin=Path(__file__).resolve().parent
sys.path.insert(0,str(rootbin/'shared'))
from offline import config,serve
from connection import connect
from workbench import canonical,opened,new_folder,need
from notify import resume_offline
from delivery import file_data

def host_path():
    cmd=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    query="[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"
    folder=subprocess.check_output([cmd,'-NoProfile','-NonInteractive','-Command',query],timeout=12).decode().strip()
    need(folder and Path(folder).is_absolute(),'找不到已安装的 Codex')
    exe=Path(folder)/'app/resources/codex.exe'
    need(exe.is_file() and exe.resolve().parts[-4:]==exe.parts[-4:] and exe.resolve().parts[-5].lower()=='windowsapps' and Path(folder).name.lower().startswith('openai.codex_'),'无法核对 Codex 来源')
    return str(exe)

def restore_config(old,cfg):
    # Accept only documented per-profile UI settings actually written by the host.
    actual=tomllib.loads(old);expected=tomllib.loads(cfg)
    local=actual['model_providers']['localtest']
    need(re.fullmatch(r'http://127[.]0[.]0[.]1:[0-9]+/v1',local['base_url']),'离线地址不符')
    local['base_url']=expected['model_providers']['localtest']['base_url']
    if actual.get('desktop')==dict(migratedFollowUpQueueToSteer=True):
        actual.pop('desktop');cfg+='\n[desktop]\nmigratedFollowUpQueueToSteer = true\n'
    if actual.get('windows')==dict(sandbox='unelevated'):
        actual.pop('windows');cfg+='\n[windows]\nsandbox = "unelevated"\n'
    if 'tui' in actual:
        panel=actual.pop('tui')
        need(set(panel)<={'screen_reader_detection_done','model_availability_nux'} and
             type(panel.get('screen_reader_detection_done',False)) is bool and type(panel.get('model_availability_nux',{})) is dict and
             all(re.fullmatch(r'[a-zA-Z0-9._-]{1,96}',k) and type(v) is int and v>=0 for k,v in panel.get('model_availability_nux',{}).items()),'终端偏好无法核实')
        cfg+='\n[tui]\n'
        if 'screen_reader_detection_done' in panel:cfg+='screen_reader_detection_done = '+json.dumps(panel['screen_reader_detection_done'])+'\n'
        if 'model_availability_nux' in panel:
            cfg+='[tui.model_availability_nux]\n'
            for k,v in panel['model_availability_nux'].items():cfg+=json.dumps(k)+' = '+str(v)+'\n'
    need(actual==expected,'候选配置发生变化，已保留并停止')
    return cfg

def prepare_projects(h,root):
    from projects import prepare
    prepare(root,lambda n,method,**kw:h.call(method,**kw))


def handles(p):
    import ctypes.wintypes as wt
    ui=ctypes.windll.user32
    found=[]
    @ctypes.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
    def each(h,_):
        pid=wt.DWORD()
        ui.GetWindowThreadProcessId(h,ctypes.byref(pid))
        if pid.value==p.pid and p.poll() is None and not ui.GetWindow(h,4):
            cls=ctypes.create_unicode_buffer(98);ui.GetClassNameW(h,cls,len(cls))
            rect=wt.RECT();ui.GetWindowRect(h,ctypes.byref(rect))
            if cls.value=='Chrome_WidgetWin_1' and rect.right-rect.left>=400 and rect.bottom-rect.top>=250:
                found.append((h,bool(ui.IsWindowVisible(h))))
        return True
    ui.EnumWindows(each,0)
    return found

def request(root,action):
    import secrets
    key=canonical(root/'owner.id')
    stamp=file_data(key).decode()
    need(re.fullmatch('[a-f0-9]{32}',stamp),'原聊天实例待核')
    path=canonical(root/(stamp+'.'+action))
    with path.open('ab'):pass

def manage(p,root,args,env,log):
    import secrets
    ui=ctypes.windll.user32
    stamp=secrets.token_hex(16)
    key=canonical(root/'owner.id')
    tmp=canonical(root/(stamp+'.id'))
    with tmp.open('x') as f:f.write(stamp)
    os.replace(tmp,key)
    wake=root/(stamp+'.show');leave=root/(stamp+'.quit')
    seen=False;hidden=None;quitting=False;retry=0;last=0;relaunch=False
    record=canonical(root/'window.log')
    def note(event):
        with record.open('a',encoding='utf8') as f:print(time.time_ns(),p.pid,event,file=f)
    note('owned')
    while p.poll() is None:
        rows=handles(p)
        visible=[h for h,v in rows if v]
        if visible:seen=True;hidden=None
        elif seen and hidden is None:hidden=time.monotonic();note('last-window-closed')
        if leave.is_file():leave.unlink();quitting=True;retry=0;note('explicit-quit')
        if wake.is_file() and not quitting:
            wake.unlink()
            if rows:
                h=rows[0][0]
                if (h,rows[0][1]) in handles(p):
                    ui.ShowWindowAsync(h,9 if ui.IsIconic(h) else 4)
                    ui.FlashWindow(h,True);note('reused')
            hidden=None
        if hidden and time.monotonic()-hidden>1.2:quitting=True
        if quitting and time.monotonic()-last>2 and retry<4:
            last=time.monotonic()
            if (not visible or (retry==2 and hidden)) and seen and not relaunch and p.poll() is None:
                # An Electron single-instance activation restores a destroyed last window.
                relaunch=True
                again=env.copy();again.pop('CODEX_ELECTRON_START_IN_BACKGROUND',None)
                q=subprocess.Popen(args,env=again,cwd=root,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
                try:note('activate '+str(q.wait(12)))
                except subprocess.TimeoutExpired:note('activation unconfirmed')
            elif rows:
                h=rows[0][0]
                if h not in [v for v,_ in handles(p)]:continue
                if not visible:ui.ShowWindowAsync(h,4)
                if not p.poll() is None:break
                retry+=1
                try:
                    rc=subprocess.run([rootbin/'beaver-quit.exe',str(p.pid),str(h),args[0]],timeout=7).returncode
                    note('menu '+str(rc))
                except (OSError,subprocess.TimeoutExpired):note('menu unavailable')
                if retry==4 and p.poll() is None:
                    note('waiting-for-user-exit')
        time.sleep(.32)
    if file_data(key).decode()==stamp:key.unlink()
    note('exit '+str(p.returncode))
    return p.returncode

def desktop(lab):
    root=lab.root
    app=Path(lab.exe).parents[1]/'ChatGPT.exe'
    profile=new_folder(root/'profile')
    bridge=canonical(rootbin/'beaver-host.exe')
    need(app.is_file() and bridge.is_file() and not (profile/'SingletonLock').exists(),'请先退出该独立聊天或核对版本')
    env=dict(lab.env,CODEX_ELECTRON_USER_DATA_PATH=str(profile),CODEX_SQLITE_HOME=str(lab.home),
        CODEX_APP_SERVER_FORCE_CLI='1',CODEX_CLI_PATH=str(bridge),BEAVER_INSTALLED_CLI=lab.exe,
        CODEX_SPARKLE_ENABLED='false',CODEX_APP_SERVER_OPENAI_BASE_URL='http://127.0.0.1:1/v1',
        CODEX_APP_SERVER_CHATGPT_BASE_URL='http://127.0.0.1:1')
    if os.environ.get('BEAVER_UI_CHECK')=='1':env['CODEX_ELECTRON_START_IN_BACKGROUND']='1'
    args=[str(app),'--do-not-de-elevate','--user-data-dir='+str(profile),'--disable-background-networking',
        '--disable-component-update','--no-first-run','--force-renderer-accessibility','--use-mock-keychain',
        '--proxy-server=http://127.0.0.1:1','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost']
    with canonical(root/'start-current.log').open('wb') as log:
        p=subprocess.Popen(args,env=env,cwd=root,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
        canonical(root/'pid').write_text(str(p.pid),encoding='ascii')
        code=manage(p,root,args,env,log)
        need(code==0,'独立聊天已退出，请重开核对状态')

def begin(data,project,check=False,gui=True):
    exe=host_path()
    with opened(data):pass
    root=new_folder(data/'原聊天')
    claim=(root/'instance.lock').open('a+b')
    claim.seek(0)
    try:msvcrt.locking(claim.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:
        claim.close()
        if not gui or check:raise
        request(root,'show')
        return
    try:
        for key in ('home','tmp','甲','乙','codex'):new_folder(root/key)
        home=root/'codex';cwd=canonical(root/project)
        need(not (home/'auth.json').exists(),'仅支持隔离离线会话')
        local=serve()
        cfg=config(root,data,local.server_port,sys.executable,rootbin/'shared/native.py')
        f=canonical(home/'config.toml')
        if f.exists():cfg=restore_config(file_data(f).decode(),cfg)
        draft=home/('config-'+str(time.time_ns()))
        draft.write_text(cfg,encoding='utf-8');os.replace(draft,f)
        env={k:os.environ[k] for k in ('SystemRoot','WINDIR','COMSPEC','PATHEXT','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS','PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMDATA') if k in os.environ}
        env.update({k:str(root/'home') for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA')})
        env.update(CODEX_HOME=str(home),TMP=str(root/'tmp'),TEMP=str(root/'tmp'),PATH=str(Path(env['SystemRoot'])/'System32'),
            NO_PROXY='127.0.0.1,localhost',HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1',ALL_PROXY='http://127.0.0.1:1')
        v=subprocess.check_output([exe,'--version'],cwd=cwd,env=env,timeout=10).decode().strip()
        need(v=='codex-cli 0.179.0','当前仅适配 Codex CLI 0.179.0')
        lab=SimpleNamespace(prefix=[],server=local,home=home,exe=exe,root=root,log=[],env=env)
        with connect(lab) as h:
            need(not h.call('account/read',refreshToken=False)['account'],'候选不使用日用账户')
            marker=canonical(root/'beaver.profile')
            if marker.exists():need(file_data(marker).decode()==h.identity,'实例不一致')
            else:marker.write_text(h.identity,encoding='utf-8')
            if gui and not check:prepare_projects(h,root)
        if check:
            p=subprocess.run([exe,'-a','never','exec','--json','--skip-git-repo-check','-s','read-only','-C',str(cwd),'-'],
                input='合计 28 903 76'.encode(),cwd=cwd,env=env,capture_output=True,timeout=45)
            need(p.returncode==0 and '不是原聊天本人回合' in p.stdout.decode('utf-8') and not list(cwd.glob('*.md')),'自动任务身份检查未通过')
            print('PASS 自动化 exec 输入未被当作本人交办')
            return
        from winlocal import running
        with running(data):
            resume_offline(lab,data)
            if gui:
                desktop(lab)
                time.sleep(1.7)
                resume_offline(lab,data)
                return
            print('河狸工坊 · 仅本机。可输入 帮助 查看格式。输入 /exit 退出原聊天。',flush=True)
            args=[exe,"-c",'model_reasoning_effort="xhigh"','-a','never','-s','read-only','-C',str(cwd),'--no-alt-screen']
            if any((home/'sessions').glob('????/??/??/rollout-*.jsonl')):
                params=input('回车新建，输入 r 查看可恢复的原会话。 ').strip().lower()
                if params=='r':args+=['resume']
            rc=subprocess.call(args,cwd=cwd,env=env)
            if rc==0:
                time.sleep(1.7)
                resume_offline(lab,data)
    finally:
        if 'local' in locals():local.shutdown();local.server_close()
        claim.close()
if __name__=='__main__':
    terminal='--terminal' in sys.argv[2:]
    check='--check' in sys.argv[2:]
    try:
        data=canonical(sys.argv[1])
        project='乙' if '乙' in sys.argv[2:] else '甲'
        if terminal and not check:project='乙' if input('回车进入甲项目，输入 2 进入乙项目。').strip()=='2' else '甲'
        begin(data,project,check,not terminal)
    except Exception as ex:
        if check or os.environ.get('BEAVER_UI_CHECK')=='1':raise
        if terminal:
            print('原聊天未完成。',str(ex));input('按回车关闭。')
        else:
            ctypes.windll.user32.MessageBoxW(None,'请确认独立原聊天没有重复启动，并核对 Codex 版本。也可从工坊选择终端入口。\n'+str(ex),'河狸工坊',16)
        sys.exit(1)
