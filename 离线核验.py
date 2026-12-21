"""Run the packaged cores against synthetic, isolated working data, without GUI or service access."""
from pathlib import Path
import hashlib,json,os,sqlite3,subprocess,sys,tempfile
from contextlib import closing
from 构建 import BUILD,OUT,require
MAC=BUILD/'Mac/河狸工坊.app/Contents/Resources'
WIN=BUILD/'Windows/BeaverWorkshop'
PYTHON=MAC/'runtime/bin/python3.12'
def test(core,lab):
    env=dict(HOME=str(lab),TMPDIR=str(lab),PATH='/usr/bin:/bin',LANG='en_US.UTF-8',BEAVER_OC_CONFIG=str(lab/'oc'))
    def call(home,op,ok=True,**kwargs):
        env['BEAVER_DATA']=str(home)
        req=json.dumps(dict(id=1,op=op,**kwargs)).encode()
        res=subprocess.run([PYTHON,'-IB',core/'panel.py'],input=req,capture_output=True,env=env,cwd=lab,timeout=25)
        require(res.returncode==0 and res.stdout,res.stderr[:300])
        reply=json.loads(res.stdout)
        require(reply['ok']==ok and reply['id']==1,(op,reply.get('error')))
        return reply.get('data',reply.get('error'))
    home=lab/'河狸工坊/工坊数据'
    new=call(home,'state')
    require(new['book']['origin']=='分享版 1.1.5 · 通用八节' and len(new['groups'])==7 and
            new['book']['text']==(core/'handbook.md').read_text().strip(),'首页与手册')
    require(call(home,'guide')['handbook']==new['book'],'主导手册读取')
    require(call(home,'jobs')['jobs']==[],'新任务页')
    require(call(home,'pause',paused=True)['paused'] and not call(home,'pause',paused=False)['paused'],'暂停恢复')
    active=call(home,'state')
    off=call(home,'book',rev=active['rev'],seq=active['seq'],index=2)
    require(off['book']['index']==2 and call(home,'state')['book']['text']=='','仅工坊规则')
    call(home,'book',ok=False,rev=-1,seq=-1,index=0)
    call(home,'extras',section='channels',cmd='list')
    call(home,'extras',section='video',cmd='list')
    call(home,'extras',section='hosts',cmd='list')
    call(home,'quota',ok=False,confirm=False)
    call(home,'unknown',ok=False)
    require(call(home,'quit')['paused'],'退出暂停')
    print(core.parent.name,'PASS 首页、七组规则、指南、手册、任务、暂停恢复、渠道、视频、宿主、未确认额度、旧写入、未知操作、退出')
    with closing(sqlite3.connect(home/'legion.sqlite3')) as db:
        seed=json.loads(db.execute('SELECT body FROM team WHERE id=1').fetchone()[0])
    def legacy(name,v,busy=False):
        target=lab/name/'河狸工坊/工坊数据'
        target.mkdir(parents=True,mode=0o700)
        data=dict(seed,rev=9,paused=False,panelBook=0,lead='prior',tickets=[dict(id='legacy')],
                  nativeGrants={'codex':dict(used=1,calls=2)},leadLaunch='discard',unresolved=busy)
        with closing(sqlite3.connect(target/'legion.sqlite3')) as db:
            db.execute('CREATE TABLE team(id INTEGER PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('INSERT INTO team VALUES(1,?)',(json.dumps(data),))
            db.execute('PRAGMA user_version='+str(v))
            db.commit()
        return target,data
    for ver in [1,2,3]:
        target,raw=legacy('old'+str(ver),ver)
        if ver==3:
            # A settled legacy answer survives migration but cannot become a new job.
            with closing(sqlite3.connect(target/'legion.sqlite3')) as db:
                db.execute('CREATE TABLE beaver(id TEXT PRIMARY KEY,body TEXT NOT NULL)')
                db.execute('INSERT INTO beaver VALUES(?,?)',('a'*32,json.dumps(dict(id='a'*32,status='accepted',
                    kind='sample',slot=1,model='fixture',at=1,reply=dict(text='sample original')))))
                db.commit()
        view=call(target,'state')
        require(view['paused'],'旧库升级未暂停')
        with closing(sqlite3.connect(target/'legion.sqlite3')) as db:
            data=json.loads(db.execute('SELECT body FROM team').fetchone()[0])
            if ver==3:
                row=json.loads(db.execute('SELECT body FROM beaver').fetchone()[0])
                require(row['frozenV3'] and row['reply']['text']=='sample original','旧单封存异常')
            require(db.execute('pragma user_version').fetchone()==(4,) and not data.get('nativeGrants') and
                    not data.get('tickets') and not data.get('leadLaunch') and data['retiredUsage']==[dict(used=1,limit=2)],
                    '旧登记、次数或代次错误')
        with closing(sqlite3.connect((target/data['upgradeBackup']).as_uri()+'?mode=ro',uri=True)) as db:
            require(db.execute('pragma user_version').fetchone()==(ver,) and
                    json.loads(db.execute('SELECT body FROM team').fetchone()[0])==raw,'备份不完整')
        call(target,'state')
        require(len(list(target.glob('pre-v4-*.backup')))==1,'重复迁移')
    for v in [3,5]:
        target,_=legacy('blocked'+str(v),v,v==3)
        path=target/'legion.sqlite3'
        before=path.read_bytes()
        call(target,'state',ok=False)
        require(path.read_bytes()==before and not list(target.glob('*.backup')),'拒绝后旧库改变')
    print(core.parent.name,'PASS 合成 1、2、3 代升级、停权、用量保留、逐库备份、重开幂等、未决和未来版本原样保留')
    probe="""
import sys,hashlib
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import trusted_services as ts,review_flow,dispatch_guard,stable_adoption,legion as L
def check(ok):
    if not ok:raise ValueError('核验不符')
def reject(fn):
    try:fn()
    except ValueError:return
    raise ValueError('未拦截')
text='这是虚构的离线回件。'
h=hashlib.sha256(text.encode()).hexdigest()
ref=dict(job=h,attempt=h,model='workbuddy/sample',receipt_sha256=h,request_sha256=h,answer_sha256=h,wire_sha256=h,credits='0')
check(ts.verified_receipt(ref,dict(ref,answer=text))==text)
from family_host import ReceiptInbox
inbox=Path(sys.argv[2])/'inbox'
inbox.mkdir(mode=0o700)
box=ReceiptInbox(inbox)
box.bind(ref)
lookup=lambda key:dict(ref,answer=text)
def interrupt(key):raise ValueError('模拟提交前中断')
reject(lambda:box.fetch(ref,lookup,interrupt))
check(ReceiptInbox(inbox).fetch(ref,lookup)==text)
check(ReceiptInbox(inbox).fetch(ref,lambda _:None)==text)
reject(lambda:box.bind(dict(ref,credits='1')))
reject(lambda:ts.verified_receipt(ref,dict(ref,answer='changed')))
reject(lambda:ts.verified_receipt(ref,dict(ref,model='workbuddy/changed',answer=text)))
check(review_flow.intent('参考项目里双盲的流程怎么用？')==('advice',()))
check(review_flow.intent('请挑刺一次')[1]==('critic',))
reject(lambda:dispatch_guard.authorized_body(dict(model='m',effort='default'),'test','j'))
g=dict(connections={'c':dict(remaining=2,url='local')},calls=3,used=0)
def stamp():return stable_adoption.workshop(g,{},Path(sys.argv[1]),'synthetic')
x=stamp()
g.update(used=1)
g['connections']['c']['remaining']=1
check(x==stamp())
g['connections']['c']['url']='other'
check(x!=stamp())
with L.use_home(Path(sys.argv[2])):reject(lambda:L.run('absent'))
"""
    subprocess.run([PYTHON,'-IB','-c',probe,core,home],env=env,cwd=lab,check=True,timeout=20)
    print(core.parent.name,'PASS 虚构同号收件中断、重开、再读、原文及型号防篡改、评审触发、拒绝无授权交出、用量变化和来源变化区分、无票据拒绝')

if __name__=='__main__':
    work=OUT/'过程'/'离线核验'
    work.mkdir(parents=True,exist_ok=True)
    for root in [MAC,WIN]:
        with tempfile.TemporaryDirectory(dir=work) as d:test(root/'core',Path(d))
