"""Review dependencies for a verified host. Intent hints alone never authorize a send."""
import re
import beaver_assignment as policy

STAGES = ('blind', 'critic', 'followup')
_NAMES = dict(blind='双盲', critic='挑刺', followup='复核')


# Remove descriptions before matching stages. The verified host still checks authorization.
def _review_instruction(first, original):
    if re.search(r'(?:禁止|不要|不许|不准|别|不得|不)(?:再)?(?:外发|派单|发单|派活|执行)', original):
        return ''
    if re.match(r'^(?:参考|原文|材料|引用|举例|可发)[:：]', first):
        return ''
    label = r'(?:完整评审|全套评审|按需评审|挑刺|双盲|复核|全套|审阅|审稿|独立出稿)'
    noun = r'(?:业务|步骤|流程|机制|功能|按钮|模块|菜单|含义|逻辑|用法|选项|方法|规则|设计|做法)'
    study = (r'只解释|只想了解|只借鉴|(?:参考|研究|梳理|分析|整理|看|了解).{0,32}(?:怎么|如何)|'
             r'^(?:请|先|仅|只|帮我)*(?:研究|梳理|只看|仅看)|参考项目里|手册里|说明书里|'
             r'已经做过|平时都|整理评审记录|(?:参考|借鉴|参照)(?:一下)?' + label)
    wording = (r'(?:按钮|菜单|选项|标题|文案|这句话|名称).{0,18}(?:改为|改成|改叫|叫做|取名|写成|增加|加上|命名|换成|设为)|'
               r'加.{0,5}按钮|放到.{0,6}菜单|命名为|一个叫|改名[为叫]|这个(?:按钮|菜单)(?:换|改|移|调|放|删)')
    kept = []
    describing = False
    for part in re.split('[，,。；;！!]', first):
        # "按他们的双盲方法给这份稿子挑刺" requests only the latter stage.
        part = re.sub(r'^(?:先|请)?(?:按|照|参考|参照).{0,32}?' + label + r'的?' + noun +
                      r'(?=给|帮|对|为|再|请)', '', part)
        mentioned = re.search(label + r'的?' + noun, part) or re.search(study, part)
        if re.search(wording, part) or (mentioned and not re.search(r'并(?:且|请)?' + label, part)):
            describing = True
            continue
        if describing and not re.match(r'(?:然后|接着|随后|再|现在|请|麻烦|帮我|给我|照着|对这|把这|不用|不要|别|只做|不做|排除|跳过)', part):
            continue
        kept.append(part)
    return '，'.join(kept)


def intent(text, *, review_context=False):
    """Recognize direct instructions only. Arguments and cited material have no authority."""
    if not isinstance(text,str) or not text.strip():
        return 'advice', ()
    text = text.strip()
    first = text.splitlines()[0]
    if re.search(r'请?(?:校对|翻译|改写|转述|朗读|解释|学习|摘录|抄写).*(?:文字|内容|材料|这段|下面|下文)',first):
        return 'advice', ()
    clean = re.sub(r'```[\s\S]*?(?:```|$)|“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"|`[^`]*`', '', text)
    lines = [x for x in clean.splitlines()
             if not re.match(r'^\s*(?:>|可发[：:]|示例|举例|引用|原文|材料[：:]|参考[：:])', x)]
    if not lines or lines[0] != clean.splitlines()[0]:
        return 'advice', ()
    s = re.sub(r'\s+', '', lines[0])
    if re.search('独立分享技能|分享版技能|谁说过|查一下审稿|查原件|查回件|有没有过|合计|算术|比价|复合方案|复合材料|口令怎么|怎么写|怎么用|示例|举例|引用[：:]',s):
        return 'advice', ()
    if re.search('不(?:要|用|必|许)?派(?:活|单)?|别派|禁止派|只预演|仅预览|只预览|暂停全部|不要外发|不得外发|不外发|暂停评审', '，'.join(lines)):
        return 'advice', ()
    if not s or re.search(r'只问|仅问|只给建议|只说|仅讨论|只讨论|不派|不要发|禁止外发|暂停评审|别发|先不发|仅预演', s):
        return 'advice', ()
    if re.search(r'有必要|要不要|能不能|是否|还缺什么|什么意思|[?？]|(?:吗|么)[。！!]*$', s):
        return 'advice', ()
    s = _review_instruction(s, text)
    if not s:
        return 'advice', ()
    context = review_context or bool(re.search('评审|审稿|双盲|挑刺|复核|审方案', s))
    if context:
        s = re.sub(r'再复合一下这版', '再复核一下这版', s)
        if '双盲' in s and '挑刺' in s:
            s = re.sub(r'复合(?=[、，,。！!]|$)', '复核', s)
    if re.search(r'(播放|演练|排练|演示|模拟).*走一遍', s):
        return 'advice', ()
    excluded, selected = set(), set()
    for stage, label in _NAMES.items():
        if re.search(r'(?:不做|不必|不要|不用|别|取消|先不|不|跳过|暂停|无需|排除)(?:再|做|跑|走|进行|独立|异构|易构|易购){0,3}'+label, s):
            excluded.add(stage)
        elif label in s:
            selected.add(stage)
    focused = {k for k, v in _NAMES.items() if re.search(r'只(?:做|要|走)?'+v, s)}
    if focused:
        return 'single', tuple(k for k in STAGES if k in focused - excluded)
    if re.search(r'(?:不要|别|不做|取消|先不|不用|无需|不走)(?:做|走)?(?:完整评审|按需评审|全套)', s):
        return ('single', tuple(k for k in STAGES if k in selected)) if selected else ('advice', ())
    full = re.search(r'完整评审|走(?:一遍)?全套|全套过一下|全套评审|补全套', s) or len(selected) == 3
    if full:
        return 'full', tuple(k for k in STAGES if k not in excluded)
    if selected:
        return ('single', tuple(k for k in STAGES if k in selected)) if selected else ('advice', ())
    if '按需评审' in s or context and re.search('方案过一下|走一遍|该补的补一下', s):
        return 'needed', tuple(k for k in STAGES if k not in excluded)
    return 'advice', ()


