"""Read adopted workshop groups locally. Capabilities and permissions stay outside this view."""
import hashlib,json
from rule_view import snapshot
from setup_flow import RULES

def active(d):
    view=snapshot(d,RULES['groups'])
    if len(view['groups'])!=7:raise ValueError('规则不全')
    return view

def decision(d, selected, *, approved_digest=None, remote=False):
    view=active(d)
    if not selected or not set(selected)<=set(g['id'] for g in view['groups']):raise ValueError('适用动作不明')
    items=[g for g in view['groups'] if g['id'] in selected]
    packet={'rev':view['rev'],'groups':items}
    raw=json.dumps(packet,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    sign=hashlib.sha256(raw.encode()).hexdigest()
    if remote and approved_digest!=sign:raise ValueError('仅经许可的当前片段可交出')
    return raw,sign

def preflight(d,prior,selected,*,allowed,project,calls_left,price,ceiling,accept_unknown,
              current_route,approved_route,balance=None,paused=False,already='new',solo=False):
    # calls_left counts requests. Price, guaranteed remaining budget and balance
    # use the same smallest currency unit. This is not an atomic reservation.
    if already not in ('new','confirmed-unsent'):return 'lookup'
    if allowed is not True or project is not True or paused is not False or solo is not False or d.get('paused') or d.get('globalLink',{}).get('on') is not True:return 'hold'
    if not isinstance(current_route,str) or current_route!=approved_route or not current_route or type(calls_left)!=int or calls_left<=0:return 'hold'
    if price is None:
        if balance is not None or ceiling is not None or accept_unknown is not True:return 'hold'
    elif type(price)!=int or price<0 or (ceiling is not None and (type(ceiling)!=int or price>ceiling)):return 'hold'
    if balance is not None and (type(balance)!=int or price>balance):return 'hold'
    if decision(d,selected)[1]!=prior:return 'recheck'
    return 'eligible'
