"""Versioned, reproducible cleaning of an already authorized query delivery."""

import hashlib
import hmac
from collections import Counter
from dataclasses import dataclass

from contracts.execution.cleaning import OPERATIONS, normalize_cleaning
from execution.delivery import digest
from execution.query.cleaning import Cleaning, SQL_TYPES
from execution.security.output_policy import field_classification, policy_for
from platform_core.access import level_for, project_result, require_action
from platform_core.storage import DomainError


VERSION = 1
SAMPLE_SIZE = 8


def can_clean(plan, result, principal):
    columns = result.get('columns', [])
    rules = (policy_for(plan) or {}).get('columns') or {}
    return (level_for(principal) >= 2 and plan['output_mode'] == 'object' and not result.get('suppressed')
            and bool(result.get('rows')) and not result.get('calculation') and 'result_section' not in columns
            and set(columns) == set(rules))


def missing(value):
    return value is None or isinstance(value, str) and not value.strip()


def operations_for(field):
    dtype = field['structure']['type']
    classification = field_classification(field)
    operations = ['missing_report']
    if dtype in ('BIGINT', 'DOUBLE') and classification != 'identifier':
        operations.append('flag_outliers')
    if classification not in ('public', 'internal', 'health') or dtype not in SQL_TYPES.values():
        return operations
    operations.extend(['drop_missing', 'fill_missing'])
    if dtype == 'VARCHAR':
        operations.extend(['trim', 'date_iso'])
    if dtype == 'DOUBLE':
        operations.append('scale')
    return operations


@dataclass
class CleaningInput:
    runtime: object
    flow: dict
    plan: dict
    delivery: dict
    result: dict
    principal: dict

    @property
    def store(self):
        return self.runtime.execution.store

    def fields(self):
        types = {**SQL_TYPES, 'scalar':'SCALAR'}
        rules = policy_for(self.plan)['columns']
        fields = {}
        for name in self.result['columns']:
            rule = rules[name]
            classification = field_classification(rule)
            if rule.get('transform'):
                classification = 'pseudonymized'
            fields[name] = {'name':name, 'classification':classification,
                            'structure':{'type':types.get(rule['type'], 'SCALAR')}}
        return fields

    def bindings(self):
        catalog = self.runtime.management.store
        rules = policy_for(self.plan)['columns']
        bindings = {}
        for name in self.result['columns']:
            rule = rules[name]
            if not rule.get('source_fields'):
                bindings[name] = None
                continue
            sources = []
            for source in rule['source_fields']:
                obj = catalog.get('object', source['id'])
                if obj is None or obj.get('status') != 'active':
                    break
                definition = catalog.get('field_definition', obj['id'])
                sources.append({'id':obj['id'],'version':obj['version'],
                                'definition_version':(definition or {}).get('version')})
            bindings[name] = digest([sources, rule]) if len(sources) == len(rule['source_fields']) else None
        return bindings


def cleaning_input(runtime, flow_id, delivery_id, principal):
    from execution.result_downloads import read_active_delivery
    from platform_core.access import can_read_management

    require_action(principal, 'delivery.read')
    flow = runtime.management.store.require('intake_flow', flow_id)
    demand = runtime.management.store.require('demand', flow['demand_id'])
    if not can_read_management(runtime, 'demand', demand, principal):
        raise DomainError('无权清洗这次查询', 403)
    plan, delivery, grant = read_active_delivery(runtime, flow, delivery_id, principal)
    result = project_result(delivery['result'], principal, grant['min_group_size'],
                            calculation=(plan.get('execution_policy') or {}).get('calculation'))
    if not can_clean(plan, result, principal):
        raise DomainError('请从当前账号可查看的明细结果进入数据清洗', 403)
    return CleaningInput(runtime, flow, plan, delivery, result, principal)


def normalize_options(body, fields):
    if not isinstance(body, dict):
        raise DomainError('请提交有效的清洗规则')
    deduplicate = body.get('deduplicate', False)
    if type(deduplicate) is not bool:
        raise DomainError('请选择是否按全部输出列去重')
    rules = normalize_cleaning(body.get('rules', []), fields)
    if not rules and not deduplicate:
        raise DomainError('请添加一项清洗规则或选择整行去重')
    if any(rule['op'] not in operations_for(fields[rule['field']]) for rule in rules):
        raise DomainError('该字段类型或分类不支持所选清洗规则', 403)
    return {'rules':rules, 'deduplicate':deduplicate}


