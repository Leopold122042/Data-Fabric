"""Output rules compiled from trusted definitions, never from returned data.

Unknown columns and classifications are denied. Content patterns are an extra
check, not a substitute for the source classification and projection lineage.
"""
import re
import unicodedata

from contracts.execution.constraints import COMPLETE_DATASET_NOTICE


def normalized(value):
    return unicodedata.normalize('NFKC', str(value)).casefold().strip()


IDENTIFIER_NAMES = {
    'patientid', 'recordid', 'personid', 'pid', 'name', 'patientname', 'fullname',
    'phone', 'telephone', 'mobile', 'email', 'idcard', 'identitynumber',
    '身份证', '身份证号', '姓名', '患者姓名', '手机号', '联系电话', '地址',
}
HEALTH_NAMES = {
    'diagnosis', 'diagnosisname', 'diagnosiscode', 'diagnoses', 'medicalrecord',
    'chiefcomplaint', 'presentillnesshistory', 'physicalexam', 'treatmentplan',
    '诊断', '诊断名称', '诊断编码', '病历', '病史', '检验结果', '健康信息',
}
CLASSIFICATIONS = {
    'public': 'public', '公开': 'public', '公开数据': 'public', 'l1': 'public',
    'internal': 'internal', '内部': 'internal', '内部数据': 'internal', 'l2': 'internal',
    'aggregate': 'aggregate', '汇总': 'aggregate',
    'pseudonymized': 'pseudonymized',
    'identifier': 'identifier', '个人标识': 'identifier', '个人信息': 'identifier',
    'health': 'health', '健康信息': 'health', '医疗健康信息': 'health',
    'sensitive': 'sensitive', '敏感': 'sensitive', '敏感数据': 'sensitive',
    'l3': 'sensitive', 'l4': 'sensitive',
}
CONTENT_PATTERNS = (
    re.compile(r'(?<!\d)(?:\+?86[\s-]?)?1[3-9](?:[\s-]?\d){9}(?!\d)'),
    re.compile(r'(?<!\d)\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dxX](?!\w)'),
    re.compile(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}'),
    re.compile(r'(?:姓名|身份证号?|手机号|诊断|病史|病历|检验结果)\s*[:：=]'),
    re.compile(r'\b(?:patient\s*name|diagnosis|medical\s*history)\s*[:=]', re.I),
)
METADATA_VALUES = {
    'notice': {
        '按实际记录汇总', '部分分组未满足输出条件', '部分分组可能未满足输出条件',
        '本地对象级结果',
        '源库实时读取','使用已授权的上一完整版本',
        COMPLETE_DATASET_NOTICE,
    },
    'fixture': {'新建虚构样例；仅用于本地演示'},
}


def supported_identifier(name):
    return name in ('patient_id', 'name')


def name_classification(name):
    key = re.sub(r'[\W_]+', '', normalized(name))
    if key in IDENTIFIER_NAMES:
        return 'identifier'
    if key in HEALTH_NAMES:
        return 'health'
    return None


def field_classification(field):
    """A known sensitive name cannot be downgraded by an annotation."""
    return name_classification(field.get('name', '')) or CLASSIFICATIONS.get(
        normalized(field.get('classification', '')), 'unknown')


def infer_catalog_classification(field):
    """Infer only classifications supported by a clear name or clinical context."""
    named=name_classification(field.get('name',''))
    if named:
        return named, '字段名规则：'+str(field.get('name',''))
    name=normalized(field.get('name',''))
    meaning=' '.join(str(field.get(key,'') or '') for key in ('meaning','semantic_baseline')).casefold()
    manual_basis=str(field.get('classification_basis') or '').startswith('人工确认')
    if name in {'dept','department','科室','科室名称'}:
        if manual_basis:
            existing=CLASSIFICATIONS.get(normalized(field.get('classification','')),'unknown')
            if existing!='unknown':return existing,'沿用人工确认的字段分类'
        table_context=normalized(field.get('table',''))
        if any(token in meaning or token in table_context for token in
                ('病历','文书','dossier','就诊','诊疗','住院','病区','临床','clinical visit','visit')):
            return 'health','字段名为科室，所属表明确指向病历或就诊记录'
        if any(token in meaning for token in ('就诊','诊疗','住院','病区','临床','clinical visit')):
            return 'health','字段含义明确指向患者就诊科室'
        return 'unknown',None
    existing=CLASSIFICATIONS.get(normalized(field.get('classification','')), 'unknown')
    if existing!='unknown':
        return existing, '沿用目录中已登记的字段分类'
    context=' '.join(str(field.get(key,'') or '') for key in
        ('name','meaning','domain','table')).casefold()
    clinical_source=str(field.get('source_id','')).casefold() in {'his','lis','pacs','emr','iot','src-clinical-operations'}
    if clinical_source or any(token in context for token in (
            '诊断','病历','病史','疾病','检验','治疗','手术','体征','影像',
            'diagnos','medical','health','vital','patient','visit')):
        return 'health', '字段名称/含义或所属医疗数据源表明其为健康信息'
    return 'unknown', None


