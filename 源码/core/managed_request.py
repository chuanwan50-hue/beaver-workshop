"""One marked, approved text review, registered only by the owner after a verified guide."""
from pathlib import Path
import json
import os
import re
import time
import hashlib
import beaver_assignment as policy
import workshop_adapter as adapter
import review_flow
import trusted_install as install
from protected_store import Store
from beaver_register import L,check
import beaver_live as live
import model_posts as posts
import onboarding
from dispatch_guard import system_user

REQUEST='Beaver.workshop-request.v1'


def _snapshot(port,home,x):
    rec=port.installation_check()
    anchor=rec['anchor']
    check(x['host']==anchor['host'] and x['grant']==anchor['grant'] and x['project']==anchor['project']
          and str(home)==anchor['home'],'安装与当前项目不符')
    return rec,anchor


def stage_request(port,home,db,d,x):
    """Guide stages only the verified user's scope, never permission or an outbound call."""
    rec,anchor=_snapshot(port,home,x)
    text=x['text']
    mode, steps=review_flow.intent(text)
    if mode!='single' or steps!=('critic',):
        return
    # No arbitrary files and no implicit permissions from a model request.
    lines=text.splitlines()
    if (len(lines)!=2 or not re.fullmatch(r'(?:请)?(?:用已选软件)?(?:只)?挑刺(?:一次)?[。！!]?',lines[0].strip())
            or not lines[1].startswith('可发：') or not lines[1][3:].strip() or re.search(live.DENY,lines[1])):
        return
    ctx={k:x[k] for k in ('host','project','sid','turn','grant','model','text','rev')}
    request=install.request_account(rec,ctx)
    db.execute("""CREATE TABLE IF NOT EXISTS managed_draft_v1(
        id TEXT PRIMARY KEY, context TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL)""")
    body=live.enc(ctx)
    db.execute("INSERT OR IGNORE INTO managed_draft_v1 VALUES(?,?,'pending',?)",(request,body,time.time()))
    check(db.execute('SELECT context FROM managed_draft_v1 WHERE id=?',(request,)).fetchone()[0]==body,
          '原回合条件已变，不能重新登记')


def _compile(record,ctx,g,team,authors):
    a=record['anchor']
    check(a['mode']=='offline','尚无可独立核清实际型号、账号、授权和余量的真实服务提供方')
    check(len(g['connections'])==1 and g['used']<g['calls'] and team['flags'][1] and g['old']=='none','账号或额度不符')
    kind,conn=next(iter(g['connections'].items()))
    check(conn['url']==a['endpoint'] and not conn.get('key_env') and
          re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}/v1/chat/completions',conn['url']),'非隔离端点')
    i=team['kinds'].index(kind)
    check(team['audits'][i]!=1 and team['review'] in (-1,i),'原评审来源与已采用设置不符')
    check(type(conn['remaining']) is int and conn['remaining']>0,'余量不明')
    check(policy._strings(authors) and authors,'缺受信原作者家族')
    origin=dict(user=system_user(),host=ctx['host'],project=ctx['project'],session=ctx['sid'],turn=ctx['turn'],request=ctx['turn'])
    key=policy.part_key(dict(origin,part='critic'))
    material=ctx['text'].splitlines()[1]
    lead=g['lead']['family']
    from beaver_route import _resolve_preset
    default,effort=_resolve_preset(team,i,3)
    candidates=[]
    for model,efforts in conn['models'].items():
        family=onboarding.family(model)
        if not family or not posts.allows(team,i,model,posts.REVIEW) or posts.self_target(team,i,model):
            continue
        candidates.append(dict(kind=kind,software=kind,source=conn['source'],endpoint=conn['url'],
            account=a['account'],model=model,version='local-receiver-v1',family=family,exact_model=True,
            grant=g['id'],expires=g['expires'],enabled=True,roles=['review'],efforts=efforts,capabilities=['text'],
            verified=True,ready=True,authorized=True,formal=True,readonly=True,isolated=True,no_fallback=True,
            cost_bound=0,priority=int(model!=default),pool='local-'+policy._digest([a['account'],conn['source']]),
            remaining=conn['remaining'],available=True))
    task=dict(role='review',stage='critic',mode='only_software',software=kind,authors=authors,authors_verified=True,
              lead_family=lead,effort=effort,max_cost=0,capabilities=['text'])
    route=adapter.preview(task,candidates)['selected']
    check(route,'没有合格的已采用评审型号')
    payload=adapter.encode(route,material)
    sha=hashlib.sha256(payload).hexdigest()
    version=hashlib.sha256(material.encode()).hexdigest()
    spec=dict(version=version,authors_verified=True,authors=authors,payload_sha256=sha,authorized=True)
    plan=dict(verified=True,mode='single',subject=version,scope='marked-text',basis=version,lead=lead,
              steps=dict(critic=spec),evidence={})
    step=review_flow.next_step(ctx['text'],plan)
    target={k:route[k] for k in policy._ROUTE}
    permit=dict(sender=record['installation'],grant=g['id'],calls=g['calls'],verified=True,part_key=key,
                max_cost=0,target=target,payload_sha256=sha)
    return dict(verified=True,initial_verified=True,context=ctx,origin=origin,installation=record['installation'],
                material=material,approved_digest=version,expires=g['expires'],task=task,candidates=candidates,
                original_material_verified=True,binding=step['binding'],review=plan,approved_steps=['critic'],permit=permit)


