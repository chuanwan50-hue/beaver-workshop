"""Interpret trusted instructions, then check individual outgoing actions.

A prediction is never a grant. The sender still verifies identity, order, model,
permissions, billing and the exact packet inside its commit fence. Offsets index
the original Unicode string, never its folded form.
"""
import re
import unicodedata
from ledger import Blocked, digest, need


def fold(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold()
                   if not c.isspace() and unicodedata.category(c) != 'Cf')


def _names():
    import collab
    names = {'智谱': 'glm', '深度求索': 'deepseek', '月之暗面': 'kimi', '海螺': 'minimax'}
    names.update((fold(k), k) for k in collab.IDS)
    for k, model in collab.IDS.items():
        # A model can have multiple accounts. Resolve aliases against live
        # eligible IDs later instead of taking the first discovered account.
        if not k.startswith('ch_'):
            names.setdefault(fold(model), k)
        else:
            row = collab.entry({}, k)
            for alias in (row.get('name'),row.get('family'),model.split('/')[-1]):
                if alias:
                    names.setdefault(fold(alias),fold(alias))
    return names


_SECRET = re.compile(
    r'(?:密码|密钥|验证码|口令|安全码|api[ _-]?key|access[ _-]?token|token|password|secret|cookie)'
    r'\s*(?:为|是|[:=])\s*(?!placeholder\b|example\b|示例|<[^>]+>)\S+|'
    r'\bbearer\s+[a-z0-9._~-]{8,}|\bsk-[a-z0-9_-]{10,}|-----begin [^-]*private key|'
    r'https?://[^/\s]+:[^/\s]+@|[?&](?:key|token|signature|password|secret)=\S+|'
    r'(?:真实|我的|客户的?)(?:银行卡密码|密码|密钥|验证码|住址|身份证号|手机号)(?:是|为|[:=]|\d)', re.I)


def public(text, limit=None):
    """Text-only boundary. A link in text does not confer network access."""
    need(type(text) is str and text.strip() and
         not re.search(r'\r(?!\n)|[\x00-\x08\x0b\x0c\x0e-\x1f]', text), '仅可提交有效纯文字')
    visible = ''.join(c for c in unicodedata.normalize('NFKC', text)
                      if unicodedata.category(c) != 'Cf')
    need(not _SECRET.search(visible), '正文疑似包含实际凭据，请仅交出无敏感值的片段')
    for m in re.finditer(r'(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?:(?<![A-Za-z])[a-zA-Z]:[\\/]|/(?:Users|Volumes|home|private)/)\S+|(?<!\d)(?:\d[ -]?){11,}(?!\d)', visible):
        item = m.group()
        prefix = re.split('[。！？;；\n]', visible[:m.start()])[-1]
        if '@' in item:
            ok = bool(re.search(r'@(?:[\w-]+\.)*example\.(?:org|net|com)$', item, re.I))
        elif item[0].isdigit():
            ok = re.search(r'ISBN|书号|订单号|商品号|公开样例|公开编号|示例编号', prefix, re.I)
        else:
            ok = re.search(r'示例路径|虚构路径|样例路径|路径示例', prefix)
        need(ok, '这段含未核明的联系方式、长号码或本机路径，请只用获准片段')
    return text.strip()


_QUOTE = re.compile(r'“([^”]*)”|「([^」]*)」|‘([^’]*)’|"([^"]*)"|《([^》]*)》|\x60([^\x60]*)\x60')
_ADOPT = re.compile(r'(?:也是|就是|作为|当作|视为|这是)(?:我|本人|项目)?(?:现在|当前|这次)?的?(?:指令|命令|要求|决定|规则)|'
                    r'(?:按(?:它|此|这句|这条|上句|原话)(?:来|办|执行)|照办|照做|依此执行)')
_STOP = r'(?:停一下|先停(?!止|下|手)|停止|暂停|中止|终止|叫停|停下|停手|暂缓|搁置|搁着|打住|先别动|撤掉|撤销(?:本单|本次协作)|取消(?:之前的?|上次的?|当前的?)?(?:这次|本次|本单|协作|派单|任务))'
_NO = r'(?:请勿|不可以|不允许|不要|不必|别|不用|不需(?:要)?|无需|不得|不能|不许|不准|不应|不可|禁止|不再|暂不|勿|不)'
_FUTURE = re.compile(r'(?:下(?:一|个|一件|一个)?(?:阶段|步|轮|版|次)|接下来那版|下一稿|后续阶段)')
_ANNOTATION = re.compile(r'(?:例句|举例|示例|按钮(?:名|文案)|按钮的?(?:名字|名称)|词典|原话|标语|标题|提示语|这个词)')
_SOURCE = re.compile(r'(?:第[一二三四五六七八九十\d]+|[甲乙丙丁戊己庚辛壬癸A-Za-z])(?:段|部分|节|章)|(?:本|这|那)份文件|原稿|原文|摘要')
_ACTIONS = {
    'rewrite': r'(?:不(?:用|要|许|准|必|得|能|需(?:要)?)?|别|禁止|勿)(?:你们?|再)?(?:改写|重写|修改|改动|动原|改原|润色|动$)|(?:原文|原稿|原表)(?:保持不变|不动|保留)|保留原文|只(?:给|提)建议',
    'numbers': r'(?:别|不(?:要|许|准|得)?|禁止)(?:改|动|修改)数字',
    'summary': r'(?:不要|不用|不必|无需|不需|禁止|别)(?:再)?(?:汇总|归纳|总结)',
    'followup': r'(?:不要|不用|不必|无需|不需|禁止|别)(?:再)?(?:问我|追问|提问)',
    'network': r'(?:不(?:准|许|要|得|能)?|禁止|别|切勿)(?:再)?(?:联网|上网|浏览网页|访问网络)',
    'publish': r'(?:别|不(?:准|许|要|得|能)?|禁止)(?:再)?(?:发布|公开|上传到?官网|发给客户|交给客户)',
    'forward': r'(?:不(?:准|许|要|得|能)?|禁止|别)(?:再)?(?:转交|转发|转给|分享给|传给第三人)',
    'execute': r'只(?:讨论|提建议|给建议|做点评)|(?:禁止|不准|不要)执行',
}
_LOCAL = re.compile(
    r'(?:在本机(?:做|处理|核对)|在本地(?:独做|处理)|(?:仅|只)(?:供|给)?(?:我|本人|主导)(?:自己)?可(?:见|看|读|知)|仅我可见|仅本人可见|只给自己|别给外人|独做$)|'
    r'(?:只|仅|留|限)(?:(?:能|准|可|供|给|限|作|在|要|允许|让|由|许|用|需))*'
    r'(?:本机|本地|这台机器|预览|预演|你(?:自己|本人)?(?:一个人|可以|来)?(?:看|做|办|处理|回答|算)|'
    r'我(?:自己|本人|个人)?(?:查看|查阅|看|读|知道|浏览)|(?:本人|自己|个人)(?:查看|查阅|看|读|浏览)|当前助手|主导(?:者)?(?:看|处理|办)|想听|问建议|咨询|自查|问问)|'
    r'(?:请|你|由你|自己|本单|这次)(?:独做|一个人做|独自处理|自己(?:来)?(?:做|处理|完成)|亲自(?:算|做|处理))|'
    r'(?:不用|无需|不必|别|不要|不需要)(?:再)?(?:其他|任何)?(?:搭档|外援|协作|派单|找人帮忙|找别人|请人|叫其他搭档)|'
    r'(?:先听听|只想听|只听)(?:你|主导)的?(?:建议|意见|看法)|'
    r'(?:don\x27t|donot|never)(?:send|share|forward|delegate|transmit|disclose)|(?:keep|stay)(?:this|it|everything)?offline|doityourself|localonly|adviceonly|'
    r'禁止(?:出网|外传)|不出(?:网|本机|本地)|仅供内部|仅限个人|先别做|先不做|暂不办理|先别动手')
