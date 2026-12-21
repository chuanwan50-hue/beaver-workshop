"""Register one OpenCode plugin. Never rewrite the user's opencode.json."""
import json,sys,os,uuid,time,hashlib,math,re
from pathlib import Path
CORE=Path(__file__).resolve().parent
sys.path.insert(0,str(CORE))
import legion as L
from legion import require as check
def digest(data):return hashlib.sha256(data).hexdigest()
def identity(p):
    check(p.is_absolute() and p.is_dir() and p.resolve()==p,'项目须为已经存在、无链接的绝对目录')
    a=p.stat()
    return [a.st_dev,a.st_ino]
def validated(g,*,model_scoped=False):
    check(set(g)=={'projects','expires','calls','permission','lead','connections','flags','manual','old','allow_rules'},'请核对登记字段')
    check(g['permission'] in ['ask','allow'] and type(g['calls']) is int and g['calls']>0,'请核对权限与总次数')
    check(type(g['expires']) in (int,float) and math.isfinite(g['expires']) and g['expires']>time.time(),'授权已到期')
    check(type(g['manual']) is bool and type(g['allow_rules']) is bool and type(g['flags']) is list and len(g['flags'])==6 and all(type(b) is bool for b in g['flags']),'需分别确认六项权限')
    check(g['old'] in ['none','work','review','missing','external'],'旧工具分工不明')
    check(g['projects'] and all(set(v)=={'scope','handoff'} and v['scope'] in ('all','marked') and type(v['handoff']) is bool for v in g['projects'].values()),'需指定项目和可发范围')
    for p,v in g['projects'].items():v['identity']=identity(Path(p))
    lead=g['lead']
    check(set(lead)=={'kind','provider','model','family'} and all(type(x) is str and x for x in lead.values()),'主导绑定不完整')
    check(g['connections'],'尚未授权文字连接')
    for kind,c in g['connections'].items():
        check(kind in ['codex','agy','claude','codebuddy'] and (kind!=lead['kind'] or (model_scoped and all(m.split('/')[-1]!=lead['model'].split('/')[-1] for m in c['models']))),'成员绑定有误')
        check({'url','source','models','family','remaining','allow_unknown','limit'}<=set(c)<=
              {'url','source','models','family','remaining','allow_unknown','limit','key_env','timeout'},'连接字段有误，不能保存密钥')
        check(type(c['limit']) is int and c['limit']>0 and type(c['allow_unknown']) is bool and
              (c['remaining'] is None or type(c['remaining']) is int and c['remaining']>=0),'额度或并发数无效')
        check(all(type(c[k]) is str and c[k].strip() for k in ('source','family','url')) and type(c['models']) is dict and
              all(isinstance(v,list) and v and all(type(i) is str and i for i in v) for v in c['models'].values()),'来源或能力缺失')
        check('key_env' not in c or type(c['key_env']) is str and re.fullmatch('BEAVER_KEY_[A-Z0-9_]{1,117}',c['key_env']),'只可引用专用环境变量')
        check(not any(x in c['url'] for x in ('@','?','#')) and c['url'].startswith(('http://127.0.0.1:','https://')),'连接地址不合规')
        check(type(c.get('timeout',20)) in (int,float) and 0<c.get('timeout',20)<=90,'超时设置无效')
    return g
def intact(g):
    if 'configSha' in g:
        from detector import _read_config_bytes
        try:
            if digest(_read_config_bytes(Path(g['installed']).parent.parent)[0])!=g['configSha']:return False
        except Exception:return False
    return plugin_intact(g)
def plugin_intact(g):
    f=Path(g['installed'])
    try:
        return (f.resolve()==f and f.is_file() and f.stat().st_nlink==1
                and f.stat().st_size<=200000 and digest(f.read_bytes())==g['sha'])
    except (OSError,RuntimeError):
        return False
def register(home,folder,spec,*,before=None):
    check(folder.is_absolute() and folder.resolve()==folder and folder.is_dir(),'请指定现有 OpenCode 配置目录')
    g=validated(json.loads(json.dumps(spec)))
    plugins=folder/'plugins'
    f=plugins/'beaver-workshop.js'
    with L.use_home(home), L.store() as d:
        check(not d.get('beaverGrant'),'已有登记，请核对后再变更')
        if before:
            from detector import _read_config_bytes
            g['configSha']=digest(_read_config_bytes(folder)[0])
            before(d)
            check(g['configSha']==digest(_read_config_bytes(folder)[0]),'确认时配置有变化，请重新预览')
        plugins.mkdir(mode=0o700,exist_ok=True)
        check(plugins.resolve()==plugins,'插件目录不能是链接')
        uid=uuid.uuid4().hex
        link=dict(python=str(Path(sys.executable).resolve()),core=str(CORE),home=str(home),grant=uid,projects=list(g['projects']),permission=g['permission'])
        raw=(CORE/'beaver_plugin.js').read_text(encoding='utf-8').replace('/*BEAVER_BINDING*/null',json.dumps(link)).encode()
        with f.open('xb') as stream:
            if hasattr(os,'fchmod'):os.fchmod(stream.fileno(),0o600)
            stream.write(raw)
        d['beaverGrant']=dict(g,id=uid,installed=str(f),sha=digest(raw),used=0)
        if before:
            import panel, responsibility
            d['beaverGrant']['bookKey']=responsibility.book_key(panel.read_book(d))
        if before:d['beaverGrant']['teamHash']=digest(json.dumps(d['panelActive'],ensure_ascii=False,sort_keys=True).encode())
    return uid
def revoke(home,expected=None):
    with L.use_home(home),L.store() as d:
        if expected is not None:check(d.get('beaverGrant',{}).get('id')==expected,'登记已变，请刷新核对')
        g=d.pop('beaverGrant',None)
    if not g:return '无生效登记'
    f=Path(g['installed'])
    if plugin_intact(g):
        f.unlink()
        return '授权已撤销，已移除本次登记的插件，请重开 OpenCode'
    return '授权已撤销。插件有变化，保留文件供本人核对'
if __name__=='__main__':
    import argparse
    a=argparse.ArgumentParser()
    a.add_argument('action',choices=['install','remove']);a.add_argument('--home',type=Path,required=True)
    a.add_argument('--config',type=Path);a.add_argument('--spec',type=Path)
    v=a.parse_args()
    check(v.home.resolve()==v.home and (v.home/'legion.sqlite3').is_file() and not (v.home/'legion.sqlite3').is_symlink(),'请先在独立工坊里配置岗位')
    if v.action=='remove':print(revoke(v.home))
    else:
        check(v.config and v.spec,'须显式指定配置目录和授权清单')
        register(v.home,v.config,json.loads(v.spec.read_text(encoding='utf-8')))
        print('登记完成。重开 OpenCode 后仅对已登记项目生效。')
