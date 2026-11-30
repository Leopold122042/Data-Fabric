"""Resolve diagnosis scopes separately from how a source counts them."""

import re
import unicodedata

from platform_core.storage import DomainError
from management.intake.calculations import DIABETES_SCOPES


DIAGNOSIS_SCOPE_KEY = 'filter.diagnosis_scope'
# Vocabulary entries supply code scopes only. Every entry uses the same
# catalog lookup, count compiler and execution path.
COLD = ('普通感冒（J00）', 'J00', None)
UPPER_RESPIRATORY = ('急性上呼吸道感染组（J00–J06）', 'J00', 'J07')
DIABETES = tuple((label, start, end) for _, label, start, end in DIABETES_SCOPES)
DIAGNOSIS_TERMS = {
    '感冒': (COLD, UPPER_RESPIRATORY),
    '普通感冒': (COLD,),
    '急性鼻咽炎': (COLD,),
    '上感': (UPPER_RESPIRATORY,),
    '上呼吸道感染': (UPPER_RESPIRATORY,),
    '急性上呼吸道感染': (UPPER_RESPIRATORY,),
    '糖尿病': DIABETES,
    '2型糖尿病': (DIABETES[1],),
    '二型糖尿病': (DIABETES[1],),
    '1型糖尿病': (DIABETES[2],),
    '一型糖尿病': (DIABETES[2],),
    '原发性高血压': (('原发性高血压（I10）', 'I10', None),),
}

ICD_CATEGORY = r'[A-Z][0-9]{2}'
ICD_CODE = rf'{ICD_CATEGORY}(?:\.[0-9A-Z]{{1,5}})?'
RECORD_MEASURE = r'(?:诊断)?记录(?:总?数|(?:有)?(?:多少|几)条?)'


def diagnosis_fields(table):
    fields = {field['name']: field for field in table['fields'] if field['status'] == 'confirmed'}
    code = next((field for name, field in fields.items()
                 if name == 'icd10_code' or (name == 'diagnosis_code' and
                    (table['source'] == 'his' or re.search(r'ICD[\s‑-]*10', field.get('definition', ''), re.I)))), None)
    name = next((fields[key] for key in ('diagnosis_name', 'icd10_label') if key in fields), None)
    return code, name


def model_diagnosis_scopes(text):
    """Provide reference labels even when other filters require model planning."""
    compact = unicodedata.normalize('NFKC', text).replace(' ', '')
    terms = re.findall('|'.join(sorted(DIAGNOSIS_TERMS, key=len, reverse=True)), compact)
    return {term: [scope[0] for scope in DIAGNOSIS_TERMS[term]] for term in terms}


def explicit_scope(term):
    code = re.sub(r'^ICD[-‑]?10[:：]?', '', term, flags=re.I).upper()
    interval = re.fullmatch(rf'({ICD_CATEGORY})[-‐‑‒–—−~至]({ICD_CATEGORY})', code)
    if interval:
        low, high = interval.groups()
        if low[0] != high[0] or low > high or high[1:] == '99':
            return ()
        following = f'{high[0]}{int(high[1:])+1:02d}'
        return ((f'ICD-10 {low}–{high}', low, following),)
    if re.fullmatch(ICD_CODE, code):
        return ((f'ICD-10 {code}', code, None),)
    named = re.fullmatch(r'(?:诊断(?:名称)?(?:为|等于)|名称为)[“"「]([^”"」]{1,80})[”"」]', term)
    if named:
        return ((f'诊断名称等于「{named[1]}」', None, named[1]),)
    return ()


def diagnosis_request(text, query_verbs, people_measure, people_total):
    normal = unicodedata.normalize('NFKC', text).strip().rstrip('?。!？')
    # Keep names quoted by the user literal, including spaces.
    compact = re.sub(r'([“"「][^”"」]+[”"」])|\s+', lambda match: match[1] or '', normal)
    source = r'(?:(模拟HIS|HIS|Doris)(?:中的|里的|的|中)?)?'
    term = (r'(?P<term>.+?)')
    match = re.fullmatch(rf'{query_verbs}{source}(?:患有|患|得了?)?{term}的?'
                         rf'(?P<measure>{RECORD_MEASURE}|(?:(?:患者|病人|人群|人)的?)?{people_measure})',
                         compact, re.I)
    if not match:
        match = re.fullmatch(rf'{query_verbs}{source}(?P<measure>{people_total})(?:患有|患|得了?){term}',
                             compact, re.I)
    if not match:
        return None
    term = match['term']
    scopes = DIAGNOSIS_TERMS.get(term) or explicit_scope(term)
    if not scopes:
        return None
    selected_source = {'his': 'his', '模拟his': 'his', 'doris': 'doris-nju'}.get((match[1] or '').casefold())
    selection = 'count' if re.fullmatch(RECORD_MEASURE, match['measure']) else 'count_people'
    return selected_source, selection, scopes


def diagnosis_count_choices(request, catalog, validate):
    source, selection, scopes = request
    measure = '去重患者人数' if selection == 'count_people' else '诊断记录数'
    tables = sorted(catalog, key=lambda table: (not table.get('connected'), table['name']))
    options = []
    problems = set()
    for table in tables:
        if source and table['source'] != source:
            continue
        code_field, name_field = diagnosis_fields(table)
        for label, code, upper_or_name in scopes:
            field = code_field if code else name_field
            if field is None:
                continue
            ref = f'{table["name"]}.{field["name"]}'
            if code and upper_or_name:
                predicates = [('>=', code), ('<', upper_or_name)]
            elif code:
                predicates = [('=' if '.' in code else 'prefix', code)]
            else:
                predicates = [('=', upper_or_name)]
            if (table['source'], table['name']) == ('his', 'visit'):
                dataset = '模拟 HIS 就诊数据'
            else:
                dataset = f'{table.get("source_label") or table["source"]} · {table.get("label") or table["name"]}'
            description = f'{label} · {dataset}'
            intent = {'selection': selection, 'entity': table['name'],
                      'summary': f'在{description}范围内统计{measure}。',
                      'outputs': [], 'order_by': [], 'limit': 1, 'questions': [],
                      'filters': [{'field': ref, 'op': op, 'value': value} for op, value in predicates]}
            try:
                validate(intent)
            except DomainError as exc:
                problems.add(str(exc))
                continue
            if not table.get('connected'):
                description += '（暂未连接）'
            options.append({'id': f'diagnosis-{len(options)}', 'label': description,
                            'recommended': not options, 'intent': intent})
    question = f'请选择本次{measure}使用的诊断范围和数据集。'
    guidance = ('已匹配到目录中的诊断字段。统计结果对应所选数据集和诊断范围。' if options else
                next(iter(problems)) if len(problems) == 1 else '当前账户可用目录缺少支持这项统计的诊断字段或人员关联。')
    return {'summary': f'统计{measure}', 'questions': [question],
            'question_keys': [DIAGNOSIS_SCOPE_KEY], 'guidance': guidance}, options
