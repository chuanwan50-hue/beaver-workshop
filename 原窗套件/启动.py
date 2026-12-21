"""从同一目录运行本机实操，启动系统只负责生命周期，不改成员与会话归属。"""
import contextlib,os,sys,signal,json,secrets,socket,subprocess,time,uuid,threading,shutil,select
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path[:0]=[str(ROOT/p) for p in ('接入','原窗','源码/core')]
from native import enc,parse,require
import global_link as G,coordination as C
PY=Path(sys.executable).resolve()

def small_env(r):
    return dict(HOME=str(r/'runtime'),CFFIXED_USER_HOME=str(r/'runtime'),USER='offline',TMPDIR=str(r/'tmp'),PATH='/usr/bin:/bin:/usr/sbin:/sbin',LANG='en_US.UTF-8',TZ='Asia/Shanghai',NO_PROXY='127.0.0.1,localhost')

def policy(r,network,allowed):
    require(not any(c in str(v) for v in [r,*allowed] for c in ('"',chr(92),chr(10),chr(13))),'离线实操目录含不支持的字符')
    sub=''.join(f'(subpath "{v}")' for v in [r,*allowed]);meta=''.join(f'(allow file-read-metadata (literal "{p}"))' for p in {a for q in [r,*allowed] for a in q.parents if str(a).startswith('/Users')})
    return (f'(version 1)(allow default)(deny network*){network}(allow network* (local unix-socket) (remote unix-socket))'
           f'(deny file-write* (subpath "/Users"))(allow file-write* (subpath "{r}"))'
           f'(deny file-read* (subpath "/Users"))(allow file-read* {sub}){meta}')

def stop(p):
    if p and p.poll() is None:
        p.terminate()
        try:p.wait(timeout=6)
        except subprocess.TimeoutExpired:p.kill();p.wait(timeout=3)

class Trial:
    def __init__(self,mode='interactive', *, bare=False, fault='', model='fixture-main',reply=None,projects=None):
        self.projects={'A':True,'B':True} if projects is None else dict(projects)
        self.reply=reply;self.bare=bare; self.fault=fault; self.worker_model=model; self.worker=None
        self.mode=mode;self.r=r=Path(os.environ.get('BEAVER_RUN_ROOT',ROOT/'运行'))/(mode+'-'+uuid.uuid4().hex[:9]);r.mkdir(parents=True,mode=0o700)
        for name in ('A','B','user','tmp','runtime'):(r/name).mkdir()
        self.env=small_env(r);self.key=secrets.token_hex(24);self.srv=self.host=self.ui=None;self.port=0
        self.ui_path=ROOT/'构建/OCPanel';self.events=[]
    def log(self,event,**kw):
        self.events.append(dict(event=event,ts=time.time_ns(),**kw));(self.r/'lifecycle.json').write_text(enc(self.events))
    def boot(self):
        from offline_wire import endpoint
        from fixture_worker import respond
        from urllib.parse import urlsplit
        r=self.r
        self.audit=[]
        self.worker=endpoint(self.reply or respond,bare=self.bare,fault=self.fault,audit=self.audit)
        url,self.received=self.worker.__enter__()
        self.route=dict(url=url,model=self.worker_model)
        self.log('fixture',route=self.route,bare=self.bare)
        sb=policy(r,f'(allow network-inbound network-bind (local ip "localhost:*"))(allow network-outbound (remote ip "localhost:{urlsplit(url).port}"))',[ROOT/'接入',ROOT/'源码/core',ROOT/'宿主',PY.parents[1]])
        (r/'service.sb').write_text(sb)
        with (r/'service.err').open('wb') as err:
            self.srv=subprocess.Popen(['/usr/bin/sandbox-exec','-p',sb,str(PY),'-IB',str(ROOT/'接入/service.py'),str(r),self.mode],env=self.env,stdin=-1,stdout=-1,stderr=err,cwd=r,text=True,start_new_session=True)
        self.srv.stdin.write(self.key+'\n'+enc(dict(route=self.route,projects=self.projects))+'\n');self.srv.stdin.flush()
        require(select.select([self.srv.stdout],[],[],15)[0],'服务启动超时');s=self.srv.stdout.readline().strip();require(s.isdigit(),(r/'service.err').read_text()[-1050:]);self.port=int(s);self.log('service',pid=self.srv.pid,port=self.port)
        (r/'port').write_text(s)
    def start(self):
        from oc_host import Host
        self.boot();r=self.r
        self.host=Host(r,self.port,G.available({'coord':{'enabled':True}}),C.BRIEF);self.host.start();self.log('host',pid=self.host.pid)
    def panel(self,action=None,scope=None,preview=None):
        r=self.r;env=dict(self.env,BEAVER_PANEL_URL=f'http://127.0.0.1:{self.port}',BEAVER_PANEL_KEY=self.key)
        sb=policy(r,f'(allow network-outbound (remote ip "localhost:{self.port}"))',[self.ui_path,ROOT/'构建']);cmd=['/usr/bin/sandbox-exec','-p',sb,str(self.ui_path)]
        if preview:env['OC_PANEL_PREVIEW']=str(r/preview)
        if scope is not None:env['OC_PANEL_SCOPE']=enc(scope)
        if not action:
            with (r/'panel.err').open('ab') as err:self.ui=subprocess.Popen(cmd,cwd=r,env=env,stdout=err,stderr=err,start_new_session=True)
            self.log('ui',pid=self.ui.pid);return
        env['OC_PANEL_ACTION']=action
        p=subprocess.run(cmd,cwd=r,env=env,text=True,capture_output=True,timeout=16)
        if p.stderr:
            with (r/'panel.err').open('a') as f:f.write(p.stderr)
        require(p.returncode==0,'面板异常 '+str(p.returncode)+' '+p.stderr[:380]);result=parse(p.stdout);self.log('panel',op=action,status=result);return result
    def new(self,proj):
        sid=self.host.new(str(self.r/proj));self.log('new',pid=self.host.pid,sid=sid,project=proj);return sid
    def ask(self,proj,sid,text):
        result=self.host.ask(str(self.r/proj),sid,text);self.log('answer',pid=self.host.pid,sid=sid,project=proj,answer=result);return result
    def close(self):
        stop(self.ui)
        try:
            if self.srv and self.srv.poll() is None and self.port and self.panel('status')['enabled']:self.panel('off')
        finally:
            try:
                if self.host:self.host.close()
            finally:
                if self.srv and self.srv.poll() is None:
                    try:self.srv.communicate('close\n',timeout=8)
                    finally:stop(self.srv)
                if self.worker:
                    self.worker.__exit__(None,None,None)
                    (self.r/'audit.json').write_text(enc(self.audit))
                    (self.r/'receiver.json').write_text(enc(self.received))
                if self.port:
                    with socket.socket() as s:require(s.connect_ex(('127.0.0.1',self.port))!=0,'本场入口未关')
                self.log('exit',service_rc=self.srv.returncode if self.srv else None,service_closed=True)
    def __enter__(self):
        print(self.r,flush=True)
        try:self.start();return self
        except BaseException:self.close();raise
    def __exit__(self,*a):self.close()