_OUT = re.compile(_NO + r'(?:再|向外|往外|对外|自动|让|将|把|请|给|允许|用|叫|请来|找|去|实际|真的)*'
                  r'(?:外发|派单|发单|发出|转出|外传|传出|送出|发往|交办|分派|派活|提交|共享|'
                  r'办理|协作|交出|出网|派$|发$|传$|发送(?!给客户)|分享(?!给客户)|离开本机|出本机|调用(?:外部|其他)?模型)|'
                  + _NO + r'[^，。！？;；,]*?(?:交给|交由|发给|传给|给|派给|邀请|叫|通知|让|找|授权|使用)'
                  r'(?:任何|外部|其他|别的|新的|其他的)*(?:模型|ai|人工智能|外人|搭档|人(?:工智能)?$|第三方|任何人|外部|别人|外援|平台|云端|工坊)|'
                  + _NO + r'(?:把|让|将)[^，。！？;；,]*?(?:离开本机|传出去|发出去|传出|外传|外发|泄露|透露|出网)|'
                  r'(?:禁止|不授权|不使用|不用|不要)(?:所有|任何|一切|别的)?(?:外部|第三方|其他|远程)模型|'
                  r'(?:禁止|不得|不许|不准|不能|不要|别|不允许)(?:把|将)?(?:这份|该)?(?:原文|原稿|材料|内容|资料)(?:外发|发出|外传|转出)|'
                  r'(?:先别发|先别传|等我(?:再次)?确认(?:后|了)?再(?:发|交|派)|不走工坊|不交给别人|不能离开本机)')
_ONLY = r'(?:只|仅|单独|单)(?:能|允许|限于|限|可|准|许|要)?(?:请|让|问|找|给|向|发给|交给|交|看|叫|由|用|委托|邀请|咨询|转给|转交给|供|派给)'
_POS = r'(?:请|让|交给|派给|找|问|邀请|发给|给|委托|指定|交由|交|只用|只给|只请|只问|只让|只许|只准|仅限|只有|只允许|只要|转交给|转给|仅供)'
_NEG = r'(?:不让|排除|除了|不给|不交给|不用|不要|别|不许|禁止|不得|不要把.*?(?:给|交给)|不准|不要告诉|别告诉|不告诉)(?:再|问|交给|给|让|找|用|邀请|请|发给|派给)*'
_COST = re.compile(r'(?:(?:本次|本单|外发|模型|调用|派单|协作|推理)(?:的)?(?:费用|费用上限|费|花费|成本|预算|积分)|(?:预算|费用)(?:不得超过|不超过|上限为?|最多))'
                   r'(?:上限|不得超过|不超过|最多|限额|为|是|只能用|限|[:≤=])*[\d零一二三四五六七八九十百千万两.]+(?:元|积分|美元|块|分)|'
                   r'(?:最多|不得超过|不超过)[\d零一二三四五六七八九十百千万两.]+(?:积分|次调用)')
_AMEND = re.compile(r'(?:取消|解除|放开|去掉)(?:原来|之前|原|旧)?的?(?:次数|调用次数)(?:上限|限制)|不(?:再)?(?:限制|限)(?:调用|回答|派单)?次数|次数不(?:再)?(?:限制|限)|不用把次数(?:卡|限)在')
_ADVANCE = re.compile(r'(?:我|本人)?(?:现在)?(?:确认|同意|允许)(?:开始|进入|继续)(?:下一阶段|下个阶段|下一版|下一轮)[。.!！]?')
_NUM = dict(zip('一二两三四五六七八九十', (1,2,2,3,4,5,6,7,8,9,10)))


def _number(n):
    return int(n) if n.isdecimal() else _NUM.get(n)


def _masked(raw):
    def mask(m):
        after = re.split(r'[。！？;；\n]', raw[m.end():], maxsplit=1)[0]
        later = _QUOTE.search(after)
        after = after[:later.start()] if later else after
        before = re.split(r'[。！？;；\n]', raw[:m.start()])[-1]
        if (_ADOPT.search(fold(after)) and not re.search(r'不是|并非|不要照|不按|不照办', fold(after))) or re.search(r'(?:照办|遵守|按以下(?:要求|规则)执行|我的指令是)[:：]?$', fold(before)):
            return m.group()
        return ' ' * len(m.group())
    return _QUOTE.sub(mask, raw)


