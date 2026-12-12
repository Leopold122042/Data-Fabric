"""Read-only aggregate recipes for the registered synthetic clinical operations source."""

import re
import sqlite3
import time
from contextlib import closing
from datetime import date

from management.catalog.operations_statistics import OPERATIONS_RECIPES, dimension_filters
from platform_core.healthcare_scenarios import APPLICATION_ID, CAMPUSES, SOURCE_FILE, SOURCE_ID
from platform_core.storage import DomainError


OPERATIONS_COLUMNS = {'campus': 'string', 'category': 'string', 'status': 'string', 'count': 'integer'}
OPERATIONS_COLUMN_LABELS = {'campus': '院区', 'category': '分类', 'status': '状态或时段', 'count': '记录数'}
MIN_GROUP_SIZE = 0


def validate_operations_params(service_id, params):
    recipe = OPERATIONS_RECIPES.get(service_id) if isinstance(service_id, str) else None
    if not recipe:
        raise DomainError('运营统计服务未登记', 404)
    filter_param = recipe['filter_param']
    dimensions = dimension_filters(recipe)
    age_keys = {'age_min', 'age_max'} if recipe['category_field'] == '年龄段' else set()
    if not isinstance(params, dict) or params.keys() - {'start_date', 'end_date', filter_param, *dimensions, *age_keys}:
        raise DomainError('运营统计包含未登记的参数')
    multi_keys = {'campus', recipe['filter_param']}
    lists = {key: value for key,value in params.items() if key in multi_keys and isinstance(value,list)}
    if lists:
        if any(not value or len(value)>30 for value in lists.values()):
            raise DomainError('请选择 1 至 30 个筛选值')
        checked = validate_operations_params(service_id, {key:(value[0] if key in lists else value) for key,value in params.items()})
        for key, items in lists.items():
            checked[key] = list(dict.fromkeys(validate_operations_params(service_id,{key:item})[key] for item in items))
        return checked
    normalized = {}
    for key in ('age_min', 'age_max'):
        if key in params:
            if type(params[key]) is not int or not 0 <= params[key] <= 130:
                raise DomainError('年龄边界须为 0 至 130 的整数')
            normalized[key] = params[key]
    if normalized.get('age_min', 0) > normalized.get('age_max', 999):
        raise DomainError('年龄右边界须大于或等于左边界')
    if age_keys.intersection(params):
        for band in recipe['category_values']:
            lower, upper = map(int, band.removesuffix('岁').split('—'))
            if (lower < params.get('age_min', 0) <= upper
                    or lower <= params.get('age_max', 130) < upper):
                raise DomainError('当前数据只保存十岁年龄组，无法精确拆分该范围。请完整包含年龄组，如 40 至 59 岁。')
    if age_keys.intersection(params) and 'age_band' in params:
        raise DomainError('请使用年龄范围或单个年龄段指定筛选条件')
    for key, (field, choices) in dimensions.items():
        if key in params:
            if params[key] not in choices:
                raise DomainError(f'{field}须选择' + '、'.join(choices))
            normalized[key] = params[key]
    for name, label in (('start_date', '开始日期'), ('end_date', '结束日期')):
        if name not in params:
            continue
        value = params[name]
        try:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                raise ValueError
            normalized[name] = date.fromisoformat(value).isoformat()
        except ValueError:
            raise DomainError(f'{label}须为有效的 YYYY-MM-DD 日期') from None
    if normalized.get('start_date', '') > normalized.get('end_date', '9999-12-31'):
        raise DomainError('开始日期须早于或等于结束日期')
    if filter_param in params:
        value = params[filter_param]
        value = value.strip() if isinstance(value, str) else ''
        if filter_param in ('project_code', 'modality'):
            value = value.upper()
        values = recipe['filter_values'] if filter_param != 'program' else ()
        valid = (1 <= len(value) <= 80 and value.isprintable()) if filter_param == 'program' else (
            value in values if values else bool(re.fullmatch(r'[A-Z0-9][A-Z0-9_-]{0,63}', value)))
        if not valid:
            field = recipe['filter_field']
            choices = '、'.join(values)
            raise DomainError(f'{field}须选择{choices}' if values else f'{field}须填写有效的名称或编号')
        normalized[filter_param] = value
    return normalized


