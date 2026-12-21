"""Public workshop adapter: approved text only, one durable handoff, private receipts.

The caller is the verified desktop host. Never expose registry, permit, live evidence
or transport as tool arguments. The sender receives only the selected route, outbound
bytes and opaque operation ID. It must not retry, redirect or add history/tools.
"""
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import beaver_assignment as core


def registry_home():
    if os.name == 'nt':
        import ctypes
        folder = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x1c, None, 0, folder) != 0:
            raise ValueError('无法核对本机账户资料目录')
        base = Path(folder.value)
        if not base.is_absolute():
            raise ValueError('缺当前用户的本地资料目录')
    else:
        import pwd
        base = Path(pwd.getpwuid(os.getuid()).pw_dir) / 'Library' / 'Application Support'
    return base / '河狸家族' / '委托登记'


def preview(task, candidates):
    if task.get('capabilities', ['text']) != ['text'] or task.get('role') not in ('work','review','discuss'):
        raise ValueError('当前适配入口只支持获准的纯文字分项')
    return core.choose(task,candidates)


def encode(route, material):
    if not isinstance(material, str) or not material.strip():
        raise ValueError('缺少已批准的正文')
    from dispatch_guard import envelope
    return envelope(route, material, 'approved-text')[1]


def _registry(directory, registered_id):
    # Only isolated fixtures pass an explicit non-account path without prior host evidence.
    home = registry_home()
    path = home if directory is None else Path(directory)
    if registered_id is not None and path != home:
        from trusted_install import locations, verified_pin
        candidate_home=path.parent.parent/'工坊数据'
        pin=verified_pin(candidate_home)
        if path!=locations(candidate_home)[1] or str(path)!=pin['path'] or registered_id!=(pin['volume'],pin['file']):
            raise ValueError('受管提交不能更换登记目录')
    if path == home and registered_id is None:
        raise ValueError('受管提交需要原账户登记目录和已核准文件身份')
    return path, core.registry_identity(path, registered_id)


def submit(registry, origin, *, installation, planned, payload, current, send, registered_id=None):
    """Read fresh evidence under the shared lock, commit one claim, then make one handoff.

    current() -> (task, candidates, permit), obtained from trusted local snapshots without I/O
    to a remote service. Every failure after COMMIT remains reserved for reconciliation.
    """
    if not isinstance(payload, bytes) or not isinstance(planned, dict):
        raise ValueError('缺预演或实际出站字节')
    origin = dict(origin)
    planned = dict(planned)
    operation = core.part_key(origin)
    path, identity = _registry(registry, registered_id)
    with closing(core.open_registry(path, registered_id=registered_id)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            core.registry_identity(path, identity)
            task,candidates,permit = current()
            core.registry_identity(path, identity)
            fresh = preview(task,candidates)['selected']
            if not fresh or fresh != planned:
                raise ValueError('当前权限或拟派目标已变')
            try:
                envelope=json.loads(payload.decode('utf-8'))
                material=envelope['messages'][0]['content']
            except (KeyError,IndexError,TypeError,UnicodeError,ValueError):
                raise ValueError('出站正文不完整') from None
            if payload != encode(fresh,material):
                raise ValueError('出站材料、工具、型号或档位发生变化')
            first=core.reserve_selected(db,origin,installation=installation,permit=permit,
                task=task,candidates=candidates,planned=planned,payload=payload)
    if not first:
        return dict(status='existing',part_key=operation)
    # The downstream adapter is responsible for matching the actual upstream model.
    # No automatic re-issue, even when the underlying transport fails.
    core.registry_identity(path, identity)
    result=send(dict(planned),payload,operation)
    return dict(status='submitted',part_key=operation,result=result)


def receive(db,origin,*,access,route,receipt):
    return core.store_reply(db,origin,access=access,attempt=core.part_key(origin),route=route,receipt=receipt)


def read(db,origin,*,access,claim=False):
    return core.read_reply(db,origin,access=access,claim=claim)


def reconcile(registry, private, origin, *, access, installation, grant, route, payload,
              lookup, quota, registered_id=None):
    """Only the transport owner may call this after committing a verified receipt."""
    path, _ = _registry(registry, registered_id)
    return core.reconcile(path, private, origin, access=access, installation=installation,
                          grant=grant, route=route, payload=payload, lookup=lookup,
                          quota=quota, registered_id=registered_id)


def refresh_quota(registry, *, pool, quota, registered_id=None):
    path, _ = _registry(registry, registered_id)
    return core.refresh_quota(path, pool=pool, quota=quota, registered_id=registered_id)
