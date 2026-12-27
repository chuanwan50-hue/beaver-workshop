"""Mac project-local Codex integration. The app owns the switch, never the chat."""
import json, os, re, secrets, stat, subprocess, sys, time, tomllib, uuid, threading
from pathlib import Path

NAME = 'beaver_workshop'
BEGIN = '# >>> Beaver Workshop (local)'
END = '# <<< Beaver Workshop (local)'
SCRIPT = Path(__file__).resolve()
TRUST = '请先在 Codex 打开这个项目，确认来源可信后再选择信任。完成后回来点「重新检查」。工坊不会替你修改信任。'
ASK = '请在目标聊天说“用河狸工坊检查连接，告诉我校验码”。若未发现工具，请在这个项目新开聊天。'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def project(path):
    p = Path(path)
    require(p.is_absolute() and p.resolve() == p and p.is_dir() and p != codex_home() and p not in
            (Path('/'), Path.home(), Path.home()/'Desktop', Path.home()/'Documents',
             Path.home()/'Downloads', Path.home()/'.codex'), '请选择具体项目文件夹，不要选整个桌面、个人目录或快捷方式。')
    f = p/'.codex/config.toml'
    require(not f.parent.is_symlink() and not f.is_symlink() and
            (not f.exists() or (f.is_file() and f.stat().st_nlink == 1)), '项目配置使用了链接或特殊文件，已保留原件。')
    return f


def codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').resolve()


def trusted(folder, profile=None):
    user = (Path(profile) if profile else codex_home())/'config.toml'
    try:
        data = tomllib.loads(user.read_text()) if user.is_file() else {}
    except (OSError, ValueError):
        raise ValueError('无法核实 Codex 项目信任，请检查设置文件和读取权限。') from None
    return data.get('projects', {}).get(str(folder), {}).get('trust_level') == 'trusted'


def read(f):
    return f.read_bytes() if f.exists() else b''


def config(data):
    try:
        return tomllib.loads(data.decode('utf-8'))
    except ValueError:
        raise ValueError('项目配置格式有误，已保留原件。请先修复 .codex/config.toml。') from None


def write(f, old, new):
    require(project(f.parents[1]) == f and read(f) == old, '配置刚刚发生变化，请重新检查。')
    if new is None:
        require(f.is_file() and read(f) == old, '配置已变化，保留原文件。')
        f.unlink()
        return
    config(new)
    f.parent.mkdir(mode=0o700, exist_ok=True)
    temp = f.with_name('.beaver-'+uuid.uuid4().hex)
    try:
        with temp.open('xb') as dest:
            if f.exists():
                os.fchmod(dest.fileno(), stat.S_IMODE(f.stat().st_mode))
            dest.write(new)
            dest.flush()
            os.fsync(dest.fileno())
        require(project(f.parents[1]) == f and read(f) == old, '项目配置已变化，不覆盖。')
        temp.replace(f)
    finally:
        temp.unlink(missing_ok=True)


def inventory(folder):
    # Use the installed client, without launching a chat or invoking a model.
    paths = [Path('/Applications')/app/'Contents/Resources'/rel
             for app in ('ChatGPT.app', 'Codex.app')
             for rel in ('codex-cli/CodexCLI.app/Contents/MacOS/codex', 'codex')]
    paths.extend([Path.home()/'.local/bin/codex', Path('/opt/homebrew/bin/codex'), Path('/usr/local/bin/codex')])
    cli = next((x for x in paths if x.is_file() and os.access(x, os.X_OK)), None)
    require(cli, '未找到 Codex。请安装并打开客户端，再重新检查。')
    try:
        r = subprocess.run([cli, 'mcp', 'list', '--json'], cwd=folder,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True)
        return next((x for x in json.loads(r.stdout) if x['name'] == NAME), None)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise ValueError('Codex 无法读取项目工具清单，请检查安装和项目配置。') from None


def remove(link):
    if not Path(link['folder']).exists():
        return
    f = project(link['folder'])
    old = read(f)
    block = link['block'].encode()
    if block not in old and BEGIN.encode() not in old and END.encode() not in old:
        return
    require(old.count(block) == 1, '接入已停用。项目登记被手动改过，已保留原文件，请核对工坊标记段。')
    new = old.replace(block, b'', 1)
    require(NAME not in config(new).get('mcp_servers', {}), '同名条目有冲突，已停用并保留文件。')
    write(f, old, None if not new and not link['hadFile'] else new)
    if not link['hadDir']:
        try:
            f.parent.rmdir()
        except OSError:
            pass  # Never remove user files.


