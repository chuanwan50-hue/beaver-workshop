"""Start an opt-in, self-contained Codex Desktop profile with the local task processor."""
import sys,os,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'shared'))
from offline import serve,config
from workbench import opened,canonical
from ledger import need
import json,os,subprocess,time,plistlib
from pathlib import Path
APP=Path('/Applications/ChatGPT.app/Contents')
BIN=APP/'MacOS/ChatGPT'
EXE=APP/'Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
def proof(root):
    assert __debug__ and root.resolve(strict=True)==root and (root/'spool/synthetic-only').is_file()
    assert (root/'home').is_dir() and (root/'codex').is_dir()
    cfg=(root/'codex/config.toml').read_text()
    assert 'model_provider = "localtest"' in cfg and 'http://127.0.0.1:' in cfg and 'requires_openai_auth = false' in cfg
    assert not (root/'codex/auth.json').exists()
    for d in ('home','codex','tmp','profile'):
        p=root/d
        assert not p.is_symlink() and p.parent==root
    info=plistlib.loads((APP/'Info.plist').read_bytes())
    assert info['CFBundleIdentifier']=='com.openai.codex' and str(info['CFBundleVersion'])=='47485'
    assert '26.1218.42203'==info['CFBundleShortVersionString']
def launch(root,local=None):
    proof(root)
    data=root/'profile';data.mkdir(mode=0o700,exist_ok=True)
    home=root/'home'; temp=root/'tmp'
    for sub in ('Library','Library/Application Support','Library/Caches','Library/Preferences','Library/Logs','Documents','Desktop'):
        (home/sub).mkdir(exist_ok=True,mode=0o700)
    env=dict(HOME=str(home),CFFIXED_USER_HOME=str(home),CODEX_HOME=str(root/'codex'),
             CODEX_ELECTRON_USER_DATA_PATH=str(data),TMPDIR=str(temp)+'/',PATH='/usr/bin:/bin:/usr/sbin:/sbin',
             SHELL='/bin/sh',LANG='en_US.UTF-8',USER='isolated',
             XDG_CONFIG_HOME=str(home/'.config'),XDG_CACHE_HOME=str(home/'.cache'),
             NO_PROXY='localhost,127.0.0.1',HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1')
    q=lambda x:json.dumps(str(x),ensure_ascii=False)
    policy='(version 1)(allow default)(deny network*)(deny file-read-data file-write* (subpath "/Users"))'
    policy+='(allow file-read-data file-read* file-write* (subpath '+q(root)+'))'
    bridge=Path(__file__).resolve().parent.parent/'shared'/'native.py'
    assert bridge.is_file() and not bridge.is_symlink()
    policy+='(allow file-read-data file-read* (subpath '+q(bridge.parent)+'))'
    for name in ('journal','workshop.format'):
        policy+='(allow file-read-data file-read* file-write* (subpath '+q(root.parent/name)+'))'
    policy+='(deny user-preference-write)(deny user-preference-read (preference-domain "com.openai.codex"))'
    policy+='(deny mach-lookup (global-name "com.apple.securityd") (global-name "com.apple.securityd.xpc"))'
    # Generated policy applies to app-server only. Leave renderer sandbox ownership with the signed app.
    if local is not None:
        host,port=local.server_address
        assert host=='127.0.0.1' and type(port)==int and 1024<port<65536
        assert local.socket.getsockname()==(host,port)
        assert f'base_url = "http://127.0.0.1:{port}/v1"' in (root/'codex/config.toml').read_text()
        policy+=f'(allow network-outbound (remote tcp "localhost:{port}"))'
    tag='current'
    (root/f'policy-{tag}.sb').write_text(policy)
    recover(root,local)
    import shlex
    wrapper=root/'isolated-codex'
    need(wrapper.resolve()==wrapper and not wrapper.is_symlink(),'启动路径不可用')
    wrapper.write_text('#!/bin/sh\nexec /usr/bin/sandbox-exec -f '+shlex.quote(str(root/f'policy-{tag}.sb'))+' /usr/bin/python3 -I -B '+shlex.quote(str(bridge.parent/'notify.py'))+' '+shlex.quote(str(EXE))+' "$@"\n')
    wrapper.chmod(0o700)
    env.update(CODEX_SPARKLE_ENABLED="false",CODEX_CLI_PATH=str(wrapper),CODEX_SQLITE_HOME=str(root/'codex'),ALL_PROXY='http://127.0.0.1:1',
               CODEX_APP_SERVER_OPENAI_BASE_URL='http://127.0.0.1:1/v1',CODEX_APP_SERVER_CHATGPT_BASE_URL='http://127.0.0.1:1')
    if os.environ.get('BEAVER_UI_CHECK')=='1':env['CODEX_ELECTRON_START_IN_BACKGROUND']='1'
    args=[str(BIN),'--user-data-dir='+str(data),'--disable-background-networking','--disable-component-update','--no-first-run','--force-renderer-accessibility','--use-mock-keychain','--proxy-server=http://127.0.0.1:1','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost','-SUEnableAutomaticChecks','NO','-SUAutomaticallyUpdate','NO']
    with (root/f'start-{tag}.log').open('wb') as f:
        p=subprocess.Popen(args,env=env,cwd=root,stdin=subprocess.DEVNULL,stdout=f,stderr=f,start_new_session=True)
    (root/'pid').write_text(str(p.pid))
    return p
def command(pid):
    return subprocess.run(['/bin/ps','-p',str(pid),'-o','command='],capture_output=True,text=True).stdout.strip()
def check(root):
    proof(root)
    pid=int((root/'pid').read_text())
    cmd=command(pid)
    assert cmd.startswith(str(BIN)+' --user-data-dir='+str(root/'profile')+' '), 'not the designated test window'
    return pid

def bootstrap(root,port):
    home=root/'codex'
    env=dict(HOME=str(root/'home'),TMPDIR=str(root/'tmp'),CODEX_HOME=str(home),PATH='/usr/bin:/bin',LANG='en_US.UTF-8')
    sb='(version 1)(allow default)(deny network*)(deny file-write* (subpath "/Users"))'
    for private in ['.codex','.claude','Library/Keychains']:
        sb+='(deny file-read* (subpath '+json.dumps(str(Path.home()/private),ensure_ascii=False)+'))'
    sb+='(allow file-read-data file-read* file-write* (subpath '+json.dumps(str(root),ensure_ascii=False)+'))'
    with (root/'prep.log').open('wb') as log:
        p=subprocess.Popen(['/usr/bin/sandbox-exec','-p',sb,str(EXE),'app-server','--stdio'],cwd=root,env=env,stdin=-1,stdout=-1,stderr=log)
        try:
            def call(index,method,**params):
                p.stdin.write((json.dumps(dict(method=method,id=index,params=params))+'\n').encode())
                p.stdin.flush()
                for line in p.stdout:
                    v=json.loads(line)
                    if v.get('id')==index:
                        need('result' in v,'宿主初始化失败')
                        return v['result']
                raise ValueError('宿主已退出')
            init=call(1,'initialize',clientInfo=dict(name='beaver_workspace',version='1'),capabilities={'experimentalApi':True})
            need(Path(init['codexHome'])==home,'实例路径不符')
            p.stdin.write(b'{"method":"initialized"}\n');p.stdin.flush()
            need(not call(2,'account/read',refreshToken=False)['account'],'请使用空白实例')
            marker=root/'beaver.profile'
            host=(home/'installation_id').read_text().strip()
            need(host,'没有实例编号')
            if marker.exists():need(marker.read_text()==host,'实例身份已改变')
            else:marker.write_text(host)
            from projects import prepare
            prepare(root,call)
        finally:
            p.stdin.close()
            try:p.wait(6)
            except subprocess.TimeoutExpired:p.terminate();p.wait(6)
            p.stdout.close()

def recover(root,server):
    from types import SimpleNamespace
    from notify import resume_offline
    env=dict(HOME=str(root/'home'),TMPDIR=str(root/'tmp'),CODEX_HOME=str(root/'codex'),PATH='/usr/bin:/bin',LANG='en_US.UTF-8',NO_PROXY='localhost,127.0.0.1',
             HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1')
    lab=SimpleNamespace(root=root,home=root/'codex',env=env,server=server,exe=str(EXE),log=[],
                        prefix=['/usr/bin/sandbox-exec','-f',str(root/'policy-current.sb')])
    try:
        resume_offline(lab,root.parent)
    except Exception as error:
        (root/'待核对.txt').write_text('原聊天回传待核。未自动重发。'+type(error).__name__)

def start(data):
    import fcntl
    need(__debug__ and data==canonical(data),'请使用独立的本机候选目录')
    with opened(data):pass
    root=canonical(data/'原聊天')
    root.mkdir(mode=0o700,exist_ok=True)
    lock=(root/'app.lock').open('ab')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    singleton=root/'profile/SingletonLock'
    if os.path.lexists(singleton):
        pid=int((root/'pid').read_text())
        need(pid>1 and singleton.is_symlink() and os.readlink(singleton).endswith('-'+str(pid)) and not command(pid),'该实例可能仍在运行')
    for d in ('home','tmp','codex','甲','乙','spool'):
        canonical(root/d).mkdir(mode=0o700,exist_ok=True)
    (root/'spool/synthetic-only').touch()
    need(not (root/'codex/auth.json').exists(),'只可使用独立的离线实例')
    server=serve()
    try:
        bridge=Path(__file__).resolve().parents[1]/'shared/native.py'
        cfg=config(root,data,server.server_port,'/usr/bin/python3',bridge)
        cfgfile=canonical(root/'codex/config.toml')
        if cfgfile.exists():
            import re
            old=cfgfile.read_text()
            norm=lambda t:re.sub('127[.]0[.]0[.]1:[0-9]+','127.0.0.1:PORT',t)
            suffix='\n[desktop]\nmigratedFollowUpQueueToSteer = true\n'
            need(norm(old) in (norm(cfg),norm(cfg+suffix)),'候选配置变化，保留原件并停止')
            if old.endswith(suffix):cfg+=suffix
        tmp=root/'codex'/('setup-'+str(time.time_ns()))
        tmp.write_text(cfg);os.replace(tmp,cfgfile)
        proof(root)
        bootstrap(root,server.server_port)
        p=launch(root,server)
        import threading
        from freetier import serve_local
        stopping=threading.Event()
        service=threading.Thread(target=serve_local,args=(data,stopping))
        service.start()
        try:code=p.wait()
        finally:
            stopping.set()
            service.join()
        if code:raise ValueError('原聊天窗口未正常结束')
        time.sleep(1.7)
        recover(root,server)
    finally:
        server.shutdown();server.server_close();lock.close()

if __name__=='__main__':
    os.umask(0o077)
    start(Path(sys.argv[1]))