def _require(ok, msg):
    if not ok:
        raise ValueError(msg)


def next_step(text, plan):
    """Return the next permitted action from immutable host evidence, never from a tool."""
    mode, allowed = intent(text, review_context=plan.get('review_context') is True)
    if not allowed:
        return dict(status='advice', reused=[])
    _require(plan.get('verified') is True and plan.get('mode') == mode, '缺少本人原委托或评审范围不符')
    scope = policy._fields(plan, ('subject', 'scope', 'basis', 'lead'))
    lead = policy._family(scope[-1])
    needed = plan.get('needed') if mode == 'needed' else allowed
    _require(isinstance(needed, (tuple,list)) and set(needed) <= set(allowed), '评审分项超出本人限制')
    required = plan.get('required', [])
    _require(isinstance(required, (tuple,list)) and set(required) <= set(STAGES), '必审依据不明')
    wanted = set(needed) | set(required)
    if mode == 'full':
        wanted.update(STAGES)
    reused = []
    evidence = plan.get('evidence', {})
    prior = {}
    for stage in STAGES:
        if stage not in wanted:
            continue
        spec = plan.get('steps', {}).get(stage)
        _require(isinstance(spec, dict) and spec.get('authors_verified') is True
                 and policy._strings(spec.get('authors')), '缺当前稿的全体作者、合并者或来源')
        authors = {policy._family(x) for x in spec['authors']}
        version, material = policy._fields(spec, ('version', 'payload_sha256'))
        if stage == 'blind':
            _require(spec.get('lead_locked') is True and spec.get('facts_only') is True,
                     '先锁主稿，独立方仅可看相同目标和事实')
        if stage != 'blind':
            _require(authors, '须核对当前全部实质作者')
        if stage == 'critic' and 'blind' in wanted:
            blind = prior['blind']
            _require(spec.get('merged') is True and spec.get('independent_draft') == blind['original']
                     and {lead, policy._family(blind['family'])} <= authors, '须先核两稿独立锁定、合并及作者')
        if stage == 'followup' and 'critic' in wanted:
            critic = prior['critic']
            _require(spec.get('reviewed') == critic['original'] and spec.get('resolution') in ('revised', 'unchanged')
                     and spec.get('risks_included') is True and spec.get('contributors_checked') is True,
                     '须核实挑刺意见、修订及剩余风险')
            if spec.get('resolution') == 'unchanged':
                _require(version == critic['version'], '未修改结论与原稿版本不符')
            if spec.get('adopted_rewrite') is True:
                _require(policy._family(critic['family']) in authors, '漏计被采纳的实质改写者')
        fingerprint = policy._digest((scope, stage, version, material, sorted(authors), spec))
        old = evidence.get(stage)
        if old is not None:
            _require(old.get('status') == 'verified' and old.get('binding') == fingerprint
                     and old.get('stage') == stage and old.get('version') == version
                     and old.get('isolated') is True and old.get('formal') is True
                     and old.get('permitted') is True and policy._id(old.get('original'))
                     and policy._family(old.get('family')) not in authors | {lead},
                     '原单未决、失效或回避不符，请先查原件，未补派')
            if stage == 'blind':
                _require(old.get('locked_before_exchange') is True, '双稿未独立锁定')
            _require(old['original'] not in reused, '同一原件不能顶替不同环节')
            prior[stage] = old
            reused.append(old['original'])
            continue
        _require(stage in allowed, '必审未满足，已排除该项及依赖')
        _require(spec.get('part', stage) == stage and spec.get('authorized') is True, '无本分项许可或稳定步骤不符')
        return dict(status='ready', stage=stage, binding=fingerprint, part=stage,
                    authors=sorted(authors), lead_family=lead, payload_sha256=material, reused=reused)
    return dict(status='complete' if wanted else 'not_needed', reused=reused)


def registered_origin(db, original, steps, stage, *, initial=False):
    """Pin the trusted host's initial request and exact approved steps, independently of version."""
    fields = policy._fields(original, policy.ORIGIN[:-1])
    _require('part' not in original and isinstance(steps,(tuple,list)) and stage in steps
             and len(steps) == len(set(steps)) and set(steps) <= set(STAGES), '缺初始分项登记或存在临时编号')
    _require(db.in_transaction, '须在原宿主登记事务中办理')
    owner = policy._digest(fields[:-1])
    binding = policy._digest((fields[-1], sorted(steps)))
    db.execute('CREATE TABLE IF NOT EXISTS review_request_v1(owner TEXT PRIMARY KEY, binding TEXT NOT NULL)')
    if initial is True:
        db.execute('INSERT OR IGNORE INTO review_request_v1 VALUES(?,?)',(owner,binding))
    stored = db.execute('SELECT binding FROM review_request_v1 WHERE owner=?',(owner,)).fetchone()
    _require(stored and stored[0] == binding,
             '原回合的请求或授权步骤已变，须先核初次登记')
    return dict(zip(policy.ORIGIN, (*fields,stage)))