def _clauses(text):
    masked = _masked(text)
    for m in re.finditer(r'[^，,。！？!?；;\n]+', masked):
        q = fold(m.group()).strip('“”「」"\x60')
        if not q:
            continue
        if re.search(r'^(?:如果|假如|假设|若)(?:我|本人|有人)?(?:说|提到|输入)|(?:之前|上次|昨天|前天|刚才)(?:曾|说过|要求|提到)|(?:怎么|如何|怎样)(?:才能|可以)?(?:暂停|停|取消)',q):
            q = re.sub(_STOP, '', q)
        if re.search(r'^(?:如果|假设|假如|假若|要是).*?(?:终止|停止|暂停|停下)|(?:说|写|收到)时(?:立即|马上)?停',q):
            q = re.sub(_STOP + '|立即停|马上停', '', q)
        q = re.sub(r'(?:不是|并非)(?:让|叫|要|请)(?:你们?)?(?:立即|现在|马上)?停(?:止|下)?', '',q)
        q = re.sub(r'(?:并非|不是|并不|不)(?:禁止|不许|不让|不准)(?=外发|协作|交给|转交)', '', q)
        q = re.sub(r'(?:不得不|必须要|必须|不能不|不是不|并非不)(?=' + _STOP + ')', '', q)
        q = re.sub(_NO + r'(?:立即|马上|现在|再|立刻|先)?' + _STOP, '', q)
        q = re.sub(r'(?:不是|并非)(?:不让|不要|禁止|不准|不许|不得|不需要|不必|不用|不)(?:你们?)?', '', q)
        nxt = ''
        if re.search(_STOP,q):
            end = re.compile('[。！？;；\n]').search(masked,m.end())
            nxt = fold(masked[m.end():end.start() if end else None])
        if re.search(_STOP, q) and _ANNOTATION.search(q + nxt) and not _ADOPT.search(q + nxt) and (
                re.search(r'(?:写着|叫做|例句|按钮|字样|原话|说明书中|提示语)', q)
                or re.match('[,，]?(?:这|它|只|仅)?是', nxt)):
            q = re.sub(_STOP, '', q)
        yield m.start(), m.end(), q


def instructions(text):
    return '，'.join(part for _, _, part in _clauses(text) if part)


def _new(text):
    return dict(kind='work', reason='', only=[], exclude=[], count=None, everyone=False,
                perPerson=None, memberCaps={}, total=None, parts=[], restrictions=[], futureHold=False,
                evidence=[], rawDigest=digest(text), ruleDigest=None, pending=[], local=[], pauseMembers=[])