def expression_fields(expression):
    """Keep all source fields, including branches, when following a mapping."""
    if not isinstance(expression, dict):
        return set()
    result = {expression['field']} if 'field' in expression else set()
    for value in expression.values():
        if isinstance(value, dict):
            result.update(expression_fields(value))
        elif isinstance(value, list):
            for item in value:
                result.update(expression_fields(item))
    return result


def field_type(field):
    dtype = normalized(field.get('structure', {}).get('type', ''))
    if 'int' in dtype:
        return 'integer'
    if any(t in dtype for t in ('real', 'double', 'float', 'decimal', 'numeric')):
        return 'number'
    if 'bool' in dtype:
        return 'boolean'
    return 'string'


def medical_output_policy():
    """The fixed fictional adapter emits buckets, never raw health records."""
    return {
        'version': 1, 'origin': 'builtin:medical',
        'columns': {
            'age_group': {'type': 'string', 'classification': 'aggregate',
                          'transform': 'age_band', 'allowed_values': ['30—39岁', '40—49岁', '50—59岁'], 'source_fields': []},
            'category': {'type': 'string', 'classification': 'aggregate',
                         'transform': 'category_bucket', 'allowed_values': ['类别甲', '类别乙'], 'source_fields': []},
            'count': {'type': 'integer', 'classification': 'aggregate', 'transform': 'count', 'source_fields': []},
        },
    }


def metadata_output_policy():
    """Allow only the reviewed metadata adapter's counts and structure names."""
    columns = {}
    for name, dtype in (('source', 'string'), ('source_name', 'string'), ('table_count', 'integer')):
        columns[name] = {
            'type': dtype, 'classification': 'public',
            'source_fields': [{'id': 'metadata.' + name, 'name': name, 'classification': 'public'}],
        }
    return {'version': 1, 'origin': 'builtin:metadata', 'columns': columns}


def view_output_policy(view, fields_by_id):
    """Compile the same names as the query executor and retain projection lineage.

    Grouping does not declassify health or identifier columns. Only the generated
    COUNT column is aggregate output; unclassified grouping keys remain denied.
    """
    projections = view.get('projections', {})
    selected = view.get('group_by', []) if view['output_mode'] == 'aggregate' else view.get('output_fields', view['fields'])
    pseudonymize = set(view.get('pseudonymize_fields', []))
    names = ['patient_token' if fid in pseudonymize else
             projections[fid]['name'] if fid in projections else fields_by_id[fid]['name']
             for fid in selected]
    names = [name if names.count(name) == 1 else name + '_' + str(i) for i, name in enumerate(names)]
    if view['output_mode'] == 'aggregate':
        names = ['count_group' if name == 'count' else name for name in names]
    columns = {}
    for fid, name in zip(selected, names):
        source_ids = expression_fields(projections[fid]['expression']) if fid in projections else {fid}
        sources = [fields_by_id[oid] for oid in sorted(source_ids)]
        classifications = {field_classification(f) for f in sources}
        classification = next((c for c in ('identifier', 'health', 'sensitive', 'unknown', 'internal', 'public') if c in classifications), 'unknown')
        if fid in pseudonymize:
            columns[name] = {
                'type': 'string', 'classification': 'pseudonymized',
                'transform': 'hmac_sha256_v1',
                'source_fields': [{'id': f['id'], 'name': f['name'], 'classification': field_classification(f)} for f in sources],
            }
            continue
        columns[name] = {
            'type': field_type(sources[0]) if len(sources) == 1 and fid not in projections else 'scalar',
            'classification': classification,
            'source_fields': [{'id': f['id'], 'name': f['name'], 'classification': field_classification(f)} for f in sources],
        }
    if view['output_mode'] == 'aggregate':
        columns['count'] = {'type': 'integer', 'classification': 'aggregate', 'transform': 'count', 'source_fields': []}
        calculation = view.get('calculation') or {}
        if calculation.get('kind') == 'analysis':
            for index,item in enumerate(calculation['measures'],1):
                field = fields_by_id[item['field']]
                columns[f'metric_{index}'] = {
                    'type': 'integer' if item['op']=='count_distinct' else 'number',
                    'classification': 'aggregate', 'transform': 'analysis_'+item['op'],
                    'source_fields': [{'id':field['id'], 'name':field['name'],
                                       'classification':field_classification(field)}],
                }
    policy={'version': 1, 'origin': 'catalog', 'columns': columns}
    from platform_core.units import annotate
    annotate(policy,policy,fields_by_id)
    return policy


