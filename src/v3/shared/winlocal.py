"""Windows WorkBuddy on this computer. No account import, remote host or forwarding."""
import http.client,os,threading
from contextlib import contextmanager
from delivery import file_data,synced_file
from ledger import need

LOCAL=b'workbuddy/windows/v1'
def _marker(data):
    return data/'journal'/'windows-source'

def selected(data):
    # An unreadable marker must never enable the legacy route.
    return os.path.lexists(_marker(data))

def available(data):
    from collab import catalog
    try:
        if file_data(_marker(data))!=LOCAL:return []
        native=data/'journal'/'native-local'
        if os.path.lexists(native) and file_data(native)!=LOCAL:return []
        # Refresh identity and capabilities together. A cached ID cannot verify the account.
        return catalog()
    except (OSError,ValueError,TypeError,KeyError,AttributeError,http.client.HTTPException):return []

def quota():
    """The isolated GUI profile must read the running gateway, never a fresh CLI profile."""
    from freetier import get
    try:
        rows=get('magpie/quotas')['data']
        need(type(rows) is list,'本机喜鹊余额格式不符')
        return [v for v in rows if isinstance(v,dict)]
    except (OSError,ValueError,AttributeError,KeyError,TypeError):
        return []  # Absent telemetry is not an exhausted plan.

@contextmanager
def _route_lock(data):
    import msvcrt
    from workbench import canonical
    path=canonical(data/'journal'/'windows-source.lock')
    with path.open('a+b') as f:
        f.seek(0)
        need(os.fstat(f.fileno()).st_nlink==1,'渠道锁不应有其他链接')
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            yield False
            return
        yield True  # Closing the descriptor releases the Windows byte-range lock.

@contextmanager
def paired(data):
    """Only an old, explicitly paired profile can use the legacy receiver."""
    with _route_lock(data) as acquired:
        need(acquired and not selected(data),'本机发送已启用，不能再配对同一份资料')
        yield

def _activate(data):
    from workbench import opened
    with opened(data) as w,w.change(None) as state:
        if selected(data):
            need(file_data(_marker(data))==LOCAL,'请核对本机发送渠道，未切换配对')
            return True
        # Never let a freshly discovered sender take responsibility for a prior order.
        if os.path.lexists(data/'paired-models.json') or any(t.get('team') and
                (t['team'].get('state')=='waiting' or any(s.get('state')=='possible'
                    for s in t['team'].get('steps',[]))) for t in state['tasks'].values()):
            return False
        synced_file(_marker(data),LOCAL)
        return True

@contextmanager
def running(data):
    """The existing journal and Sender still own every model handoff and receipt."""
    from freetier import serve_local
    with _route_lock(data) as acquired:
        if not acquired or not _activate(data):
            yield False
            return
        stop=threading.Event()
        service=threading.Thread(target=serve_local,args=(data,stop),name='workbuddy-local')
        service.start()
        try:yield True
        finally:
            stop.set()
            service.join()


def enable_native(data):
    from delivery import synced_file
    with _route_lock(data) as acquired:
        need(acquired and _activate(data), '此资料仍有待核配对或在途请求，未切换本机来源')
        marker=data/'journal'/'native-local'
        if not os.path.lexists(marker):synced_file(marker, LOCAL)
        need(file_data(marker)==LOCAL, '本机来源标记有变化')