def _parse(text, source='input'):
    out = _new(text)
    names = _names()
    name = '(?:' + '|'.join(re.escape(x) for x in sorted(names, key=len, reverse=True) if x) + ')'
    def block(kind, reason):
        if {'work':0, 'amend':1, 'local':2, 'hold':3}[kind] > {'work':0, 'amend':1, 'local':2, 'hold':3}[out['kind']]:
            out.update(kind=kind, reason=reason)
    def mark(tag):
        out['evidence'].append(dict(source=source, start=start, end=end, effect=tag))
    rows = list(_clauses(text))
    for idx, (start, end, q) in enumerate(rows):
        previous = rows[idx-1] if idx else None
        if not q:
            continue
        if re.search(r'先(?:让|给)我(?:过目|确认|检查|看看|审一遍)|等我(?:先)?(?:说可以|批准|同意|确认)(?:了|后)?再|未经我(?:批准|确认|许可)', q):
            block('local','先由本人确认，等待期间仅做本地工作')
            mark('confirmation')
        if _FUTURE.search(q) and re.search(r'等我|再说|确认|拍板|暂停|暂缓|先别|再定|不发', q):
            out['futureHold'] = True
            out['local'].append([start,end])
            mark('futureHold')
            continue
        held = [names[m[1] or m[2]] for m in re.finditer(
            r'(?:请|先)?(?:停(?:止|下)?|暂停|暂缓|取消|撤掉)(?:给|让|发给|交给)?(' + name +
            r')|(' + name + r')(?:那项|这项|那单|的工作)?(?:先)?(?:暂停|先停|停一下|暂缓|先别发)',q)]
        if held:
            out['pauseMembers'].extend(k for k in held if k not in out['pauseMembers'])
            out['exclude'].extend(k for k in held if k not in out['exclude'])
            out['local'].append([start,end])
            mark('memberHold')
            continue
        if re.search(_STOP, q) and not re.search('(?:原表|原文|原稿|数字|正文).*别动',q):
            block('hold', '已暂停对应委托，请只查原件，不再交出')
            mark('hold')
        if re.search(r'(?:(?:先|都)?停(?:吧|了|一停|到这里)?$|先不干了|今天不再发单)',q) and not re.search(r'(?:不要|别|不必|不用|无需)停',q):
            block('hold', '已暂停本单后续交出')
            mark('hold')
        if _AMEND.search(q) and not re.search('假如|如果|假设|是否|要不要|问问|解释|意思|举例|报价|套餐|条款|限购|顾客|活动',q):
            block('amend', '仅修改原委托次数，须有原单和原决定依据，不新发或增加费用')
            mark('amend')
        if _COST.search(q):
            block('local', '模型费用上限尚未获可核实的预留，仅可本地处理')
            mark('cost')
        for key, pattern in _ACTIONS.items():
            if re.search(pattern, q) and key not in out['restrictions']:
                out['restrictions'].append(key)
                mark(key)
        personal = re.search('(' + name + r')(?:这次|本轮|本次)?(?:仅|只|最多|至多|只能|限)(?:答|回答|作答|发言|调用|派|发)?([一二两三四五六七八九十]|\d+)次',q)
        if personal:
            member = names[personal[1]]
            value = _number(personal[2])
            out['memberCaps'][member] = min(value,out['memberCaps'].get(member,value))
            mark('memberCap')
        if re.search(r'(?:每个人|每人|每位(?:搭档|成员|模型)?|各自|各)(?:都)?(?:只|最多|仅|限|只能|至多)(?:答|回答|作答|发言|调用|派|发)?([一二两三四五六七八九十]|\d+)次', q):
            n = re.search(r'([一二两三四五六七八九十]|\d+)次', q)[1]
            out['perPerson'] = min(_number(n),out['perPerson']) if out['perPerson'] is not None else _number(n)
            mark('perPerson')
        elif re.search(r'(?:模型|工坊|调用|交出|发单|派单|本单|本次|总共|一共)(?:总共|一共)?(?:只|最多|仅|限|只能|至多)(?:答|回答|作答|发言|调用|派|发)?([一二两三四五六七八九十]|\d+)次', q):
            out['total'] = _number(re.search(r'([一二两三四五六七八九十]|\d+)次', q)[1])
            mark('total')
        if re.search(r'(?:只|仅|至多|最多)(?:(?:给|让|交给)(?:一|1)(?:位|个)?人)?(?:核对|核算|算|核|做|问|派|发|交出|检查|复算|复核)(?:一|1)(?:遍|次)', q) and not re.search(r'(?:每|各)(?:人|位|个|自)', q):
            out['total'] = min(1, out['total']) if out['total'] is not None else 1
            mark('total')
        # A stand-alone answer cap is a limit on this request, not a new work item.
        bare = re.fullmatch(r'(?:这次|本次|本轮|就)?(?:仅|只|至多|最多|只能|仅限)(?:允许)?(?:答|回答|作答|发言|调用|派单|发单)?([一二两三四五六七八九十]|\d+)次(?:就行|即可|就好)?',q)
        if bare:
            n = _number(bare[1])
            out['total'] = n if out['total'] is None else min(n,out['total'])
            mark('total')
        count = re.search(r'([一二两三四五六七八九十]|\d+)(?:位(?:搭档|成员|模型)?|名搭档|个(?:人|搭档|模型))(?=检查|核对|分别|各|照旧|看|挑|审|校|帮|复|分析|讨论|独立|推理|比较|写|参与|算|$)', q)
        if count and not re.search('顾客|商品|限额|活动人数|另一个人复核', q):
            out['count'] = _number(count[1])
            if re.search(r'(?:另请|另找|另外请|任选|再找|再请|另选)|(?:分别|各自)?独立(?:核算|核对|审查|复算|撰写)|(?:请|找|安排|邀请)(?:两|二|2)位(?:搭档|成员|模型)(?:各自|分别)?独立复核', q):
                out['choose'] = True
            mark('count')
        if re.search(r'(?:请|让|由|邀请|叫|找|给|交给|^)(?:大家|全员|所有搭档|每一位搭档)', q):
            out['everyone'] = True
            mark('everyone')
        targets = []
        for m in re.finditer(name, q):
            before, after = q[:m.start()], q[m.end():]
            mid = names[m.group()]
            if re.search(_NEG + '$', before) or re.match(r'(?:暂时)?(?:不参与|不要参与|不参加|除外|不许看|不能看|不得看|先休息|暂停参与)', after):
                if mid not in out['exclude']:
                    out['exclude'].append(mid)
                mark('exclude')
            elif re.match(r'(?:仅|只|先)?(?:看|核对|复算|检查|审校|读|负责|继续|处理|来算|能看|可以看)(?:一下|这|那|第|[甲乙丙丁]|$)',after) and not before or re.search('(?:' + _POS + '|' + _ONLY + r')(?:模型)?[:：]?$', before) or (targets and re.search(r'(?:和|及|与|、|还有)$', before)):
                if mid not in targets:
                    targets.append(mid)
                mark('recipient')
        limited = _SOURCE.search(q)
        if not limited and previous and re.match(r'^(?:只|仅)(?:供|给)?(?:本人|我|主导)',q):
            limited = _SOURCE.search(previous[2])
            if limited:
                out['local'].append([previous[0],previous[1]])
        private = bool(_LOCAL.search(q) or _OUT.search(q) or re.search(
            r'(?:不要|别|不许|禁止|不得|不能)(?:再)?(?:透露|披露|传出|告诉别人|给第三方|转给第三人)|(?:不|别)(?:告诉|透露给)任何人|(?:原文|原稿)(?:不许|禁止|不得)转|仅主导|这份文件保密',q))
        if re.search(r'(?:不用|无需|不需要)(?:再)?找其他(?:模型|搭档)(?:复核|验收|检查)', q):
            private = False
            out['restrictions'].append('extraReview')
        if private:
            if limited and (len(rows)>1 or re.search(r'离开本机|不许转给第三人',q)):
                out['local'].append([start,end])
                out['parts'].append(dict(start=start,end=end,to=[],label=limited.group(),derived=not bool(re.search(r'仅禁原文|只禁原文|原稿不许转',q))))
                mark('localPart')
            else:
                block('local', '本次仅由主导或本机处理，未交给其他人')
                mark('local')
        elif targets:
            for mid in targets:
                if mid not in out['only']:
                    out['only'].append(mid)
            if limited:
                out['parts'].append(dict(start=start,end=end,to=targets,label=limited.group(),derived=True))
        elif (re.search(_ONLY+r'(?:小组|组|团队|第|[a-z])',q) or
              re.search(r'(?:只|仅)(?:能|可|准|许|要)?(?:给(?!出)|让|交给|交|问|找|发给|邀请|派给|转给)(?!我|本人|建议|当前|你|自己|公开|[一二三四五六七八九十两0-9]|前文|大家|工坊)',q)) and not re.search(r'(?:不给|不要|不准|不要给|只给建议)',q):
            out['pending'].append('请核明限定的接收对象')
            mark('unknownRecipient')
    if _ADVANCE.fullmatch(fold(text)):
        block('local','仅确认下一阶段，原委托沿用已有授权，不另派确认语')
        out['advanceOnly'] = True
    if out['futureHold']:
        current = [fold(text[a:b]) for a,b,q in rows if [a,b] not in out['local']]
        if current and all(re.fullmatch(
                r'(?:请|先|现在|这次|当前|继续|照常|这一步|本阶段)*(?:不要|不用|不必|别|无需|不用再|不许|不能)?'
                r'(?:停|停止|停下|暂停|中止|终止|接着办|做下去|继续)(?:当前|本次|这次|本单|手头的|本阶段|的|核对|工作|任务|办理|执行)*',
                value) for value in current):
            out['continuationOnly'] = True
            block('local','沿用已有步骤，不另发进度指令。下一阶段等本人确认')
    # Apply labelled constraints to their actual material clauses as well as
    # the instruction clause. A repeated label can only narrow earlier rights.
    scopes = {}
    for part in out['parts']:
        label = part['label']
        scopes[label] = [m for m in part['to'] if m in scopes.get(label,part['to'])]
    if scopes:
        for part in out['parts']:
            part['to'] = scopes[part['label']]
        seen = {(p['start'],p['end']) for p in out['parts']}
        for a,b,q in rows:
            if (a,b) in seen:
                continue
            labels = [label for label in scopes if label in q]
            if not labels:
                continue
            ids = [m for m in scopes[labels[0]] if all(m in scopes[k] for k in labels)]
            out['parts'].append(dict(start=a,end=b,to=ids,label=labels[0],derived=True))
            if not ids and [a,b] not in out['local']:
                out['local'].append([a,b])
    if out['pauseMembers'] and not out['only'] and not any(
            [a,b] not in out['local'] and re.search('继续|核对|检查|复算|处理|照常|另做',q) for a,b,q in rows):
        block('local', '暂停指定搭档，其他已准步骤照常')
    if out['pending']:
        block('local', out['pending'][0])
    if out['local'] and not any([a,b] not in out['local'] and q for a,b,q in rows):
        block('local', '当前只有待确认或限本机材料，请保留本地')
    if any(p['label'].endswith('文件') and not p['to'] for p in out['parts']) and not any(
            re.search('公开|已准脱敏', q) for a,b,q in rows if [a,b] not in out['local']):
        block('local', '这份文件仅限本机，可另行处理已获准的独立公开说明')
    if out['only'] and not set(out['only']).difference(out['exclude']):
        block('local', '所指对象已被排除，仅在本地保留')
    return out


