"""在桌面库旁分场保存原聊天的受限工单。只返回脱敏视图，禁止回灌工单正文。"""
import sys,json,sqlite3,contextlib,subprocess,os,re
from pathlib import Path
import job_view
KIT=Path(__file__).resolve().parents[1]/'原窗套件'
def available():return sys.platform=='darwin' and (KIT/'宿主/bin/opencode').is_file()
def jobs(home,alerts=None):
    folder=home/'运行'
    if not folder.is_dir() or folder.is_symlink():return []
    result=[]
    skipped=False
    try:
        runs=[r for r in folder.iterdir() if re.fullmatch(r'(?:duo|realA|realB|solo)-[a-f0-9]{9}',r.name)]
    except OSError:
        runs=[]
        skipped=True
    for r in runs:
        try:
            if r.is_symlink() or not r.is_dir():continue
            db=r/'workshop/legion.sqlite3'
            if db.resolve()!=db or not db.is_file() or db.stat().st_nlink!=1:continue
            with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=2)) as con:
                row=con.execute('select body from team where id=1').fetchone()
            if not row:continue
            doc=json.loads(row[0])
            meta=doc.get('isolatedOpenCode') if isinstance(doc,dict) else None
            if not isinstance(meta,dict) or meta.get('root')!=str(r):continue
            items=job_view.project(doc)
            for item in items:
                item.update(title=('本机双模拟' if not r.name.startswith('real') else '受控实测')+' · 核稿',canCancel=False)
            result.append((r.stat().st_mtime_ns,items))
        except (OSError,sqlite3.Error,ValueError,TypeError,RuntimeError):
            skipped=True
    if skipped and alerts is not None:alerts.append('部分独立运行记录无法读取，原文件已保留。请核对原任务后再决定是否重试。')
    result.sort(key=lambda pair:pair[0],reverse=True)
    return [item for _,items in result for item in items]
def demo(home):
    if not available():raise ValueError('此包未安装 Mac 原聊天组件')
    import fcntl
    run=home/'运行';run.mkdir(mode=0o700,exist_ok=True)
    if run.resolve()!=run:raise ValueError('试用目录异常')
    with (home/'原窗试用.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('已有实操在进行，请查看任务记录')
        env=dict(PATH='/usr/bin:/bin:/usr/sbin:/sbin',HOME=str(home),TMPDIR=str(home),BEAVER_RUN_ROOT=str(run),LANG='en_US.UTF-8')
        proc=subprocess.run([sys.executable,'-IB',str(KIT/'入口.py')],cwd=home,env=env,text=True,capture_output=True)
        if proc.returncode:
            with (home/'联用诊断.log').open('a') as f:print(proc.stdout,proc.stderr,file=f)
            raise ValueError('实操未完成，请核对分工规则、暂停状态和本机诊断记录。未自动重试。')
        return json.loads(proc.stdout.splitlines()[-1])
