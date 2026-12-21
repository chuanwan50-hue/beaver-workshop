"""Validated model preferences shared by both desktop hosts. No I/O or grants."""
import copy

LEAD, WORK, REVIEW, BOT = range(4)

def checked(team):
    book=team.get('modelRoles')
    if not isinstance(book,dict) or type(book.get('version'))!=int or book['version']!=1 or set(book)!={'version','sources','rows'}:
        raise ValueError('型号分工版本不匹配，请更新客户端')
    if not all(type(book[k]) is list and len(book[k])==4 for k in ('rows','sources')):
        raise ValueError('需要四条来源登记')
    for i,(src,rows) in enumerate(zip(book['sources'],book['rows'])):
        if not isinstance(src,str) or len(src)>160 or not all(c.isalnum() or c in '-_.:' for c in src):
            raise ValueError('来源登记无效')
        models=team['catalog'][i]
        if type(rows) is not dict or len(set(models))!=len(models) or set(rows)!=set(models):
            raise ValueError('型号目录已变或有重复，请重检')
        for flags in rows.values():
            if not isinstance(flags,list) or len(flags)!=5 or not all(type(v) is bool for v in flags):
                raise ValueError('需分别提供型号启停与四个岗位')
        if team['roles'][i]!=[any(v[0] and v[r+1] for v in rows.values()) for r in range(3)]:
            raise ValueError('来源摘要与型号分工不一致')
    return copy.deepcopy(book)

def allows(t,i,model,role):
    if not t['enabled'][i]:return False
    if 'modelRoles' not in t:
        return t['roles'][i][WORK if role==BOT else role]
    flags=t['modelRoles']['rows'][i].get(model)
    return bool(flags and flags[0] and flags[role+1])

def any_role(t,i,role):
    return any(allows(t,i,m,role) for m in t['catalog'][i])

def lead_model(t,i):
    daily=t['catalog'][i][t['model'][i][0][0]]
    if 'modelRoles' not in t or allows(t,i,daily,LEAD):return daily
    choices=[m for m in t['catalog'][i] if allows(t,i,m,LEAD)]
    if len(choices)!=1:raise ValueError('请将日常型号设为明确的主导候选')
    return choices[0]

def self_target(t,i,model):
    if i!=t['r'][0]:return False
    return 'modelRoles' not in t or model.split('/')[-1]==lead_model(t,i).split('/')[-1]


def independent_candidate(team, i):
    """A second adopted model may review within the same software, never the lead itself."""
    if 'modelRoles' not in team or i != team['r'][0]:
        return i != team['r'][0]
    from onboarding import family
    from beaver_assignment import _family
    lead = family(lead_model(team, i))
    if not lead:
        return False
    return any(allows(team, i, m, REVIEW) and not self_target(team, i, m)
               and family(m) and _family(family(m)) != _family(lead) for m in team['catalog'][i])