def analyze(text, rules=None):
    need(type(text) is str and text.strip(), '缺可核的本人原文')
    out = _parse(text)
    if rules is None:
        return out
    need(type(rules) is dict and type(rules.get('groups')) is list and
         rules.get('state') not in ('error','failed','stale','invalid'), '已采用规则读取失败，仅可本地处理')
    out['ruleDigest'] = rules.get('sha256') or digest(rules['groups'])
    for group in rules['groups']:
        need(type(group) is dict and group.get('origin') in ('user','default') and
             type(group.get('text')) is str and group['text'].strip(), '规则来源或原文未能核实')
        if group['origin'] != 'user':
            continue
        rule = _parse(group['text'], 'rule:' + group.get('id','user'))
        out['evidence'].extend(rule['evidence'])
        for key in ('restrictions','exclude'):
            out[key].extend(k for k in rule[key] if k not in out[key])
        for k, n in rule['memberCaps'].items():
            out['memberCaps'][k] = min(n,out['memberCaps'].get(k,n))
        if rule['only']:
            ids = [k for k in rule['only'] if not out['only'] or k in out['only']]
            if not ids:
                out.update(kind='local', reason='本轮对象与生效规则没有交集，仅保留本地')
            out['only'] = ids
        for key in ('perPerson','total'):
            if rule[key] is not None:
                out[key] = min(rule[key],out[key]) if out[key] is not None else rule[key]
        if rule['kind'] != 'work' or rule['parts']:
            # Only a stated, narrow exception in this same rule can make a
            # prohibition conditional. A dispatch argument cannot lift it.
            exception = re.search(r'除(?:了)?([^，,。；;]+?)外', fold(group['text']))
            except_id = _names().get(exception[1]) if exception else None
            if except_id and (not out['only'] or except_id in out['only']):
                out['only'] = [except_id]
                if except_id in rule['exclude'] and except_id not in _parse(text)['exclude']:
                    out['exclude'].remove(except_id)
            elif out['kind'] == 'work':
                out.update(kind='local', reason='当前采用的规则限制了外发，只在本地继续')
    return out


def check(intent):
    need(intent['kind'] == 'work', intent['reason'])
    return intent


def once(text):
    """An exception to auto-pause requires an explicit workshop instruction."""
    q = instructions(text)
    found = re.match(r'^(?:现在|这次|本次|马上|立即|请|麻烦|让)*(?:河狸)?工坊(?:这次|本次|仅这次|就这次)?' + _ONLY, q)
    if not found or re.search('如果|假如|举例|例如|引用|然后|再让|随后|再请|转交|假设|是否应该|不要|别让', q):
        return None
    intent = analyze(text)
    if intent['kind'] != 'work' or len(intent['only']) != 1 or intent['exclude'] or intent['count'] or intent['everyone']:
        return None
    for alias, key in _names().items():
        if key == intent['only'][0] and q[found.end():].startswith(alias) and q[found.end()+len(alias):].strip('，,。？！?!'):
            return key
    return None


def bind(intent, members, scope=None, *, preview=False):
    """Narrow live eligible members using trusted prior decisions, never a tool proposal."""
    check(intent)
    scope = scope or {}
    ids = [m for m in members if m not in intent['exclude'] and
           (not intent['only'] or m in intent['only'])]
    required = intent['only'] if intent['only'] else []
    count = intent['count']
    if count or intent['everyone']:
        key = 'group' if intent['everyone'] else 'pair' if count == 2 else 'selected'
        old = scope.get(key, [])
        need(type(old) in (list, tuple) and all(type(k) is str for k in old) and
             len(old) == len(set(old)), '前文所指名单无效')
        if intent.get('choose') and not old and count and not required and not intent['everyone']:
            need(len(ids) >= count, '独立分工的可用人数不足')
            return ids, ''
        if not old and count and len(required) == count:
            old = required
        if not old or count and len(old) != count:
            if preview:
                return [], '尚缺本次指代的名单，可先由主导核对公开部分'
            raise Blocked('尚缺本次指代的名单，请核对已选对象，不使用默认名单补齐')
        required = [m for m in old if m not in intent['exclude']]
        if count:
            need(len(required) == count, '指定人数与排除项冲突，不能擅自补人')
        ids = [m for m in required if m in ids]
    need(ids, '指定对象不在本次获准、已启用且可用的范围内')
    missing = [m for m in required if m not in ids and m not in intent['exclude']]
    return ids, ('本次另有暂缺或未获准的对象：' + '、'.join(missing) if missing else '')


