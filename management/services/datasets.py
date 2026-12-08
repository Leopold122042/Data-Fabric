"""Reviewed, reusable dataset queries backed by the normal execution engine."""

import re

from sqlglot import exp, parse_one

from execution.security.output_policy import field_classification, field_type
from management.catalog.field_library import FieldLibrary
from management.intake.professional import professional_shape
from platform_core.access import can_read_management, require_table_scope
from platform_core.storage import DomainError


def _text(body, name, label, maximum):
    value = body.get(name)
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise DomainError(f'请填写{label}（1 至 {maximum} 字）')
    return value.strip()


def _bindings(store, shape):
    definitions = FieldLibrary(store).confirmed()
    return {field_id: [store.require('object', field_id)['version'], definitions[field_id]['version']]
            for field_id in shape['fields']}


def _simple_conditions(tree):
    def flatten(term):
        if isinstance(term, exp.Paren):
            yield from flatten(term.this)
        elif isinstance(term, exp.And):
            yield from flatten(term.this)
            yield from flatten(term.expression)
        else:
            yield term

    return list(flatten(tree.args['where'].this))


def _parameters(store, shape):
    tree = parse_one(shape['sql'], read='duckdb')
    operators = {exp.EQ: '=', exp.GTE: '>=', exp.LTE: '<=', exp.GT: '>', exp.LT: '<'}
    terms = _simple_conditions(tree)
    definitions = FieldLibrary(store).confirmed()
    if len(terms) != len(shape['filters']):
        return []
    params = []
    for index, (term, condition) in enumerate(zip(terms, shape['filters'])):
        if (type(term) not in operators or not isinstance(term.this, exp.Column)
                or not isinstance(term.expression, (exp.Literal, exp.Neg))):
            continue
        field = store.require('object', condition['field'])
        if field_classification(field) not in ('public', 'internal'):
            continue
        if field_type(field) not in ('string', 'integer', 'number', 'date', 'datetime'):
            continue
        params.append({'key': f'p{index + 1}', 'label': definitions[field['id']]['label'] + ' ' + condition['op'],
                       'default': condition['value'], 'index': index,
                       'numeric': isinstance(term.expression, exp.Neg) or not term.expression.is_string})
    return params


def dataset_metadata(shape, store, *, name, grain, service=None):
    definitions = FieldLibrary(store).confirmed()
    by_id = {table['id']: table for table in shape['tables']}
    columns = [{'name': field['name'], 'label': definitions[field['id']]['label'],
                'definition': definitions[field['id']].get('definition', ''),
                'type': field_type(field), 'source': by_id[field['parent_id']]['source_id'] + '.' + field['table']}
               for field in shape['output_fields']]
    return {'id': service['id'] if service else None, 'version': service['version'] if service else None,
            'name': name, 'grain': grain, 'max_rows': shape['max_rows'], 'columns': columns,
            'sources': [table['source_id'] + '.' + table['table'] for table in shape['tables']],
            'joins': shape.get('join_path', []),
            'filters': [{'field': definitions[item['field']]['label'], 'op': item['op'],
                         'value': (item['value'] if field_classification(store.require('object', item['field']))
                                   in ('public', 'internal') else '受控条件')}
                        for item in shape['filters']],
            'missing_values': '保留空值。多表查询按计划中显示的关联方式组合。'}


