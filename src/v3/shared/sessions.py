"""Trusted host boundary for synthetic sessions. Only structured decisions enter the journal."""
import re
from ledger import LocalJournal, need, digest

RIGHTS = ['send','query','claim','read','forward','present','check']


def intent(text):
    """Small regression vocabulary. Unknown text never grants an action."""
    t = text.strip().rstrip('！？?。!')
    if re.fullmatch(r'怎么停(下来)?了|为什么停了|进度怎么样了|怎么还没好|查一下原单', t):
        return 'status'
    if t in ('先停下','暂停任务','别协作了'):
        return 'pause'
    if t in ('别停，继续','不要停下来，继续原任务','继续原任务'):
        return 'continue'
    if t in ('先不发','只预演','暂停发单，继续本地整理','进展如何，先别发单'):
        return 'hold_send'
    return 'explain'


def review_plan(*, high_risk, rules, local=False, enough=True):
    if any(k in rules for k in ['advice','self','unreadable']):
        return []
    if high_risk and ('default' in rules or 'full' in rules):
        if not enough:
            return ['缺独立人选，禁止放行']
        return [(('local' if local else 'approved'), k) for k in ('blind','critic','review')]
    return []


def binding(r):
    keys = ('source','account','model','family','provider')
    need(all(isinstance(r.get(k),str) and r[k].strip() and r[k] != 'unknown' for k in keys), '身份不完整')
    return {k:r[k] for k in keys}


def level(r, choice):
    policy = choice if choice else 'daily'
    value = r.get('daily') if policy == 'daily' else policy
    need(value and value in r['supports'], '档位未知或不支持')
    return dict(source=policy, requested=value, wire=None if value == 'default' else value, adopted=None)