def fragments(text, intent, member):
    """Build a separate view for each recipient. Never re-use normalized offsets."""
    check(intent)
    need(digest(text) == intent['rawDigest'] and member not in intent['exclude'] and
         (not intent['only'] or member in intent['only']), '原件版本变化或收件人不符')
    if not (intent['parts'] or intent['local']):
        return [(0, len(text))]
    rows = list(_clauses(text))
    parts = {(r['start'],r['end']): r['to'] for r in intent['parts']}
    selected = [(a,b) for a,b,q in rows if [a,b] not in intent['local'] and
                member in parts.get((a,b), [member]) and q]
    if any(p['to'] for p in intent['parts']):
        selected = [(a,b) for a,b in selected if member in parts.get((a,b), [])]
    elif any(not p['to'] for p in intent['parts']):
        # An unlabeled continuation of restricted material cannot be assumed
        # public. Keep independently labelled or clearly separate work only.
        selected = [(a,b) for a,b in selected if re.search(
            r'公开|已准脱敏|(?:再|另|请|继续)(?:让|交给|核对|复算|检查|审校|处理)|'
            r'(?:第[一二三四五六七八九十0-9]+|[甲乙丙丁戊己庚辛壬癸])段|(?:个人|各自|独立)(?:意见|建议|看法|结论)',
            fold(text[a:b]))]
    return selected


def task_for(text, intent, member):
    rows = fragments(text,intent,member)
    need(rows, '该对象没有获准片段，可先本地办理')
    return public('。'.join(text[a:b] for a,b in rows))


def preview(text, members, scope=None, rules=None):
    plan = resolve_names(check(analyze(text, rules)), members)
    ids, message = bind(plan, members, scope, preview=True)
    tasks = {k:task_for(text, plan, k) for k in ids}
    return dict(targets=ids, tasks=tasks, pending=message, intent=plan)


def action(intent, operation):
    check(intent)
    need(operation not in intent['restrictions'], '本次未准该动作：' + operation)
    if operation == 'next':
        need(not intent['futureHold'], '下一阶段等本人决定，当前阶段可继续')
    if operation == 'write':
        need(not {'rewrite','numbers','execute'}.intersection(intent['restrictions']), '仅核对或保留原文，不准写回')
    if operation == 'revise':
        need('rewrite' not in intent['restrictions'], '本轮仅核对，不得改写')


def provenance(records, refs, member, *, purpose, derived=False):
    """Use server-owned source records. All parents must permit the actual use."""
    need(type(refs) in (list,tuple) and refs and type(derived) is bool, '缺少材料原件依据')
    seen, visiting = set(), set()
    def visit(ref, transform):
        need(type(ref) is dict and set(ref) == {'id','version','seal'}, '缺原件标识、版本或摘要')
        row = records.get(ref['id'])
        need(row and row.get('active') is True and ref['version'] == row.get('version') and
             ref['seal'] == digest(row), '依赖的材料已撤销、编辑或无法核实')
        key = (ref['id'],transform)
        if key in seen:
            return
        need(key not in visiting, '材料来源循环')
        visiting.add(key)
        allowed = row.get('derived' if transform else 'direct', [])
        need(member in allowed and purpose in row.get('purposes', []), '原材料的接收人或用途未获准')
        for parent in row.get('parents', []):
            visit(parent, True)
        visiting.remove(key)
        seen.add(key)
    for ref in refs:
        visit(ref,derived)
    return True


def propose(text, intent, member, spans):
    """A lead may select offsets, but cannot add text, recipients or purpose."""
    allowed = fragments(text,intent,member)
    need(type(spans) is list and spans, '请指出本轮原文位置')
    result = []
    for span in spans:
        need(type(span) in (list,tuple) and len(span)==2 and all(type(n) is int for n in span)
             and any(a <= span[0] < span[1] <= b for a,b in allowed), '所选范围含未准材料')
        result.append(text[span[0]:span[1]])
    return public('\n'.join(result))


def check_batch(intent, jobs, members, sent, planned, turn, sending, *, completed=()):
    """Recheck per-recipient and total caps at reservation and at hand-off."""
    check(intent)
    now = [j['member'] for j in jobs]
    roster = now + list(completed)
    if not sending and all(j.get('version',1)==1 for j in jobs) and (
            intent['count'] or intent['everyone'] or len(intent['only']) > 1):
        if intent.get('choose') and intent['count'] and not intent['only'] and not intent['everyone']:
            need(len(set(roster)) == len(roster) == intent['count'] and set(roster) <= set(members),
                 '独立分工须按指定人数逐人办理')
        else:
            need(set(roster) == set(members), '本次要求的名单未按范围交齐')
    keys = {digest([turn,j['id'],j.get('version',1)]) for j in jobs}
    existing = [p.get('member') for book in (sent, planned) for k,p in book.items()
                if p['turn'] == turn and k not in keys]
    if 'extraReview' in intent['restrictions']:
        need(len(set(existing+now)) == 1, '仅原分工复算，不另加复核人')
    if intent['total'] is not None:
        need(len(existing)+len(now) <= intent['total'], '本次交出次数已达本人上限')
    for k, n in intent['memberCaps'].items():
        if k in now:
            need(existing.count(k)+now.count(k) <= n, '该搭档已达到个人限次')
    if intent['perPerson'] is not None:
        need(all(existing.count(k)+now.count(k) <= intent['perPerson'] for k in set(now)),
             '该搭档本次已达本人指定的回答次数，不能换步骤或退改加发')


