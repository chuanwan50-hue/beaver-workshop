"""Read the original installer binding only. Never provision or adopt from a request."""
import json
import subprocess
import sys
import beaver_assignment as policy
import workshop_adapter as app
from dispatch_guard import system_user

SERVICE = 'Beaver.family-registry.v1'


def _windows_read(account):
    import ctypes as c
    from ctypes import wintypes as w
    class Credential(c.Structure):
        _fields_ = [('Flags',w.DWORD),('Type',w.DWORD),('TargetName',w.LPWSTR),('Comment',w.LPWSTR),
                    ('LastWritten',w.FILETIME),('CredentialBlobSize',w.DWORD),
                    ('CredentialBlob',c.POINTER(w.BYTE)),('Persist',w.DWORD),('AttributeCount',w.DWORD),
                    ('Attributes',w.LPVOID),('TargetAlias',w.LPWSTR),('UserName',w.LPWSTR)]
    api = c.WinDLL('Advapi32',use_last_error=True)
    api.CredReadW.argtypes = [w.LPCWSTR,w.DWORD,w.DWORD,c.POINTER(c.POINTER(Credential))]
    api.CredReadW.restype = w.BOOL
    api.CredFree.argtypes = [w.LPVOID]
    api.CredFree.restype = None
    ref = c.POINTER(Credential)()
    if not api.CredReadW(SERVICE+'/'+account,1,0,c.byref(ref)):
        raise ValueError('缺少本机受保护的原登记')
    try:
        size = ref.contents.CredentialBlobSize
        if not 0 < size <= 8192:
            raise ValueError('原登记记录无效')
        return c.string_at(ref.contents.CredentialBlob,size)
    finally:
        api.CredFree(ref)


def _read(account):
    if sys.platform == 'win32':
        return _windows_read(account)
    if sys.platform != 'darwin':
        raise ValueError('此系统尚无受信登记读取入口')
    return subprocess.run(['/usr/bin/security','find-generic-password','-w','-a',account,'-s',SERVICE],
                          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          timeout=5,check=True).stdout


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('记录字段重复')
    return result


def registered_id():
    root, user = app.registry_home(), system_user()
    account = policy._digest(['family-registry-v1', user, str(root)])
    try:
        record = json.loads(_read(account), object_pairs_hook=_unique)
        if (record['user'] == user and record['path'] == str(root)
                and all(type(record[k]) is int and record[k] > 0 for k in ('volume','file'))):
            return policy.registry_identity(root,(record['volume'],record['file']))
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
        pass
    raise ValueError('无法核对本机原始登记，未创建或接管其他资料库')
