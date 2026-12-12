"""Field capabilities and aggregate-only research recipes."""
from collections import Counter, defaultdict
from datetime import datetime
import re
from platform_core.storage import DomainError
from execution.security.output_policy import field_classification, CONTENT_PATTERNS

EXTRA = {'frequency':'频数与占比','cross':'交叉统计','month':'月度趋势','day':'每日趋势',
         'year':'年度趋势','weekday':'星期分布','season':'月份分布','keywords':'关键词提取',
         'classify':'文本分类','distinct':'去重计数','association':'标识关联分析'}
BINARY = {'correlation','regression','add','subtract','multiply','divide','cross','association'}
DATES = {'month','day','year','weekday','season'}
KINDS = {'number':'数值','category':'分类','date':'日期','text':'文本','identifier':'标识','other':'其他'}


def clean(v):
    return '' if v is None else str(v).strip()


def date_value(value):
    s=clean(value)
    try:
        return datetime.fromisoformat(s).date()
    except ValueError:
        match=re.fullmatch(r'(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T]\d\d?:\d\d(?::\d\d)?)?',s)
        if match:
            try:
                return datetime(*map(int,match.groups())).date()
            except ValueError:
                pass
    return None


def infer(name,rule,values):
    from execution.research import numeric
    classification=field_classification({**rule,'name':name})
    sources=rule.get('source_fields') or []
    labels=[name]+[s.get('name','') for s in sources]
    if (classification in ('identifier','pseudonymized') or any(field_classification(s)=='identifier' for s in sources)
            or any(re.search(r'(^id$|_id$|Id$|ID$|编号$|标识$|姓名$|证件号$|^patientid$|^doctor$|^医生$|^doctor_name$|^test_no$)',s) for s in labels)):
        return ['identifier']
    if classification not in ('public','internal','health','aggregate'):
        return ['other']
    values=[clean(v) for v in values if clean(v)]
    dtype=str(rule.get('type','')).lower()
    if dtype in ('date','timestamp','datetime') or (values and
            (sum(date_value(v) is not None for v in values)*2>len(values)
             or (re.search('date|time|_at$|日期|时间',name,re.I) and any(date_value(v) for v in values)))):
        return ['date']
    kinds=[]
    if dtype in ('number','integer','float','double','decimal') or (dtype not in ('boolean','bool') and values and
            sum(numeric(v) is not None for v in values)*2>=len(values)):
        kinds.append('number')
    if (not values or max(map(len,values))<=48) and ('number' not in kinds or len(set(values))<=30):
        kinds.append('category')
    if 'number' not in kinds and dtype not in ('boolean','bool'):
        kinds.append('text')
    return kinds or ['other']


def capabilities(result,rules,methods):
    fields={k:infer(k,rules[k],(r[i] for r in result['rows'])) for i,k in enumerate(result['columns'])}
    options={}
    for method in methods:
        kind=('date' if method in DATES else 'category' if method in ('frequency','cross')
              else 'text' if method in ('keywords','classify') else 'identifier' if method=='association'
              else None if method=='distinct' else 'number')
        xs=[k for k,v in fields.items() if not kind or kind in v]
        ys=(list(fields) if method=='association' else xs) if method in BINARY else []
        if xs and (method not in BINARY or len(ys)>1):
            options[method]={'x':xs,'y':ys}
    return {k:' / '.join(KINDS[t] for t in v) for k,v in fields.items()},options


def categories(raw):
    if not isinstance(raw,str) or len(raw)>2000:
        raise DomainError('请填写分类规则，最多 2000 字')
    rules={}
    for line in raw.strip().splitlines():
        if not line.strip():
            continue
        label,_,terms=line.replace('：',':',1).partition(':')
        label=label.strip()
        words=[s.strip().casefold() for s in re.split('[,，、]',terms) if s.strip()]
        if not label or len(label)>24 or label in rules or label=='未匹配' or not words or len(words)>30:
            raise DomainError('每行填写一个不同的类别和关键词，例如 呼吸道：咳嗽、咳痰')
        rules[label]=words
    if not 1<=len(rules)<=20:
        raise DomainError('请填写 1 至 20 条分类规则')
    return rules


def terms(text):
    # Chinese phrase candidates and Latin words, counted once per input row.
    words=set()
    for token in re.findall(r'[a-zA-Z]{2,32}|[\u4e00-\u9fff]{2,}',text.casefold()):
        if token.isascii() or len(token)<=4:
            words.add(token)
        else:
            for size in (2,3,4):
                words.update(token[i:i+size] for i in range(len(token)-size+1))
    return words-{'患者','目前','出现','进行','伴有','以及','the','and','with','for'}


def analyze_extra(method,pairs,rules=None):
    counts=Counter()
    links=defaultdict(set)
    valid=0
    for a,b in pairs:
        x,y=clean(a),clean(b)
        if not x or (method in BINARY and not y):
            continue
        if method in DATES:
            d=date_value(x)
            if not d:
                continue
            key={'month':d.isoformat()[:7],'year':str(d.year),'day':d.isoformat(),
                 'weekday':str(d.isoweekday()),'season':f'{d.month:02d}月'}[method]
        elif method=='association':
            links[x].add(y)
        elif method=='keywords':
            counts.update(terms(x))
        elif method=='classify':
            key=next((label for label,words in rules.items() if any(w in x.casefold() for w in words)),'未匹配')
        else:
            key=(x,y) if method=='cross' else x
        valid+=1
        if method not in ('association','keywords'):
            counts[key]+=1
    metrics={'有效行数':valid,'排除行数':len(pairs)-valid}
    if method=='distinct':
        return {'metrics':{**metrics,'去重数量':len(counts),'重复行数':valid-len(counts)}}
    if method=='association':
        return {'metrics':{**metrics,'标识数量':len(links),'不同关联对数':sum(map(len,links.values())),
                           '只关联一个值的标识数':sum(len(v)==1 for v in links.values()),
                           '关联多个值的标识数':sum(len(v)>1 for v in links.values())}}
    if not valid:
        raise DomainError('没有符合该方法的有效记录，请检查缺失值或日期格式。')
    if method=='keywords':
        counts=Counter({k:v for k,v in counts.items() if not any(p.search(k) for p in CONTENT_PATTERNS)})
    items=sorted(counts.items(),key=lambda kv:kv[0] if method in DATES else (-kv[1],kv[0]))
    if method=='keywords':
        items=items[:20]
    columns=(['字段 X','字段 Y'] if method=='cross' else
             ['关键词' if method=='keywords' else '时间' if method in DATES else '类别'])
    rows=[]
    for key,n in items:
        labels=list(key) if method=='cross' else [key]
        if method=='weekday':
            labels=['星期'+'一二三四五六日'[int(key)-1]]
        if any(p.search(v) for p in CONTENT_PATTERNS for v in labels):
            raise DomainError('分组标签包含敏感内容，请改用去重计数或调整分类规则。')
        rows.append([*labels,n,round(100*n/valid,2)])
    return {'metrics':metrics,'table':{'columns':columns+['行数','占比 (%)'],'rows':rows}}