# Instructions may combine non-factual verbs and the words in the authorized
# material. Never accept novel numbers, names, links or free-form additional facts.
_FRAME = re.compile(r'(?:请|分别|独立|逐项|逐一|再问我|再|只|仅|需要|列出|指出|说明|比较|对照|分析|检查|查|复核|复算|核对|核实|'
                    r'计算|找出|验证|总结|整理|概括|归纳|提出|给出|解释|给|的|并|和|与|两款|产品|区别|差别|差异|不同|'
                    r'问题|逻辑|事实|依据|建议|结论|遗漏|错误|风险|是否|相同|不一致|项目|原文|原稿|正文|材料|这段|以下|'
                    r'不用|不需要|不要|修改|改动|重写|再问我|拿回来让我看|[，。,.、:：!！?？\s])+')
# A correction can refer to an omitted term or describe arithmetic on original
# values. The added words cannot introduce names, amounts or destinations.
_CORRECTION = re.compile(r'(?:漏算了?|漏掉了?|漏记了?|多算了?|重复计算了?|漏了|算错了?|忘了|'
                         r'请把|请将|把它|将它|它加到|它计入|计入|加到|加上|加回|减去|扣除|合并到|'
                         r'重新计算|重新核算|重新核对|并入|补上|补回|补算|里|中去|当中|之后)')
_NUMBER_LITERAL = re.compile(r'(?<![0-9.])[0-9]+(?:[.][0-9]+)?(?![0-9.])')
_FORBIDDEN_ACTION = {'rewrite':r'(?<!不)(?:请|直接|按要求)?(?:重写|改写|修改|润色|修订)',
                     'network':r'(?:访问网址|联网|上网|浏览网页|爬取)',
                     'publish':r'(?:发布|发给客户|上传到?官网)',
                     'summary':r'(?:汇总|总结|归纳)', 'followup':r'(?:追问|提问)',
                     'forward':r'(?:转发|转交|转给)', 'numbers':r'(?:修改|改动|改)数字'}


def allowed(value, context, grant, member, intent, prefixes=(), feedback=False):
    need(public(value)==value, '仅接受边界完整的已核文字')
    check(intent)
    text = context['text']
    if member is not None:
        selected = fragments(text, intent, member)
    else:
        need(not intent['parts'] and not intent['local'], '请先核对具体接收人及获准片段')
        selected = [(0,len(text))]
    body = value
    for prefix in prefixes:
        if body.startswith((prefix+'\n',prefix+'：')):
            body = body[len(prefix)+1:]
            break
    evidence = [text[a:b] for a,b in selected]
    if member is not None and (intent['parts'] or intent['local']):
        need(any(body in span for span in evidence) or body == '。'.join(evidence),
             '本次只能交出该对象获准的原文片段，其他材料仍留本地')
    # A short substring cannot strip a sensitive value of its identifying
    # prefix. Check its originating clause before accepting an extract.
    if body != text and any(body in span for span in evidence):
        for a, b, _ in _clauses(text):
            original = text[a:b]
            if body in original and any(lo <= a and b <= hi for lo,hi in selected):
                public(original)
    known = digest(body) in grant.get('spans', [])
    copied = grant.get('public_input') and any(body in span for span in evidence)
    if grant.get('public_input') and body == '。'.join(evidence):
        copied = True
    for op, pat in _FORBIDDEN_ACTION.items():
        if op in intent['restrictions']:
            proposed = value if value not in evidence else ''
            proposed = re.sub(_NO + r'(?:再|你们)?(?:修改|改写|重写|联网|发布|转发|汇总|提问|改数字)', '', fold(proposed))
            need(not re.search(pat, proposed), '拟交出的要求违反限制：' + op)
    if known or copied or (feedback and value in prefixes):
        return True
    if not feedback and 'forward' not in intent['restrictions'] and check_use(context, grant, value, member):
        return True
    # Split on the closed instruction grammar. New factual content is never
    # accepted merely because the public-input setting is enabled.
    framed = value
    if feedback and _CORRECTION.search(value):
        action(intent, 'revise')
        need('numbers' not in intent['restrictions'], '本次未准修改数字')
        framed = _CORRECTION.sub('，', value)
        known_numbers = {n for span in evidence for n in _NUMBER_LITERAL.findall(span)}
        need(set(_NUMBER_LITERAL.findall(value)) <= known_numbers, '退改含未获准的新数字')
    rest = [r for r in _FRAME.split(framed) if r]
    for a,b,_ in _clauses(text):
        if any(r in text[a:b] for r in rest):
            public(text[a:b])
    need(grant.get('public_input') and not (intent['parts'] or intent['local']) and
         (feedback or bool(rest)) and all(len(r)>=2 and any(r in span for span in evidence) for r in rest)
         and _FRAME.search(framed), '缺少这段材料的授权或可核原文，请只补该片段的依据')
    return True


def resolve_names(intent, members):
    """Map a spoken family to one eligible channel, without guessing between accounts."""
    import collab
    from copy import deepcopy
    out = deepcopy(intent)
    def candidates(k):
        if k in members and k.startswith('ch_'):
            return [k]
        keys = []
        for member in members:
            if member not in collab.IDS:
                continue
            record = collab.entry({},member)
            aliases = (member,record.get('family') or '',record.get('name') or '',
                       record.get('model','').split('/')[-1])
            if any(re.fullmatch(re.escape(fold(k))+r'(?:[-_. ][a-z0-9.\-]+)?',fold(x)) for x in aliases):
                keys.append(member)
        return keys
    def unique(k):
        keys = candidates(k)
        need(len(keys) <= 1, '同名搭档对应多个获准账号，请仅补这次对象')
        return keys[0] if keys else k
    out['only'] = [unique(k) for k in out['only']]
    out['memberCaps'] = {i:n for k,n in out['memberCaps'].items() for i in (candidates(k) or [k])}
    out['pauseMembers'] = [i for k in out['pauseMembers'] for i in (candidates(k) or [k])]
    out['exclude'] = [i for k in out['exclude'] for i in (candidates(k) or [k])]
    for p in out['parts']:
        p['to'] = [unique(k) for k in p['to']]
    return out


