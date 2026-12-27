"""Local-only tasks. No credentials, network or arbitrary commands."""
import re
from ledger import need, Blocked, encode
from quote import compute
from roster import BUILTIN

HELP='本机可以核算两份含运费的报价、合计、清单去重和整理表格。请说明每份货款和运费，包邮可直接注明。'
NAMES={'audit':'核算','check':'复查'}
DEFAULT={'mode':'off','members':list(NAMES)}

def catalog():
    return {key:dict(source='builtin',provider='local',account='offline',model=key,
        family='local-'+key,local=True,actions=['independent','execute','discuss'],enabled=True,
        isolated=True,no_tools=True,no_retry=True,pinned=True,pool='local',no_conversion=True,
        external_hold=False,bound=0,daily='medium',supports=['default','low','medium','high','xhigh']) for key in BUILTIN}

def parse(text):
    need(isinstance(text,str) and text.strip(),HELP)
    text=text.strip()
    if text.startswith("后台 "):text=text[3:].strip()
    head,sep,body=text.partition('\n')
    if sep and head.strip(' ：:') in ('整理成表格','校对文本','转成表格','整理表格','检查重复行'):
        m=dict(label='文本校对' if head.strip(' ：:') in ('校对文本','检查重复行') else '表格整理',kind='document',body=body)
        compute(m)
        return m
    m=re.fullmatch(r'(?:请(?:帮我)?|帮我)?(?:工坊)?(?:核对|计算)?合计[：: ]+([\d ,，、+＋]+)[。？?]?',text)
    if m:
        parts=re.split(r'[,，、+＋ ]+',m[1].strip())
        need(all(re.fullmatch('[0-9]{1,12}',v) for v in parts),HELP)
        material=dict(label='合计',kind='sum',rows=list(map(int,parts)))
    elif re.fullmatch(r'(?:请)?清单去重[：: ]+[\w \u3000、，,\n-]+',text):
        rows=[x.strip() for x in re.split(r'[、，,\n]',re.sub('^(?:请)?清单去重[：: ]+','',text))]
        need(all(re.fullmatch(r'[\w][\w -]{0,79}',x) for x in rows),'每行或每项须为简短纯文字')
        material=dict(label='清单',kind='list',rows=rows)
    else:
        t=re.sub(r'[ \t]','',text)
        m=re.fullmatch(r'(?:请|帮我)?(?:工坊)?(?:比价|核算报价|对比报价)[：:]?(\d{1,10})[+＋](\d{1,10})(?:和|与|对比|，|,)(\d{1,10})[+＋](\d{1,10})[。？?]?',t)
        if m:
            a,b,c,d=map(int,m.groups())
        else:
            m=re.fullmatch(r'(?:[甲乙丙]项目，)?(?:(?:请两位各算一遍|帮我复核|请核对|请比价)[。；，]?)?(?:第一份)?(\d{1,10})元(?:另付|加)运费(\d{1,10})元[，和与](?:第二份)?(\d{1,10})元(?:包邮|含运费|(?:另付|加)运费(\d{1,10})元)，?哪份便宜[？?。]?',t)
            if not m:
                m=re.fullmatch(r'(?:麻烦)?(?:请|帮我|请帮我)?(?:比较|核对|核算|对比)(?:这)?(?:两份|两家)?报价[，,:：]?(?:第一家|第一份|甲方?)?(?:货款)?(\d+)元?[，,]?(?:另付|加)?运费(\d+)元?[，,](?:另一家|第二份|第二家|乙方?)(?:货款)?(\d+)元?(?:包邮|含运费|(?:另付|加)运费(\d+)元?)[，,]?(?:省多少|哪份便宜|哪家便宜)[？?。]?',t)
            need(m,HELP)
            a,b,c,d=map(int,m.groups('0'))
        material=dict(label='报价',offers=[dict(goods=a,shipping=b),dict(goods=c,shipping=d)])
    compute(material)
    return material

def worker(material,member,depth=None):
    need(member in BUILTIN,'未知本机成员')
    result=calculate(material,member)
    if depth in ('medium','high','xhigh'):need(compute(material)==result,'复算不一致')
    if depth in ('high','xhigh'):need(calculate(material,'check' if member!='check' else 'audit')==result,'交叉检查未通过')
    if depth=='xhigh':
        import json
        from quote import render
        restored=json.loads(encode(material))
        need(render(restored,result)==render(material,result),'交付文本复核未通过')
    return result

def calculate(material,member):
    if material.get('kind')=='document' or member in ('source','layout'):return compute(material)
    if member=='audit':
        if 'offers' in material:
            a,b=(sum(r.values()) for r in material['offers'])
            return dict(totals=[a,b],best=0 if a==b else [a,b].index(min(a,b))+1,difference=max(a,b)-min(a,b))
        rows=material['rows']
        if material['kind']=='sum':return dict(total=sum(rows),count=len(rows))
        seq=[]
        for x in rows:
            if x not in seq:seq.append(x)
        return dict(rows=seq,count=len(rows))
    if 'offers' in material:
        a,b=[r['shipping']+r['goods'] for r in material['offers']]
        diff=b-a
        return dict(totals=[a,b],difference=abs(diff),best=1 if diff>0 else 2 if diff<0 else 0)
    seq=material['rows']
    if material['kind']=='sum':
        total=0
        for value in reversed(seq):total+=value
        return dict(total=total,count=len(seq))
    return dict(rows=sorted(set(seq),key=seq.index),count=len(seq))

def opinion(member,material,result):
    if member=='source':return '原文已核对。'+summary(result)
    if member=='layout':return '交付格式已检查。'+summary(result)
    return ('逐项核算。' if member=='audit' else '按相反顺序复查。')+summary(result)

def summary(result):
    if 'description' in result:return result['description']
    if 'totals' in result:
        a,b=result['totals']
        how='两份同价' if a==b else ('第一份' if a<b else '第二份')+'便宜 '+str(result['difference'])+' 元'
        return f'第一份到手 {a} 元，第二份到手 {b} 元。{how}。'
    if 'rows' in result:return '原有 %d 项，去重后 %d 项。'%(result['count'],len(result['rows']))
    return '共 %d 项，合计 %d。'%(result['count'],result['total'])