def policy_for(plan):
    policy = plan.get('output_policy')
    # Existing fixed medical plans may predate the policy field. No fallback is
    # allowed for arbitrary services, queries, or user-supplied result metadata.
    if policy is None and plan.get('scenario') == 'medical':
        policy = medical_output_policy()
    return policy


def _safe_content(value):
    if not isinstance(value, str):
        return True
    value = normalized(value)
    return not any(pattern.search(value) for pattern in CONTENT_PATTERNS)


def _reviewed_clinical_transform(output_name, rule, source):
    projection = (output_name, rule.get('type'), source.get('source_id'), source.get('table'), source.get('name'))
    return ((rule.get('transform') == 'hba1c_result_presence_v1'
             and projection == ('has_result', 'boolean', 'lis', 'result', 'value_num'))
            or (rule.get('transform') == 'hba1c_admission_date_v1'
                and projection == ('admission_time', 'string', 'his', 'visit', 'admission_time')))


def output_authorization_requirements(plan):
    """Return exact health and identity fields requiring explicit authorization."""
    policy = policy_for(plan)
    if not isinstance(policy, dict) or policy.get('origin') != 'catalog':
        return {'health':{},'identifier':{}}
    columns = policy.get('columns')
    if not isinstance(columns, dict):
        return None
    health={};identifiers={}
    for output_name, rule in columns.items():
        if not isinstance(rule, dict):
            return None
        classification = CLASSIFICATIONS.get(normalized(rule.get('classification', '')), 'unknown')
        if classification in ('public','internal','aggregate','pseudonymized'):
            continue
        sources = rule.get('source_fields')
        if (not isinstance(sources, list) or len(sources) != 1
                or not isinstance(sources[0], dict)):
            return None
        source = sources[0]
        if not ((not rule.get('transform') and output_name == source.get('name'))
                or (classification == 'health' and _reviewed_clinical_transform(output_name, rule, source))):
            return None
        field_id = source.get('id')
        if not isinstance(field_id, str) or not field_id:
            return None
        requirement={'field_id':field_id,'field_name':source['name'],
                     'output_name':output_name,'type':rule.get('type')}
        if (classification=='identifier' and supported_identifier(output_name)
                and field_classification(source)=='identifier'
                and rule.get('type') in ('string','integer')):
            identifiers[field_id]=requirement
        elif (classification=='health' and output_name!='patient_id'
              and name_classification(output_name)!='identifier'
              and field_classification(source)=='health'
              and rule.get('type') in ('string','integer','number','boolean')):
            if output_name!='admission_time' and name_classification(output_name)=='identifier':return None
            health[field_id]=requirement
        else:
            return None
    return {'health':health,'identifier':identifiers}


def health_output_requirements(plan):
    """Return only health fields; reject identifier-bearing plans for legacy callers."""
    requirements=output_authorization_requirements(plan)
    if requirements is None or requirements['identifier']:
        return None
    return requirements['health']


def identifier_output_requirements(plan):
    requirements=output_authorization_requirements(plan)
    return None if requirements is None else requirements['identifier']


