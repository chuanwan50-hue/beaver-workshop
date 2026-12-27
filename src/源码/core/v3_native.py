"""Adapt the original verified host tickets to both V3 views, without exporting routes."""
from __future__ import annotations
import json,re,time,hashlib
from pathlib import Path
import bot_session as bot
from beaver_register import check
import beaver_route

MODES=('demand','named','all')
def digest(raw):
    return hashlib.sha256(json.dumps(raw,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def ensure(db):
    bot.ensure_tables(db)
    db.execute('CREATE TABLE IF NOT EXISTS v3_choice(room TEXT,epoch INTEGER,body TEXT NOT NULL,PRIMARY KEY(room,epoch))')
    db.execute('CREATE TABLE IF NOT EXISTS v3_operations(op TEXT PRIMARY KEY,who TEXT NOT NULL,signature TEXT NOT NULL,after TEXT NOT NULL,revision INTEGER NOT NULL)')

def resolve(routes,choice):
    ids=choice.get('members')
    check(isinstance(ids,list) and len(ids)>0 and len(ids)==len(routes) and len(set(ids))==len(ids),'名单不一致')
    check(choice.get('mode') in MODES and (choice.get('target') in ids if choice['mode']=='named' else choice.get('target') is None),'回答对象有误')
    ex=choice.get('exceptions')
    check(isinstance(ex,dict) and set(ex)<=set(ids),'例外档位和成员不一致')
    for mid,r in zip(ids,routes):
        check(r.get('id')==mid,'成员身份变更')
        requested=ex.get(mid,choice.get('common'))
        check(requested in ('daily','default','low','medium','high','xhigh','max'),'无法确认档位')
        if requested!='daily':
            check(not beaver_route._check_model_effort(r['kind'],r,r['model'],requested),'该渠道没有确认支持所选档位，未降档')
            r['effort']=requested
    return routes

def current(db,room,routes):
    if db.execute("select 1 from sqlite_master where type='table' and name='v3_choice'").fetchone():
        row=db.execute('SELECT body FROM v3_choice WHERE room=? AND epoch=?',(room['room'],room['epoch'])).fetchone()
        if row:return resolve(routes,json.loads(row[0]))
    return routes

def list_rooms(d,db):
    ensure(db)
    v=bot.panel(d,db,dict(cmd='windows',focus=''))
    return [dict(code='native-'+x['label'],title=x['host']+' · '+x['label'],active=not x['selecting']) for x in v['windows']]

def snapshot(d,db,code):
    check(code.startswith('native-'),'聊天来源不符')
    v=bot.panel(d,db,dict(cmd='windows',focus=code[7:]))
    check(v.get('key') and v['label']==code[7:],'原聊天已关闭、授权发生变化或身份无法核对。')
    row=bot._load_panel_row(db,ticket=v['key'])
    room=bot._load_room_row(db,row['owner'])
    people=[]
    for m in v['members']:
        r=bot._resolve_routes(d,row['ctx'],[m['id']],check_batch=False)[0]
        model=r['model'];allowed=r.get('models',{}).get(model,[])
        people.append(dict(id=m['id'],name=m['name'],model=model,role=m['detail'],source=r['kind'],enabled=True,
                           family=r.get('family'),daily=r.get('effort'),supports=sorted(set(allowed)|{r['effort']})))
    base=dict(members=[p['id'] for p in people],mode='demand',target=None,common='daily',exceptions={})
    choice=base
    if v['on']:
        prev=db.execute('select body from v3_choice where room=? and epoch=?',(room['room'],room['epoch'])).fetchone()
        choice=json.loads(prev[0]) if prev else dict(base,members=v['selected'],mode=MODES[v['mode']],target=v['target'] or None)
    for u in v['unavailable']:
        people.append(dict(id='disabled-'+digest(u),name=u['name'],role=u['reason'],source='未接入',model=u['name'],enabled=False,daily=None,supports=[]))
    epoch=room['epoch'] if room else 0
    stamp=digest([row['owner'],row['key'],epoch,d['rev'],row['perm_sig'],people,choice])
    scope=dict(project=digest(row['ctx']['project']),chat=digest(row['owner']),
               instance=digest([row['ctx']['instance'],row['key']]))
    data=dict(code=code,scope=scope,enabled=v['on'],stamp=stamp,choice=choice,defaults=base,members=people,version=epoch,
        lead='档位未知',leadName=v['lead']['name'],native=True,paused=d['paused'],synced=True,savedDefault=False,receipt=None)
    return data,row

def handle(d,db,a):
    ensure(db)
    cmd=a['cmd']; op=a.get('operation');code=a['code']
    data,row=snapshot(d,db,code)
    if cmd=='view':return data
    check(cmd in ('save','off','receipt') and re.fullmatch('[a-z0-9-]{12,80}',op or ''),'无效的保存请求')
    op_row=db.execute('SELECT who,signature,after FROM v3_operations WHERE op=?',(op,)).fetchone()
    sign=digest([code,cmd,a.get('choice'),a.get('stamp'),a.get('binding')])
    if op_row:
        check(row['owner']==op_row[0] and (cmd=='receipt' or op_row[1]==sign),'保存操作已变化')
        data['receipt']=op_row[2]
        return data
    if cmd=='receipt':return data
    check(a['stamp']==data['stamp'],'原聊天或名单已变化，旧草稿不能覆盖新设置')
    if cmd=='off':
        db.execute('INSERT INTO v3_operations VALUES(?,?,?,?,?)',(op,row['owner'],sign,op,d['rev']))
        bot.panel(d,db,dict(cmd='close',key=row['key']))
        return dict(closed=True,code=code,receipt=op)
    choice=a['choice']
    check(isinstance(choice,dict) and set(choice)==set(data['defaults']),'名单字段不符')
    if data['enabled'] and choice==data['choice']:
        db.execute('INSERT INTO v3_operations VALUES(?,?,?,?,?)',(op,row['owner'],sign,data['stamp'],d['rev']))
        return dict(data,receipt=data['stamp'])
    routes=bot._resolve_routes(d,row['ctx'],choice['members'],check_batch=False)
    resolve(routes,choice)
    bot.panel(d,db,dict(cmd='save',key=row['key'],selected=choice['members'],mode=MODES.index(choice['mode']),target=choice['target'] or ''))
    room=bot._load_room_row(db,row['owner'])
    db.execute('INSERT INTO v3_choice VALUES(?,?,?)',(room['room'],room['epoch'],json.dumps(choice)))
    saved,_=snapshot(d,db,code)
    check(saved['choice']==choice and saved['enabled'],'保存后读回不一致')
    db.execute('INSERT INTO v3_operations VALUES(?,?,?,?,?)',(op,row['owner'],sign,saved['stamp'],d['rev']))
    saved['receipt']=saved['stamp']
    return saved

def _select(d,a,v):
    # The desktop page owns the selection. Background reads cannot change it.
    client=a.get('client')
    if client is None:return
    seq=a.get('seq')
    edit=a.get('edit')
    check(type(client) is str and re.fullmatch('[a-f0-9]{32}',client)
          and type(seq) is int and seq>0 and type(edit) is int and edit>=0,'界面代次不符')
    state=d.setdefault('v3Selection',dict(serial=0,retired=[]))
    prev=state.get('binding',{})
    if client!=prev.get('client'):
        check(client not in state['retired'],'旧界面不能接管当前选择')
        if prev:state['retired'].append(prev['client'])
    else:
        check(seq>state['seq'] and edit>=prev['edit'],'已收到更新的界面操作')
    state['seq']=seq
    binding=dict(v['scope'],code=v['code'],stamp=v['stamp'],client=client,edit=edit)
    if any(binding[k]!=prev.get(k) for k in binding if k!='edit'):
        state['serial']+=1
    binding['selection']=state['serial']
    v['binding']=state['binding']=binding

def _bound(d,a):
    b=d.get('v3Selection',{}).get('binding')
    check(b and type(a.get('binding')) is dict and digest(a['binding'])==digest(b)
          and a.get('code')==b['code'],'原选择、连接或编辑已变化，请核对原窗')
    if a['cmd'] in ('save','off','daily','bot-preview'):
        check(a.get('stamp')==b['stamp'],'设置已变化，请核对原窗')
    return b

def attach(home,a,local):
    import legion as L
    cmd=a.get('cmd','')

    if cmd=='focus':
        return local(home,dict(cmd='focus'))
    if cmd.startswith('text-'):
        # The legacy receiver independently rechecks its task and rights. Do not
        # hold the desktop selection DB lock while looking up an old receipt.
        with L.store(with_db=True) as (d,db):
            _bound(d,a)
        return local(home,a)
    # Keep the desktop selection lock through dispatch. The local writer checks
    # its own current chat, rights and settings stamp in its journal transaction.
    with L.store(with_db=True) as (d,db):
        if cmd in ('save','off','daily','read','bot-withdraw','selection-edit',
                   'bot-preview','bot-confirm','bot-cancel','bot-receipt','return-chat'):
            b=_bound(d,a)
            if cmd=='selection-edit':
                b['edit']+=1
                return dict(binding=b)
        rooms=list_rooms(d,db)
        code=a.get('code','')
        if cmd=='view' and not code:
            code='default'
            a=dict(a,code=code)
        if code.startswith('native-'):
            result=handle(d,db,dict(a,code=code))
            if result.get('closed'):return result
            v=local(home,dict(cmd='view',code='default'))
            result.update(rooms=rooms+v['rooms'],tasks=v['tasks'])
        else:
            result=local(home,a)
            if 'rooms' in result:result['rooms']=rooms+result['rooms']
        if cmd=='view':_select(d,a,result)
        return result