def transform(values, field, rule):
    import duckdb
    from execution.security.output_policy import field_type

    compiler = Cleaning([rule], [rule['field']], {rule['field']:field})
    parameters = []
    expression = compiler.expression(rule['field'], 'item', parameters)
    dtype = SQL_TYPES[field_type(field)]
    if rule['op'] == 'fill_missing':
        values = [None if missing(value) else value for value in values]
    with duckdb.connect(':memory:', config={'enable_external_access':False,'threads':1,'memory_limit':'128MB'}) as db:
        return [row[0] for row in db.execute(
            f'SELECT {expression} FROM UNNEST(CAST(? AS {dtype}[])) WITH ORDINALITY AS v(item, position) ORDER BY position',
            [*parameters, values]).fetchall()]


def compute(context, options, *, prepare=None):
    result = context.result
    columns = result['columns']
    original = result['rows']
    source_rows = context.delivery['result']['rows']
    fields = context.fields()
    indexed = [(i, row[:]) for i, row in enumerate(original)]
    reports = []
    audit = []
    removed = {}
    marked = set()
    changed = set()
    changed_columns = set()
    if prepare:
        changes=Counter()
        for row_index,column,value,operation in prepare(indexed):
            row=indexed[row_index][1]
            if row[column]!=value:
                row[column]=value
                changed.add(row_index)
                changed_columns.add((row_index,column))
                changes[columns[column],operation]+=1
                audit.append({'row':row_index+1,'field':columns[column],'action':operation})
        reports.extend({'field':field,'op':'repair','label':operation,'affected':count}
                       for (field,operation),count in changes.items())
    for rule in options['rules']:
        field, operation = rule['field'], rule['op']
        column = columns.index(field)
        affected = []
        values = [row[column] for _, row in indexed]
        if operation == 'drop_missing':
            affected = [index for (index, _), value in zip(indexed, values) if missing(value)]
            removed.update((index, '删除缺失行') for index in affected)
            indexed = [(index, row) for index, row in indexed if index not in removed]
        elif operation == 'missing_report':
            affected = [index for (index, _), value in zip(indexed, values) if missing(value)]
            marked.update(affected)
        elif operation == 'flag_outliers':
            affected = [index for (index, _), value in zip(indexed, values)
                        if type(value) in (int, float) and not rule['min'] <= value <= rule['max']]
            marked.update(affected)
        else:
            new_values = transform(values, fields[field], rule) if values else []
            for (index, row), old_value, new_value in zip(indexed, values, new_values):
                if old_value != new_value:
                    row[column] = new_value
                    affected.append(index)
                    changed_columns.add((index,column))
            changed.update(affected)
        label = OPERATIONS[operation][0]
        reports.append({'field':field, 'op':operation, 'label':label, 'affected':len(affected)})
        audit.extend({'row':index+1, 'field':field, 'action':label} for index in affected)
    duplicates = 0
    if options['deduplicate']:
        unique = {}
        for index, row in indexed:
            key = tuple(row)
            if key in unique:
                duplicates += 1
                removed[index] = '整行重复'
                audit.append({'row':index+1, 'field':None, 'action':'整行去重'})
            else:
                unique[key] = (index, row)
        indexed = list(unique.values())
    rows = [row for _, row in indexed]
    # Keep masked identifiers as seen by the account. Validate changed cells against
    # the original unprojected schema and grant before returning or downloading.
    validated = [source_rows[index][:] for index, _ in indexed]
    for (index, row), raw in zip(indexed, validated):
        for column in range(len(columns)):
            if (index,column) in changed_columns:
                raw[column] = row[column]
    grant = context.store.require('grant', context.delivery['grant_id'])
    context.runtime.execution.delivery.require_checks({**context.delivery['result'],'rows':validated}, context.plan, grant)
    surviving = dict(indexed)
    samples = [{'row':i+1, 'before':original[i], 'after':surviving.get(i),
                'action':removed.get(i, '修改' if i in changed else '标记')}
               for i in sorted(changed | removed.keys() | marked)[:SAMPLE_SIZE]]
    report = {'input_rows':len(original), 'output_rows':len(rows), 'deleted_missing':len(removed)-duplicates,
              'deduplicated_rows':duplicates, 'changed_rows':len(changed), 'flagged_rows':len(marked),
              'columns':[{'name':name,'missing_before':sum(missing(row[i]) for row in original),
                          'missing_after':sum(missing(row[i]) for row in rows)} for i,name in enumerate(columns)],
              'rules':reports, 'samples':samples, 'audit':audit}
    return {**result,'rows':rows}, report


def preview_token(context, options, result):
    data = digest([VERSION, context.principal['id'], level_for(context.principal),
                   context.delivery['id'], context.delivery['receipt']['result_digest'], options, digest(result)])
    return hmac.new(context.runtime.execution.delivery.key, data.encode(), hashlib.sha256).hexdigest()


