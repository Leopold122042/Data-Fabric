"""Reviewed, read-only tools made available to natural language query plans."""

import math
import sqlite3
from datetime import datetime

from contracts.execution.constraints import QUERY_MAX_ROWS
from management.catalog.openalex import DETAIL, SEARCH, SERVICES, STATS, TABLES, validate_params
from management.catalog.cohort_coverage import (COVERAGE_MIN_GROUP_SIZE, COVERAGE_NAME,
                                               COVERAGE_SERVICE, COVERAGE_SOURCE_FIELDS,
                                               HBA1C_DATASET_GRAIN, HBA1C_DATASET_NAME, HBA1C_DATASET_SERVICE)
from management.catalog.operations_statistics import OPERATIONS_RECIPES, dimension_filters
from platform_core.storage import DomainError


_WORK_COLUMNS = {
    'work_id': 'string',
    'title': 'string',
    'doi': 'string',
    'publication_date': 'string',
    'publication_year': 'integer',
    'work_type': 'string',
    'cited_by_count': 'integer',
    'source_title': 'string',
    'landing_page_url': 'string',
    'oa_status': 'string',
    'is_oa': 'boolean',
}
_AUTHOR_COLUMNS = {
    'author_id': 'string',
    'author_name': 'string',
    'orcid': 'string',
    'author_order': 'integer',
    'institution_id': 'string',
    'institution_name': 'string',
}
_COLUMNS = {
    SEARCH: _WORK_COLUMNS,
    DETAIL: {**_WORK_COLUMNS, **_AUTHOR_COLUMNS},
    STATS: {'publication_year': 'integer', 'work_count': 'integer', 'citation_count': 'integer'},
}
_DESCRIPTIONS = {
    SEARCH: '在 OpenAlex 当前同步快照中按原文标题或摘要关键词、年份、作者、机构、主题或开放获取状态检索文献。结果按发表日期倒序，可用 work_id 查询详情。',
    DETAIL: '按 OpenAlex 文献 ID 或 DOI 查询文献详情。每行包含文献、作者和署名机构，缺失的署名或机构字段留空。',
    STATS: '统计 OpenAlex 当前同步快照中各发表年份的文献数及引用次数之和。可指定发表年份。',
}
_PARAMETER_DETAILS = {
    'keyword': {'description': '原文标题或摘要中的关键词'},
    'publication_year': {'description': '只筛选指定的一个公历发表年份。按各年统计时省略。',
                         'minimum': 1000, 'maximum': 9999, 'x-unit': 'calendar_year'},
    'publication_year_start': {'description': '发表年份范围的开始年份，含当年。', 'minimum': 1000, 'maximum': 9999},
    'publication_year_end': {'description': '发表年份范围的结束年份，含当年。', 'minimum': 1000, 'maximum': 9999},
    'author': {'description': '作者姓名'},
    'institution': {'description': '作者机构名称'},
    'topic': {'description': '主题名称'},
    'open_access': {'description': 'true 只包含开放获取，false 只包含非开放获取'},
    'limit': {'description': '最多返回条数，默认 20', 'minimum': 1, 'maximum': 100},
    'identifier': {'description': 'OpenAlex 文献 ID 或 DOI，也可引用检索结果的 work_id'},
}
_PARAMETER_TYPES = {'string': 'string', 'int': 'integer', 'bool': 'boolean'}
_PUBLIC_COLUMNS = {
    **_WORK_COLUMNS,
    **_AUTHOR_COLUMNS,
    **_COLUMNS[STATS],
    'result_section': 'string',
}
_SCOPE = 'OpenAlex 当前同步快照'
_COLUMN_LABELS = {name: label for fields in reversed(list(TABLES.values()))
                  for name, (_, label) in fields.items()}


