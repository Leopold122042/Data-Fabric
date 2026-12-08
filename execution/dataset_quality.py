"""Purpose-specific checks over a delivered dataset, with explicit denominators."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from math import isfinite
from statistics import median
from urllib.parse import urlsplit
import json
import re

from execution.cleaning_product import missing
from execution.delivery import digest
from platform_core.storage import DomainError


SKILL_ID = 'dataset-quality'
PURPOSES = {'explore':'探索与发布', 'analysis':'统计分析', 'training':'模型训练', 'evaluation':'独立评测'}
MODALITIES = {
    'table':'结构化记录', 'series':'时间序列与日志', 'text':'文本与文档',
    'media':'图像、音频与视频清单', 'geo':'地理空间记录', 'graph':'网络与实体关系',
    'mixed':'多模态清单',
}
FORMATS = {'timestamp':'日期或时间', 'json':'JSON', 'hash':'SHA-256', 'latitude':'纬度',
           'longitude':'经度', 'url':'HTTP(S) 地址'}
TESTS = {'range':'数值范围', 'length':'文本长度', 'allowed':'值域校验', 'format':'格式校验',
         'compare':'字段比对', 'paired':'成对存在'}
REPAIR_OPS = {'trim','date_iso','fill_missing','drop_missing','scale'}


def number(value):
    return type(value) in (int,float) and abs(value)<=1e100 and isfinite(value)


def timestamp_info(value):
    if not isinstance(value,str) or len(value)>48 or len(value)<10:
        return None
    try:
        time=datetime.fromisoformat(value)
    except ValueError:
        return None
    aware=time.tzinfo is not None
    return ((time if aware else time.replace(tzinfo=timezone.utc)).timestamp(),aware)


def stamp(value):
    info=timestamp_info(value)
    return info[0] if info is not None else None


def value_key(value):
    if type(value) is float and isfinite(value) and value.is_integer():
        value=int(value)
    return digest(value)


def checked_fields(names, fields, maximum):
    if (not isinstance(names,list) or len(names)>maximum or
            any(not isinstance(name,str) or name not in fields for name in names) or len(set(names))!=len(names)):
        raise DomainError('请从已交付字段中选择，字段需互不重复')
    return list(names)


def _name(value, fields):
    return checked_fields([value],fields,1)[0]


def _text(value, title, limit=200):
    if not isinstance(value,str) or len(value.strip())>limit:
        raise DomainError(f'{title}须为不超过 {limit} 字的文本')
    return value.strip()


def _options(value, allowed, title):
    if not isinstance(value,str) or value not in allowed:
        raise DomainError(f'请选择有效的{title}')
    return value


def _is_value(value):
    return value is None or type(value) is bool or number(value) or isinstance(value,str) and len(value)<=400


def _check(rule, fields):
    if not isinstance(rule,dict):
        raise DomainError('检查规则应包含字段与检查方式')
    op=_options(rule.get('op'),TESTS,'检查方式')
    field=_name(rule.get('field'),fields)
    if op in ('range','length'):
        low,high=rule.get('min'),rule.get('max')
        if not number(low) or not number(high) or low>high:
            raise DomainError('范围检查需要有效且有序的上下界')
        if op=='length' and (type(low) is not int or type(high) is not int or low<0):
            raise DomainError('文本长度需要非负整数范围')
        params={'min':low,'max':high}
    elif op=='allowed':
        values=rule.get('values')
        if not isinstance(values,list) or not 1<=len(values)<=100 or not all(_is_value(v) and not missing(v) for v in values):
            raise DomainError('允许值需要包含 1 至 100 个明确值')
        params={'values':values}
    elif op=='format':
        params={'format':_options(rule.get('format'),FORMATS,'格式')}
    else:
        other=_name(rule.get('other'),fields)
        if field==other:
            raise DomainError('请指定两个不同字段')
        params={'other':other}
        if op=='compare':
            params['relation']=_options(rule.get('relation'),{'eq','le','ge'},'比较方式')
            params['as']=_options(rule.get('as'),{'value','number','timestamp'},'比较口径')
    return {'op':op,'field':field,**params,'basis':_text(rule.get('basis',''),'检查依据')}


def parse_spec(raw, fields):
    if not isinstance(raw,dict):
        raise DomainError('请提交有效的数据集要求')
    purpose=_options(raw.get('purpose'),PURPOSES,'用途')
    modality=_options(raw.get('modality'),MODALITIES,'数据类型')
    spec={'purpose':purpose,'modality':modality,
          'name':_text(raw.get('name','数据质量评估'),'数据集名称',80) or '数据质量评估',
          'grain':_text(raw.get('grain',''),'数据粒度'),
          'required':checked_fields(raw.get('required',[]),fields,30),
          'key':checked_fields(raw.get('key',[]),fields,8),
          'group':checked_fields(raw.get('group',[]),fields,1)}
    for key in ('time','label','split'):
        spec[key]=checked_fields(raw.get(key,[]),fields,1)
    if spec['split'] and set(spec['split'])&set(spec['key']):
        raise DomainError('数据划分列须与记录标识分开')
    # The same object can span several observation rows.
    spec['entity']=checked_fields(raw.get('entity',[]),fields,5)
    if set(spec['entity'])&set(spec['split']):
        raise DomainError('划分泄漏应按对象标识检查')
    gap=raw.get('gap_seconds')
    if gap is not None and (not spec['time'] or not number(gap) or gap<=0):
        raise DomainError('时间缺口检查需要时间字段和正数间隔')
    spec['gap_seconds']=gap
    expected=raw.get('expected',[])
    if (not isinstance(expected,list) or len(expected)>100 or
            any(not _is_value(value) or missing(value) for value in expected) or expected and not spec['group']):
        raise DomainError('请为预期覆盖类别选择分组字段和有效类别')
    spec['expected']=expected
    checks=raw.get('checks',[])
    if not isinstance(checks,list) or len(checks)>24:
        raise DomainError('每次最多配置 24 项专项检查')
    spec['checks']=[_check(rule,fields) for rule in checks]
    return spec


def _typed(value, dtype):
    return {
        'integer':lambda: type(value) is int and -(2**63)<=value<2**63,
        'number':lambda: number(value),
        'boolean':lambda: type(value) is bool,
        'string':lambda: isinstance(value,str),
        'scalar':lambda: type(value) in (str,bool) or number(value),
    }.get(dtype,lambda: False)()


def _format(value, fmt):
    if fmt=='timestamp':
        return stamp(value) is not None
    if fmt=='latitude':
        return number(value) and -90<=value<=90
    if fmt=='longitude':
        return number(value) and -180<=value<=180
    if fmt=='hash':
        return isinstance(value,str) and re.fullmatch(r'[a-fA-F0-9]{64}',value) is not None
    if not isinstance(value,str):
        return False
    try:
        if fmt=='json':
            json.loads(value)
            return True
        url=urlsplit(value)
        return url.scheme in ('http','https') and bool(url.hostname) and not any(char.isspace() for char in value)
    except (ValueError,RecursionError):
        return False


def _result(title, checked, failed, detail=''):
    return {'title':title,'checked':checked,'failed':failed,'detail':detail,
            'status':'attention' if failed else 'pass' if checked else 'unverified'}


def _counts(rows, indexes, *, skip_missing=False):
    return Counter(tuple(value_key(row[i]) for i in indexes) for row in rows
                   if not skip_missing or all(not missing(row[i]) for i in indexes))


def _specific(rule, rows, lookup):
    op=rule['op']
    field=rule['field']
    title=f'{field} · {TESTS[op]}'
    checked=failed=0
    accepted={value_key(v) for v in rule.get('values',[])}
    for row in rows:
        value=row[lookup[field]]
        if op in ('paired','compare'):
            other=row[lookup[rule['other']]]
            if op=='paired':
                checked+=1
                failed+=missing(value)!=missing(other)
                continue
            if missing(other) or missing(value):
                continue
            if rule['as']=='timestamp':
                value,other=stamp(value),stamp(other)
                valid=value is not None and other is not None
            elif rule['as']=='number':
                valid=number(value) and number(other)
            else:
                valid=rule['relation']=='eq' or type(value) is type(other) is str
            passed=valid and {'eq':lambda: value_key(value)==value_key(other),'le':lambda: value<=other,
                              'ge':lambda: value>=other}[rule['relation']]()
        else:
            if missing(value):
                continue
            if op=='range':
                passed=number(value) and rule['min']<=value<=rule['max']
            elif op=='length':
                passed=isinstance(value,str) and rule['min']<=len(value)<=rule['max']
            elif op=='allowed':
                passed=value_key(value) in accepted
            else:
                passed=_format(value,rule['format'])
        checked+=1
        failed+=not passed
    return _result(title,checked,failed,rule['basis'])


def _series(rows, lookup, spec):
    time_index=lookup[spec['time'][0]]
    grouped=defaultdict(list)
    failures=unassigned=0
    for row in rows:
        time=timestamp_info(row[time_index])
        if time is None:
            failures+=1
            continue
        parts=[row[lookup[name]] for name in spec['entity']]
        if any(missing(value) for value in parts):
            unassigned+=1
            continue
        key=tuple(value_key(value) for value in parts)
        grouped[key].append(time)
    result=[_result('时间可解析性',len(rows),failures,'ISO 日期或时间，同一时间基准比较')]
    if spec['entity']:
        result.append(_result('序列标识完整性',len(rows)-failures,unassigned))
    elapsed=[]
    inconsistent=0
    for series in grouped.values():
        if len({aware for _,aware in series})>1:
            inconsistent+=1
            continue
        ordered=sorted(time for time,_ in series)
        elapsed.extend(second-first for first,second in zip(ordered,ordered[1:]))
    result.append(_result('同一序列时区记录一致性',len(grouped),inconsistent,
                          '同时出现带时区和未标时区的记录时，跳过该序列的间隔计算'))
    result.append(_result('时间戳重复',len(elapsed),sum(delta==0 for delta in elapsed),
                          '同一序列按时间比较'))
    if spec['gap_seconds'] is not None:
        result.append(_result('采样间隔',len(elapsed),sum(delta>spec['gap_seconds'] for delta in elapsed),
                              f"超过 {spec['gap_seconds']} 秒记为缺口"))
    return result


def recommend(fields, modality, purpose):
    return {
        '必要项':['确认一条记录代表的对象','绑定必需字段和业务键'],
        '专项检查':{
            'table':['核对单位、编码和输入值域','有参考记录时比较关键字段'],
            'series':['选择时间列与序列标识，核对采样间隔','插值只处理有实测边界的短缺口'],
            'text':['检查空文本与完全重复','有提取质量字段时检查解析状态'],
            'media':['检查素材和标注的配对、校验和与数据范围','内容质量交给素材解析器或人工抽检'],
            'geo':['分别检查经纬度及坐标参考系','有参考坐标时做匹配校验'],
            'graph':['确认节点、边与方向的粒度','检查边端点成对存在与标识冲突'],
            'mixed':['核对对象标识、时间字段与不同模态是否配对','分别核对各模态的覆盖'],
        }[modality]+(['选择标签、对象标识和划分列，检查跨集合重叠'] if purpose in ('training','evaluation') else []),
        '修补建议':['优先用可信编码映射、明确的日期和单位规则修补',
                  '同一业务键有多个源值时保留冲突证据；整行去重作为独立操作']
                 if fields else [],
    }


def assess(result, fields, spec, coverage=None):
    columns, rows=result['columns'],result['rows']
    lookup={key:index for index,key in enumerate(columns)}
    checks=[]
    profile=[]
    for name,index in lookup.items():
        values=[row[index] for row in rows if not missing(row[index])]
        field=fields[name]
        absent=len(rows)-len(values)
        failures=sum(not _typed(value,field['type']) for value in values)
        bounds=typical_bounds(values) if field['type'] in ('number','integer') else None
        outliers=sum(number(value) and not bounds[0]<=value<=bounds[1] for value in values) if bounds else None
        profile.append({'field':name,'missing':absent,'typed':len(values)-failures,
                        'invalid_type':failures,'total':len(rows),'possible_outliers':outliers})
        if name in spec['required']:
            checks.append(_result(f'{name} · 必需字段',len(rows),absent))
        if failures:
            checks.append(_result(f'{name} · 类型有效性',len(values),failures))
    exact=len(rows)-len({tuple(map(value_key,row)) for row in rows})
    checks.append(_result('完全重复行',len(rows),exact,'按全部交付列比较，需结合记录粒度判定重复原因'))
    if spec['key']:
        slots=[lookup[name] for name in spec['key']]
        counts=_counts(rows,slots,skip_missing=True)
        checked=sum(counts.values())
        checks.extend([_result('业务键完整性',len(rows),len(rows)-checked),
                       _result('业务键重复记录',checked,checked-len(counts),
                               '按选定业务键统计，重复记录保留待核对')])
    grouped=[]
    if spec['group']:
        index=lookup[spec['group'][0]]
        categories=defaultdict(list)
        for row in rows:
            categories[value_key(row[index])].append(row)
        sorted_categories=sorted(categories.values(),key=len,reverse=True)
        for part in sorted_categories[:30]:
            group_value=part[0][index]
            grouped.append({'value':group_value,'rows':len(part),
                            'missing_required':{name:sum(missing(row[lookup[name]]) for row in part)
                                                for name in spec['required']}})
        if spec['expected']:
            expected={value_key(value) for value in spec['expected']}
            checks.append(_result('已登记类别覆盖',len(expected),len(expected-categories.keys())))
    if spec['time']:
        checks.extend(_series(rows,lookup,spec))
    if spec['label']:
        label_index=lookup[spec['label'][0]]
        checks.append(_result('标注完整性',len(rows),sum(missing(row[label_index]) for row in rows)))
        if spec['key']:
            labels=defaultdict(set)
            for row in rows:
                key=tuple(row[lookup[name]] for name in spec['key'])
                if all(not missing(value) for value in key) and not missing(row[label_index]):
                    labels[tuple(map(value_key,key))].add(value_key(row[label_index]))
            checks.append(_result('同一记录的标签冲突',len(labels),sum(len(value)>1 for value in labels.values())))
    if spec['split'] and spec['entity']:
        splits=defaultdict(set)
        for row in rows:
            key=tuple(row[lookup[name]] for name in spec['entity'])
            split=row[lookup[spec['split'][0]]]
            if all(not missing(value) for value in key) and not missing(split):
                splits[tuple(map(value_key,key))].add(value_key(split))
        checks.extend([_result('划分字段完整性',len(rows),sum(
            any(missing(row[lookup[name]]) for name in [*spec['split'],*spec['entity']]) for row in rows)),
            _result('按对象检查跨集合重叠',len(splits),sum(len(value)>1 for value in splits.values()))])
    checks.extend(_specific(rule,rows,lookup) for rule in spec['checks'])
    if not spec['grain']:
        checks.append(_result('记录粒度',0,0,'尚未说明一条记录代表什么'))
    if not spec['key']:
        checks.append(_result('业务键检查',0,0,'尚未指定业务键，无法核对记录唯一性'))
    if not any(rule['op']=='compare' and rule['relation']=='eq' and rule['basis'] for rule in spec['checks']):
        checks.append(_result('参考值一致性',0,0,'尚未登记可比较的参考字段和依据'))
    if spec['purpose'] in ('analysis','evaluation'):
        checks.append(_result('目标总体代表性',0,0,'需要可核对的总体范围、抽样信息或外部参照'))
    if spec['purpose'] in ('training','evaluation') and not (spec['split'] and spec['entity']):
        checks.append(_result('评估独立性',0,0,'需要明确划分列与对象标识，才能检查跨集合重叠'))
    if spec['modality'] in ('media','mixed'):
        checks.append(_result('素材内容或标注质量',0,0,'当前以清单字段为证据；素材内容需专用解析或人工复核'))
    return {'rows':len(rows),'columns':len(columns),'profile':profile,'checks':checks,'duplicates':exact,
            'groups':grouped,'group_count':len(categories) if spec['group'] else 0,'join_coverage':coverage,
            'status':'attention' if any(item['failed'] for item in checks) else
                     'limited' if not rows or any(item['status']=='unverified' for item in checks) else 'checked'}


def typical_bounds(values):
    """Report a robust screening interval, leaving each observed value untouched."""
    numeric=[value for value in values if number(value)]
    if len(numeric)<8:
        return None
    center=median(numeric)
    dispersion=median(abs(value-center) for value in numeric)
    if dispersion:
        return center-3.5*dispersion/0.67448975,center+3.5*dispersion/0.67448975
    return None
