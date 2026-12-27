"""任务特有的文字要求，不参与连接或工单授权。"""
import json,re

def quote_steps(steps,rows):
    # Derive the contract from authorized inputs, never from the reply.
    return [k for k,v in steps.items() if v['category']=='review'
            and any(rows[i].startswith(('公开说明：','宣传稿：')) for i in v['ids'])]

def prompt(category,criterion,retry,rows,*,quote=True):
    if category=='review' and not quote:
        goal='逐条核对给定材料，text 写核对意见及依据。'
    elif category=='review':
        goal='核对下列公开原文与文案，指出依据和差异，不得改写原文。公开说明的 text 只写标签后的逐字原句，宣传稿的 text 写成单行判断、全角竖线｜和标签后的逐字文案。'
    elif category=='sort':
        goal=('按处理紧急程度' if criterion=='urgency' else '按主题')+'逐条归类，保留原文，text 写作类别、分隔符和原文。'
    else:
        raise ValueError('没有适用的文字任务')
    return ('仅补缺项。' if retry else '')+goal+'只返回 JSON 数组，每条仅含 id 与 text 两个字符串字段。\n'+json.dumps(rows,ensure_ascii=False)

def split_category(text, original):
    if not isinstance(text, str) or not isinstance(original, str):
        raise ValueError('分类与原文必须为字符串。')
    if not original or not original.strip():
        raise ValueError('原文不能为空。')
    if not text.endswith(original):
        raise ValueError('原文未逐字保留。')
    prefix = text[:-len(original)]
    sep_match = re.search(
        r'(?:[ \t\u00a0\u3000]*(?:——|[·・•:：|｜—])[ \t\u00a0\u3000]*'
        r'|[ \t\u00a0\u3000]+[-－–][ \t\u00a0\u3000]+)\Z',
        prefix,
    )
    if not sep_match:
        raise ValueError('缺少清楚的分类与原文分隔符。')
    raw_cat = prefix[:sep_match.start()]
    if any(ch in '\r\n\v\f\x85\u2028\u2029' or (ord(ch) < 32 and ch != '\t') or ord(ch) == 127 for ch in raw_cat):
        raise ValueError('分类不能包含换行或控制字符。')
    category = raw_cat.strip()
    if not category or not category.strip('\u200b\ufeff'):
        raise ValueError('分类不能为空。')
    edge_seps = '·・•:：|｜—'
    spaced_dashes = '-－–'
    if category[0] in edge_seps or category[-1] in edge_seps:
        raise ValueError('分隔符存在歧义。')
    if re.search(r'(?:\A[-－–][ \t\u00a0\u3000]|[ \t\u00a0\u3000][-－–]\Z)', category):
        raise ValueError('分隔符存在歧义。')
    if all(ch in edge_seps or ch in spaced_dashes or ch.isspace() for ch in category):
        raise ValueError('分类不能为空。')
    sep_token = sep_match.group(0).strip(' \t\u00a0\u3000')
    if sep_token in spaced_dashes and category[-1] in spaced_dashes:
        raise ValueError('分隔符存在歧义。')
    return category


def valid(p, k, rows, *, partial=False):
    step = p['steps'][k]
    category = step['category']
    if category not in ('sort', 'review'):
        return True
    if not isinstance(rows, list):
        return False
    source_rows = p.get('rows')
    if not isinstance(source_rows, dict):
        return False
    raw_ids = step['ids'] if 'ids' in step else list(source_rows)
    if not isinstance(raw_ids, (list, tuple, set)) or not raw_ids:
        return False
    expected = set()
    for sid in raw_ids:
        if not isinstance(sid, str) or sid not in source_rows or not isinstance(source_rows[sid], str):
            return False
        expected.add(sid)
    quote = category == 'review' and k in p.get('quoteSteps', [k])
    if quote:
        invisible = '\u200b\u200c\u200d\u2060\ufeff'

        def is_blank(text):
            return not text or all(ch.isspace() or ch in invisible for ch in text)

        parsed = {}
        for sid in expected:
            src = source_rows[sid]
            if src.startswith('公开说明：'):
                kind, body = 'public', src[len('公开说明：'):]
            elif src.startswith('宣传稿：'):
                kind, body = 'promo', src[len('宣传稿：'):]
            else:
                return False
            if is_blank(body):
                return False
            parsed[sid] = (kind, body)
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'id', 'text'}:
            return False
        rid, txt = row['id'], row['text']
        if not isinstance(rid, str) or not isinstance(txt, str):
            return False
        if rid not in expected or rid in seen:
            return False
        if category == 'sort':
            try:
                split_category(txt, source_rows[rid])
            except ValueError:
                return False
        elif not quote:
            if not txt.strip():return False
        else:
            kind, body = parsed[rid]
            # Accept the exact source field or its exact body, without altering the receipt.
            allowed = (body, source_rows[rid])
            if kind == 'public':
                if txt not in allowed:
                    return False
            else:
                judgment, sep, quoted = txt.partition('｜')
                if not sep or quoted not in allowed or is_blank(judgment):
                    return False
                if any(
                    ch in '\u2028\u2029'
                    or (ord(ch) < 32 and ch != '\t')
                    or 0x7F <= ord(ch) <= 0x9F
                    for ch in judgment
                ):
                    return False
        seen.add(rid)
    return bool(seen) and (partial or seen == expected)