def coverage_descriptor():
    from execution.cohort_coverage import COVERAGE_COLUMNS, COVERAGE_COLUMN_LABELS

    return {
        'id': COVERAGE_SERVICE,
        'name': COVERAGE_NAME,
        'description': '从合成 HIS 诊断和 LIS 检验统计同一次就诊的检验覆盖率与数值分布。以就诊为分母，按同一就诊及患者核对。未匹配有效检验的就诊仍计入分母。只交付满足最小分组规则的汇总。',
        'method_steps': [
            '按诊断编码前缀和已选日期、科室筛选 HIS 就诊，确定入组范围。',
            '以就诊编号和患者编号核对同次 LIS 检验，按检验单号匹配项目。每次就诊取最新有效数值。',
            '保留未取得有效结果的入组就诊，以全部入组就诊数为分母计算检验覆盖率。',
            '按单位汇总中位数、四分位数及适用的数值区间，按去重患者数执行小样本保护。',
        ],
        'parameters': {
            'type': 'object', 'additionalProperties': False,
            'required': ['diagnosis_prefix', 'lab_code'],
            'properties': {
                'diagnosis_prefix': {'type': ['string', 'array'], 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 30, 'description': '诊断编码前缀，例如 2 型糖尿病为 E11。'},
                'lab_code': {'type': ['string', 'array'], 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 30, 'description': '一个检验编码或编码数组，如 ["WBC","HGB"]。多项目分别计算覆盖率和结果分布。'},
                'start_date': {'type': 'string', 'format': 'date', 'description': '可选，就诊起始日 YYYY-MM-DD，含当日。'},
                'end_date': {'type': 'string', 'format': 'date', 'description': '可选，就诊结束日 YYYY-MM-DD，含当日。'},
                'department': {'type': ['string', 'array'], 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 30, 'description': '可选，按所给就诊科室名称精确筛选。'},
            },
        },
        'columns': dict(COVERAGE_COLUMNS),
        'column_labels': dict(COVERAGE_COLUMN_LABELS),
        'output_mode': 'aggregate',
        'min_group_size': COVERAGE_MIN_GROUP_SIZE,
        'source_label': '本地合成 HIS 与 LIS 数据',
    }


def hba1c_dataset_descriptor():
    from execution.cohort_coverage import HBA1C_DATASET_COLUMNS, HBA1C_DATASET_LABELS

    supported = {'start_date': '起始就诊日期', 'end_date': '结束就诊日期', 'department': '就诊科室'}
    standard = coverage_descriptor()['parameters']['properties']
    return {
        'id': HBA1C_DATASET_SERVICE, 'name': HBA1C_DATASET_NAME,
        'description': '从本地合成 HIS 与 LIS 生成 2 型糖尿病就诊及同次 HbA1c 检验的行级数据集，保留没有有效结果的就诊。',
        'method_steps': [
            '以 HIS 中诊断编码前缀 E11 的就诊为范围，可按就诊日期和科室筛选。',
            '同时核对就诊编号与患者编号，按检验单号匹配 HbA1c，取同次就诊最新有效数值。',
            '保留每次入组就诊。没有有效结果时，结果数值与单位留空。',
        ],
        'parameters': {'type': 'object', 'additionalProperties': False, 'required': [],
                       'properties': {key: standard[key] for key in supported}},
        'columns': dict(HBA1C_DATASET_COLUMNS), 'column_labels': dict(HBA1C_DATASET_LABELS),
        'output_mode': 'object', 'min_group_size': 0, 'source_label': '本地合成 HIS 与 LIS 数据',
        'dataset_builtin': {
            'grain': HBA1C_DATASET_GRAIN, 'max_rows': QUERY_MAX_ROWS,
            'columns': [{'name': name, 'label': HBA1C_DATASET_LABELS[name], 'type': dtype}
                        for name, dtype in HBA1C_DATASET_COLUMNS.items()],
            'parameters': [{'key': key, 'label': label, 'default': '',
                            'type': 'date' if key in ('start_date', 'end_date') else 'string'}
                           for key, label in supported.items()],
        },
    }


