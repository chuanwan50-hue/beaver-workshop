"""Compile the Win32 version resource and apply it only to a build-local copy of the verified unsigned apphost."""
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# This exact unsigned 0.1.18 template is the only supported input. A signed or changed host requires a new build review.
TEMPLATE = '4ffdcaf46dccc84a049c127942c9498fe888f0579b7d6ca5adbdc07986125e62'
NAME = 'BeaverWorkshop.exe'
RT_VERSION = 16
k = ct.WinDLL('kernel32', use_last_error=True)
P = ct.c_void_p
LANGPROC = ct.WINFUNCTYPE(wt.BOOL, P, P, P, wt.WORD, ct.c_ssize_t)


def api(name, result, *args):
    fn = getattr(k, name)
    fn.argtypes, fn.restype = args, result
    return fn


def ok(value):
    if not value:
        raise ct.WinError(ct.get_last_error())
    return value


def data(path):
    # LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE. No entry point runs.
    module = ok(api('LoadLibraryExW', P, wt.LPCWSTR, P, wt.DWORD)(str(path), None, 0x22))
    try:
        langs = []
        callback = LANGPROC(lambda _a, _b, _c, lang, _d: langs.append(lang) or True)
        ok(api('EnumResourceLanguagesW', wt.BOOL, P, P, P, LANGPROC, ct.c_ssize_t)(
            module, RT_VERSION, 1, callback, 0))
        if len(langs) != 1:
            raise ValueError('Unexpected VERSIONINFO languages')
        resource = ok(api('FindResourceExW', P, P, P, P, wt.WORD)(module, RT_VERSION, 1, langs[0]))
        size = ok(api('SizeofResource', wt.DWORD, P, P)(module, resource))
        raw = ok(api('LoadResource', P, P, P)(module, resource))
        return langs[0], ct.string_at(ok(api('LockResource', P, P)(raw)), size)
    finally:
        ok(api('FreeLibrary', wt.BOOL, P)(module))


def make(base, verify):
    original = base.parent/'base/BeaverWorkshop'/NAME
    app = base/'BeaverWorkshop'/NAME
    raw = original.read_bytes()
    if hashlib.sha256(raw).hexdigest() != TEMPLATE:
        raise ValueError('Unrecognized apphost template')
    if app.resolve() != app or app.stat().st_nlink != 1 or app.samefile(original):
        raise ValueError('Expected a separate build copy')
    if not verify and app.read_bytes() != raw:
        raise ValueError('Unverified build input')
    language, _ = data(original)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        work = Path(tmp)
        compiler = Path(os.environ['SystemRoot'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        # Generate VERSIONINFO with the correct OriginalFilename; this intermediate image is never run or shipped.
        stamp = work/NAME
        stub = work/'Metadata.cs'
        stub.write_text('static class Metadata { static void Main() {} }', encoding='ascii')
        subprocess.run([compiler, '/nologo', '/target:winexe', '/codepage:65001', '/out:'+str(stamp),
                        base/'Windows/Version.cs', stub], check=True, cwd=work)
        _, version = data(stamp)
        target = work/'candidate.exe'
        target.write_bytes(raw)
        handle = ok(api('BeginUpdateResourceW', P, wt.LPCWSTR, wt.BOOL)(str(target), False))
        end = api('EndUpdateResourceW', wt.BOOL, P, wt.BOOL)
        try:
            ok(api('UpdateResourceW', wt.BOOL, P, P, P, wt.WORD, P, wt.DWORD)(
                handle, RT_VERSION, 1, language, ct.create_string_buffer(version), len(version)))
        except BaseException:
            end(handle, True)
            raise
        ok(end(handle, False))
        if data(target) != (language, version) or original.read_bytes() != raw:
            raise ValueError('Unexpected resource or source change')
        if verify:
            if target.read_bytes() != app.read_bytes():
                raise ValueError('Packaged apphost differs from the independently rebuilt image')
        else:
            # Preserve the build directory's inherited permissions. A temp directory can have a private ACL.
            with app.open('r+b') as output:
                if not os.path.samestat(os.fstat(output.fileno()), app.stat()) or output.read() != raw:
                    raise ValueError('Build copy changed before write')
                output.seek(0)
                output.write(target.read_bytes())
                output.truncate()
        print('Verified apphost' if verify else 'Built apphost', hashlib.sha256(app.read_bytes()).hexdigest())


if __name__ == '__main__':
    action, batch = sys.argv[1:]
    if action not in ('build', 'verify'):
        raise ValueError('Unknown operation')
    make(Path(batch).resolve(strict=True), action == 'verify')
