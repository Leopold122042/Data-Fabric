"""Build a query revision from the user's exact catalog selections."""
from datetime import date, datetime
from math import isfinite
import re

from contracts.execution.constraints import ANALYSIS_MEASURES
from contracts.execution.filters import OPERATORS, filter_values
from execution.security.output_policy import supported_identifier, field_type, name_classification
from management.intake.calculations import SUMMARY_SCOPES
from management.intake.field_references import person_name_field, person_name_recommendation
from platform_core.storage import DomainError


EDITABLE_STATES = {
    'waiting_manual_spec_confirmation', 'awaiting_plan_confirmation', 'query_completed', 'query_failed',
}


def editable(flow):
    if (flow['state'] not in EDITABLE_STATES or (flow.get('candidate_query') or {}).get('fixed')
            or (flow.get('dataset_service') or {}).get('id') or flow.get('custom_service')):
        return False
    if flow.get('query_mode')=='assistant_service':
        return bool(service_steps(flow))
    return (flow.get('query_mode')=='semantic' and bool(flow.get('professional_preview'))
            and isinstance(flow.get('semantic_intent'), dict))


def service_steps(flow):
    return ((flow.get('draft') or {}).get('execution_constraints') or {}).get('service_steps', [])


def service_editor(flow, tools):
    indexed = {tool['id']:tool for tool in tools}
    steps = []
    for item in service_steps(flow):
        tool = indexed[item['service_id']]
        labels = tool.get('column_labels',{})
        parameters = tool['parameters']
        steps.append({
            'id':item['id'], 'label':tool['name'], 'params':item['params'],
            'bindings':list(item['inputs']),
            'properties':parameters['properties'], 'required':parameters['required'],
            'outputs':item['outputs'],
            'columns':[{'name':name,'label':labels.get(name,name)} for name in tool['columns']],
            'fixed_outputs':tool.get('output_mode')=='aggregate' or bool(tool.get('dataset_builtin')),
        })
    return {'kind':'service','version':flow['version'],'steps':steps}


def revised_service_steps(flow, body):
    from execution.service_chain import validate_service_steps

    steps = body.get('steps')
    original = service_steps(flow)
    if set(body)!={'expected_version','steps'} or not isinstance(steps,list) or len(steps)!=len(original):
        raise DomainError('请为当前方案的每项服务提交参数和返回字段')
    updated = []
    for item, current in zip(steps,original):
        if not isinstance(item,dict) or set(item)!={'id','params','outputs'} or item['id']!=current['id']:
            raise DomainError('服务步骤与当前方案不一致')
        updated.append({**current,'params':item['params'],'outputs':item['outputs']})
    return validate_service_steps(updated)


def fields_for(catalog, shape):
    calculation = shape.get('calculation') or {}
    scope = SUMMARY_SCOPES.get(calculation.get('kind'))
    scope_fields = {item['field'] for item in shape['filters']} if scope else set()
    return {
        field['id']: {
            **field, 'table': table['name'], 'table_label': table['label'],
            'source_label': table.get('source_label') or table['source'],
            'connected': table['connected'],
            'value_type': field_type({'structure': {'type': field['type']}}),
            'options': scope if field['id'] in scope_fields else None,
            'returnable': (field['classification'] in ('public', 'internal', 'health', 'identifier')
                           and (name_classification(field['name']) != 'identifier'
                                or supported_identifier(field['name']))),
        }
        for table in catalog for field in table['fields'] if field['status'] == 'confirmed'
    }


def editor(flow, catalog):
    shape = flow['professional_preview']
    calculation = shape.get('calculation') or {}
    fields = fields_for(catalog, shape)
    filters = [{
        **item, 'recommended': person_name_recommendation(
            catalog, item['field'], item['value'], flow['request_text'].split('\n',1)[0])
        if item['op'] == '=' else None,
    } for item in shape['filters']]
    kind = calculation.get('kind', 'records')
    equality_fields = {item['field'] for item in filters if item['op']=='='}
    name_owner = next((table for table in catalog if any(
        field['id'] in equality_fields and person_name_field(table,field) for field in table['fields'])),None)
    return {
        'kind': kind, 'version': flow['version'], 'base': flow['semantic_intent']['entity'],
        'fields': list(fields.values()), 'filters': filters,
        'outputs': [field['id'] for field in shape['output_fields']],
        'groups': calculation.get('groups', []), 'measures': calculation.get('measures', []),
        'count_keys': calculation.get('keys',[]),
        'count_field': calculation.get('field') if kind in ('person_count','distinct_count') else None,
        'identifier_field':next((field['id'] for field in (name_owner or {}).get('fields',[])
                                 if field['name']=='patient_id' and field['id'] in fields),None),
        'measure_options': ANALYSIS_MEASURES,
    }


def checked_field(fields, field_id):
    if not isinstance(field_id, str) or field_id not in fields:
        raise DomainError('所选字段不在当前账户可用的已确认目录内，请重新选择', 403)
    field = fields[field_id]
    if not field['connected']:
        raise DomainError(f"「{field['table_label']} · {field['label']}」的数据源当前未连接，请恢复连接后重试", 503)
    return field


def reference(field):
    return field['table'] + '.' + field['name']