def hba1c_dataset_policy(store):
    from execution.security.output_policy import field_classification, field_type
    from management.catalog.cohort_coverage import coverage_source_ids

    source_ids = coverage_source_ids(store)
    descriptor = hba1c_dataset_descriptor()
    output_sources = {
        'admission_time': ('his', 'visit', 'admission_time', 'hba1c_admission_date_v1'),
        'dept': ('his', 'visit', 'dept', None),
        'has_result': ('lis', 'result', 'value_num', 'hba1c_result_presence_v1'),
        'value_num': ('lis', 'result', 'value_num', None),
        'unit': ('lis', 'result', 'unit', None),
    }
    fields = {(field.get('source_id'), field.get('table'), field.get('name')): field
              for field in store.list('object') if field.get('kind') == 'field'
              and field.get('parent_id') in source_ids and field.get('status') == 'active'}
    columns = {}
    for name, dtype in descriptor['columns'].items():
        source_id, table, field_name, transform = output_sources[name]
        field = fields.get((source_id, table, field_name))
        if field is None:
            raise DomainError('HbA1c 数据集字段已变化，请维护目录后再执行', 409)
        classification = field_classification(field)
        if (classification not in ('health', 'internal', 'public')
                or (name != 'dept' and classification != 'health')
                or field_type(field) != ('number' if name == 'has_result' else dtype)):
            raise DomainError('HbA1c 数据集字段分类或类型已变化，请维护目录后再执行', 409)
        source = {'id': field['id'], 'name': field_name, 'classification': classification,
                  'source_id': source_id, 'table': table}
        columns[name] = {'type': dtype, 'classification': classification, 'source_fields': [source]}
        if transform:
            columns[name]['transform'] = transform
    return {'version': 1, 'origin': 'catalog', 'columns': columns}


def operations_descriptor(service_id):
    from execution.operations_statistics import MIN_GROUP_SIZE, OPERATIONS_COLUMNS, OPERATIONS_COLUMN_LABELS

    recipe = OPERATIONS_RECIPES[service_id]
    field = recipe['filter_field']
    return {
        'id': service_id, 'name': recipe['name'], 'description': recipe['description'],
        'method_steps': list(recipe['method_steps']),
        'source_label': '临床业务协同合成数据',
        'parameters': {
            'type': 'object', 'additionalProperties': False, 'required': [],
            'properties': {
                'start_date': {'type': 'string', 'format': 'date', 'description': f'可选，{recipe["date_field"]}起始日 YYYY-MM-DD，含当日。'},
                'end_date': {'type': 'string', 'format': 'date', 'description': f'可选，{recipe["date_field"]}结束日 YYYY-MM-DD，含当日。'},
                **{key: {'type': 'string', 'title': label, 'enum': list(values)}
                   for key, (label, values) in dimension_filters(recipe).items()},
                **({'age_min': {'type': 'integer', 'title': '年龄左边界', 'minimum': 0, 'maximum': 130},
                    'age_max': {'type': 'integer', 'title': '年龄右边界', 'minimum': 0, 'maximum': 130}}
                   if recipe['category_field'] == '年龄段' else {}),
                recipe['filter_param']: {'type': 'string', 'description': f'可选，按{field}名称或编码精确筛选。',
                    **({'enum': list(recipe['filter_values'])} if recipe['filter_values'] and recipe['filter_param'] != 'program' else {})},
            },
        },
        'columns': dict(OPERATIONS_COLUMNS),
        'group_columns': ['campus', 'category', 'status'],
        'column_labels': {**OPERATIONS_COLUMN_LABELS, 'category': recipe['category_field'],
                          'status': recipe['status_field'], 'count': '记录数'},
        'output_mode': 'aggregate', 'min_group_size': MIN_GROUP_SIZE,
    }


def tool_descriptor(service_id):
    if not isinstance(service_id, str):
        return None
    if service_id == COVERAGE_SERVICE:
        return coverage_descriptor()
    if service_id == HBA1C_DATASET_SERVICE:
        return hba1c_dataset_descriptor()
    if service_id in OPERATIONS_RECIPES:
        return operations_descriptor(service_id)
    if service_id not in _COLUMNS:
        return None
    name, _, service_params, _ = SERVICES[service_id]
    properties = {}
    for param in service_params:
        key = param['k']
        kind = _PARAMETER_TYPES[param['type']]
        schema = {'type': kind, **_PARAMETER_DETAILS[key]}
        if kind == 'string':
            schema['maxLength'] = 300
            if param['req']:
                schema['minLength'] = 1
        properties[key] = schema
    return {
        'id': service_id,
        'name': name,
        'description': _DESCRIPTIONS[service_id],
        'parameters': {
            'type': 'object',
            'properties': properties,
            'required': [param['k'] for param in service_params if param['req']],
            'additionalProperties': False,
        },
        'columns': dict(_COLUMNS[service_id]),
        **({'group_columns': ['publication_year']} if service_id == STATS else {}),
        'column_labels': {name: _COLUMN_LABELS[name] for name in _COLUMNS[service_id]},
        'output_mode': 'object',
        'min_group_size': 0,
    }


