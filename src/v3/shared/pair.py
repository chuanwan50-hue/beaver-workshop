"""Optional Mac sender for an explicitly paired Windows profile over an existing SSH stdio link."""
import json,os,re,sys,time,subprocess,base64,queue,threading
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from ledger import need,encode,Blocked
from workbench import canonical,operate,opened
from teamwork import run_one
from freetier import Sender
import secrets,tempfile
from collab import POLICY, IDS, catalog

def announce(data,ids,nonce):
    need(type(ids) is list and 0<len(ids)<=len(IDS) and all(type(k) is str and k in IDS for k in ids)
        and len(set(ids))==len(ids),'配对目录无效')
    target=canonical(data/'paired-models.json')
    with tempfile.NamedTemporaryFile(dir=data,delete=False) as f:
        tmp=Path(f.name)
        f.write(encode(dict(version=POLICY,models=ids,at=time.time(),pair=nonce)).encode())
    try:os.replace(tmp,target)
    finally:tmp.unlink(missing_ok=True)

def connect_catalog(data,line):
    nonce=secrets.token_hex(16)
    line.put(dict(hello=nonce,version=POLICY))
    hello=line.get(15)
    need(set(hello)=={'pair','models'} and hello['pair']==nonce,'配对身份不符')
    ids=hello['models']
    announce(data,ids,nonce)
    line.beat=(nonce,lambda:announce(data,ids,nonce))
    line.put(dict(ready=nonce))
    return nonce


class Pipe:
    def __init__(self,r,w):
        self.w=w;self.beat=None;self.lock=threading.Lock()
        self.q=queue.Queue(8)
        def reader():
            while True:
                row=r.readline(65537)
                if self.beat and row and len(row)<=65536:
                    try:
                        if json.loads(row)==dict(beat=self.beat[0]):
                            self.beat[1]()
                            continue
                    except (OSError,ValueError):pass
                self.q.put(row)
                if not row or len(row)>65536:return
        threading.Thread(target=reader,daemon=True).start()
    def put(self,x):
        msg=(encode(x)+'\n').encode()
        need(len(msg)<=65536,'配对内容过长')
        with self.lock:
            self.w.write(msg)
            self.w.flush()
    def get(self,seconds):
        raw=self.q.get(timeout=seconds)
        need(raw and len(raw)<=65536 and raw.endswith(b'\n'),'直连回执不完整')
        x=json.loads(raw)
        need(type(x) is dict and not x.get('failed'),'配对端未核实，保留原单')
        return x

class Receiver:
    def __init__(self,line):self.line=line
    def prepare(self,req):
        self.line.put(dict(action='prepare',job=req))
        return self.line.get(65)['ticket']
    def submit(self,req,ticket):
        self.line.put(dict(action='submit',job=req,ticket=ticket))
        need(self.line.get(10).get('accepted')==req['op'],'发送待核')
    def collect(self):return self.line.get(160)['result']
    def recover(self,req,ticket):
        self.line.put(dict(action='recover',job=req,ticket=ticket))
        return self.line.get(30)['result']
    def close(self):pass

def listen(data):
    need(os.name=='nt' and (data/'workshop.format').is_file(),'请先在隔离实例打开原聊天')
    import msvcrt
    for stream in (sys.stdin,sys.stdout):msvcrt.setmode(stream.fileno(),os.O_BINARY)
    from winlocal import paired
    with paired(data):
        line=Pipe(sys.stdin.buffer.raw,sys.stdout.buffer)
        nonce=connect_catalog(data,line)
        try:listen_loop(data,line)
        finally:
            line.beat=None
            p=data/'paired-models.json'
            try:
                if json.loads(p.read_text(encoding='utf8'))['pair']==nonce:p.unlink()
            except (OSError,ValueError,KeyError):pass

def listen_loop(data,line):
    until=time.monotonic()+720
    while time.monotonic()<until:
        if line.get(40).get('action')!='poll':break
        if run_one(data,Receiver(line)):operate(data,dict(op='tick'))
        with opened(data) as w,w.change(None) as s:
            live=any(t.get('team',{}).get('state')=='waiting' and not t.get('stopped') and not t.get('problem') and not t['paused'] and not t['resume']
                     and not any(p.get('queried') and p['state']=='possible' for p in t['team']['steps']) for t in s['tasks'].values())
        line.put(dict(action='idle',pending=live))
    line.put(dict(action='end'))

