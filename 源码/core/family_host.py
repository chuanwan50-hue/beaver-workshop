"""Native, managed text transport. Capabilities are installed by the desktop owner, never RPC.

An unbound connector cannot manufacture a permit from model arguments. Its normal
single-app traffic stays separate. A bound grant never falls back to that traffic.
"""
import hashlib
import json
import re
import time
import copy
import beaver_assignment as policy
import workshop_adapter as app
import beaver_live as live
import beaver_wire as wire
import dispatch_guard as guard
import model_posts as posts
import review_flow
import registry_host
from beaver_register import L, check


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _access(x, origin):
    return dict(origin, verified=True, valid=True, part_key=policy.part_key(origin),
                grant=x['grant'], revision=str(x['rev']), lead=x['model'])


def _bound(d, x, port):
    g, project, team = live.authorized(d, x)
    check(x['rev'] == d['rev'] and g.get('familyPort') == port.binding, '受管入口或分工已变')
    return g, project, team


def _owner(x):
    return live.token([guard.system_user(), x['host'], x['grant'], x['project'], x['sid'], x['model'], x['rev']])


class FamilyPort:
    """resolve(ctx) reads a local verified assignment. lookup and quota query independent services."""

    def __init__(self, installation, resolve, lookup, quota, *, installation_check=None):
        self.installation_check=installation_check
        self.registry=app.registry_home()
        if installation_check is None:
            registered_id=registry_host.registered_id()
        else:
            from pathlib import Path
            self.registry=Path(installation_check()['pin']['path'])
            registered_id=self._check_identity()
        check(policy._id(installation) and isinstance(registered_id, tuple) and len(registered_id) == 2
              and all(type(n) is int for n in registered_id) and all(callable(f) for f in (resolve, lookup, quota))
              and lookup != quota, '缺受信安装、原单或余量查询')
        self.installation, self.identity = installation, registered_id
        self.binding = policy._digest((installation, registered_id))
        self.resolve, self.lookup, self.quota = resolve, lookup, quota

    def _check_identity(self):
        if self.installation_check is None:
            return registry_host.registered_id()
        record=self.installation_check()
        check(record['installation']==getattr(self,'installation',record['installation']), '安装身份已变化')
        pin=record['pin']
        return (pin['volume'],pin['file'])

    def register_review(self, home, x):
        """Called only by the authenticated host at initial approval, never by team/review."""
        with L.use_home(home), L.store(with_db=True) as (d,db):
            _bound(d,x,self)
            context = {k:x[k] for k in ('host','project','sid','turn','grant','model','text','rev')}
            rec = self.resolve(context)
            mode, allowed = review_flow.intent(context['text'],review_context=rec.get('review',{}).get('review_context') is True)
            origin = rec['origin']
            steps = rec.get('approved_steps')
            check(mode != 'advice' and rec.get('verified') is True and rec.get('initial_verified') is True
                  and rec.get('context') == context and rec.get('installation') == self.installation
                  and rec.get('expires',0) > time.time() and steps and set(steps) <= set(allowed)
                  and origin == dict(user=guard.system_user(),host=x['host'],project=x['project'],
                                     session=x['sid'],turn=x['turn'],request=x['turn']), '原始交办与审批不符')
            review_flow.registered_origin(db,origin,steps,steps[0],initial=True)

    def _plan(self, d, db, x):
        import bot_session
        g, project, team = _bound(d, x, self)
        check(team['flags'][1] and g['used'] < g['calls'] and g.get('old') == 'none', '分工或原授权不允许')
        check(not re.search('独做|自己做|不派|别派|不调用|别发|不要发|停下|禁止外发|仅讨论|只讨论|仅预览|只预览', x['text'])
              and not re.search('主导独自完成|主导独做|不调用执行成员|禁止派活|禁止外发', d.get('rules',{}).get('assign','')),
              '本次已限制发送')
        bot_session.ensure_tables(db)
        who = live.owner(x)
        check(not bot_session._pending_is_live(d, bot_session._load_panel_row(db, who), time.time())
              and not db.execute('SELECT 1 FROM bot_rooms WHERE owner=? AND active=1', (who,)).fetchone()
              and not db.execute('SELECT 1 FROM bot_turn_seen WHERE owner=? AND turn=?', (who,x['turn'])).fetchone(),
              '讨论或选人不能转成普通交办')
        args = x['args']
        review = args == {'action':'review'}
        if review:
            item, slot = {}, 3
        else:
            check(args['action'] == 'work' and len(args['parts']) == 1, '每次只处理宿主核准的当前分项')
            item = args['parts'][0]
            (slot, excerpt), = live.validate_parts(args['parts'], x['text'], project['scope'])
            check(slot != 3, '正式评审请用受管评审入口')
        # Only original host facts enter the resolver. Never forward model tool fields.
        context = {k:x[k] for k in ('host','project','sid','turn','grant','model','text','rev')}
        record = copy.deepcopy(self.resolve(context))
        check(isinstance(record,dict) and record.get('verified') is True and record.get('context') == context
              and record.get('expires',0) > time.time() and record.get('installation') == self.installation,
              '找不到当前宿主的原委托')
        origin = record['origin']
        check((origin['user'],origin['host'],origin['project'],origin['session'],origin['turn']) ==
              (guard.system_user(),x['host'],x['project'],x['sid'],x['turn']), '原请求归属不符')
        if review:
            check(origin.get('request') == x['turn'], '原生评审请求必须使用原始本人回合')
            excerpt = record.get('material')
            check(record.get('original_material_verified') is True and isinstance(excerpt,str)
                  and record.get('approved_digest') == sha(excerpt.encode())
                  and not re.search(live.DENY,excerpt), '没有核准的原稿或材料授权')
        else:
            check(record.get('lines') == item['lines'] and record.get('material') == excerpt
                  and record.get('slot') == slot and record.get('source_jobs',[]) == item.get('source_jobs',[]),
                  '材料、作者原件或岗位超出核准范围')
        task = record['task']
        role = 'review' if slot == 3 else 'work'
        check(task.get('role') == role and task.get('max_cost') == 0, '受管文字入口仅支持已核准的零费用分项')
        if role == 'review':
            step = review_flow.next_step(x['text'], record['review'])
            if step['status'] != 'ready':
                return step
            check(record.get('initial_verified') is True, '缺少受信原始登记，未签发')
            origin = review_flow.registered_origin(db,origin,record.get('approved_steps'),step['stage'])
            check(step['part'] == origin['part'] and record.get('binding') == step['binding']
                  and step['lead_family'] == policy._family(g['lead']['family']), '稿件、主导或分项不符')
            task.update(stage=step['stage'], authors=step['authors'], authors_verified=True,
                        lead_family=step['lead_family'])
        else:
            mode, steps = review_flow.intent(x['text'])
            check(not steps and record.get('work_requested') is True, '评审不得改走普通执行')
        eligible = []
        for c in record['candidates']:
            kind = c.get('kind')
            conn = g['connections'].get(kind)
            if not conn or kind not in team['kinds']:
                continue
            i = team['kinds'].index(kind)
            model = c['model']
            from onboarding import family
            known = family(model)
            if ((known and policy._family(known) != policy._family(c['family']))
                    or (conn.get('family') not in (None,'unknown',c['family']))):
                continue
            if (not posts.allows(team,i,model,posts.REVIEW if slot == 3 else posts.WORK)
                    or posts.self_target(team,i,model) or c['source'] != conn['source']
                    or c.get('endpoint') != conn['url'] or c.get('grant') != g['id']
                    or c.get('expires',0) <= time.time() or c.get('exact_model') is not True
                    or task.get('effort','default') not in conn['models'].get(model,[])
                    or conn.get('remaining') == 0 or slot == 3 and team['audits'][i] == 1):
                continue
            if slot == 3 and team['review'] >= 0 and task.get('mode','auto') == 'auto' and i != team['review']:
                continue
            if type(conn.get('remaining')) is int:
                c['remaining'] = min(c['remaining'],conn['remaining'])
            eligible.append(c)
        route = app.preview(task, eligible)['selected']
        check(route and (not item.get('target') or item['target'] == route['model']
              and task.get('mode') == 'only_model'), '无符合要求的已采用型号')
        chosen = [c for c in eligible if all(c[k] == route[k] for k in policy.TARGET)]
        check(len(chosen) == 1, '候选来源冲突')
        conn = g['connections'][chosen[0]['kind']]
        payload = app.encode(route, excerpt)
        if role == 'review':
            check(sha(payload) == step['payload_sha256'], '评审材料或版本已变')
        permit = record['permit']
        check(permit['grant'] == g['id'] and permit['calls'] == g['calls'] and permit['max_cost'] == 0,
              '授权累计上限不一致')
        return dict(status='ready', origin=origin, route=route, task=task, candidates=eligible, permit=permit,
                    material=excerpt, connection=dict(conn,model=route['model'],effort=route['effort'],_slot=slot),
                    binding=record.get('binding'), payload=payload)

    def run(self, home, x):
        action = x['args']['action']
        if self.installation_check is not None and action in ('work','review'):
            profile=self.installation_check()['anchor']
            check(profile['mode']=='offline' and action=='review','该入口尚无独立服务签发，不占用、不转发')
        check(self._check_identity() == self.identity, '受管登记已变')
        if action in ('read','claim'):
            return self.read(home,x)
        if action == 'reconcile':
            return self.confirm(home,x,x['args']['job'])
        check(action in ('work','review'), '受管分项未允许该操作，未改走其他入口')
        with L.use_home(home), L.store(with_db=True) as (d,db):
            plan = self._plan(d, db, x)
            if plan['status'] != 'ready':
                return plan
            origin, route, payload = plan['origin'], plan['route'], plan['payload']
            key = policy.part_key(origin)
            def current():
                check(self._check_identity()==self.identity,'占用前原安装身份已变化')
                if action == 'review':
                    # Legacy step-N handoffs do not acquire fresh rights by changing names.
                    from contextlib import closing
                    legacy = [policy.part_key(dict(origin,part='step-'+str(n))) for n in range(8)]
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='beaver'").fetchone():
                        check(not db.execute("SELECT 1 FROM beaver WHERE json_extract(body,'$.turn')=? AND json_extract(body,'$.owner')=? LIMIT 1",
                                             (x['turn'],live.owner(x))).fetchone(), '本轮已有普通原单，先核对应关系')
                    with closing(policy.open_registry(self.registry,registered_id=self.identity)) as ledger:
                        if ledger.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='family_parts_v1'").fetchone():
                            check(not ledger.execute('SELECT 1 FROM family_parts_v1 WHERE part IN (?,?,?,?,?,?,?,?)',
                                                    legacy).fetchone(), '检测到旧步骤登记，先核原单，未重发')
                fresh = self._plan(d,db,x)
                check(plan == fresh, '最终材料、作者、目标或权限已变')
                return fresh['task'], fresh['candidates'], fresh['permit']
            # The local handoff only arms the single HTTP request after both commits.
            result = app.submit(self.registry, origin, installation=self.installation, registered_id=self.identity,
                planned=route, payload=payload, current=current, send=lambda r,b,k:(r,b,k))
            if result['status'] == 'existing':
                return [dict(status='existing',id=key)]
            check(result['result'] == (route,payload,key), '出站材料发生变化')
            db.execute('''CREATE TABLE IF NOT EXISTS family_native_v1
                       (part TEXT PRIMARY KEY, owner TEXT, origin TEXT, route TEXT, payload BLOB, state TEXT)''')
            db.execute("INSERT INTO family_native_v1 VALUES(?,?,?,?,?,'possible')",
                       (key,_owner(x),live.enc(origin),live.enc(route),payload))
            d['nativeGrants'][x['host']]['used'] += 1
        connection, material = plan['connection'], plan['material']
        seal, body = guard.envelope(connection,material,key)
        check(body == payload, '最终出口不一致')
        def commit(actual):
            with L.use_home(home), L.store(with_db=True) as (d,db):
                g,_,_ = _bound(d,x,self)
                # Revalidate the final request under the revocation lock, including the
                # already charged call. Never decrease the persisted usage counter.
                snapshot = copy.deepcopy(d)
                snapshot['nativeGrants'][x['host']]['used'] -= 1
                check(actual == seal and self._plan(snapshot,db,x) == plan, '交出前授权、作者或目标已变')
                check(self._check_identity() == self.identity, '交出前登记已变')
                check(db.execute("UPDATE family_native_v1 SET state='handed' WHERE part=? AND state='possible' AND owner=?",
                                 (key,_owner(x))).rowcount == 1, '已有原单')
        if self.installation_check is not None:
            anchor=self.installation_check()['anchor']
            check(anchor['mode']=='offline' and connection['url']==anchor['endpoint']
                  and anchor['account']==route['account'] and not connection.get('key_env')
                  and connection['url'].startswith('http://127.0.0.1:'),'缺真实服务签发，未交出')
        with guard.sealed(seal, commit):
            answer = wire.send(connection,material,key)
        # Preserve the exact response privately even when the independent lookup fails.
        with L.use_home(home), L.store(with_db=True) as (d,db):
            db.execute('CREATE TABLE IF NOT EXISTS family_arrival_v1(part TEXT PRIMARY KEY, raw TEXT)')
            db.execute('INSERT INTO family_arrival_v1 VALUES(?,?)', (key, live.enc(answer)))
        return [self.confirm(home, x, key)]

    def confirm(self, home, x, key):
        """Same-part recovery after timeout or restart. Never sends a new request."""
        with L.use_home(home), L.store(with_db=True) as (d,db):
            _bound(d,x,self)
            row = db.execute('SELECT origin,route,payload FROM family_native_v1 WHERE part=? AND owner=? AND state IN (\'handed\',\'received\')',
                             (key,_owner(x))).fetchone()
            check(row, '无可核对的原分项')
            origin,route,payload = json.loads(row[0]), json.loads(row[1]), row[2]
            check(policy.part_key(origin) == key and all(origin[k] == v for k, v in (
                ('user', guard.system_user()), ('host', x['host']), ('session', x['sid']),
                ('project', x['project']))), '原聊天或分项不符')
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='family_arrival_v1'").fetchone()
            raw = db.execute('SELECT raw FROM family_arrival_v1 WHERE part=?',(key,)).fetchone() if exists else None
        access = _access(x, origin)
        # A process can exit after handoff but before saving the response. Only
        # the installed service may return it. A quota or usage row is not a reply.
        from contextlib import closing
        expected = (policy._digest(self.installation),
                    policy._digest((policy._fields(route, policy._ROUTE), sha(payload))),
                    policy._digest(x['grant']), policy._digest(route['pool']))
        def reserved():
            with closing(policy.open_registry(self.registry, registered_id=self.identity)) as ledger:
                saved = ledger.execute("SELECT sender,seal,grant_id,pool FROM family_parts_v1 "
                                       "WHERE part=? AND state IN ('possible','settled')",(key,)).fetchone()
                check(saved and tuple(saved)==expected, '原登记与请求不符，保留占用')
        reserved()
        native = self.installation_check is not None and self.installation_check()['anchor']['mode']=='native'
        if native:
            # Recheck the original installed channel before consulting its local service.
            with L.use_home(home), L.store(with_db=True) as (d,db):
                g,_,_=_bound(d,x,self)
                connection,=g['connections'].values()
                anchor=self.installation_check()['anchor']
                check(connection['source']==route['source'] and route['model'] in connection['models']
                      and connection['url']==anchor['endpoint'] and anchor['account']==policy._digest(
                          ['source-ref-v1',connection['source'],g.get('channel_ids',[])]),
                      '原连接或授权范围变化，拒绝查件')
        lookup = self.lookup(key,route=route) if native else self.lookup(key)
        check(isinstance(lookup,dict), '原件尚未收到，保留占用')
        if native and lookup.get('status')=='metered_only':
            with L.use_home(home), L.store(with_db=True) as (d,db):
                _bound(d,x,self)
                check(self._check_identity()==self.identity and db.execute(
                    "SELECT origin,route,payload FROM family_native_v1 WHERE part=? AND owner=? "
                    "AND state IN ('handed','received')",(key,_owner(x))).fetchone()==row,
                    '查件期间授权或原单变化')
                reserved()
            return dict(id=key,status='metered_only',model=route['model'],credits=lookup['credits'],
                        accounting='pending',message='同号调用和用量已核，服务未交回完整原答。保留占用，勿重发。')
        if raw:
            answer = json.loads(raw[0])
            if 'response' in lookup:
                encoded=json.dumps(lookup['response'],allow_nan=False).encode()
                check(len(encoded)<=wire.MAX_RESPONSE_BYTES and
                      wire._parse_response(encoded,route['model'])=={k:answer[k] for k in ('id','model','text')},
                      '服务原答与留存原件不一致，不覆盖')
        else:
            check(isinstance(lookup.get('response'),dict), '服务没有可恢复的完整原答，保留占用')
            encoded = json.dumps(lookup['response'],allow_nan=False).encode()
            check(len(encoded) <= wire.MAX_RESPONSE_BYTES, '服务原件过大')
            answer = wire._parse_response(encoded, route['model'])
        check(lookup and lookup.get('verified') is True and lookup.get('complete') is True
              and lookup.get('status') == 'completed' and lookup.get('part_key') == lookup.get('attempt') == key
              and lookup.get('receipt_id') == answer['id'] and answer['model'] == route['model']
              and lookup.get('target') == {k:route[k] for k in policy._ROUTE}
              and lookup.get('pool') == route['pool'] and lookup.get('payload_sha256') == sha(payload)
              and lookup.get('reply_sha256') == sha(answer['text'].encode()), '服务回件尚未核准')
        receipt = dict(route,part_key=key,attempt=key,id=answer['id'],text=answer['text'],
                       sha256=lookup['reply_sha256'],verified=True,complete=True)
        with L.use_home(home), L.store(with_db=True) as (d,db):
            _bound(d,x,self)
            check(self._check_identity()==self.identity, '登记已变化')
            current = db.execute("SELECT origin,route,payload FROM family_native_v1 WHERE part=? AND owner=? "
                                 "AND state IN ('handed','received')", (key,_owner(x))).fetchone()
            check(current and tuple(current)==tuple(row), '原单已变，暂不接收')
            reserved()
            if not raw:
                db.execute('CREATE TABLE IF NOT EXISTS family_arrival_v1(part TEXT PRIMARY KEY, raw TEXT)')
                db.execute('INSERT OR IGNORE INTO family_arrival_v1 VALUES(?,?)', (key, live.enc(answer)))
                prior = json.loads(db.execute('SELECT raw FROM family_arrival_v1 WHERE part=?',(key,)).fetchone()[0])
                check(all(prior[k]==answer[k] for k in ('id','model','text')), '原回件不一致，拒绝覆盖')
            app.receive(db,origin,access=access,route=route,receipt=receipt)
            db.execute("UPDATE family_native_v1 SET state='received' WHERE part=?", (key,))
        if native:
            # A recovered original is readable. No Magpie quota is tied to this particular receipt.
            return dict(self.read(home,dict(x,args=dict(action='read',job=key))),accounting='pending')
        import sqlite3
        with closing(sqlite3.connect((home/'legion.sqlite3').as_uri()+'?mode=rw',uri=True)) as private:
            def current_quota(pool):
                value = self.quota(pool)
                with L.use_home(home), L.store(with_db=True) as (d,_):
                    _bound(d,x,self)
                return value
            app.reconcile(self.registry,private,origin,access=access,installation=self.installation,grant=x['grant'],
                          route=route,payload=payload,lookup=self.lookup,quota=current_quota,registered_id=self.identity)
        return self.read(home,dict(x,args=dict(action='read',job=key)))

    def read(self,home,x):
        key = x['args'].get('job')
        with L.use_home(home), L.store(with_db=True) as (d,db):
            _bound(d,x,self)
            row = db.execute("SELECT origin,route FROM family_native_v1 WHERE part=? AND owner=? AND state='received'",
                             (key,_owner(x))).fetchone()
            check(row, '未找到原聊天已核准的回件')
            origin,route = map(json.loads,row)
            access = _access(x,origin)
            text = app.read(db,origin,access=access)
            digest = sha(text.encode())
            if x['args']['action'] == 'claim':
                check(x['args']['digest'] == digest, '原件版本已变')
                app.read(db,origin,access=dict(access,claim_verified=True),claim=True)
            return dict(id=key,status='received',model=route['model'],answer=text,digest=digest)