def tool_source_fields(service_id):
    if service_id in (COVERAGE_SERVICE, HBA1C_DATASET_SERVICE):
        return COVERAGE_SOURCE_FIELDS
    return {('openalex', table): () for table in SERVICES[service_id][3]}


def validate_args(service_id, params, references=()):
    descriptor = tool_descriptor(service_id)
    if descriptor is None or not isinstance(params, dict):
        raise DomainError('工具或参数未登记')
    try:
        reference_names = () if references is None else tuple(references)
    except TypeError:
        raise DomainError('工具输入引用参数无效') from None
    schema = descriptor['parameters']
    allowed = schema['properties'].keys()
    if isinstance(references, str) or any(not isinstance(key, str) for key in reference_names):
        raise DomainError('工具输入引用参数无效')
    bound = set(reference_names)
    if len(bound) != len(reference_names) or bound & params.keys():
        raise DomainError('工具参数不能同时填写固定值和输入引用')
    if (params.keys() | bound) - allowed:
        raise DomainError('工具包含未登记的参数')
    missing = set(schema['required']) - (params.keys() | bound)
    if missing:
        raise DomainError('工具缺少必填参数：' + '、'.join(sorted(missing)))

    if service_id == COVERAGE_SERVICE:
        from execution.cohort_coverage import validate_coverage_params

        if bound:
            raise DomainError('就诊与检验统计参数应按本次研究条件直接指定')
        return validate_coverage_params(params)
    if service_id == HBA1C_DATASET_SERVICE:
        from execution.cohort_coverage import validate_hba1c_dataset_params

        if bound:
            raise DomainError('请直接指定 HbA1c 数据集的日期和科室')
        return validate_hba1c_dataset_params(params)
    if service_id in OPERATIONS_RECIPES:
        from execution.operations_statistics import validate_operations_params

        if bound:
            raise DomainError('请直接指定本次统计的参数')
        return validate_operations_params(service_id, params)

    # The only required parameter is the detail identifier. During plan
    # validation an upstream binding may stand in for its value. Resolved
    # values are validated normally again before any service dispatch.
    values = dict(params)
    if service_id == DETAIL and 'identifier' in bound:
        values['identifier'] = 'W1'
    normalized = validate_params(service_id, values)
    return {key: value for key, value in normalized.items() if key not in bound}


def tool_output_policy(columns, *, aggregate=False):
    if aggregate:
        from execution.operations_statistics import OPERATIONS_COLUMNS

        if columns == OPERATIONS_COLUMNS:
            return {
                'version': 1, 'origin': 'builtin:operations_statistics',
                'columns': {
                    name: ({'type': 'integer', 'classification': 'aggregate',
                            'transform': 'count', 'source_fields': []} if name == 'count' else
                           {'type': dtype, 'classification': 'internal',
                            'source_fields': [{'id': 'clinical_operations.' + name,
                                               'name': name, 'classification': 'internal'}]})
                    for name, dtype in columns.items()
                },
            }
        if columns != coverage_descriptor()['columns']:
            raise DomainError('科研覆盖率报告必须交付已审核的统计表结构')
        return {
            'version': 1, 'origin': 'builtin:cohort_coverage',
            'columns': {name: {'type': dtype, 'classification': 'aggregate',
                               'source_fields': []} for name, dtype in columns.items()},
        }
    if not isinstance(columns, dict) or not columns or any(
            name not in _PUBLIC_COLUMNS or _PUBLIC_COLUMNS[name] != dtype
            for name, dtype in columns.items()):
        raise DomainError('工具输出列或类型未登记')
    return {
        'version': 1,
        'origin': 'builtin:metadata',
        'columns': {
            name: {
                'type': dtype,
                'classification': 'public',
                'source_fields': [{'id': 'openalex.' + name, 'name': name, 'classification': 'public'}],
            }
            for name, dtype in columns.items()
        },
    }


