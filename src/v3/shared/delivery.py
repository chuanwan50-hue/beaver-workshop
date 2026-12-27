"""One durable artifact per conversation and turn."""
from pathlib import Path
from hashlib import sha256
import os, re, stat, time, secrets
from ledger import need, digest
from quote import compute, render

def first(text):
    # One restricted Markdown form. Reject earlier links, stray references and traversal.
    hits=re.findall(r'\[([^\[\]\n]+)\]\(([^)\n]+)\)',text)
    need(len(hits)==1 and text.count('[')==1 and text.count(']')==1 and
         not any(c in text for c in ('://','<','>',chr(92),'![')), '首入口不唯一')
    return hits[0][1]

def file_data(path):
    need(path.parent.resolve(strict=True)==path.parent and not path.is_symlink(),'文件路径不符')
    fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0)|getattr(os,'O_BINARY',0))
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(fd)
        need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=65536 and (os.name=='nt' or s.st_uid==os.getuid()) and os.path.samestat(s,path.lstat()),
             '成品文件异常')
        return f.read(65537)

def synced_file(path,data):
    with path.open('xb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

def exclusive_move(src,dst):
    """No overwrite even when a different process wins after our last read."""
    if os.name=='nt':
        os.rename(src,dst)  # Windows fails if the destination exists
    else:
        import ctypes,sys
        libc=ctypes.CDLL(None,use_errno=True)
        if sys.platform=='darwin':
            rc=libc.renamex_np(os.fsencode(src),os.fsencode(dst),4)  # RENAME_EXCL
        else:
            rc=libc.renameat2(-100,os.fsencode(src),-100,os.fsencode(dst),1)
        if rc:
            code=ctypes.get_errno()
            raise OSError(code,os.strerror(code),str(dst))
        fd=os.open(dst.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)

def staged(path,data):
    draft=path.with_name('.beaver-'+secrets.token_hex(16)+'.tmp')
    synced_file(draft,data)
    need(file_data(draft)==data,'暂存正文不符')
    return draft

def escrow(path,n):
    key=n.get('escrow')
    need(re.fullmatch('[0-9a-f]{32}',key or ''),'原稿移交记录异常')
    return path.with_name('.beaver-'+key+'.pending')

def install(path,n,body):
    old=escrow(path,n)
    pending=n['pending'].encode()
    draft=staged(path,body)
    if not os.path.lexists(old):
        exclusive_move(path,old)
    try:
        need(file_data(old)==pending,'入口已被修改，保留原件')
        exclusive_move(draft,path)
    except (OSError,ValueError):
        if not os.path.lexists(path) and os.path.lexists(old):
            exclusive_move(old,path)
        raise
    # Keep the isolated original as evidence. Never unlink a raced file.
    need(file_data(old)==pending and file_data(path)==body,'移交时文件变化，请核对原件')

def filename(label,tid):
    need(isinstance(label,str) and 0<len(label)<=64 and all(ch.isalnum() or ch in '_-' for ch in label)
         and len(tid)==64 and all(ch in '0123456789abcdef' for ch in tid),'查收文件名不符')
    return label+'-'+tid[:16]+'.md'

def ticket(w,actor,tid):
    with w.change('原聊天入口',tid) as s:
        t=w.access(s,actor,tid,'present')
        w.access(s,actor,tid,'read')
        target=w.chat(s,actor)['origin']
        e=t['event']
        need(not t['paused'] and not t['resume'] and not s['exited'] and e['origin']==target
             and t['version']==e['version'] and not t.get('native'),'不创建重复或失效入口')
        label=e['groups'][0]['material']['label']
        name=filename(label,tid)
        path=Path(target['project'])/name
        note=f'# {label} · 核算中\n\n还在整理结果。稍后从原答打开这份文件即可，无需重新交办。\n'
        if t.get('collab'):note='# 公开文字协作 · 等待核验\n\n原件和用量核齐后在这里查收。未交付时请在任务记录查看进度。\n'
        if t.get('writing'):note='# 文字委托 · 待核对\n\n请到河狸工坊的任务记录核对本次委托。核准后，成品会显示在这里。\n'
        if path.exists():
            need(file_data(path)==note.encode(),'同名文件已存在且不属于本单，保留原件')
        else:
            exclusive_move(staged(path,note.encode()),path)
            need(file_data(path)==note.encode(),'首次落盘后内容变化')
        t['native']=dict(name=name,pending=note,state='waiting',target=target,version=t['version'],
                         turn=e['turn'],authority=t['decision']['auth'])
        t['link']=f'[查收{label}成品]({name})'
        if 'writing' not in t:
            from peer import bind
            if t.get('collab'):
                from collab import register
                register(s,t,tid)
            elif e.get('team'):
                from teamwork import register
                register(s,t,tid)
            else:bind(s,t,tid)
        return t['link']

def verify_current(w,actor,s,tid,current):
    t=w.access(s,actor,tid,'present')
    w.access(s,actor,tid,'read')
    c=w.chat(s,actor)
    n=t['native']
    f=t['final']
    need(c['origin']==current==t['event']['origin']==n['target'],'不允许改投')
    need(c['ready'] and not s['exited'] and not t['paused'] and not t['resume']
         and c['auth']==n['authority'] and t['decision']['expires']>time.time()
         and t['version']==n['version']==t['event']['version'] and f and f['version']==t['version'],
         '暂停、撤权、退出、旧版或未验收')
    need(t['decision']['scope']==digest(t['event']) and n['turn']==t['event']['turn'],'题面已改')
    expected=filename(t['event']['groups'][0]['material']['label'],tid)
    need(n['name']==expected,'交付文件名不符')
    for keys in t['groups'].values():
        for k in keys:w._raw(s,actor,k)
    material=t['event']['groups'][0]['material']
    if t.get('collab'):
        from collab import final_text
        need(f['body']==final_text(t) and f['sha']==digest(f['body']),'历史原件或验收材料已变')
        return n,f['body'].encode()
    if 'writing' in t:
        from writing import final_text
        need(f['body']==final_text(t) and f['sha']==digest(f['body']),'成品与核准稿不符')
        return n,f['body'].encode()
    from peer import evidence
    need(f['sha']==digest(f['body']) and f['body']==render(material,compute(material))+evidence(t,material),'成品复算不符')
    return n,f['body'].encode()

def publish(w,actor,tid,current,text,*,drop_ack=False):
    # The journal owner is the only writer. Do not mint a second link on recovery.
    with w.mutex:
        with w.change('投递前核对',tid) as s:
            t=s['tasks'][tid]
            if t.get('collab'):
                from native import recheck
                need(s['auto'] and not t.get('problem') and not t.get('stopped'),'该委托已停止')
                plan=t['event']['team']
                if plan.get('flow') and plan.get('sourceRef'):
                    from flow import cited
                    need(cited(s,s['chats'][t['cid']],plan['sourceRef'])==plan['context']['quote'],'引用已失效')
                recheck(t)
            n,body=verify_current(w,actor,s,tid,current)
            need(first(text)==n['name'],'首链错投')
            path=Path(current['project'])/n['name']
            present=os.path.lexists(path)
            if n['state']=='possible' and n.get('escrow') and not present:
                data=file_data(escrow(path,n))
                need(data==n['pending'].encode(),'待核文件已变化')
            else:data=file_data(path)
            moved=not n.get('escrow') or os.path.lexists(escrow(path,n))
            if present and moved and n['state'] in ('possible','ready') and data==body:
                need(n.get('sha256')==sha256(body).hexdigest(),'核准版本变化')
                if n.get('escrow'):need(file_data(escrow(path,n))==n['pending'].encode(),'原入口已变化')
                n['state']='ready'
                return 'recovered'
            need(n['state'] in ('waiting','possible') and data==n['pending'].encode(),'原文件有变化，不覆盖')
            if n['state']=='possible':
                need(n.get('sha256')==sha256(body).hexdigest(),'稿件发生变化')
            n.setdefault('escrow',secrets.token_hex(16))
            n.update(state='possible',sha256=sha256(body).hexdigest())
        install(path,n,body)
        if drop_ack:return 'possible'
        with w.change('成品回读',tid) as s:
            n,body=verify_current(w,actor,s,tid,current)
            need(file_data(path)==body,'复开失败')
            n['state']='ready'
        return 'published'

def supersede(w,actor,tid,current,text,*,revoking=False):
    """Retire a waiting link only. Never overwrite a delivered or ambiguous item."""
    with w.mutex:
        with w.change('旧版停止提示',tid) as s:
            t=w.access(s,actor,tid,'present')
            w.access(s,actor,tid,'read')
            c=w.chat(s,actor)
            n=t['native']
            need(n['state']=='waiting' and c['origin']==current==n['target']==t['event']['origin']
                 and c['ready'] and not s['exited'] and not t['paused'] and not t['resume']
                 and c['auth']==n['authority'] and t['decision']['expires']>time.time()
                 and t['version']>n['version']==t['event']['version'],'不能撤换此入口')
            expected=filename(t['event']['groups'][0]['material']['label'],tid)
            need(first(text)==n['name']==expected,'首链错投')
            path=Path(current['project'])/expected
            pending=n['pending'].encode()
            need(file_data(path)==pending,'入口已被替换')
            n.update(state='retiring',escrow=secrets.token_hex(16))
        body='# 已停止旧版交付\n\n要求已更新。此处不会显示旧版内容。\n'.encode()
        if revoking:body='# 交付权限已撤销\n\n本次任务已停止交付，无需继续等待。\n'.encode()
        install(path,n,body)
        with w.change('停止提示回读',tid) as s:
            need(file_data(path)==body,'停止提示未写入')
            s['tasks'][tid]['native']['state']='superseded'

def retire(w,tid):
    """Resume only an explicitly stopped link. Never replay the task or overwrite a changed file."""
    try:
        with w.change(None) as s:
            t=s['tasks'][tid];n=t['native'];c=s['chats'][t['cid']];e=t['event']
            if n['state']=='superseded':return
            name=e['groups'][0]['material']['label']+'-'+tid[:16]+'.md'
            need(t.get('stopped') and not t['rights'] and n['state']=='retiring' and not s['exited']
                 and c['ready'] and c['auth']==n['authority'] and {'read','present'}<=set(c['rights'])
                 and c['origin']==e['origin']==n['target'] and n['turn']==e['turn'] and c['turns'][n['turn']]==tid
                 and t['version']>n['version']==e['version'] and first(t['link'])==n['name']==name,'停止入口已变更')
            path=Path(e['origin']['project'])/name
            old=escrow(path,n);pending=n['pending'].encode()
        body='# 交付权限已撤销\n\n本次任务已停止交付，无需继续等待。\n'.encode()
        if os.path.lexists(path):
            now=file_data(path)
            need(now==pending or now==body and file_data(old)==pending,'入口被修改')
            if now==pending:
                need(not os.path.lexists(old),'停止交接位置有变化')
                install(path,n,body)
        else:
            need(file_data(old)==pending,'原入口异常')
            install(path,n,body)
        with w.change('停止提示回读',tid) as s:
            need(file_data(path)==body and file_data(old)==pending,'停止提示不符')
            s['tasks'][tid]['native']['state']='superseded'
    except (OSError,ValueError):
        # The durable stop still applies. A changed user file is never replaced.
        return