def current(L, d, link):
    if not link.get('on') or d['paused']:
        return False
    try:
        os.kill(link['pid'], 0)
        f = project(link['folder'])
        return trusted(f.parents[1], link['profile']) and read(f).count(link['block'].encode()) == 1
    except (ValueError, OSError):
        return False


def role(L, d):
    if not d.get('lead') or not d.get('prefer') or d['lead'] == d['prefer']:
        return ''
    lead = L.by(d, 'members', d['lead'])
    worker = L.by(d, 'members', d['prefer'])
    if not L.desktop_ready(d, lead):
        return ''
    src = L.by(d, 'sources', worker['source'])
    if d.get('lockedRoles') and (not worker.get('lastProbe') or
            worker.get('probeSig') != L.setup_flow.fingerprint(src['kind'], src['endpoint'])):
        return ''
    if L.quota.remaining(src) == 0:
        return ''
    ticket = dict(kind='work', output='', parallel=False, replaces='', retryOf='')
    if not L.configured_dispatch(d, ticket, worker, src) or worker not in L.visible(d, 'work'):
        return ''
    return worker['name'] + ' · ' + worker['model']


def report(L, d, message=''):
    link = d.get('chatLink', {})
    proof = link.get('proof', {})
    on = link.get('on', False)
    valid = on and not d['paused'] and proof.get('gen') == link.get('gen') and proof.get('rev') == d['rev'] and time.time() - proof.get('at', 0) < 300
    allow = on and not d['paused'] and bool(link.get('owner')) and link.get('allowedRev') == d['rev'] and bool(role(L,d))
    return dict(folder=link.get('folder', ''), registered=on, pending=bool(link.get('block')),
                verified=bool(valid), allowed=bool(allow), code=proof['code'] if valid else '',
                worker=role(L,d) if valid or allow else '', message=message or link.get('notice', '') or
                (('已收到聊天查询。请对照聊天中的校验码。' if valid else ASK) if on else '未接入。请选择要使用的 Codex 项目。'))


def panel(L, a):
    require(not os.getenv('LEGION_LAUNCH') and os.getenv('LEGION_PANEL_SESSION'), '请在工坊面板操作。')
    op = a['op']
    if op in ('chat_state','chat_off'):
        with L.store() as d:
            shared=bool(d.get('globalLink',{}).get('record'))
        if shared:
            import global_link
            return global_link.panel(L,dict(op='global_off' if op=='chat_off' else 'global_state', quitting=a.get('quitting') is True))
    if op == 'chat_off':
        # Commit revocation before touching project files, even when cleanup fails.
        with L.store() as d:
            link = d.get('chatLink', {})
            link.update(on=False, proof={}, owner='', notice='')
            d.pop('extensionScope', None)
            if link.get('gen'):
                d['tickets'] = [t for t in d['tickets'] if t.get('chatGen') != link['gen']]
        with L.store() as d:
            old = d.get('chatLink', {})
            require(not old.get('on'), '状态已变化，请重新检查。')
            if old.get('block'):
                remove(old)
                d['chatLink'] = dict(folder=old['folder'], key=old['key'])
            return report(L,d,'已断开。项目原有设置保留，旧连接不能派单。')
    if op == 'chat_on':
        f = project(a.get('folder','')); root = f.parents[1]
        require(trusted(root), TRUST)
        require(not inventory(root), '已存在同名工坊入口，请先检查原设置，未覆盖。')
        with L.store() as d:
            old = d.get('chatLink', {})
            require(not d.get('globalLink', {}).get('record'), '请先移除全局入口。')
            require(not old.get('block'), '请先断开当前项目，再接入新项目。')
            require(not d['paused'], '请先恢复新派单，再启用聊天接入。')
            require(trusted(root), TRUST)
            data = read(f);parsed = config(data)
            require(NAME not in parsed.get('mcp_servers', {}) and BEGIN.encode() not in data and END.encode() not in data, '已有同名工具或工坊标记，不覆盖。')
            key = old['key'] if old.get('folder') == str(root) else L.uid()
            args = ['-IB', str(SCRIPT), str(L.home().resolve()), key]
            entry = dict(command=sys.executable, args=args, tool_timeout_sec=L.clients.CHAT_WAIT)
            block = '\n'+BEGIN+'\n[mcp_servers.'+NAME+']\n'+''.join(k+' = '+json.dumps(v,ensure_ascii=False)+'\n' for k,v in entry.items())+END+'\n'
            new = data + block.encode();merged = config(new)
            require(merged['mcp_servers'].pop(NAME) == entry,'工具参数异常。')
            if not merged['mcp_servers'] and 'mcp_servers' not in parsed:merged.pop('mcp_servers')
            require(merged == parsed, '项目原有设置会发生变化，已取消。')
            link = dict(folder=str(root), profile=str(codex_home()), key=key, gen=L.uid(), on=False, block=block,
                        hadFile=f.exists(), hadDir=f.parent.exists(), pid=os.getppid())
            d['chatLink'] = link
        try:
            write(f,data,new)
            found = inventory(root)
            require(found and found['enabled'] and found['transport']['args']==args and
                    found['transport']['command']==sys.executable, '项目尚未识别入口。请在 Codex 检查信任设置。')
            with L.store() as d:
                item = d['chatLink'];require(item.get('gen')==link['gen'] and not d['paused'] and read(f)==new,'接入已取消，未继续。')
                item['on'] = True
                return report(L,d)
        except Exception:
            if read(f)==new:remove(link)
            with L.store() as d:
                if d.get('chatLink',{}).get('gen')==link['gen'] and read(f)==data:
                    d['chatLink']=old
            raise
    with L.store() as d:
        link=d.get('chatLink',{})
        if op=='chat_allow':
            v=report(L,d);proof=link.get('proof',{})
            require(current(L,d,link) and v['verified'] and v['worker'] and proof.get('full') and v['code']==a.get('code') and v['worker']==a.get('worker'), '请先在目标聊天重新查连接，并核对当前执行成员。')
            link.update(owner=proof['thread'],allowedRev=d['rev'])
        elif op=='chat_revoke':
            d.pop('extensionScope', None)
            link.update(owner='',proof={},gen=L.uid());d['tickets']=[t for t in d['tickets'] if not t.get('chatGen')]
        elif op=='chat_inspect':
            f=project(a.get('folder',''));root=f.parents[1]
            require(trusted(root),TRUST)
            return report(L,d,'该项目已受信任。点击启用后，只在这个项目注册工坊。')
        elif op=='chat_state':
            if link.get('on') and not current(L,d,link):
                link.update(owner='',proof={})
                return dict(report(L,d), verified=False, allowed=False, code='', worker='', message='接入已暂停或项目设置有变。请恢复派单或断开后重新启用。')
        else:raise ValueError('未知的接入操作。')
        return report(L,d)