def typed_value(field, value):
    if isinstance(value, str):
        value = value.strip()
    label = field['label']
    if type(value) not in (str, int, float) or value == '' or len(str(value)) > 400:
        raise DomainError(f'请填写「{label}」的有效筛选值')
    if field['options'] is not None and str(value) not in field['options']:
        raise DomainError(f'请为「{label}」选择已登记的范围')
    try:
        if field['value_type']=='integer':
            if not re.fullmatch(r'[+-]?\d+', str(value)):
                raise ValueError
            result=int(value)
            if not -(2**63) <= result < 2**63:
                raise ValueError
            return result
        if field['value_type']=='number':
            result=float(value)
            if not isfinite(result):
                raise ValueError
            return result
        dtype=field['type'].casefold()
        if dtype=='date':
            return date.fromisoformat(str(value)).isoformat()
        if 'timestamp' in dtype or dtype=='datetime':
            datetime.fromisoformat(str(value))
        if field['value_type']=='boolean' and str(value).casefold() not in ('true','false','0','1'):
            raise ValueError
    except (ValueError, OverflowError):
        raise DomainError(f'「{label}」的筛选值与字段类型不符') from None
    return str(value)


def revised_filter(item, fields):
    if not isinstance(item, dict) or set(item) != {'field','op','value'}:
        raise DomainError('每项筛选都需要字段、比较方式和值')
    field = checked_field(fields, item['field'])
    op = item['op']
    if not isinstance(op, str) or (op not in OPERATORS and op != 'between'):
        raise DomainError('筛选方式不在平台支持的范围内')
    if op == 'prefix' and field['value_type'] != 'string':
        raise DomainError(f"「{field['label']}」需要按其字段类型筛选")
    if op in ('in', 'between'):
        values = item['value']
        if not isinstance(values,list) or not 1 <= len(values) <= 50 or (op=='between' and len(values)!=2):
            raise DomainError('请填写有效的集合或闭区间')
        value = [typed_value(field, value) for value in values]
        if op=='between' and value[0]>value[1]:
            raise DomainError(f"「{field['label']}」的下界不能大于上界")
    else:
        value = typed_value(field, item['value'])
    if op != 'between':
        filter_values(op, value)
    return {'field': reference(field), 'op': op, 'value': value}


def revised_intent(flow, catalog, body):
    shape = flow['professional_preview']
    fields = fields_for(catalog, shape)
    original = flow['semantic_intent']
    if not isinstance(body,dict) or set(body)!={'expected_version','filters','outputs','groups','measures'}:
        raise DomainError('请从修改面板提交当前查询方案')
    payload = {key: body[key] for key in ('filters','outputs','groups','measures')}
    for key, limit in (('filters',20),('outputs',10),('groups',4),('measures',6)):
        if not isinstance(payload[key],list) or len(payload[key])>limit:
            raise DomainError(f'本次查询的条件、字段或统计项超过支持数量（{limit} 项）')
    filters = [revised_filter(item,fields) for item in payload['filters']]
    outputs = [checked_field(fields,item) for item in payload['outputs']]
    groups = [checked_field(fields,item) for item in payload['groups']]
    measures = []
    for item in payload['measures']:
        if (not isinstance(item,dict) or set(item)!={'op','field'} or not isinstance(item['op'],str)
                or item['op'] not in ANALYSIS_MEASURES):
            raise DomainError('请为每项统计量选择字段和统计方式')
        measures.append({'field':reference(checked_field(fields,item['field'])),'op':item['op']})
    if len({field['id'] for field in outputs})!=len(outputs) or len({field['id'] for field in groups})!=len(groups):
        raise DomainError('请移除重复的返回字段或分组字段')
    if len({(item['field'],item['op']) for item in measures})!=len(measures):
        raise DomainError('请移除重复的统计指标')
    if any(not field['returnable'] for field in outputs):
        raise DomainError('所选返回字段超出当前可交付范围',403)
    calculation = shape.get('calculation') or {}
    kind = calculation.get('kind')
    if (kind and outputs) or ((not kind or kind in SUMMARY_SCOPES) and (groups or measures)):
        raise DomainError('查询粒度与当前可选择的返回字段或统计口径不一致')

    keep = ('entity','limit','distinct','cleaning','delivery_summary')
    intent = {key:original[key] for key in keep if key in original}
    intent['order_by'] = [{
        'field': reference(checked_field(fields,item['field'])), 'direction':item['direction'],
    } for item in shape['order_by']]
    if kind=='tuple_count':
        if groups or measures:
            raise DomainError('联合去重暂不支持追加分组或指标，请保留联合口径或重新选择统计方式')
        intent['count_field']=[reference(checked_field(fields,k)) for k in calculation['keys']]
    elif kind=='distinct_count' or original.get('selection')=='count_distinct':
        intent['count_field']=reference(checked_field(fields,calculation['field']))
    elif kind=='person_count':
        intent['count_field']=calculation['field']
    selection = original.get('selection') or (
        'latest' if re.search('最近|最新',original['summary']) else 'records')
    if kind=='analysis' or groups or measures:
        selection = 'analysis' if groups or measures else 'count'
        intent.pop('count_field', None)
        if selection=='analysis':
            intent['analysis']={'groups':[reference(field) for field in groups],'measures':measures}
            if groups and not calculation.get('groups'):
                intent['limit']=10000
    old_fields = {item['field'] for item in shape['filters']} | {item['id'] for item in shape['output_fields']}
    old_fields.update(calculation.get('groups',[]))
    old_fields.update(item['field'] for item in calculation.get('measures',[]))
    new_fields = {item['field'] for item in payload['filters']} | set(payload['outputs']) | set(payload['groups'])
    new_fields.update(item['field'] for item in payload['measures'])
    if old_fields == new_fields and selection == original.get('selection',selection) and shape.get('joins'):
        intent['join_path'] = shape['joins']
    return {**intent,'selection':selection,'summary':'按已修改的方案查询。',
            'filters':filters,'outputs':[reference(field) for field in outputs],
            'questions':[],'execution_preference':'review'}