def save_dataset_service(runtime, body, principal, *, sql=None, seed_id=None):
    if not isinstance(body, dict):
        raise DomainError('请填写数据集服务定义')
    store = runtime.management.store
    name = _text(body, 'name', '服务名称', 100)
    description = _text(body, 'description', '服务说明', 800)
    grain = _text(body, 'grain', '数据粒度', 180)
    adjustable = body.get('adjustable', False)
    if type(adjustable) is not bool:
        raise DomainError('请选择筛选条件是否可调整')
    with store.atomic():
        old = None
        if service_id := body.get('id'):
            if (not isinstance(service_id, str) or len(service_id)>100
                    or type(body.get('expected_version')) is not int or body['expected_version']<1):
                raise DomainError('请刷新数据集服务后再编辑')
            old = store.require('service', service_id)
            if not old.get('dataset_definition') or not can_read_management(runtime, 'service', old, principal):
                raise DomainError('无权编辑这项数据集服务', 403)
        shape = professional_shape(sql if sql is not None else body.get('sql'), store, complete_dataset=True)
        require_table_scope(principal, shape['tables'])
        runtime.execution.queries.sources({
            'field_versions': {field_id: store.require('object', field_id)['version'] for field_id in shape['fields']},
            'mapping_versions': {}, 'joins': shape['joins'], 'join_validation': 'catalog' if shape['joins'] else None,
        },verify_only=True)
        if any(field_classification(store.require('object', item['field'])) == 'identifier'
               for item in shape['filters']):
            raise DomainError('共享数据集服务的固定条件不能包含个人标识，请改用研究时间范围或业务条件', 403)
        info = dataset_metadata(shape, store, name=name, grain=grain)
        definition = {'sql': shape['sql'], 'grain': grain, 'adjustable': adjustable,
                      'columns': info['columns'], 'bindings': _bindings(store, shape),
                      'parameters': _parameters(store, shape) if adjustable else []}
        if adjustable and not definition['parameters']:
            raise DomainError('当前方案没有可复用的普通等值或范围条件')
        record = {
            'name': name, 'description': description, 'desc': description, 'service_type': 'query',
            'mode': 'regular', 'visibility': 'internal', 'provider': (old or {}).get('provider', principal['id']),
            'purpose': '按已确认取数方案交付科研数据集', 'output': '科研数据集',
            'audience': '具备本服务来源表访问权限的工作台用户', 'conditions': grain,
            'source_scope': '、'.join(info['sources']), 'source_objects': [table['id'] for table in shape['tables']],
            'update_period': '调用时读取来源', 'quality_commitment': '保留空值，超出交付预算时提示调整范围',
            'restrictions': '按当前账户、字段分类和用途执行与交付', 'metering': '记录服务、方案和交付版本',
            'input_schema': {'type': 'object'}, 'output_schema': {'type': 'object'},
            'sample_input': {}, 'dataset_definition': definition,
        }
        if old:
            record.update(id=old['id'], expected_version=body.get('expected_version'))
        elif seed_id:
            record['id']=seed_id
        return runtime.management.services.save(record, principal['id'], dataset=True)


def check_dataset_definition(store, service):
    definition = service['dataset_definition']
    shape = professional_shape(definition['sql'], store, complete_dataset=True)
    if ([table['id'] for table in shape['tables']] != service.get('source_objects')
            or _bindings(store, shape) != definition['bindings']):
        raise DomainError('数据集引用的字段或来源版本已变化，请维护服务并重新发布', 409)
    return shape


def dataset_service_shape(runtime, service, principal, supplied):
    store = runtime.management.store
    if service.get('lifecycle') != 'published' or not can_read_management(runtime, 'service', service, principal):
        raise DomainError('当前账户无法调用这项数据集服务，或服务已经下架', 403)
    shape = check_dataset_definition(store, service)
    require_table_scope(principal, shape['tables'])
    parameters = {item['key']: item for item in service['dataset_definition']['parameters']}
    if not isinstance(supplied, dict) or set(supplied) - set(parameters):
        raise DomainError('数据集服务包含未登记的筛选参数')
    if not supplied:
        return shape
    tree = parse_one(shape['sql'], read='duckdb')
    terms = _simple_conditions(tree)
    for key, value in supplied.items():
        param = parameters[key]
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 300:
            raise DomainError(f'请填写{param["label"]}的有效值')
        term = terms[param['index']]
        if param['numeric']:
            if not re.fullmatch(r'-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?', value.strip()):
                raise DomainError(f'{param["label"]}需要数字')
            literal = parse_one(value.strip(), read='duckdb')
        else:
            literal = exp.Literal.string(value.strip())
        term.set('expression', literal)
    return professional_shape(tree.sql(dialect='duckdb'), store, complete_dataset=True)