def _registered_path(runtime, table):
    catalog = runtime.management.catalog
    source = catalog.store.get('source', SOURCE_ID) or {}
    path = source.get('path')
    if (catalog.store.environment != 'demo' or source.get('connector') != 'sqlite'
            or not isinstance(path, str) or path.replace('\\', '/') != SOURCE_FILE
            or catalog.source_removed(SOURCE_ID) or table in catalog.hidden_tables(SOURCE_ID)):
        raise DomainError('合成医疗运营数据源登记不可用，请检查目录', 409)
    try:
        return catalog.sources.resolve_path(SOURCE_FILE)
    except (DomainError, OSError):
        raise DomainError('本机合成医疗运营数据源不可用，请检查目录', 503) from None


def _quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _grouped_rows(db, recipe, params, minimum):
    table = recipe['source_table']
    by_campus = recipe.get('campus_field', '院区')
    category = recipe['category_field']
    status = recipe['status_field']
    day = recipe['date_field']
    filter_param = recipe['filter_param']
    filter_field = recipe['filter_field']
    fixed_filters = recipe.get('fixed_filters', {})
    if db.execute('SELECT type FROM sqlite_master WHERE name = ?', (table,)).fetchone() != ('table',):
        raise DomainError('运营统计源表已变更，请重新核对服务目录', 409)
    schema = {row[0] for row in db.execute('SELECT name FROM pragma_table_info(?)', (table,))}
    required = {by_campus, category, status, day, filter_field, *fixed_filters}
    if not required <= schema:
        raise DomainError('运营统计源表字段已变更，请重新核对服务目录', 409)

    status_expr = _quote(status)
    if table == 'laboratory_reports':
        status_expr = f"coalesce(nullif(trim({status_expr}), ''), '未登记')"
    dimensions = f'{_quote(by_campus)}, {_quote(category)}, {status_expr}'
    tests = [(f'{_quote(field)} = ?', value) for field, value in fixed_filters.items()]
    for name, expression in (
        ('start_date', f'date({_quote(day)}) >= ?'),
        ('end_date', f'date({_quote(day)}) <= ?'),
        (filter_param, f'{_quote(filter_field)} = ?'),
    ):
        if name in params:
            tests.append((expression, params[name]))
    for key, (field, _) in dimension_filters(recipe).items():
        if key in params:
            tests.append((f'{_quote(field)} = ?', params[key]))
    if 'age_min' in params or 'age_max' in params:
        bands = [band for band in recipe['category_values']
                 if int(band.split('—')[0]) >= params.get('age_min', 0)
                 and int(band.split('—')[1].removesuffix('岁')) <= params.get('age_max', 999)]
        if not bands:
            return []
        tests.append((f'{_quote(category)} IN (' + ','.join('?' for _ in bands) + ')', bands))
 
    tests = [(expression.replace('= ?', 'IN (' + ','.join('?' for _ in value) + ')') if isinstance(value,list) and expression.endswith('= ?') else expression, value) for expression,value in tests]
    predicates = ' WHERE ' + ' AND '.join(expr for expr, _ in tests) if tests else ''
    bound = [item for _, value in tests for item in (value if isinstance(value, list) else [value])]
    # Return only the approved dimensions and counts meeting the grant minimum.
    return db.execute(
        f'SELECT {dimensions}, COUNT(*) FROM {_quote(table)}{predicates} '
        'GROUP BY 1, 2, 3 HAVING COUNT(*) >= ? ORDER BY 1, 2, 3',
        (*bound, minimum),
    ).fetchall()


def run_operations(runtime, service_id, params, *, min_group_size):
    checked = validate_operations_params(service_id, params)
    recipe = OPERATIONS_RECIPES[service_id]
    source_path = _registered_path(runtime, recipe['source_table'])
    from execution.aggregate_worker import compute
    return compute('operations', [source_path], checked, min_group_size, service_id)


def compute_operations(source_path, service_id, checked, min_group_size):
    recipe = OPERATIONS_RECIPES[service_id]
    deadline = time.monotonic() + 6
    try:
        with closing(sqlite3.connect(source_path.as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
            db.execute('PRAGMA query_only = ON')
            db.execute('PRAGMA trusted_schema = OFF')
            if db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                raise DomainError('运营统计仅能使用已核验的合成医疗业务数据源', 409)
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            rows = _grouped_rows(db, recipe, checked, max(MIN_GROUP_SIZE, min_group_size))
    except sqlite3.Error:
        raise DomainError('合成医疗运营数据读取失败，请检查数据源', 503) from None

    if any(campus not in CAMPUSES or category not in recipe['category_values'] or status not in recipe['status_values']
           for campus, category, status, _ in rows):
        raise DomainError('统计分组值与已审核的目录范围不一致，请核对数据源', 409)
    return {'columns': list(OPERATIONS_COLUMNS), 'rows': [list(row) for row in rows],
            'scope': '合成医疗运营数据', 'synced_at': None}
