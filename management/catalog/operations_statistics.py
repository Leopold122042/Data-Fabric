"""Published count summaries on the built-in clinical operations demo source."""

from contextlib import closing
import sqlite3

from execution.security.output_policy import field_classification
from management.catalog.field_library import FieldLibrary
from management.catalog.sources import SQLiteSource
from platform_core.healthcare_scenarios import APPLICATION_ID, CAMPUSES, SOURCE_FILE, SOURCE_ID, TABLES
from platform_core.storage import DomainError


OPERATIONS_RECIPES = {
    'SVC-CLINICAL-FOLLOWUP-STATS': {
        'name': '慢病随访进度统计',
        'service_category': '医疗运营统计',
        'description': '按院区、慢病随访项目和完成状态统计服务记录，可核对已完成和待回访数量。',
        'source_table': 'chronic_followup',
        'date_field': '随访日期',
        'category_field': '服务项目',
        'status_field': '随访状态',
        'filter_param': 'program',
        'filter_field': '服务项目',
        'category_values': ('高血压随访', '糖尿病随访'),
        'status_values': ('已完成', '待回访'),
        'filter_values': ('高血压随访', '糖尿病随访'),
        'fixed_filters': {},
        'method_steps': (
            '按随访日期和项目筛选慢病随访登记。',
            '按院区、服务项目和完成状态统计服务记录。',
        ),
        'example': '统计 2026 年 9 月高血压随访进度，按院区看已完成和待回访记录。',
    },
    'SVC-CLINICAL-COHORT-STATS': {
        'name': '科研队列入组分层统计',
        'service_category': '科研统计',
        'description': '按院区和年龄段汇总符合纳入条件的科研登记，支持按课题代码和入组日期筛选。',
        'source_table': 'research_cohort',
        'date_field': '入组日期',
        'category_field': '年龄段',
        'status_field': '入组状态',
        'filter_param': 'project_code',
        'filter_field': '课题代码',
        'category_values': ('40—49岁', '50—59岁', '60—69岁'),
        'status_values': ('符合纳入',),
        'filter_values': (),
        'fixed_filters': {'入组状态': '符合纳入'},
        'method_steps': (
            '按入组日期和课题代码筛选科研队列登记，保留符合纳入条件的记录。',
            '按院区和年龄段统计入组记录。',
        ),
        'example': '统计 2026 年 9 月课题 RSP-2026-MET-09 的科研入组，按院区和年龄段汇总。',
    },
    'SVC-CLINICAL-IMAGING-TIMING': {
        'name': '影像报告签发时效统计',
        'service_category': '医疗运营统计',
        'description': '按院区和检查类型比较报告当日签发、次日签发、超过次日的检查记录数。',
        'source_table': 'imaging_turnaround',
        'date_field': '检查日期',
        'category_field': '检查类型',
        'status_field': '签发时段',
        'filter_param': 'modality',
        'filter_field': '检查类型',
        'category_values': ('CT', 'MR', '超声'),
        'status_values': ('当日签发', '次日签发', '超过次日'),
        'filter_values': ('CT', 'MR', '超声'),
        'fixed_filters': {},
        'method_steps': (
            '按检查日期和检查类型筛选影像报告签发登记。',
            '按院区、检查类型和签发时段统计检查记录。',
        ),
        'example': '统计 2026 年 9 月 CT 报告签发时效，按院区比较当日、次日和超过次日的检查数。',
    },
    'SVC-CLINICAL-LAB-QUALITY': {
        'name': '检验报告核验状态统计',
        'service_category': '医疗运营统计',
        'description': '按院区、检验类别和状态统计报告登记，区分已核验、复核中和未登记状态。',
        'source_table': 'laboratory_reports',
        'date_field': '报告日期',
        'category_field': '检验类别',
        'status_field': '报告状态',
        'filter_param': 'lab_category',
        'filter_field': '检验类别',
        'category_values': ('血常规', '生化', '凝血'),
        'status_values': ('已核验', '复核中', '未登记'),
        'filter_values': ('血常规', '生化', '凝血'),
        'fixed_filters': {},
        'method_steps': (
            '按报告日期和检验类别筛选检验报告质量登记。',
            '按院区、检验类别和核验状态统计报告记录，空白状态归入未登记。',
        ),
        'example': '统计 2026 年 9 月生化检验报告核验状态，按院区区分已核验和复核中记录。',
    },
}

def dimension_filters(recipe):
    fields = {'campus': ('院区', CAMPUSES)}
    if recipe['category_field'] == '年龄段':
        fields['age_band'] = ('年龄段', recipe['category_values'])
    return fields


_ACTOR = 'demo-platform'