class ReceiptInbox:
    """Receiving side of a trusted same-job handoff. No registration, send, claim or settlement."""
    def __init__(self,folder):
        import os
        from pathlib import Path
        self.folder=Path(folder)
        st=self.folder.lstat()
        check(self.folder.resolve(strict=True)==self.folder and self.folder.is_dir()
              and (os.name=='nt' or (st.st_uid==os.getuid() and not st.st_mode&0o077)),
              '收件目录不可用')
        self.owner=policy._digest([guard.system_user(),str(self.folder),st.st_dev,st.st_ino])
        self.db=self.folder/'received.sqlite3'

    def _open(self,create=False):
        import sqlite3,os
        if create and not os.path.lexists(self.db):
            os.close(os.open(self.db,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        st=self.db.lstat()
        check(self.db.resolve(strict=True)==self.db and self.db.is_file() and st.st_nlink==1 and
              (os.name=='nt' or (st.st_uid==os.getuid() and not st.st_mode&0o077)),'收件文件归属变化')
        return sqlite3.connect(self.db.as_uri()+'?mode=rw',uri=True,timeout=3)

    def bind(self,ref):
        from contextlib import closing
        check('answer' not in ref and re.fullmatch('[0-9a-f]{64}',ref['job']),'只接受原号收件范围')
        with closing(self._open(True)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS inbox(job TEXT PRIMARY KEY,owner TEXT,ref TEXT,body TEXT)')
            db.execute('INSERT OR IGNORE INTO inbox VALUES(?,?,?,NULL)',(ref['job'],self.owner,policy._digest(ref)))
            check(db.execute('SELECT owner,ref FROM inbox WHERE job=?',(ref['job'],)).fetchone()
                  ==(self.owner,policy._digest(ref)),'拒绝重复绑定其他回件')

    def fetch(self,ref,lookup,before_commit=None):
        from contextlib import closing
        from trusted_services import verified_receipt
        key=ref['job']
        def row(db):
            saved=db.execute('SELECT owner,ref,body FROM inbox WHERE job=?',(key,)).fetchone()
            check(saved and saved[:2]==(self.owner,policy._digest(ref)),'同号收件权限已变')
            if saved[2] is not None:check(sha(saved[2].encode())==ref['answer_sha256'],'已有正文已变')
            return saved[2]
        with closing(self._open()) as db:
            original=row(db)
            if original is not None:return original
            incoming=verified_receipt(ref,lookup(key))
            with db:
                db.execute('BEGIN IMMEDIATE')
                current=row(db)
                check(current in (None,incoming),'已有不同回件')
                if current is None:
                    db.execute('UPDATE inbox SET body=? WHERE job=? AND body IS NULL',(incoming,key))
                    if before_commit:before_commit(key)
            check(row(db)==incoming,'原件写入后核对失败')
            return incoming
