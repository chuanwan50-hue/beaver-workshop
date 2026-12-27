"""Deterministic local acceptance for shipping, totals and line lists."""
from ledger import need, natural
import csv,io,re
from collections import Counter

def document(m):
    text=m['body']
    need(type(text) is str and text.strip() and not any(ord(c)<32 and c not in '\t\n\r' for c in text),'请提供可读取的纯文字')
    lines=[v.strip() for v in text.splitlines() if v.strip()]
    need(lines,'请提供非空正文')
    if m['label']=='文本校对':
        counts=Counter(lines)
        duplicates=[(i+1,counts[line]) for i,line in enumerate(lines) if counts[line]>1 and lines.index(line)==i]
        return dict(description=f'共 {len(lines)} 个非空行，{len(duplicates)} 组重复行。',dupes=[list(d) for d in duplicates],chars=sum(map(len,lines)))
    sep=next((s for s in ['\t',',','，','|'] if s in lines[0]),None)
    need(sep,'首行需要表头，请用制表符、逗号或竖线分列')
    try:rows=list(csv.reader(io.StringIO(text),delimiter=sep,strict=True))
    except csv.Error:need(False,'表格引号不配对')
    width=len(rows[0])
    need(len(rows)>1 and width>1 and all(len(row)==width for row in rows),'表格行列不一致，请核对原文')
    need(all(c.strip() for c in rows[0]),'表头不可为空')
    return dict(description=f'已整理 {len(rows)-1} 行数据，共 {width} 列。',table=rows)



def compute(material):
    if type(material) is dict and material.get('kind')=='document':return document(material)
    if type(material) is dict and material.get('kind')=='list':
        rows=material['rows']
        need(isinstance(rows,list) and len(rows)>0 and all(type(x) is str and 0<len(x)<=80 for x in rows),'清单有误')
        return dict(rows=list(dict.fromkeys(rows)),count=len(rows))
    if type(material) is dict and material.get('kind')=='sum':
        rows=material['rows']
        need(isinstance(rows,list) and len(rows)>0 and all(natural(x) for x in rows),'数值有误')
        return dict(total=sum(rows),count=len(rows))
    need(type(material) is dict and set(material)=={'label','offers'} and
         type(material['label']) is str and material['label'].isalnum() and
         type(material['offers']) is list and len(material['offers'])==2,'报价格式不符')
    totals=[]
    for row in material['offers']:
        need(type(row) is dict and set(row)=={'goods','shipping'} and
             natural(row['goods']) and natural(row['shipping']),'须明确列出货款与另付运费')
        totals.append(row['goods']+row['shipping'])
    left,right=totals
    return dict(totals=totals,difference=abs(left-right),
                best=1 if left<right else 2 if right<left else 0)


def render(material,result):
    need(compute(material)==result,'复算不一致')
    if 'table' in result:
        def quote(x):
            return re.sub(r'([\\|\[\]*_\x60<>!~])',r'\\\1',x.strip().replace('\n',' ').replace('\r',' '))
        table=['| '+' | '.join(quote(c) for c in row)+' |' for row in result['table']]
        table.insert(1,'|'+'---|'*len(result['table'][0]))
        return '# 表格整理\n\n'+result['description']+'\n\n'+'\n'.join(table)+'\n'
    if 'dupes' in result:
        lines=[f'- 第 {i} 个非空行的内容共出现 {n} 次。' for i,n in result['dupes']]
        return '# 文本校对\n\n'+result['description']+'去除首尾空白后共 '+str(result['chars'])+' 字符。\n\n'+'\n'.join(lines)+'\n'
    if 'rows' in result:
        return '# 去重清单\n\n原有 %d 项，去重后 %d 项。\n\n'%(result['count'],len(result['rows']))+'\n'.join('%d. %s'%(i,x) for i,x in enumerate(result['rows'],1))+'\n'
    if 'total' in result:
        return '# 合计核对\n\n共 %d 项，合计 %d。\n\n'%(result['count'],result['total'])+' + '.join(map(str,material['rows']))+' = '+str(result['total'])+'\n'
    first,second=material['offers']
    verdict=('两份同价' if not result['best'] else
             '第'+('一' if result['best']==1 else '二')+'份便宜 '+str(result['difference'])+' 元')
    rows=[("# 报价复核" if material['label']=='报价' else f"# {material['label']} · 报价复核"), '', f'**{verdict}。**', '',
          '| 报价 | 货款或包邮价 | 另付运费 | 到手价 |','|---|---:|---:|---:|']
    for name,row,total in zip(('第一份','第二份'),(first,second),result['totals']):
        rows.append(f"| {name} | {row['goods']} 元 | {row['shipping']} 元 | {total} 元 |")
    return '\n'.join(rows+['','按两份报价的到手价比较。仅计入题面列明的金额和运费。',''])