def _public_cell(column, dtype, value):
    if value is None:
        return None
    if dtype == 'boolean':
        if type(value) is bool:
            return value
        if type(value) is int and value in (0, 1):
            return bool(value)
    elif dtype == 'string' and isinstance(value, str):
        return value
    elif dtype == 'integer' and type(value) is int:
        return value
    elif dtype == 'number' and (type(value) is int or type(value) is float and math.isfinite(value)):
        return value
    raise DomainError('OpenAlex 返回的列类型与工具契约不符：' + column, 502)


def _snapshot_timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.tzinfo is not None else None


def _detail_records(payload):
    paper = payload.get('paper')
    authors = payload.get('authors')
    if not isinstance(paper, dict) or not isinstance(authors, list) or any(
            not isinstance(author, dict) for author in authors):
        raise DomainError('OpenAlex 文献详情格式异常', 502)
    # Preserve a work even if its snapshot does not include any authorships.
    return [
        {**{key: paper.get(key) for key in _WORK_COLUMNS},
         **{key: author.get(key) for key in _AUTHOR_COLUMNS}}
        for author in (authors or [{}])
    ]


def invoke_tool(runtime, service_id, params, *, min_group_size=0):
    """Dispatch a pre-authorized service and expose only its reviewed tabular projection."""
    checked = validate_args(service_id, params)
    if service_id == COVERAGE_SERVICE:
        from execution.cohort_coverage import run_coverage

        return run_coverage(runtime, checked, min_group_size=max(COVERAGE_MIN_GROUP_SIZE, min_group_size))
    if service_id == HBA1C_DATASET_SERVICE:
        from execution.cohort_coverage import run_hba1c_dataset

        return run_hba1c_dataset(runtime, checked)
    if service_id in OPERATIONS_RECIPES:
        from execution.operations_statistics import run_operations

        return run_operations(runtime, service_id, checked, min_group_size=min_group_size)
    columns = _COLUMNS[service_id]
    store = runtime.management.store
    try:
        # Keep the checked handler binding fixed through dispatch. The local
        # OpenAlex adapter only reads its separate snapshot database.
        with store.atomic():
            service = store.get('service', service_id)
            if service is None or service.get('lifecycle') != 'published':
                raise DomainError('OpenAlex 服务尚未发布或已失效', 409)
            if service.get('handler_id') != service_id:
                raise DomainError('OpenAlex 服务绑定已变更', 403)
            snapshot = getattr(runtime, 'openalex', None)
            if snapshot is None:
                raise DomainError('OpenAlex 数据源暂不可用', 503)
            try:
                payload = runtime._dispatch(service_id, checked)
            except DomainError as exc:
                # The local detail adapter uses 404 specifically for an
                # identifier absent from its current snapshot.
                if service_id != DETAIL or exc.status != 404:
                    raise
                return {'columns': list(columns), 'rows': [], 'scope': _SCOPE,
                        'synced_at': _snapshot_timestamp(snapshot.status().get('last_success_at'))}
    except sqlite3.Error:
        raise DomainError('OpenAlex 数据源暂不可用，请稍后重试', 503) from None
    if not isinstance(payload, dict):
        raise DomainError('OpenAlex 返回格式异常', 502)
    records = _detail_records(payload) if service_id == DETAIL else payload.get('items')
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise DomainError('OpenAlex 返回记录格式异常', 502)
    return {
        'columns': list(columns),
        'rows': [[_public_cell(name, dtype, record.get(name)) for name, dtype in columns.items()]
                 for record in records],
        'scope': _SCOPE,
        'synced_at': _snapshot_timestamp(payload.get('synced_at')),
    }