def schema(name, desc, fields, readonly=False):
    return dict(name=name,description=desc,inputSchema=dict(type='object',
        properties={k:dict(type='string') for k in fields},required=fields,additionalProperties=False),
        annotations=dict(readOnlyHint=readonly,destructiveHint=False,openWorldHint=name=='workshop_check'))


TOOLS=[schema('workshop_status','只查河狸工坊连接，返回本次校验码。不发送任务。',[],True),
       schema('workshop_check','仅在用户点名用河狸工坊派单且已允许这条聊天时使用。只交给已配置执行成员一次文字任务，material 填本单必要原文。pending 后只用 workshop_result 查原单，失败不补发。',['material']),
       schema('workshop_result','查本聊天已有工单，不新发。未完成时保留原单，稍后再取。',['job'],True),
       schema('workshop_assess','主导核对当前答复。decision 仅可 accept 或 rework，evidence 写核对依据，不自动重发。',['job','receipt','decision','evidence']),
       schema('workshop_deliver','仅取回当前聊天本单已通过验收的结果。',['job','receipt'],True)]


next(t for t in TOOLS if t['name']=='workshop_check')['inputSchema']['properties']['tier'] = dict(
    type='string', enum=['light', 'normal', 'heavy'], description='默认普通，仅明确复杂任务用 heavy。')


def gate(L,d,key,owner=None):
    link=d.get('chatLink',{})
    require(key and link.get('key')==key and current(L,d,link),'河狸工坊已断开或暂停，请在分工配置中检查接入。')
    if owner:
        require(link.get('owner')==owner and link.get('allowedRev')==d['rev'],'本聊天尚未获准派单，请查连接后在工坊核对校验码和执行成员。')
    return link


def validate_ticket(L,d,ticket):
    link=gate(L,d,ticket['chatKey'],ticket['chatOwner'])
    require(link['gen']==ticket['chatGen']==link.get('jobGen') and link.get('jobOwner')==ticket['chatOwner'] and link.get('job')==ticket['id'],'接入已变化，旧工单不能再发送。')


# Return the original ID before even a legacy host's 9-minute timeout.
# Keep the same non-daemon worker alive if the input stream is closed.
CHAT_INLINE_WAIT = 180


