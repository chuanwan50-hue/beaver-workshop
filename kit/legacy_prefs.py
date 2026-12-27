"""Explicit, offline preference snapshot. Input is a closed ordinary workshop database, never a live install."""
import hashlib, importlib.util, json, os, sqlite3, sys
from contextlib import closing
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('installer',HERE/'install.py')
kit=importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)
def read(home):
    kit.checked(home)
    kit.require(home.name=='工坊数据','指定完整工坊数据目录')
    dbfile=kit.checked(home/'legion.sqlite3')
    if kit.WIN:
        import ctypes
        kit.require(ctypes.windll.kernel32.GetDriveTypeW(home.anchor)==3,'请选本机固定磁盘')
    else:kit.require(not home.is_relative_to(Path('/Volumes')),'请选本机用户目录')
    def identity():
        kit.require(dbfile.is_file() and all(not os.path.lexists(str(dbfile)+s)
                    for s in ('-wal','-shm','-journal')) and not os.path.lexists(home/'.freeze'),'旧版仍在使用或有未合并变更')
        st=kit.checked(dbfile).stat()
        return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
    before=identity()
    with closing(sqlite3.connect(dbfile.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        kit.require(db.execute('PRAGMA user_version').fetchone()==(4,) and
                    db.execute("SELECT type FROM sqlite_master WHERE name='team'").fetchall()==[('table',)]
                    and db.execute('PRAGMA quick_check').fetchall()==[('ok',)],'仅支持普通版第四代完整资料')
        row,=db.execute('SELECT id,body FROM team').fetchall()
        kit.require(row[0]==1,'团队归属待核')
        team=json.loads(row[1],object_pairs_hook=kit._unique)
    kit.require(before==identity() and type(team.get('rev')) is int
                and all(type(team.get(k)) is list for k in ('jobs','members','sources','tickets')),'资料已变化或不完整')
    # Reuse the product validator. Never import a module from the selected old folder.
    core=HERE/kit.APP/('core' if kit.WIN else 'Contents/Resources/core')
    sys.path.insert(0,str(core))
    import panel
    items={}
    for k in ('panelActive','panelDraft'):
        if team.get(k):items[k]=panel.checked(team[k])
    rules=team.get('rules',{})
    kit.require(type(rules) is dict and all(type(k) is str and type(v) is str for k,v in rules.items()),'规则格式待核')
    items.update(rules=rules, panelBook=0 if team.get('panelBook')==0 else 2)
    return dict(format='beaver-preferences-archive-1',active=False,preferences=items,
        counts=dict(jobs=len(team['jobs']),teams=len(team['members'])),revision=team['rev'])
def save(snapshot,destination):
    kit.checked(destination)
    if kit.WIN:
        import ctypes
        kit.require(ctypes.windll.kernel32.GetDriveTypeW(destination.anchor)==3,'请选本机固定磁盘')
    else:kit.require(not destination.is_relative_to(Path('/Volumes')),'请选本机用户目录')
    kit.require(destination.is_dir(),'请选择已有的私人本机备份目录')
    target=destination/'河狸工坊旧版偏好备份.json'
    blob=json.dumps(snapshot,ensure_ascii=False,sort_keys=True,indent=2).encode('utf8')
    with target.open('xb') as fp:
        fp.write(blob)
        fp.flush()
        os.fsync(fp.fileno())
    kit.require(kit.checked(target).read_bytes()==blob,'备份复验未通过')
    return hashlib.sha256(blob).hexdigest()
def main():
    os.umask(0o077)
    print('只读核对普通版第四代工坊数据。先正常退出旧版。不会接管旧任务或更改授权。')
    p=input('输入旧版「工坊数据」目录的绝对路径，直接回车取消。\n').strip().strip('"')
    if not p:return
    home=Path(p)
    snap=read(home)
    prefs=snap['preferences']
    print('已保存分工',int('panelActive' in prefs),'草稿',int('panelDraft' in prefs),'自定义规则',len(prefs['rules']),'旧任务条数',snap['counts']['jobs'])
    print('可单独留存分工、草稿、自动化原值、手册选项及库内自定义规则。文字可能含私人信息，请妥善保管。')
    print('未备份工单、账单、附件、外置规则文件、模型账号、连接和授权。请另保留原始目录。')
    p=input('输入本机私人备份目录会新建偏好备份，直接回车只核对。\n').strip().strip('"')
    if not p:return
    dest=Path(p)
    kit.require(not dest.is_relative_to(home) and not dest.is_relative_to(HERE) and
                all(not (q/'.beaver-isolated').exists() for q in (dest,*dest.parents)),'请选独立备份位置')
    kit.require(snap==read(home),'旧资料已变化')
    print('偏好已备份并回读，不会启用任何设置。SHA-256',save(snap,dest))
if __name__=='__main__':
    try:main()
    except Exception:
        print('无法安全完成，请核对版本、目录、同名文件和旧程序退出状态。原资料未修改。')
        sys.exit(1)