class Sessions(LocalJournal):
    def enroll(self, origin, owner, *, lead='gpt', effort=None):
        need(set(origin)=={'user','host','project','session'} and all(type(x) is str and x.strip()
             for x in [*origin.values(),owner,lead]), '原聊天身份缺失')
        cid = digest(origin)
        with self.change('绑定', cid) as s:
            need(cid not in s['chats'], '重复登记')
            s['chats'][cid] = dict(origin=origin, owner=owner, revision=1, lead=lead, effort=effort,
                active=False, room=0, saved=None, draft=None, edit=0, version=0, ops={}, previews={},
                rights=RIGHTS, auth=1, synced=True, turns={}, blocked=[], ready=True)
        return self.attach(origin, owner)

    def attach(self, origin, owner):
        cid = digest(origin)
        with self.change(None) as s:
            c = s['chats'].get(cid)
            need(c and c['owner']==owner and c['origin']==origin, '无对应接任记录')
            return (cid, owner, c['revision'], self.generation)

    def chat(self, s, actor, right=None):
        cid = actor[0]
        c = s['chats'].get(cid)
        need(c and tuple(actor)==(cid,c['owner'],c['revision'],self.generation), '旧办理者或原聊天不符')
        need(right is None or right in c['rights'], '权限已撤销')
        return c

    def access(self, s, actor, tid, right):
        c = self.chat(s, actor, right)
        t = s['tasks'].get(tid)
        need(t and t['cid']==actor[0] and right in t['rights'], '无本单权限')
        return t

    @staticmethod
    def stamp(s,c):
        return [s['generation'], c['revision'], c['room'], c['version'], c['auth'], s['settings'], c['edit']]

    @staticmethod
    def cancel(s, cid=None, *, bot=False, tid=None):
        for a in s['attempts'].values():
            if (a['state']=='held' and (cid is None or cid==a['cid']) and
                    (not bot or a['bot']) and (tid is None or tid==a['task'])):
                a.update(state='cancelled',never_sent=True)

    def handoff(self, actor, owner, rights, *, target):
        with self.change('接任', actor[0]) as s:
            c = self.chat(s, actor)
            need(target == c['origin'] and owner and owner != actor[1] and
                 set(rights) <= set(c['rights']) and 'query' in rights, '接任依据不足')
            self.cancel(s,actor[0])
            c.update(owner=owner,revision=c['revision']+1,rights=rights,draft=None,previews={})
            for t in s['tasks'].values():
                if t['cid']==actor[0]:
                    t['rights']=[r for r in t['rights'] if r in rights]
        return self.attach(target,owner)

    def rights(self, actor, remove=(), restore=()):
        with self.change('权限变更', actor[0]) as s:
            c = self.chat(s,actor)
            need(set(remove) | set(restore) <= set(RIGHTS), '未知权限')
            c.update(auth=c['auth']+1,rights=sorted((set(c['rights'])-set(remove)) | set(restore)),
                     draft=None, previews={})
            if c.get('hostLead'):
                from bot_actions import invalidate
                invalidate(c)
                if 'read' in remove:c['hostReadFrom']=c['auth']
                if 'forward' in remove:c['hostForwardFrom']=c['auth']
            for t in s['tasks'].values():
                if t['cid']==actor[0]:
                    t['rights']=[r for r in t['rights'] if r not in remove]
            self.cancel(s,actor[0])

    def control(self, actor, command, tid=None):
        with self.change(command,tid) as s:
            self.chat(s,actor)
            if command in ('exit','reopen','pause_auto','resume_auto'):
                if command=='exit':
                    s['exited']=True
                    for t in s['tasks'].values():
                        t['resume']=True
                    for c in s['chats'].values():
                        c.update(ready=False,previews={},draft=None)
                    self.cancel(s)
                elif command=='reopen':
                    s['exited']=False
                else:
                    s['auto']=command=='resume_auto'
                    if not s['auto']:
                        self.cancel(s)
                return
            if command=='resume_chat':
                need(not s['exited'], '尚未重开')
                s['chats'][actor[0]]['ready']=True
                return
            t = s['tasks'].get(tid)
            need(t and t['cid']==actor[0], '任务不符')
            if command=='pause':
                t['paused']=True
                self.cancel(s,tid=tid)
            elif command=='resume_task':
                t['paused']=False
            elif command=='continue':
                need(not s['exited'], '尚未重开')
                t['resume']=False
                s['chats'][actor[0]]['ready']=True
            elif command=='update':
                t['version']+=1
                self.cancel(s,tid=tid)
            elif command=='end_wait':
                t['end_wait']=True
            else:
                need(command=='status','未知操作')
            return dict(paused=t['paused'],resume=t['resume'],version=t['version'],end_wait=t.get('end_wait',False))

    def configure(self, member, **changes):
        with self.change('合成渠道变化',member) as s:
            s['catalog'][member].update(changes)
            s['settings']+=1
            for c in s['chats'].values():
                c['previews']={}
            # Freeze only groups that used the changed member, including unsent siblings.
            related={(a['task'],a['group']) for a in s['attempts'].values() if a['member']==member}
            for a in s['attempts'].values():
                if a['state']=='held' and (a['task'],a['group']) in related:
                    a.update(state='cancelled',never_sent=True)

    def bot(self, actor, active):
        with self.change('开关临时搭档',actor[0]) as s:
            c=self.chat(s,actor)
            if c['active'] != active:
                c.update(active=active,room=c['room']+1,draft=None,saved=None,previews={},edit=0,version=0)
                self.cancel(s,actor[0],bot=True)

    def view(self, actor):
        with self.change(None) as s:
            c=self.chat(s,actor,'read')
            return dict(stamp=self.stamp(s,c), active=c['active'],saved=c['saved'],draft=c['draft'],
                        leader=c['effort'] or '沿用原聊天，档位未知',synced=c['synced'])

    def edit(self,actor,stamp,members,mode='demand',target=None,common='daily',exceptions=None):
        with self.change('编辑',actor[0]) as s:
            c=self.chat(s,actor,'read')
            need(c['active'] and stamp==self.stamp(s,c), '草稿过期')
            need(mode in ('demand','named','all') and len(members)==len(set(members)), '名单或回答方式无效')
            if target not in members:
                target=None
                if mode=='named':
                    mode='demand'
            c['edit']+=1
            c['draft']=dict(members=members,mode=mode,target=target,common=common,
                exceptions={k:v for k,v in (exceptions or {}).items() if k in members},
                stamp=self.stamp(s,c))
            return c['draft']

    def save(self,actor,op,draft):
        with self.change('保存',op) as s:
            c=self.chat(s,actor,'read')
            if op in c['ops']:
                old=c['ops'][op]
                need(old['key']==digest(draft), '同号异内容')
                return old['version']
            need(not s['exited'] and c['active'] and c['synced'] and c['draft']==draft and
                 draft and draft['stamp']==self.stamp(s,c) and draft['members'], '未同步或草稿失效')
            identities=set()
            for m in draft['members']:
                r=s['catalog'].get(m)
                need(r and r['enabled'] and 'discuss' in r['actions'] and r['family']!=c['lead'], '搭档不可用')
                identities.add(digest(binding(r)))
                level(r,draft['exceptions'].get(m,draft['common']))
            need(len(identities)==len(draft['members']), '重复身份')
            c.update(saved=draft,version=c['version']+1,draft=None,previews={})
            c['ops'][op]=dict(key=digest(draft),version=c['version'])
            self.cancel(s,actor[0],bot=True)
            return c['version']

    def effort(self,actor,member):
        with self.change(None) as s:
            c=self.chat(s,actor,'read')
            v=c['saved'] or {}
            return level(s['catalog'][member],v.get('exceptions',{}).get(member,v.get('common','daily')))

    def sync(self, actor, observed_settings, elapsed):
        with self.change('补查版本',actor[0]) as s:
            c=self.chat(s,actor)
            c['synced']=observed_settings==s['settings'] and 0 <= elapsed <= 2
            return self.stamp(s,c),c['synced']

    def import_history(self, rows, mapping):
        """Read-only synthetic projection. Never enables a route or recovers authority."""
        with self.change('旧件只读投影') as s:
            for row in rows:
                k=row['id']
                match=mapping.get(row['member'],[])
                new=dict(raw=row, member=match[0] if len(match)==1 else None, active=False)
                need(s['history'].setdefault(k,new)==new, '历史冲突，不覆盖')
            return len(s['history'])
