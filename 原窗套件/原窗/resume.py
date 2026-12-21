"""隔离版。OpenCode 首次发现工具时拉起，随标准输入关闭退出。"""
from pathlib import Path
import contextlib,fcntl,hashlib,hmac,json,os,sys,threading,time,uuid
here=Path(__file__).resolve().parent
sys.path[:0]=[str(here),str(here.parent/'接入')]
from 本场 import Session,HTTP,ThreadingHTTPServer,parse,require,enc
from 本地模拟 import Rehearsal,Pair
from oc_mcp import main
r=Path(sys.argv[1])
require(r.is_absolute() and r.resolve()==r and r.parent.name=='运行' and r.parent.parent.name in ('工坊数据','自测数据') and r.stat().st_mode&0o077==0,'隔离目录不符')
def record(event,**details):
    with (r/'startup.jsonl').open('a') as f:print(enc(dict(event=event,pid=os.getpid(),at=time.time_ns(),**details)),file=f,flush=True)
def read(p):
    require(p.resolve()==p and p.is_file() and p.stat().st_nlink==1,'入口文件不符')
    return p.read_bytes()
cfg=read(r/'user/.config/opencode/opencode.json')
spec=parse(read(r/'binding.json'))
port=spec['port'];mp=spec['modelPort']
require(all(type(n)==int and 1024<n<65536 and n!=3425 for n in [port,mp]) and port!=mp,'端口范围不符')
from 续用 import review,fingerprint
def unchanged():
    require(read(r/'user/.config/opencode/opencode.json')==cfg,'运行中配置已变')
hold=[]
if 'pinned' in spec:
    try:
        cfg,unchanged=review(r,spec,hold)
    except (ValueError,TypeError,OSError,KeyError) as e:
        hint='权限变化，请核对后再协作' if '权限' in str(e) else '配置变化，请核对后再协作'
        record('held',reason=hint)
        raise SystemExit(hint)
else:
    require(fingerprint(cfg)==spec['config'],'登记已变化')
active=fingerprint(cfg)
require(parse(cfg)['provider']['workbuddy']['options']['baseURL']==f'http://127.0.0.1:{port}/v1','登记已变化')
require(0<spec['until']-time.time()<=900,'离线试用已到期')
class Local(HTTP):
    def do_GET(self):
        if self.path.startswith('/health/'):
            challenge=self.path[8:]
            if str(uuid.UUID(challenge))!=challenge:return self.send('invalid',code=400)
            try:unchanged()
            except (OSError,ValueError):
                record('changed');return self.send('changed',code=409)
            proof=challenge+':'+active
            return self.send(hmac.digest(bytes.fromhex(spec['verify']),proof.encode(),'sha256').hex(),'text/plain')
        return super().do_GET()
with contextlib.ExitStack() as stack:
    lock=stack.enter_context((r/'runtime.lock').open('a'))
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        srv=stack.enter_context(ThreadingHTTPServer(('127.0.0.1',port),Local))
        fake=None if (r/'受控转发').exists() and (r/'转发就绪').exists() else stack.enter_context(ThreadingHTTPServer(('127.0.0.1',mp),Rehearsal))
    except OSError as e:
        record('blocked',reason=e.errno,port=port,modelPort=mp)
        raise
    if fake:
        fake.root=r
        fake.pair=Pair(r)
        stack.callback(fake.pair.close)
    srv.panelkey=read(r/'panel.key').decode()
    require(len(srv.panelkey)==48,'面板不可用')
    url=f'http://127.0.0.1:{mp}/v1/chat/completions'
    class OfflinePairSession(Session):
        def panel(self,op,body):
            status=super().panel(op,body)
            if op=='off' and fake:fake.pair.close()
            return status
    srv.svc=OfflinePairSession(r,False,url,time.monotonic()+spec['until']-time.time(),direct=True)
    srv.svc.check_settings=unchanged
    if hold and set(hold)<={'steps_ask','guide_ask'}:
        srv.svc.ask=tuple(hold)
        hold=[]
    srv.svc.hold=tuple(hold)
    if hold:srv.svc.channel.stopped=True
    # 持有本场独占锁，此前的执行服务已退出，保留原单和发出凭据。
    import legion as L
    if fake and not hold and not srv.svc.channel.live and r.name.startswith('duo-') and (r/'面板版本').is_file():
        L.run=srv.svc.run_local_example
    with L.use_home(srv.svc.core.legion_home),L.store() as d:
        for job in d['jobs']:
            if job.get('globalOwner') and job.get('releasedAt') and job['status'] in ('运行中','取消中'):
                job['status']='待核查'
                record('unresolved',job=job['id'])
    for server in ((srv,) if hold or not fake else (fake,srv)):
        threading.Thread(target=server.serve_forever,args=(.05,),daemon=True).start()
        stack.callback(server.shutdown)
    record('ready',ask=srv.svc.ask,hold=hold,config=active,baseline=spec['config'],port=port,modelPort=mp,enabled=srv.svc.core.status()['enabled'])
    try:main(port,paused=bool(hold))
    finally:
        srv.svc.channel.stopped=True
        record('exit',pending=len(srv.svc.pending),unused=len(srv.svc.nonces))