def run_once(L, jid):
    errors = []
    def execute():
        try:
            L.run(jid)
        except Exception as exc:
            errors.append(exc)
        finally:
            with L.store() as d:
                d['tickets'] = [q for q in d['tickets'] if q['id'] != jid]
    thread = threading.Thread(target=execute, daemon=False)
    thread.start()
    thread.join(CHAT_INLINE_WAIT)
    if thread.is_alive():
        # Atomically keep a registered job or withdraw an unconsumed ticket.
        # A stalled local credential lookup must not block the host indefinitely.
        with L.store() as d:
            if any(j['id'] == jid for j in d['jobs']):
                return
            if any(t['id'] == jid for t in d['tickets']):
                d['tickets'] = [t for t in d['tickets'] if t['id'] != jid]
        raise ValueError('尚未登记，已撤回本次预览。请先核对任务记录，勿自动补发。')
    if errors:
        raise errors[0]


def pending(L, job):
    return dict(id=job['id'], job=job['id'], phase=L.workshop.phase(job),
                deadline=job['deadline'], extensions=job.get('extensions', 0),
                pending=True, message='本单尚未交付，只查原单，不要重发或反复轮询。')


def call(L,key,p):
    name=p.get('name');args=p.get('arguments',{});meta=p.get('_meta',{});sid=meta.get('threadId');info=meta.get('x-codex-turn-metadata',{})
    spec=next((v for v in TOOLS if v['name']==name),None)
    if name == 'workshop_check' and isinstance(args, dict):
        tier = args.get('tier', 'normal')
        require(tier in ('normal', 'light', 'heavy'), '请明确任务档位。')
        args = {k:v for k,v in args.items() if k != 'tier'}
    require(spec and isinstance(args,dict) and set(args)==set(spec['inputSchema']['required']) and all(isinstance(x,str) and x.strip() for x in args.values()),'工坊操作或参数不符。')
    require(isinstance(sid,str) and sid,'请在 Codex 项目聊天中检查连接。')
    owner=L.digest(sid);full=bool(sid==meta.get('sessionId')==info.get('session_id')==info.get('thread_id') and info.get('turn_id') and meta.get('callId'))
    with L.store() as d:
        link=gate(L,d,key,None if name=='workshop_status' else owner)
        if name=='workshop_status':
            require(not link.get('owner') or link['owner']==owner or link.get('allowedRev')!=d['rev'],'已有其他聊天绑定此项目，请在工坊取消原授权后重试。')
            code=secrets.token_hex(8)
            link['proof']=dict(code=code,thread=owner,full=full,rev=d['rev'],gen=link['gen'],at=time.time())
            return dict(status='河狸工坊已连接',code=code,canDispatch=bool(full and link.get('owner')==owner and link.get('allowedRev')==d['rev'] and role(L,d)))
        require(full,'本次缺少聊天或回合证明，不可派单。')
        if name=='workshop_check':
            require(role(L,d),'请选择 Codex 主导和已配置的独立文字执行成员。')
            turn=L.digest(info['turn_id'])
            require(link.get('turn')!=turn,'本回合已提交，请查看原单，不重复派发。')
            if link.get('job'):
                prior=next((j for j in d['jobs'] if j['id']==link['job']),None)
                require(prior and L.workshop.phase(prior) in ('已验收','已核查','已终止'), '上一单还未结清，请先查看任务记录。')
            res=L.preview(d,dict(kind='work',member=d['prefer'],prompt=args['material'],tier=tier))
            require(res['configured'],'此任务需要单独确认，请从工坊面板操作。')
            t=L.by(d,'tickets',res['ticket']);m=L.by(d,'members',t['member']);src=L.by(d,'sources',m['source'])
            t.update(chatGen=link['gen'],chatOwner=owner,chatKey=key)
            t['binding']=L.approval_digest(d,t,m,src,L.outgoing(d,'work',t['prompt']))
            link.update(job=t['id'],turn=turn,jobOwner=owner,jobGen=link['gen']);jid=t['id'];gen=link['gen']
        else:
            require(link.get('job')==args['job'] and link.get('jobOwner')==owner and link.get('jobGen')==link['gen'],'仅限这条聊天当前的工单。')
            job=L.by(d,'jobs',args['job'])
            if name == 'workshop_result':
                require(job['lead']==d['lead'] and job['member']==d['prefer'] and job['configRev']>=d.get('accessRev',d['rev']), '原授权已失效。')
                if job['status'] in ('运行中', '取消中'):
                    return pending(L,job)
                require(job['status']=='已完成' and job.get('receipt')==L.digest(job['answer']), '请在工坊核查原单，勿重派。')
                return dict(job=job['id'], receipt=job['receipt'],answer=job['answer'],phase=L.workshop.phase(job))
            require(job.get('receipt')==args['receipt']==L.digest(job['answer']) and job['lead']==d['lead'] and job['member']==d['prefer'] and job['configRev']>=d.get('accessRev',d['rev']),'工单、分工或回执已变化，请回到工坊核对。')
            if name=='workshop_assess':
                require(args['decision'] in ('accept','rework'),'只允许通过或退回。')
                return L.workshop.action(L,d,dict(op='assess',id=job['id'],receipt=args['receipt'],decision=args['decision'],evidence=args['evidence']))
            require(L.workshop.phase(job)=='已验收','验收通过后才能交付。')
            return dict(job=job['id'],receipt=job['receipt'],answer=job['answer'],code=L.digest(job['id']+job['receipt'])[:12])
    try:
        run_once(L,jid)
    except Exception:
        with L.store() as d:
            d['tickets'] = [t for t in d['tickets'] if t['id'] != jid]
            link = d.get('chatLink', {})
            if link.get('job') == jid and not any(j['id'] == jid for j in d['jobs']):
                link.pop('job', None)
        raise
    with L.store() as d:
        link=gate(L,d,key,owner);require(link['gen']==gen and link.get('job')==jid,'入口已切换，结果留在工坊原单。')
        job=L.by(d,'jobs',jid)
        if job['status'] in ('运行中', '取消中'):return pending(L, job)
        require(job['status']=='已完成' and job.get('receipt')==L.digest(job['answer']),'结果待核查，请查看工坊记录，勿重派。')
        return dict(job=jid,receipt=job['receipt'],answer=job['answer'],phase=L.workshop.phase(job))


