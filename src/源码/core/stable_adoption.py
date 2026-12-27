"""Fingerprint adopted policy only. Dispatch checks live availability and reservations independently."""
import hashlib,json,os,stat
from pathlib import Path

_RUNTIME={'jobs','pending','sessions','readonly_sessions','session_efforts','session_issuers',
          'reminded','checked','checking','misses','gemini','magpie_cache','v5Returns','videoCatalog'}
def _unique(entries):
    result=dict(entries)
    if len(result)!=len(entries):raise ValueError('采用记录字段重复')
    return result

def _bad(value):
    raise ValueError('面板中的数值无效')

def fingerprint(raw):
    doc=json.loads(raw,object_pairs_hook=_unique,parse_constant=_bad)
    if (not isinstance(doc,dict) or set(doc)!={'ultraPanelVersion','state'} or
        type(doc['ultraPanelVersion']) is not int or doc['ultraPanelVersion'] not in (2,3) or
        not isinstance(doc['state'],dict)):
        raise ValueError('采用记录版本不符')
    state=doc['state']
    roles=state.get('v5')
    if (not isinstance(roles,dict) or not isinstance(roles.get('people'),dict)
        or type(roles.get('rev')) is not int or not isinstance(state.get('ordinaryGrants'),dict)
        or not isinstance(state.get('jobs'),dict) or not isinstance(state.get('pending'),dict)
        or not isinstance(state.get('magpieList'),list) or state.get('dispatch_paused')):
        raise ValueError('缺有效分工、当前授权或已停派')
    # Retain unknown fields. Only remove documented runtime data, not directory/role evidence.
    keep={k:v for k,v in state.items() if k not in _RUNTIME}
    if 'v5Catalog' in keep:
        keep['v5Catalog']={name:{k:v for k,v in row.items() if k not in ('checked','lastSuccess')}
                           for name,row in keep['v5Catalog'].items()}
    if 'claude_sources' in keep:
        keep['claude_sources']={name:{k:v for k,v in row.items() if k!='at'}
                                for name,row in keep['claude_sources'].items()}
    packed=json.dumps(['beaver-adoption-v4',doc['ultraPanelVersion'],keep],sort_keys=True,
                      separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    return hashlib.sha256(packed).hexdigest()

def workshop(grant, team, root, user):
    """Pin the installation and policy. Never use this digest to authorize a call."""
    root=Path(root)
    info=root.lstat()
    if not stat.S_ISDIR(info.st_mode) or root.resolve(strict=True)!=root or not info.st_ino:
        raise ValueError('当前安装目录身份不符')
    # A replaced program must not inherit a grant, even with the same title and path.
    files=[]
    for path in sorted(root.glob('*.py')):
        st=path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
            raise ValueError('原聊天组件身份不符')
        files.append([path.name,hashlib.sha256(path.read_bytes()).hexdigest()])
    policy={k:v for k,v in grant.items() if k not in ('used','observed','adoption','familyPort')}
    if not isinstance(policy.get('connections'),dict) or not policy['connections']:
        raise ValueError('缺少已采用来源')
    connections={}
    for name,conn in policy['connections'].items():
        if not isinstance(conn,dict) or 'remaining' not in conn:
            raise ValueError('缺少原来源或余量记录')
        remaining=conn['remaining']
        if remaining is not None and (type(remaining) is not int or remaining<0):
            raise ValueError('当前余量无效')
        connections[name]={k:v for k,v in conn.items() if k!='remaining'}
    policy['connections']=connections
    value=['workshop-adoption-v1',user,str(root),info.st_dev,info.st_ino,files,policy,team]
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
                          separators=(',',':'),allow_nan=False).encode()).hexdigest()


def read_locked(path):
    if os.name!='posix':raise ValueError('此文件属于本机 Ultra 安装')
    # The caller already holds the shared panel lock. Reject replaced or ambiguous sources.
    path=Path(path)
    before=path.lstat()
    if (not path.is_absolute() or path.resolve(strict=True)!=path or before.st_uid!=os.getuid()
        or before.st_nlink!=1 or before.st_mode&0o077 or not stat.S_ISREG(before.st_mode)
        or not 0<before.st_size<=8*1024*1024):
        raise ValueError('采用记录文件身份或权限异常')
    with path.open('rb') as f:
        raw=f.read(8*1024*1024+1)
        after=os.fstat(f.fileno())
    if (not os.path.samestat(before,after) or not os.path.samestat(after,path.lstat())
        or len(raw)!=before.st_size or after.st_mtime_ns!=before.st_mtime_ns):
        raise ValueError('读取中采用记录已变化')
    return fingerprint(raw)