def describe(context):
    bindings = context.bindings()
    names = set(bindings)
    templates = []
    for item in context.store.list('cleaning_template'):
        if item['actor'] != context.principal['id']:
            continue
        compatible = ((not item['options']['deduplicate'] or item['bindings'].keys() == names)
                      and all(bindings.get(name) == fingerprint for name, fingerprint in item['bindings'].items()))
        templates.append({**item, 'applicable':compatible})
    products = [{'id':item['id'],'created_at':item['updated_at'],'output_rows':item['output_rows']}
                for item in context.store.list('cleaning_product')
                if item['actor'] == context.principal['id'] and item['delivery_id'] == context.delivery['id']]
    return {'fields':[{'name':name,'type':field['structure']['type'],'operations':operations_for(field)}
                      for name,field in context.fields().items()],
            'templates':templates, 'products':products,
            'can_save_template':any(value is not None for value in bindings.values())}


def options_for(context, body):
    if not isinstance(body, dict):
        raise DomainError('请提交有效的清洗参数')
    if template_id := body.get('template_id'):
        if not isinstance(template_id, str) or len(template_id) > 80:
            raise DomainError('清洗方案编号无效')
        template = next((item for item in describe(context)['templates'] if item['id'] == template_id), None)
        if not template or not template['applicable']:
            raise DomainError('清洗方案与本次字段或版本不匹配，请重新选择规则', 409)
        return normalize_options(template['options'], context.fields())
    return normalize_options(body, context.fields())


def subset(result):
    return {'columns':result['columns'],'rows':result['rows'][:SAMPLE_SIZE]}


def public_report(report):
    return {key:value for key,value in report.items() if key != 'audit'}


def preview(context, body):
    options = options_for(context, body)
    result, report = compute(context, options)
    return {'preview_token':preview_token(context, options, result), 'options':options,
            'report':public_report(report), 'sample':subset(result)}


def apply(context, body):
    if not isinstance(body, dict) or body.get('confirmed') is not True:
        raise DomainError('请先预览并确认清洗影响', 409)
    options = options_for(context, body)
    result, report = compute(context, options)
    token = preview_token(context, options, result)
    supplied = body.get('preview_token')
    if not isinstance(supplied, str) or not hmac.compare_digest(token, supplied):
        raise DomainError('结果或规则已变化，请重新预览再确认', 409)
    name = body.get('template_name', '')
    if not isinstance(name, str) or len(name.strip()) > 80:
        raise DomainError('清洗方案名称最多 80 个字符')
    name = name.strip()
    actor = context.principal['id']
    product_id = 'CLEAN-' + token[:28]
    saved = None
    with context.store.atomic():
        if name:
            bindings = context.bindings()
            scope = set(bindings) if options['deduplicate'] else {rule['field'] for rule in options['rules']}
            if any(not bindings.get(field) for field in scope):
                raise DomainError('所选结果列没有可追溯的字段版本，可清洗本次结果。请去掉方案名称后再确认。', 409)
            selected = {field:bindings[field] for field in scope}
            template_id = 'CT-' + digest([actor, name, options, selected])[:28]
            saved = context.store.get('cleaning_template', template_id) or context.store.save('cleaning_template',template_id,
                {'actor':actor,'name':name,'options':options,'bindings':selected},0,actor,'保存可复用的清洗规则')
        existing = context.store.get('cleaning_product', product_id)
        if not existing:
            context.store.save('cleaning_product',product_id,{
                'actor':actor, 'account_level':level_for(context.principal), 'flow_id':context.flow['id'],
                'delivery_id':context.delivery['id'], 'source_digest':context.delivery['receipt']['result_digest'],
                'options':options, 'cleaning_version':VERSION, 'result_digest':digest(result),
                'output_rows':len(result['rows']),
            },0,actor,'确认清洗结果及原交付版本')
    return {'id':product_id, 'report':public_report(report), 'sample':subset(result), 'template':saved['id'] if saved else None}


def read_product(context, product_id):
    product = context.store.require('cleaning_product', product_id)
    if (product['actor'] != context.principal['id'] or product['account_level'] != level_for(context.principal)
            or product['flow_id'] != context.flow['id'] or product['delivery_id'] != context.delivery['id']):
        raise DomainError('当前账户无权读取这份清洗结果', 403)
    if (product['source_digest'] != context.delivery['receipt']['result_digest'] or product['cleaning_version'] != VERSION):
        raise DomainError('清洗结果版本已变化，请从原结果重新生成', 410)
    result, report = compute(context, normalize_options(product['options'], context.fields()))
    if digest(result) != product['result_digest']:
        raise DomainError('清洗结果完整性复核未通过，请重新生成', 409)
    return product, result, report
