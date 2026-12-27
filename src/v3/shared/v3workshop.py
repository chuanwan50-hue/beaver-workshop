"""Local dispatch, reservation, receipt, verification and handoff."""
import time
from ledger import need, natural, digest, encode, Blocked
from part_identity import part_key
from sessions import Sessions, binding, level


def routed(r, action):
    need(r and r['enabled'] and action in r['actions'], '指定对象或动作不可用')
    need(r['local'] and r['isolated'] and r['no_tools'] and r['no_retry'] and r['pinned'],
         '不能限制上下文、工具或改路')
    need(r['pool']=='local' and r['no_conversion'] and not r['external_hold'] and
         natural(r['bound']), '同池、转付费或外部预扣风险')
    return binding(r)


def audit_plan(groups, catalog, lead, authors):
    """Frozen steps, no implicit re-planning by entry point or after a crash."""
    seen=set()
    peers=set()
    for g in groups:
        need(g['id'] not in seen and set(g['needs'])<=seen, '重复或未定义前置步骤')
        seen.add(g['id'])
        members=g['members']
        need(members and len(members)==len(set(members)), '重复或空名单')
        if g['action']=='independent':
            families=[catalog[m]['family'] for m in members]
            need(not g['needs'] and not g.get('preview') and len(set(families))==len(members)
                 and not set(families) & (peers | {lead} | set(authors)), '不具备独立性')
        elif g['action']=='discuss':
            peers.update(catalog[m]['family'] for m in members)
        elif g['action']=='execute':
            need(len(members)==1, '请给每个执行步骤指定唯一办理者')
        else:
            raise Blocked('动作未实现')


