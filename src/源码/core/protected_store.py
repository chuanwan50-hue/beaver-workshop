"""Account-bound, create-only approval records. No fallback between protection domains."""
import ctypes as c
import json
import os
from pathlib import Path
import sys
from beaver_assignment import _digest
from dispatch_guard import system_user, require
from registry_host import _unique

SERVICE = 'Beaver.family-registry.v1'
APPROVAL = 'Beaver.workshop-approval.v1'


def _validate(path):
    st=path.lstat()
    require(path.resolve(strict=True)==path and not path.is_symlink()
            and (not path.is_file() or st.st_nlink==1), '受保护记录路径不唯一')
    if os.name!='nt':
        require(st.st_uid==os.getuid() and not st.st_mode & 0o077, '存储权限不符合当前用户独占要求')


def _dpapi(data, entropy, protect):
    """DPAPI CurrentUser, no UI, additional entropy selects the exact service and scope."""
    from ctypes import wintypes as w
    class Blob(c.Structure):
        _fields_=[('size',w.DWORD),('data',c.POINTER(w.BYTE))]
    raw=c.create_string_buffer(data)
    ent=c.create_string_buffer(entropy)
    source=Blob(len(data),c.cast(raw,c.POINTER(w.BYTE)))
    extra=Blob(len(entropy),c.cast(ent,c.POINTER(w.BYTE)))
    result=Blob()
    lib=c.WinDLL('crypt32',use_last_error=True)
    call=lib.CryptProtectData if protect else lib.CryptUnprotectData
    call.argtypes=[c.POINTER(Blob),c.c_void_p,c.POINTER(Blob),c.c_void_p,c.c_void_p,w.DWORD,c.POINTER(Blob)]
    call.restype=w.BOOL
    if not call(c.byref(source),None,c.byref(extra),None,None,1,c.byref(result)):
        raise ValueError('当前 Windows 用户无法核对批准记录')
    free=c.WinDLL('kernel32').LocalFree
    free.argtypes=[c.c_void_p]
    free.restype=c.c_void_p
    try:return c.string_at(result.data,result.size)
    finally:free(result.data)


def _mac(service,account,data=None):
    """Keychain add-only, no update/delete or password material on the command line."""
    sec=c.CDLL('/System/Library/Frameworks/Security.framework/Security')
    foundation=c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    ptr=c.c_void_p
    k=c.c_uint32
    args=[ptr,k,c.c_char_p,k,c.c_char_p]
    s,a=service.encode(),account.encode()
    if data is not None:
        call=sec.SecKeychainAddGenericPassword
        call.argtypes=args+[k,ptr,ptr]
        call.restype=c.c_int32
        rc=call(None,len(s),s,len(a),a,len(data),data,None)
        require(rc==0,'批准记录已存在或系统未允许新建')
        return
    call=sec.SecKeychainFindGenericPassword
    call.argtypes=args+[c.POINTER(k),c.POINTER(ptr),ptr]
    call.restype=c.c_int32
    n=k();buf=ptr()
    rc=call(None,len(s),s,len(a),a,c.byref(n),c.byref(buf),None)
    require(rc==0,'系统未提供本次批准记录')
    try:return c.string_at(buf,n.value)
    finally:
        free=sec.SecKeychainItemFreeContent
        free.argtypes=[ptr,ptr]
        free(None,buf)


class Store:
    """Isolated offline profiles use private owner-only files with no external-send capability.

    Native profiles require an explicit user approval, with macOS Keychain or Windows DPAPI.
    A missing native record is never read from the isolated profile.
    """
    def __init__(self,root,*,offline):
        self.root=Path(root)
        _validate(self.root)
        self.offline=offline

    def _name(self,service,account):
        return _digest([service,account,system_user(),str(self.root)])

    def _io(self,service,account,data=None):
        _validate(self.root)
        name=self._name(service,account)
        if not self.offline and sys.platform=='darwin':
            return _mac(service,account,data)
        require(self.offline or sys.platform=='win32','缺系统保护存储')
        path=self.root/(name+'.record')
        def convert(raw,write):
            return _dpapi(raw,name.encode(),write) if sys.platform=='win32' else raw
        if data is not None:
            raw=convert(data,True)
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,'wb') as f:
                f.write(raw);f.flush();os.fsync(f.fileno())
            return
        _validate(path)
        require(path.is_file() and path.stat().st_size<=65536,'批准记录异常')
        return convert(path.read_bytes(),False)

    def add(self,service,account,record):
        raw=json.dumps(record,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        self._io(service,account,raw)
        require(self.read(service,account)==record,'批准记录读回失败')

    def read(self,service,account):
        return json.loads(self._io(service,account),object_pairs_hook=_unique)
