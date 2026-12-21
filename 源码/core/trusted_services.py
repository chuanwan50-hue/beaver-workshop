"""Installer-owned read-only service. No model arguments select URL, account or proof."""
import hashlib
import http.client
import json
import re
from decimal import Decimal
from urllib.parse import urlsplit
from registry_host import _unique
from beaver_register import check


def _bad_number(value):
    raise ValueError('无效的服务数字')


def _get(endpoint,path,*,magpie=False):
    u=urlsplit(endpoint)
    check(u.scheme=='http' and u.hostname=='127.0.0.1' and u.port
          and endpoint==f'http://127.0.0.1:{u.port}/v1/chat/completions','受管端点无效，未换站')
    conn=http.client.HTTPConnection('127.0.0.1',u.port,timeout=5)
    try:
        headers={'Accept':'application/json'}
        if magpie:headers['Authorization']='Bearer magpie'
        conn.request('GET',path,headers=headers)
        r=conn.getresponse()
        check(r.status==200,'服务未提供对应原件或余量')
        limit=8*1024*1024 if magpie else 65536
        raw=r.read(limit+1)
        check(len(raw)<=limit,'服务凭据过大')
        doc=json.loads(raw,object_pairs_hook=_unique,parse_constant=_bad_number)
        check(type(doc) is dict,'缺少服务记录')
        return doc
    finally:conn.close()


def _one(items,field,key):
    check(type(items) is list and all(type(i) is dict for i in items),'服务记录格式不明')
    matches=[item for item in items if item.get(field)==key]
    check(len(matches)==1,'原单缺失或重复，只查原件，勿重发')
    return matches[0]


def magpie_original(endpoint,key,route):
    """Query the actual Magpie API. Counts and contentAt never contain the answer."""
    check(re.fullmatch('[0-9a-f]{64}',key) and route['source']=='magpie'
          and route['pool']==route['software']=='workbuddy' and route['model'].startswith('workbuddy/')
          and re.fullmatch('[0-9a-f]{64}',route['account']),'缺原安装的定向渠道')
    root=_get(endpoint,'/',magpie=True)
    apis=root.get('apis')
    check(type(apis) is list and {'/v1/magpie/trace','/v1/magpie/usage/requests'}<=set(apis),
          '安装来源未提供可核实的调用记录')
    trace=_get(endpoint,'/v1/magpie/trace',magpie=True)
    usage=_get(endpoint,'/v1/magpie/usage/requests?provider=workbuddy&limit=200',magpie=True)
    t=_one(trace['routes'],'session',key)
    u=_one(usage['rows'],'session',key)
    model=route['model']; label=model.split('/',1)[1]
    check(t.get('done') is True and t.get('provider')==u.get('provider')=='workbuddy'
          and t.get('model')==u.get('req')==model and t.get('served')==u.get('served')==u.get('model')==label
          and isinstance(t.get('pinned'),str) and t['pinned']
          and hashlib.sha256(t['pinned'].encode()).hexdigest()==route['account']
          and isinstance(t.get('responseId'),str) and t['responseId'].strip() and t['responseId']==u.get('response_id')
          and t.get('id') and t['id']==u.get('route_id') and u.get('access')=='subscription'
          and all(type(n) is int and n==200 for n in (t.get('status'),u.get('status'),u.get('upstream_status'))),
          '账号、回执、状态或型号不符，保留原占用')
    check(all(type(t.get(k)) is list and len(t[k])==1 and type(t[k][0]) is dict
              for k in ('tries','usage')), '尝试或计量记录不唯一')
    attempt,=t['tries']
    meter,=t['usage']
    check(attempt.get('done') is True and attempt.get('status')==200
          and attempt.get('model')==attempt.get('served')==meter.get('model')==label
          and meter.get('provider')=='workbuddy' and not any(u.get(k) for k in ('retried','fallback'))
          and all(type(n) in (float,int) and Decimal(str(n)).is_finite() and n>=0
                  for n in (u.get('credits'),meter.get('credits'))) and u['credits']==meter['credits'],
          '尝试次数、渠道或计量不符，保留原占用')
    if '/original/{key}' not in apis:
        return dict(status='metered_only',verified=False,complete=False,credits=str(u['credits']),
                    model=model,accounting='pending')
    # Only a service-provided original can enter the existing receipt validator.
    doc=_get(endpoint,'/original/'+key,magpie=True)
    check(doc.get('account')==route['account'] and doc.get('receipt_id')==t['responseId']
          and doc.get('part_key')==doc.get('attempt')==key and isinstance(doc.get('response'),dict),
          '服务原件与同号跟踪记录矛盾')
    return doc


class Services:
    def __init__(self,record):
        self.record=record
        self.anchor=record['anchor']
        self.endpoint=self.anchor['endpoint']
        self.account=self.anchor['account']

    def _read(self,path):
        check(self.anchor['mode']=='offline','缺可核的真实服务对账入口，保持占用')
        doc=_get(self.endpoint,path)
        check(doc.get('account')==self.account,'服务账号已变')
        return doc

    def lookup(self,key,*,route=None):
        check(re.fullmatch('[0-9a-f]{64}',key),'原单号无效')
        if self.anchor['mode']=='native':
            check(route and route.get('role')=='review' and route.get('cost_bound')==0,
                  '未核到原登记的零现金评审目标')
            return magpie_original(self.endpoint,key,route)
        return self._read('/original/'+key)

    def quota(self,pool):
        check(re.fullmatch('[a-zA-Z0-9_.-]{1,120}',pool),'额度池不明')
        return self._read('/balance/'+pool)

    def resolve(self,context):
        from trusted_install import read_approval
        return read_approval(self.record,context)


def verified_receipt(reference,answer):
    """Read-only, origin-authorized handoff. The reference arrives on the trusted host channel."""
    fields={'job','attempt','model','receipt_sha256','request_sha256','answer_sha256','wire_sha256','credits'}
    check(type(reference) is dict and set(reference)==fields and type(answer) is dict
          and set(answer)==fields|{'answer'} and all(answer[k]==reference[k] for k in fields),
          '交接与原服务凭据不符')
    check(reference['job']==reference['attempt'] and all(
          isinstance(reference[k],str) and re.fullmatch('[0-9a-f]{64}',reference[k])
          for k in ('job','receipt_sha256','request_sha256','answer_sha256','wire_sha256')),
          '缺同号服务回执')
    check(re.fullmatch('workbuddy/[a-zA-Z0-9._-]+',reference['model'])
          and isinstance(reference['credits'],str) and re.fullmatch('[0-9]+(?:[.][0-9]+)?',reference['credits']),
          '目标或用量不符')
    text=answer['answer']
    check(type(text) is str and text.strip() and len(text.encode())<=2*1024*1024
          and hashlib.sha256(text.encode()).hexdigest()==reference['answer_sha256'],'原文不完整，未覆盖')
    return text