class Workshop(Sessions):
    def register(self, actor, event, decision, *, local_record=None):
        """Require a host-confirmed, matched local operation.
        A message or model response by itself cannot expand its scope.
        """
        with self.change('本人委托', event.get('turn')) as s:
            c=self.chat(s,actor,'send')
            need(not s['exited'] and event.get('origin')==c['origin'] and event.get('source')=='person'
                 and event.get('submitted') is True and event.get('turn') and event.get('request')
                 and event.get('purpose') and event.get('groups') and event.get('version')==1, '委托事实不足')
            proof=digest([actor[0],event,decision])
            need(s['confirmations'].get(proof)==c['auth'], '无独立确认记录')
            turn=event['turn']
            if turn in c['turns']:
                tid=c['turns'][turn]
                need(s['tasks'][tid]['event']==event, '同回合不同委托')
                return tid
            need(not any(s['tasks'][previous]['event']['request']==event['request']
                         for previous in c['turns'].values()), '原委托已登记，请查原号')
            tid=digest([actor[0],turn,event['request']])
            need(decision.get('source')=='confirmed-setting' and decision.get('submitted') is True
                 and decision.get('question')==event['request'] and decision.get('scope')==digest(event)
                 and decision.get('auth')==c['auth'] and decision.get('unit')=='合成点'
                 and natural(decision.get('limit')) and natural(decision.get('calls'))
                 and natural(decision.get('expires')) and decision['expires']>time.time()
                 and set(decision.get('rights',[]))<=set(c['rights']) and 'send' in decision['rights'],
                 '缺匹配授权、次数、期限或计用上限')
            groups=event['groups']
            need(not any(g['action']=='independent' and g['material']!=groups[0]['material']
                         for g in groups),'独立原题不一致')
            if event['once']:
                need(len(groups)==1 and len(groups[0]['members'])==1, '仅办指定一次')
            need(not event.get('conflict'), '回答方式冲突')
            for g in groups:
                need(g['id'] and g['material'] and set(g['members'])<=set(event['allowed']), '对象或材料越界')
                if g['action']=='discuss':
                    saved=c['saved']
                    need(c['active'] and saved and g['selection']==[c['room'],c['version']], '搭档选择失效')
                    if g['mode']=='all':
                        need(saved['members']==g['members'], '全员名单不完整')
                    elif g['mode']=='named':
                        need(len(g['members'])==1 and g['explicit'], '未明确点名')
                    else:
                        need(g['mode']=='demand' and set(g['members'])<=set(saved['members']), '名单越界')
                if g.get('preview'):
                    prev=c['previews'].get(g['preview'])
                    need(prev and prev['confirmed'] and g['members']==[prev['to']] and
                         g['material']==prev['body'] and g['action']=='discuss','未确认或选段已变')
                for m in g['members']:
                    r=s['catalog'].get(m)
                    route=routed(r,g['action'])
                    self._check_history(s,c,g,m)
                    need(m not in s['suspended'] and route==decision['routes'].get(m), '来源、账号或型号不符')
            audit_plan(groups,s['catalog'],c['lead'],event['authors'])
            for g in groups:
                if g.get('preview'):
                    prev=c['previews'][g['preview']]
                    need(not prev.get('used'), '一次性引用已使用')
                    prev['used']=tid
            c['turns'][turn]=tid
            s['tasks'][tid]=dict(cid=actor[0],event=event,decision=decision,rights=decision['rights'],
                version=1,resume=False,paused=False,end_wait=False,groups={},delivery=None,final=None)
            if local_record is not None:
                need(set(local_record)=={'input','created','bot','source','background'},'登记字段错误')
                s['tasks'][tid].update(local_record)
            return tid

    def _eligible(self,s,actor,tid,g):
        c=self.chat(s,actor,'send')
        t=self.access(s,actor,tid,'send')
        e,grant=t['event'],t['decision']
        need(not s['exited'] and c['ready'] and not t['paused'] and not t['resume']
             and (s['auto'] or e['once']), '已暂停或退出待继续')
        need(s['guarded'] and s['compatible'] and c['synced'], '出口不可控或尚未同步')
        need(t['version']==e['version'] and c['auth']==grant['auth'] and grant['expires']>time.time()
             and grant['scope']==digest(e), '许可、材料或版本失效')
        for dep in g['needs']:
            prior=t['groups'].get(dep)
            need(prior and all(s['attempts'][k].get('checked') for k in prior), '必要意见未齐')
        if g['action']=='discuss':
            need(c['active'] and g['selection']==[c['room'],c['version']], '本次搭档已变更')
        if g.get('preview'):
            prev=c['previews'].get(g['preview'])
            need(prev and prev.get('used')==tid and self._reference(s,actor,prev)==g['material'], '原答引用失效')
        return c,t

    @staticmethod
    def _group(t, gid):
        g=next((v for v in t['event']['groups'] if v['id']==gid),None)
        need(g,'未知分项')
        return g

    @staticmethod
    def _check_history(s,c,g,m):
        for old in s['history'].values():
            raw=old['raw']
            if raw.get('kind')=='拒绝' and raw.get('origin')==c['origin']:
                need(old['member'] not in (None,m) or raw.get('action') not in (None,g['action']),
                     '历史拒绝仍有效')

    def _route(self,s,c,t,g,m):
        r=s['catalog'][m]
        ident=routed(r,g['action'])
        self._check_history(s,c,g,m)
        need(m not in s['suspended'] and ident==t['decision']['routes'][m], '路由被停用或变化')
        prefs=c['saved'] if g['action']=='discuss' else {}
        choice=prefs['exceptions'].get(m,prefs['common']) if prefs else 'daily'
        effort=level(r,choice)
        need(effort['requested'] in t['decision']['levels'][m], '超出获准档位')
        return ident,effort,r['bound']

    def reserve(self,actor,tid,gid):
        with self.change('本地预留',gid) as s:
            t=self.access(s,actor,tid,'send')
            g=self._group(t,gid)
            c,t=self._eligible(s,actor,tid,g)
            existing=t['groups'].get(gid,[])
            cancelled={k for k in existing if s['attempts'][k]['state']=='cancelled'}
            need(not any(s['attempts'][k]['state']=='quarantined' for k in existing),
                 '组内来源异常，先核原件')
            if existing and not cancelled:
                return existing
            # Only the current owner may re-plan a provably local cancellation. Never replay possible.
            for k in cancelled:
                old=s['attempts'][k]
                need(old.get('never_sent') and not self._trace('send',k) and 'bill' not in old,
                     '不能排除已交出')
            p=s['pool']
            grant=t['decision']
            pending=self.outstanding(s)
            free=min(p['limit']-p['used'],p['balance'])-sum(pending.values())
            prior=[a for a in s['attempts'].values() if a['state']!='cancelled']
            ours=[a for a in prior if a['task']==tid]
            used=sum(s['bills'][a['bill']]['cost'] if 'bill' in a else a['bound'] for a in ours)
            n=len(cancelled) if existing else len(g['members'])
            need(n+len(ours)<=grant['calls'] and n+len(prior)<=p['calls']
                 and n+sum(a['state'] in ('held','possible','accepted') for a in prior)<=p['slots'],
                 '次数或并发不足')
            keys=[]
            for i,m in enumerate(g['members']):
                if existing and existing[i] not in cancelled:
                    keys.append(existing[i])
                    continue
                ident,effort,bound=self._route(s,c,t,g,m)
                free-=bound
                used+=bound
                need(free>=0 and used<=grant['limit'], '本地或授权余量不足')
                e=t['event']
                origin=dict(c['origin'],turn=e['turn'],request=e['request'],part=encode([gid,i]))
                k=part_key(origin)
                need(k not in s['attempts'] or k in cancelled,'分项已占用')
                prior_numbers=[]
                if k in cancelled:
                    previous=s['attempts'][k]
                    prior_numbers=previous['prior_numbers']+[previous['number']]
                keys.append(k)
                s['attempts'][k]=dict(task=tid,cid=actor[0],number=digest([k,len(prior_numbers)+1]),
                    prior_numbers=prior_numbers,group=gid,
                    bot=g['action']=='discuss',member=m,route=ident,effort=effort,bound=bound,
                    state='held',version=t['version'],settings=digest(s['catalog'][m]),automatic_queries=0,
                    material=digest(g['material']),claimed=False,checked=False)
            t['groups'][gid]=keys
            return keys

    def _final(self,s,actor,k):
        a=s['attempts'][k]
        t=self.access(s,actor,a['task'],'send')
        g=self._group(t,a['group'])
        c,t=self._eligible(s,actor,a['task'],g)
        ident,effort,bound=self._route(s,c,t,g,a['member'])
        need((ident,effort,bound)==(a['route'],a['effort'],a['bound']) and
             a['material']==digest(g['material']) and a['settings']==digest(s['catalog'][a['member']]), '预留条件已变')
        need(sum(self.outstanding(s).values())<=min(s['pool']['balance'],s['pool']['limit']-s['pool']['used']),
             '余额不足')
        return dict(ref=k,attempt=a['number'],route=ident,action=g['action'],
                    material=g['material'],effort=effort['wire'],tools=[],history=[])

    def dispatch(self,actor,k,*,fault=None,interrupt=None):
        # A single file-lock owner serializes check, commit and synchronous local handoff.
        with self.mutex:
            with self.change('可能已发',k) as s:
                a=s['attempts'][k]
                self.access(s,actor,a['task'],'send')
                if a['state']!='held':
                    return a['state']
                payload=self._final(s,actor,k)
                self._fault('before',fault)
                a['state']='possible'
            self._fault('recorded',fault)
            if interrupt:
                interrupt()
            try:
                with self.change(None) as s:
                    need(self._final(s,actor,k)==payload,'交出前内容变化')
            except Blocked:
                with self.change('本机确未交出',k) as s:
                    s['attempts'][k].update(state='cancelled',never_sent=True)
                raise
            self._emit('send',k,payload)
            self._fault('transport',fault)
            self._emit('ack',k,dict(ref=k,attempt=payload['attempt']))
            self._fault('after',fault)
            if fault=='lost':
                return 'possible'
            with self.change('已受理',k) as s:
                s['attempts'][k]['state']='accepted'
            return 'accepted'

    def _fault(self,where,fault):
        pass  # The crash harness overrides this in a disposable child process.

    def query(self,actor,k,*,manual=False):
        with self.change('查原单',k) as s:
            a=s['attempts'][k]
            t=self.access(s,actor,a['task'],'query')
            need(not s['exited'], '退出期间不能查询')
            if a['state'] in ('possible','accepted'):
                need(manual or (not t['end_wait'] and not a['automatic_queries']), '已自动查过或结束等待')
                a['automatic_queries']+=int(not manual)
                if self._trace('ack',k):
                    a['state']='accepted'
            return dict(state=a['state'],claimed=a['claimed'],checked=a['checked'],
                        settled='bill' in a,number=a['number'])

    def receive(self,k,receipt):
        """Passive arrival, independent of current window. Never returns the text."""
        with self.change('原渠道登记',k) as s:
            a=s['attempts'][k]
            need(self._trace('send',k) and a['state'] not in ('held','cancelled'), '无交出记录')
            if 'original' in a:
                if a['original']==receipt:
                    return a['state']
                a.setdefault('conflicts',[]).append(receipt)
                a.update(state='quarantined',checked=False)
                self.cancel(s,tid=a['task'])
                return a['state']
            a['original']=receipt
            duplicate_id=any(other is not a and other.get('original',{}).get('id')==receipt.get('id')
                             for other in s['attempts'].values())
            if (duplicate_id or receipt.get('ref')!=k or receipt.get('attempt')!=a['number'] or
                receipt.get('route')!=a['route'] or receipt.get('material')!=a['material'] or
                receipt.get('adopted') not in (None,a['effort']['requested']) or not receipt.get('id')):
                self.cancel(s,tid=a['task'])
                s['suspended'].append(a['member'])
                a['state']='quarantined'
            elif receipt.get('status')=='failed':
                a['state']='failed'
            elif receipt.get('status')=='complete' and type(receipt.get('text')) is str and receipt['text'].strip():
                a.update(state='received',sha=digest(receipt['text']))
                a['effort']['adopted']=receipt.get('adopted')
            else:
                a['state']='quarantined'
            return a['state']

    def _raw(self,s,actor,k,*,require_claim=True):
        a=s['attempts'][k]
        t=self.access(s,actor,a['task'],'read')
        need(a['state']=='received' and a['sha']==digest(a['original']['text']), '正文未到或已隔离')
        if self._group(t,a['group'])['action']=='independent':
            need(all(s['attempts'][x]['state']=='received' for x in t['groups'][a['group']]), '独立稿未齐')
        need(not require_claim or a['claimed'],'先领取')
        return a['original']['text']

    def claim(self,actor,k):
        with self.change('原件访问',k) as s:
            a=s['attempts'][k]
            self.access(s,actor,a['task'],'claim')
            text=self._raw(s,actor,k,require_claim=False)
            if not a['claimed']:
                s['events'].append(['首次领取',k,self.generation])
                a['claimed']=True
            return text

    def read(self,actor,k):
        with self.change(None) as s:
            return self._raw(s,actor,k)

    def check(self,actor,k):
        from quote import compute
        with self.change('核对原件',k) as s:
            a=s['attempts'][k]
            t=self.access(s,actor,a['task'],'check')
            text=self._raw(s,actor,k)
            g=self._group(t,a['group'])
            need(a['version']==t['version'], '要求已变化')
            if g['action']=='discuss':
                a['checked']=True  # Receipt of a discussion opinion only.
                return 'opinion'
            expected=encode(compute(g['material']))
            a['checked']=text==expected
            if not a['checked']:
                a['reason']='逐笔金额、运费、差额或推荐与原题不符'
                return 'reject'
            return 'verified'

    def preview(self,actor,k,start,end,to,question):
        with self.change('预览',k) as s:
            a=s['attempts'][k]
            t=self.access(s,actor,a['task'],'forward')
            c=self.chat(s,actor)
            raw=self._raw(s,actor,k)
            need(c['active'] and to in s['catalog'] and type(start) is type(end) is int and
                 0<=start<end<=len(raw) and type(question) is str and question.strip(), '选段或目标无效')
            need(any([start,end,to]==span for span in t['decision'].get('spans',{}).get(a['member'],[])),
                 '未获准转交该段或该接收者')
            body=dict(excerpt=raw[start:end],question=question)
            ref=dict(k=k,start=start,end=end,to=to,sha=a['sha'],version=t['version'],body=body,
                     stamp=self.stamp(s,c),confirmed=False)
            token=digest([ref,len(s['events'])])
            c['previews'][token]=ref
            return token,body

    def _reference(self,s,actor,ref):
        a=s['attempts'][ref['k']]
        t=self.access(s,actor,a['task'],'forward')
        raw=self._raw(s,actor,ref['k'])
        need(self.stamp(s,self.chat(s,actor))==ref['stamp'] and a['sha']==ref['sha']
             and t['version']==ref['version'] and raw[ref['start']:ref['end']]==ref['body']['excerpt'],
             '原答、权限或选段有变化')
        return ref['body']

    def confirm(self,actor,token,to,body,*,cancel=False):
        with self.change('确认或取消引用',token) as s:
            refs=self.chat(s,actor,'read')['previews']
            ref=refs.get(token)
            need(ref and not ref.get('used'),'引用已失效')
            if cancel:
                del refs[token]
                return
            need(ref['to']==to and self._reference(s,actor,ref)==body, '预览与实际不符')
            ref['confirmed']=True

    def finish(self,actor,tid,gid):
        from quote import compute, render
        with self.change('核准成品',tid) as s:
            t=self.access(s,actor,tid,'check')
            self.access(s,actor,tid,'read')
            g=self._group(t,gid)
            need(g['action'] in ('independent','execute') and gid==t['event']['groups'][-1]['id']
                 and len(t['groups'])==len(t['event']['groups']) and t['version']==t['event']['version'],
                 '不是可验的最终版本')
            expected=compute(g['material'])
            rejected=[]
            confirmed=0
            for group,keys in t['groups'].items():
                for k in keys:
                    a=s['attempts'][k]
                    self._raw(s,actor,k)
                    if group!=gid:
                        need(a['checked'],'有依赖未核')
                    elif a['checked'] and a['original']['text']==encode(expected):
                        confirmed+=1
                    else:
                        need(a.get('reason'), '未完成核验')
                        rejected.append(k)
            need(confirmed>=1,'没有合格原答')
            from peer import evidence
            body=render(g['material'],expected)+evidence(t,g['material'])
            final=dict(body=body,sha=digest(body),version=t['version'],rejected=rejected,
                       correction=expected if rejected else None)
            need(t['final'] is None or t['final']==final, '同版内容变化')
            t['final']=final
            return final

    def present(self,actor,tid,target,*,first=None,lost=False,uncertain=False):
        """A durable outbox and a separate synthetic chat trace. Never auto-repost."""
        with self.mutex:
            with self.change('核对首入口',tid) as s:
                t=self.access(s,actor,tid,'present')
                self.access(s,actor,tid,'read')
                c=self.chat(s,actor)
                f=t['final']
                need(not s['exited'] and not t['paused'] and not t['resume'] and f
                     and t['version']==f['version'] and c['origin']==target,
                     '未验收、版本过期或目标不符')
                for keys in t['groups'].values():
                    for k in keys:
                        self._raw(s,actor,k)
                filename=tid+'-v'+str(f['version'])+'.md'
                file=self.folder/filename
                if not file.exists():
                    with file.open('x',encoding='utf8') as handle:
                        handle.write(f['body'])
                link=first if first is not None else filename
                need(link==filename and file.is_file() and not file.is_symlink()
                     and digest(file.read_text(encoding='utf8'))==f['sha'], '首入口无效或成品已变')
                item=dict(target=target,link=link,sha=f['sha'],version=f['version'])
                if t['delivery']:
                    need(item==t['delivery']['item'],'不能改投')
                    posts=self._trace('post',tid)
                    if posts==[item]:
                        t['delivery']['status']='fixture_visible'
                    return t['delivery']['status']
                t['delivery']=dict(item=item,status='possible')
            if uncertain:
                return 'possible'
            self._emit('post',tid,item)
            if lost:
                return 'possible'
            with self.change('受控聊天回读',tid) as s:
                need(self._trace('post',tid)==[item] and digest(file.read_text())==item['sha'],'回读失败')
                s['tasks'][tid]['delivery']['status']='fixture_visible'
            return 'fixture_visible'