def _source_fields(store, service_id):
    if store.environment != 'demo':
        raise DomainError('此类统计仅支持本地合成业务协同数据', 403)
    recipe = OPERATIONS_RECIPES.get(service_id)
    if recipe is None:
        raise DomainError('未登记该统计服务', 409)
    registration = store.get('source', SOURCE_ID) or {}
    table_name = recipe['source_table']
    if (registration.get('connector') != 'sqlite'
            or str(registration.get('path', '')).replace('\\', '/') != SOURCE_FILE
            or table_name in (registration.get('hidden_tables') or ())):
        raise DomainError('本地合成业务源绑定已变化，请重新审核统计服务', 409)
    objects = [item for item in store.list('object')
               if item.get('source_id') == SOURCE_ID and item.get('table') == table_name
               and item.get('status') == 'active']
    tables = [item for item in objects if item.get('kind') == 'table' and item['name'] == table_name]
    if len(tables) != 1:
        raise DomainError('统计服务的来源表尚未登记或已变化', 409)
    table = tables[0]
    structure = table.get('structure') or {}
    if (structure.get('remote_binding') or structure.get('physical_name', table_name) != table_name
            or tuple(structure.get('columns', ())) != TABLES[table_name][1]):
        raise DomainError('统计服务的来源表结构已变化', 409)

    names = {'院区', recipe['date_field'], recipe['category_field'], recipe['status_field'],
             recipe['filter_field'], *recipe['fixed_filters']}
    fields = [item for item in objects if item.get('kind') == 'field' and item['parent_id'] == table['id']
              and item['name'] in names and field_classification(item) in ('internal', 'public')
              and str((item.get('structure') or {}).get('type', '')).upper() == 'TEXT']
    if len(fields) != len(names) or {item['name'] for item in fields} != names:
        raise DomainError('统计服务所需字段的结构或分类已变化', 409)
    return table['id'], fields


def operations_source_ids(store, service_id):
    """Resolve only the registered, reviewed source table used by this recipe."""
    table_id, fields = _source_fields(store, service_id)
    confirmed = FieldLibrary(store).confirmed()
    if any(field['id'] not in confirmed for field in fields):
        raise DomainError('来源字段定义需先核对，才能运行统计服务', 409)
    return [table_id]


def _confirm_seed_fields(store, fields):
    """Record the seeded meanings on fresh demo catalogs before publishing the recipe."""
    library = FieldLibrary(store)
    for field in fields:
        definition = store.get('field_definition', field['id'])
        if (definition is None or definition['version'] != 1 or definition.get('status') != 'draft'
                or definition.get('definition') or not field.get('meaning')):
            continue
        edited = library.save(field['id'], {
            'expected_version': definition['version'],
            'definition': field['meaning'],
            'basis': '本地合成业务协同数据固定结构及登记含义',
        }, _ACTOR)
        library.save(field['id'], {'expected_version': edited['version'],
            'confirmation_note': '核对内置合成业务协同数据列及统计用途'}, _ACTOR, confirm=True)


def register_operations_services(runtime):
    """Publish reviewed built-in recipes once, preserving subsequent lifecycle changes."""
    from execution.service_tools import tool_descriptor

    catalog = runtime.management.catalog
    store = catalog.store
    if store.environment != 'demo':
        return
    try:
        path = catalog.sources.resolve_path(SOURCE_FILE)
        with closing(SQLiteSource(path).connection()) as source:
            if source.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                return
    except (DomainError, OSError, sqlite3.Error):
        return

    for service_id, recipe in OPERATIONS_RECIPES.items():
        with store.atomic():
            existing = store.get('service', service_id)
            if existing and existing.get('handler_id') != service_id:
                continue
            descriptor = tool_descriptor(service_id)
            schema = descriptor['parameters']
            labels = {'start_date': '开始日期', 'end_date': '结束日期',
                      recipe['filter_param']: recipe['filter_field'], 'age_min': '年龄左边界', 'age_max': '年龄右边界',
                      **{key: field for key, (field, _) in dimension_filters(recipe).items()}}
            params = [{'k': name, 'label': labels[name], 'type': 'string',
                       'req': name in schema['required']} for name in schema['properties']]
            if existing:
                old_keys = set((existing.get('input_schema') or {}).get('properties', {}))
                builtin_keys = {'start_date', 'end_date', recipe['filter_param']}
                if (builtin_keys <= old_keys <= set(schema['properties'])
                        and existing.get('input_schema') != schema):
                    store.save('service', service_id, {**existing, 'params': params, 'input_schema': schema},
                               existing['version'], _ACTOR, '补充内置统计服务的分层筛选参数')
                continue
            try:
                _, fields = _source_fields(store, service_id)
                _confirm_seed_fields(store, fields)
                source_ids = operations_source_ids(store, service_id)
            except DomainError:
                continue
            store.save('service', service_id, {
                'name': recipe['name'], 'desc': recipe['description'], 'description': recipe['description'],
                'handler_id': service_id, 'source_objects': source_ids,
                'service_type': 'metric', 'mode': 'regular', 'lifecycle': 'published',
                'visibility': 'internal', 'provider': _ACTOR,
                'purpose': recipe['name'], 'output': '分组计数', 'audience': '有来源数据表权限的工作台用户',
                'conditions': '先确认统计范围和流程，再执行汇总',
                'source_scope': '本地合成临床业务协同数据',
                'update_period': '按需读取',
                'quality_commitment': '仅交付已核验维度和实际分组计数',
                'restrictions': '按授权范围交付汇总统计',
                'metering': '记录方案、运行和交付凭证',
                'min_group_size': descriptor['min_group_size'],
                'params': params, 'input_schema': schema,
                'output_schema': {name: {'type': kind, 'classification': 'aggregate'}
                                  for name, kind in descriptor['columns'].items()},
                'tags': ['业务统计', '合成数据'],
            }, 0, _ACTOR, '登记本地合成业务协同统计服务')