def pending(home,host,grant,project):
    with L.use_home(home),L.store(with_db=True) as (d,db):
        check(db.execute("SELECT 1 FROM sqlite_master WHERE name='managed_draft_v1' AND type='table'").fetchone(),
              '无本人已核原回合')
        rows=db.execute("SELECT id,context,created FROM managed_draft_v1 WHERE state='pending'").fetchall()
        found=[]
        for k,body,when in rows:
            ctx=json.loads(body)
            if (ctx['host'],ctx['grant'],ctx['project'])==(host,grant,str(project)) and 0<=time.time()-when<300:
                found.append((k,ctx))
        check(len(found)==1,'原回合缺失、过期或不唯一，不能自行指定')
        return found[0]


def authorize(port,home,host,grant,project,confirm):
    """Exclusive, interactive owner operation. No command argument can supply a request or scope."""
    key,ctx=pending(home,host,grant,project)
    record,a=_snapshot(port,home,ctx)
    check(a['mode']=='offline','此签发器只支持核准的离线回环，不能代替真实服务授权')
    authors=confirm(dict(project=ctx['project'],account=a['account'],host=host,material=ctx['text'].splitlines()[1],
                         action='critic',calls=1,mode='仅限本机隔离回环'))
    check(authors,'未核准本分项')
    check((key,ctx)==pending(home,host,grant,project),'批准时原回合已变化')
    with L.use_home(home),L.store(with_db=True) as (d,db):
        check(_snapshot(port,home,ctx)[0]==record,'初次批准已变化')
        row=db.execute('SELECT model,text_digest,rev FROM native_host_reads WHERE grant_id=? AND host=? AND sid=? AND turn=?',
                       (grant,host,ctx['sid'],ctx['turn'])).fetchone()
        from host_context import _sha
        check(row==(ctx['model'],_sha(ctx['text']),ctx['rev']) and d['rev']==ctx['rev'],'没有原生原文登记')
        latest=db.execute('SELECT turn FROM native_host_reads WHERE grant_id=? AND host=? AND sid=? ORDER BY rowid DESC LIMIT 1',
                          (grant,host,ctx['sid'])).fetchone()
        check(latest==(ctx['turn'],),'该原回合不再是最新回合')
        g,_,team=live.authorized(d,dict(ctx,guide=True))
        check(g.get('familyPort')==port.binding,'原安装授权已撤销')
        data=_compile(record,ctx,g,team,authors)
        check(db.execute("UPDATE managed_draft_v1 SET state='approved' WHERE id=? AND state='pending'",(key,)).rowcount==1,
              '分项已经办理，不能重签')
        review_flow.registered_origin(db,data['origin'],['critic'],'critic',initial=True)
        store=Store(install.locations(home)[2],offline=True)
        store.add(REQUEST,key,data)
    return data['permit']['part_key']
