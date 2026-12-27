"""0.1.18 beaver_assignment.py · verified pure subset."""
import hashlib
import json

ORIGIN = ('user', 'host', 'project', 'session', 'turn', 'request', 'part')

def _id(v):
    return isinstance(v, str) and bool(v) and v.strip() == v and all(x.isprintable() for x in v)

def _fields(row, keys):
    if not isinstance(row, dict) or not all(_id(row.get(k)) for k in keys):
        raise ValueError('身份字段不完整，请核原始登记')
    return tuple(row[k] for k in keys)

def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()

def part_key(origin):
    """Use original host facts. Never hash text, installation or destination into identity."""
    return _digest(('beaver-part-v1', _fields(origin, ORIGIN)))