def panel_messages(fd, pid):
    # Codex can keep stdin open after the panel exits. Check only between
    # messages, so an inference already handed to a worker can finish normally.
    import select
    pending = bytearray()
    while True:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        if not select.select([fd], [], [], 2)[0]:
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            return
        pending.extend(chunk)
        while b'\n' in pending:
            line, _, pending = pending.partition(b'\n')
            yield line
        if len(pending) > 1048576:
            return


def serve(global_mode=False):
    os.umask(0o077)
    folder,key=sys.argv[1:];require(Path(folder).is_absolute() and (Path(folder)/'legion.sqlite3').is_file() and re.fullmatch('[a-f0-9]{32}',key),'接入未初始化。')
    require(not os.getenv('LEGION_WORKER') and not os.getenv('LEGION_LAUNCH'),'独立主导与执行端不重复接入。')
    os.environ['LEGION_HOME']=folder
    sys.path.insert(0,str(SCRIPT.parent));import legion as L
    with L.store() as d:
        active = d.get('globalLink' if global_mode else 'chatLink', {})
        if active.get('key') != key or not active.get('on'):
            return
        pid = active['pid']
    api = sys.modules['__main__'] if global_mode else sys.modules[__name__]
    tools = api.available(active) if global_mode else api.TOOLS
    for raw in panel_messages(sys.stdin.fileno(), pid):
        try:
            req=json.loads(raw);method=req.get('method');p=req.get('params') or {}
            if 'id' not in req:continue
            out={'id':req['id'],'jsonrpc':'2.0'}
            if method=='initialize':v=dict(protocolVersion=p['protocolVersion'],capabilities={'tools':{}},serverInfo=dict(name=NAME,version='0.1.18'))
            elif method=='tools/list':v={'tools':tools}

            elif method=='tools/call':
                try:text=json.dumps(api.call(L,key,p),ensure_ascii=False);error=False
                except Exception as ex:text=str(ex)[:200] if type(ex)==ValueError else '操作未完成，请在工坊核查，勿重复发送。';error=True
                v=dict(isError=error,content=[dict(type='text',text=text)])
            elif method=='ping':v={}
            elif method in ('resources/list','resources/templates/list','prompts/list'):v={dict(zip(('resources/list','resources/templates/list','prompts/list'),('resources','resourceTemplates','prompts')))[method]:[]}
            else:out['error']=dict(code=-32601,message='Unsupported method')
            if 'error' not in out:out['result']=v
            if method=='initialize' and global_mode:
                v['instructions']=api.C.BRIEF if active.get('coord') else api.GUIDE
            print(json.dumps(out,ensure_ascii=False),flush=True)
        except (KeyError,TypeError,ValueError):continue


if __name__=='__main__':serve()