def _safe_column(name, rule, origin, authorized_health_fields=(), authorized_identifier_fields=()):
    if not isinstance(rule, dict):
        return False
    classification = CLASSIFICATIONS.get(normalized(rule.get('classification', '')), 'unknown')
    sources = rule.get('source_fields')
    if not isinstance(sources, list) or any(not isinstance(source, dict) for source in sources):
        return False
    if classification=='identifier':
        return (origin=='catalog' and supported_identifier(name) and rule.get('type') in ('string','integer')
                and rule.get('transform') is None and len(sources)==1
                and sources[0].get('id') in authorized_identifier_fields
                and sources[0].get('name')==name
                and field_classification(sources[0])=='identifier')
    if name_classification(name)=='identifier':return False
    if classification == 'pseudonymized':
        return (origin == 'catalog' and name == 'patient_token'
                and rule.get('type') == 'string'
                and rule.get('transform') == 'hmac_sha256_v1'
                and len(sources) == 1
                and field_classification(sources[0]) == 'identifier')
    if classification == 'aggregate':
        transform = rule.get('transform')
        if transform == 'count':
            return name == 'count' and rule.get('type') == 'integer'
        if origin == 'catalog' and re.fullmatch(r'metric_[1-6]',name) and len(sources)==1:
            source = field_classification(sources[0])
            if transform == 'analysis_count_distinct':
                return source in ('public','internal','health','identifier') and rule.get('type')=='integer'
            if transform in ('analysis_avg','analysis_sum','analysis_min','analysis_max'):
                return source in ('public','internal','health') and rule.get('type')=='number'
        return (origin == 'builtin:medical' and transform in ('age_band', 'category_bucket')
                and bool(rule.get('allowed_values')) and rule.get('type') == 'string')
    if classification == 'health':
        if origin != 'catalog' or not isinstance(authorized_health_fields, (set, frozenset, list, tuple)):
            return False
        return (len(sources) == 1
                and isinstance(sources[0].get('id'), str)
                and sources[0]['id'] in authorized_health_fields
                and field_classification(sources[0]) == 'health'
                and ((name == sources[0].get('name') and rule.get('transform') is None)
                     or _reviewed_clinical_transform(name, rule, sources[0]))
                and rule.get('type') in ('string', 'integer', 'number', 'boolean'))
    if classification not in ('public', 'internal') or not sources:
        return False
    return all(field_classification(source) in ('public', 'internal') for source in sources)


def sensitive_output_allowed(result, plan, authorized_health_fields=(), allow_health_plan=False,
                             authorized_identifier_fields=()):
    policy = policy_for(plan)
    if not isinstance(policy, dict) or policy.get('version') != 1:
        return False
    origin = policy.get('origin')
    coverage = origin == 'builtin:cohort_coverage'
    if coverage:
        from execution.service_tools import coverage_descriptor, tool_output_policy

        if policy != tool_output_policy(coverage_descriptor()['columns'], aggregate=True):
            return False
    elif origin == 'builtin:operations_statistics':
        from execution.operations_statistics import OPERATIONS_COLUMNS
        from execution.service_tools import tool_output_policy

        if policy != tool_output_policy(OPERATIONS_COLUMNS, aggregate=True):
            return False
    elif origin not in ('catalog', 'builtin:medical', 'builtin:metadata'):
        return False
    rules = policy.get('columns')
    if not isinstance(result, dict) or not isinstance(rules, dict):
        return False
    columns, rows = result.get('columns'), result.get('rows')
    if not isinstance(columns, list) or not columns or any(not isinstance(c, str) for c in columns):
        return False
    if len(set(columns)) != len(columns) or set(columns) != set(rules):
        return False
    if not isinstance(rows, list) or any(not isinstance(row, list) or len(row) != len(columns) for row in rows):
        return False
    if allow_health_plan and rows:
        return False  # Plan compilation may inspect schema only; it never permits data rows.
    if allow_health_plan:
        requirements = output_authorization_requirements({'output_policy': policy})
        if requirements is None:
            return False
        authorized_health_fields = set(requirements['health'])
        authorized_identifier_fields = set(requirements['identifier'])
    if not coverage and not all(_safe_column(name, rules[name], origin, authorized_health_fields,
                            authorized_identifier_fields) for name in columns):
        return False
    # Additional result keys are delivered too, so they need the same boundary.
    for key in set(result) - {'columns', 'rows'}:
        if key=='units' and origin=='catalog' and policy.get('units') and result[key]==policy['units']:
            continue
        if key not in METADATA_VALUES or not isinstance(result[key],str) or result[key] not in METADATA_VALUES[key]:
            return False
    for row in rows:
        for name, value in zip(columns, row):
            rule = rules[name]
            if isinstance(value, (dict, list, tuple, set)):
                return False  # Nested values require a separately reviewed schema.
            if value is None:
                continue  # Completeness is independently checked by the quality gate.
            dtype = rule.get('type')
            valid = (dtype == 'string' and isinstance(value, str)
                     or dtype == 'integer' and type(value) is int
                     or dtype == 'number' and type(value) in (int, float)
                     or dtype == 'boolean' and type(value) is bool
                     or dtype == 'scalar' and type(value) in (str, int, float, bool))
            if rule.get('classification') == 'pseudonymized':
                valid = dtype == 'string' and isinstance(value, str) and re.fullmatch(r'pt_[0-9a-f]{64}', value) is not None
            if not valid or not _safe_content(value):
                return False
            if 'allowed_values' in rule and value not in rule['allowed_values']:
                return False
    return True