def combine(a, b):
    """Intersect the latest host turn with the confirmed, independently rechecked Bot question."""
    check(a)
    check(b)
    result = dict(a)
    result['exclude'] = list(dict.fromkeys(a['exclude'] + b['exclude']))
    result['restrictions'] = list(dict.fromkeys(a['restrictions'] + b['restrictions']))
    result['only'] = [k for k in a['only'] if k in b['only']] if a['only'] and b['only'] else a['only'] or b['only']
    need(result['only'] or not (a['only'] and b['only']), '当前对象与确认时不符')
    result['memberCaps'] = dict(a['memberCaps'])
    for k,n in b['memberCaps'].items():
        result['memberCaps'][k] = min(n,result['memberCaps'].get(k,n))
    result['everyone'] = a['everyone'] or b['everyone']
    result['futureHold'] = a['futureHold'] or b['futureHold']
    need(not a['count'] or not b['count'] or a['count']==b['count'], '当前人数与已确认范围不符')
    result['count'] = a['count'] or b['count']
    if b.get('choose') and not a['count']:
        result['choose'] = True
    for key in ('perPerson','total'):
        result[key] = min((v for v in (a[key],b[key]) if v is not None),default=None)
    return result


def remember_limits(s, context, key, decision):
    """Journal only restrictions, never a transcript or a new authorization."""
    row = s['nativeTurns'][key]
    cap = _parse(context['text'])
    if cap['total'] is not None or cap['perPerson'] is not None or cap['memberCaps']:
        record = dict(text=cap['rawDigest'],total=cap['total'],perPerson=cap['perPerson'],memberCaps=cap['memberCaps'])
        old = row.setdefault('requestedLimits',record)
        need(old == record,'原限次依据有变化')
    row['forwardRestricted'] = bool(decision['parts'] or decision['local'] or decision['only']
            or decision['exclude'] or 'forward' in decision['restrictions'])


def amend_limits(s, context):
    """A genuine update changes only a uniquely attributed request cap, never a grant."""
    from work_origin import capability, identity
    from work_native import prior
    from work_orders import get
    parsed = analyze(context['text'])
    if capability(context)['missing']:
        return None
    if parsed.get('continuationOnly') or parsed.get('advanceOnly'):
        return _phase(s,context,parsed)
    if parsed['kind'] != 'amend':
        return None
    owner = identity(context)
    event = digest(['intent-amend',owner,context['event'],context['revision']])
    amendments = s.setdefault('intentAmendments',{})
    if event in amendments:
        need(amendments[event]['digest']==parsed['rawDigest'],'修改次数的原件已经变化')
        return amendments[event]
    entries = prior(s,context)
    if len(entries)!=1:
        return None
    old = entries[0]
    row = s.get('nativeTurns',{}).get(old['key'],{})
    limit = row.get('requestedLimits')
    if not limit or limit['text']!=row.get('text') or row.get('paused') or row.get('limitsRemoved'):
        return None
    order = get(s,owner,old['order'],old['epoch'])
    if order.get('frozen'):
        return None
    receipt = dict(order=old['order'],before=limit,digest=parsed['rawDigest'],source=event,
                   change='remove-request-count',grantsChanged=False)
    row['limitsRemoved'] = event
    amendments[event] = receipt
    return receipt


def effective(intent, row, rules):
    """An amendment cannot remove panel rules, account caps or a spend ceiling."""
    if not row.get('limitsRemoved') or (row.get('requestedLimits') or {}).get('text')!=intent['rawDigest']:
        return intent
    rule = analyze('核对', rules)
    return dict(intent, total=rule['total'],perPerson=rule['perPerson'],memberCaps=rule['memberCaps'])


def proposal(context, rules, eligible, member, spans, *, operation='send'):
    """Check a lead's selection against ingress text, not caller-supplied authority."""
    plan = resolve_names(analyze(context['text'],rules),eligible)
    ids, pending = bind(plan,eligible,context.get('intentScope'))
    need(member in ids, '该对象不在本次指定范围')
    action(plan,operation)
    body = propose(context['text'],plan,member,spans)
    return dict(member=member, task=body, source=plan['rawDigest'],
                evidence=plan['evidence'], pending=pending)


def check_use(context, grant, body, member):
    """Accept only a local, version-bound grant for an exact derived body.

    The bridge never copies this resolver from a lead's request. It must read
    current records afresh on both plan and submit. No lookup, no new right.
    """
    lookup = context.get('_intentSource')
    if not callable(lookup) or not grant.get('forward') or member is None:
        return False
    use = lookup(digest(body), member)
    if use is None:
        return False
    need(type(use) is dict and use.get('body')==digest(body) and
         use.get('member')==member and use.get('turn')==context['turn'] and
         use.get('authorization')==digest(grant) and use.get('purpose')=='review',
         '派生材料与当前接收人、原件、用途或许可不符')
    return provenance(use['records'],use['refs'],member,purpose='review',derived=use['derived'])


def _phase(s, context, parsed):
    # A change of timing attaches to one known order. It never creates a task
    # or relaxes stops, grants or ceilings. Replaying the event is read-only.
    from work_origin import identity
    from work_native import prior
    from work_orders import get
    owner = identity(context)
    event = digest(['intent-phase',owner,context['event'],context['revision']])
    history = s.setdefault('intentAmendments',{})
    if event in history:
        need(history[event]['digest']==parsed['rawDigest'],'同一阶段指示的原文已变化')
        return history[event]
    candidates = prior(s,context)
    if len(candidates)!=1:
        return None
    entry = candidates[0]
    order = get(s,owner,entry['order'],entry['epoch'])
    row = s['nativeTurns'][entry['key']]
    if order.get('frozen') or row.get('paused'):
        return None
    if parsed.get('continuationOnly'):
        row['deferNext'] = event
        change = 'defer-next'
    elif row.get('deferNext'):
        del row['deferNext']
        change = 'confirm-next'
    else:
        return None
    receipt = dict(order=entry['order'],source=event,change=change,
                   digest=parsed['rawDigest'],grantsChanged=False)
    history[event] = receipt
    return receipt