def serve(line,sender,seconds):
    until=time.monotonic()+seconds;count=0
    end=until+420
    while time.monotonic()<(end if count else until):
        line.put(dict(action='poll'))
        x=line.get(20)
        if x.get('action')=='end':return
        if x.get('action')=='prepare':
            try:
                req=x['job'];ticket=sender.prepare(req)
                line.put(dict(ticket=ticket))
                x=line.get(10)
                need(x==dict(action='submit',job=req,ticket=ticket),'配对端未确认原单')
                sender.submit(req,ticket)
                line.put(dict(accepted=req['op']))
                r=sender.collect()
                line.put(dict(result=r))
                print('等待核对原号' if r.get('unconfirmed') else '已存原件，待核用量',req['op'],flush=True)
                count+=1
            except Exception:
                line.put(dict(failed=True))
                raise
            finally:sender.close()
            x=line.get(18)
        elif x.get('action')=='recover':
            try:
                r=sender.recover(x['job'],x['ticket'])
                line.put(dict(result=r))
                if r and (r.get('missing') or r.get('billOnly')):
                    count+=1
                    print('原号无完整原件，已隔离，不会重发',flush=True)
                if r and r.get('failure'):
                    count+=1
                    print('原单未成功，限流记录',r['failure']['records'],'条。积分待核，不会重发',flush=True)
                if r and r.get('proof'):
                    count+=1
                    print('原单用量',r['op'],r['proof']['model'],r['proof']['credits'],flush=True)
            finally:sender.close()
            x=line.get(18)
        need(x.get('action')=='idle','配对原单有变化')
        if count and not x['pending']:break
        time.sleep(1)
    line.put(dict(action='end'))

def pair(data,config,host,app,remote):
    need(sys.platform=='darwin' and re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}',host),'核对已登记的连接名')
    need((data/'workshop.format').is_file(),'先打开本机候选原聊天')
    with opened(data):pass
    for path in (app,remote):
        need(re.fullmatch(r'[A-Za-z]:[\\/][^\x00-\x1f\x27]+',path) and '..' not in path,'配对目录须为绝对路径')
    command="& '"+app+r"\runtime\python.exe' -I -B -X utf8 '"+app+r"\v3\shared\pair.py' listen '"+remote+"';exit $LASTEXITCODE"
    args=['/usr/bin/ssh','-T','-F',str(config),'-o','BatchMode=yes','-o','ConnectTimeout=7',host,
          'powershell.exe -NoProfile -NonInteractive -EncodedCommand '+base64.b64encode(command.encode('utf-16le')).decode()]
    ids=catalog()
    need(ids,'没有核到已启用的免费模型')
    with subprocess.Popen(args,stdin=-1,stdout=-1) as proc:
        line=Pipe(proc.stdout,proc.stdin);stop=threading.Event()
        try:
            hello=line.get(15);nonce=hello.get('hello')
            need(hello==dict(hello=nonce,version=POLICY) and re.fullmatch('[a-f0-9]{32}',nonce or ''),'配对版本不符')
            line.put(dict(pair=nonce,models=ids))
            need(line.get(15)==dict(ready=nonce),'对方未确认本次目录')
            def pulse():
                while not stop.wait(6):
                    try:line.put(dict(beat=nonce))
                    except (OSError,ValueError):break
            threading.Thread(target=pulse,daemon=True).start()
            print('Windows 已配对，约四分钟内可交办',len(ids),'位真实搭档',flush=True)
            serve(line,Sender(data/'journal'),240)
        finally:
            stop.set();proc.stdin.close()
        need(proc.wait(timeout=30)==0,'配对已结束，核对两端的原单')
if __name__=='__main__':
    os.umask(0o077)
    mode=sys.argv[1];data=canonical(sys.argv[2])
    if mode=='listen':listen(data)
    elif mode=='pair':pair(data,*sys.argv[3:])
    else:raise SystemExit('请选择配对端和资料目录')
