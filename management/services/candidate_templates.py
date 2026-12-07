"""Editable candidate templates built from confirmed, scoped catalog fields."""

from datetime import date, datetime

from contracts.execution.constraints import ANALYSIS_MEASURES
from contracts.execution.filters import filter_values
from execution.security.output_policy import field_classification, field_type
from management.catalog.operations_statistics import OPERATIONS_RECIPES
from management.intake.assistant_services import template_fields
from management.intake.field_references import table_name
from management.services.discovery import _literal_present, _needs_distribution
from platform_core.healthcare_scenarios import CAMPUSES, SOURCE_ID
from platform_core.storage import DomainError


FILTER_OPS = {'=': '等于', '!=': '不等于', '<': '早于 / 小于', '<=': '不晚于 / 不大于',
              '>': '晚于 / 大于', '>=': '不早于 / 不小于', 'between': '介于', 'in': '属于', 'prefix': '以此开头'}


def _choice(value, label):
    return {'value': value, 'label': label}


def _catalog_fields(row, snapshot):
    fields = {}
    objects = {(item.get('parent_id'),item['name']):item for item in snapshot.store.list('object')
               if item.get('kind')=='field' and item.get('status')=='active'}
    for oid in row['table_ids']:
        table = snapshot.tables[oid]
        recipe = next((item for item in OPERATIONS_RECIPES.values()
                       if table.get('source_id') == SOURCE_ID and item['source_table'] == table_name(table)), None)
        enums = ({'院区': CAMPUSES, recipe['category_field']: recipe['category_values'],
                  recipe['status_field']: recipe['status_values']} if recipe else {})
        for item in snapshot.fields[oid]:
            if item['status'] != 'confirmed':
                continue
            field = objects[oid,item['name']]
            kind = field_type(field)
            hint = item['name'].lower()
            if kind == 'string':
                if (hint.endswith(('_date', '日期')) or item['type'].lower() == 'date'):
                    kind = 'date'
                elif hint.endswith(('_time', '_at', '时间')) or 'timestamp' in item['type'].lower():
                    kind = 'datetime'
            ref = item['ref']
            fields[ref] = {**_choice(ref, item['label']), 'type': kind, 'table': table_name(table),
                           'classification': field_classification(field),
                           **({'choices': [_choice(value, value) for value in enums[item['name']]]}
                               if item['name'] in enums else {})}
    matched = set(row['proposal']['fields'])
    return dict(sorted(fields.items(), key=lambda item: (item[0] not in matched, item[0])))


def _module_template(row, tools):
    index = {tool['id']: tool for tool in tools}
    lines, fields, values = [], [], {}
    for position, step in enumerate(row['proposal']['steps']):
        tool = index.get(step.get('service_id')) if isinstance(step, dict) else None
        if not tool:
            continue
        by_name = {arg['name']: arg for arg in step['arguments'] if isinstance(arg, dict) and isinstance(arg.get('name'), str)}
        tokens = []
        for spec in template_fields(tool):
            name = spec['key']
            argument = by_name.get(name, {})
            if 'from_step' in argument:
                tokens.append(spec['label']+'取自前置步骤 '+argument['from_step'])
                continue
            key = f'step{position}:{name}'
            value = argument.get('value')
            if _literal_present(value) or type(value) is bool:
                values[key] = value
            fields.append({**spec, 'key':key, 'anchor':None,
                           'type':spec['type'] if spec['type'] in ('integer','number','date','boolean') else 'string'})
            tokens.append('{{'+key+'}}')
        if tool['output_mode'] == 'aggregate' or tool.get('dataset_builtin'):
            tokens.append('固定输出 '+'、'.join(tool['column_labels'].get(name,name) for name in tool['columns']))
        else:
            key = f'step{position}:outputs'
            fields.append({'key':key,'label':'输出字段','multiple':True,'required':len(row['proposal']['steps'])==1,
                           'choices':[_choice(name,tool.get('column_labels',{}).get(name,name)) for name in tool['columns']]})
            values[key] = step['outputs']
            tokens.append('{{'+key+'}}')
        lines.append(tool['name']+'。'+' '.join(tokens))
    return lines, fields, values


def build(row, card, snapshot, tools):
    proposal = row['proposal']
    intent = proposal.get('intent') or {}
    if proposal['operation'] == 'modules':
        lines, fields, values = _module_template(row, tools)
        return {'template':'\n'.join([proposal['name'],*lines]),'template_fields':fields,'initial_values':values}
    fields = _catalog_fields(row, snapshot)
    selection = intent.get('selection') or 'records'
    if _needs_distribution(proposal):
        selection = 'analysis'
    query_fields, values = [], {}

    def columns(key, label, choices, default, required=False):
        query_fields.append({'key':key,'label':label,'choices':choices,'multiple':True,'required':required})
        values[key] = [value for value in default if value in {choice['value'] for choice in choices}]

    tables = [table_name(snapshot.tables[oid]) for oid in row['table_ids']]
    entity = intent.get('entity')
    lines = [proposal['name']]
    if entity not in tables or len(tables) > 1:
        query_fields.append({'key':'entity','label':'基础表','required':True,'choices':[_choice(t,t) for t in tables]})
        if entity in tables or len(tables) == 1:
            values['entity'] = entity if entity in tables else tables[0]
        lines.append('从 {{entity}} 取数。')
    else:
        lines.append('从 '+entity+' 取数。')

    conditions = []
    for item in intent.get('filters') or []:
        if not isinstance(item,dict):
            continue
        ref = item.get('field')
        op = item.get('op')
        if isinstance(ref,str) and ref in fields and op in FILTER_OPS:
            conditions.append({'field':ref,'op':op,'value':item['value'] if _literal_present(item.get('value')) else None})
    query_fields.append({'key':'filters','label':'筛选条件','type':'filters',
                         'required':selection in ('records','latest','earliest') or any(c['value'] is None for c in conditions),
                         'choices':list(fields.values()), 'operators':FILTER_OPS})
    values['filters'] = conditions
    lines.append('{{filters}}。')
    if selection == 'analysis':
        analysis = intent.get('analysis') or {}
        distribution = proposal.get('distribution') or {}
        labels = card.get('plan',{}).get('column_labels',{})
        count_label = labels.get('count') or (row.get('reviewed_distribution') or {}).get('count') or '基础记录数'
        groups = [item for item in fields.values() if item['classification'] in ('public','internal','health')]
        default_groups = analysis.get('groups') or distribution.get('groups') or []
        columns('groups','分组字段',groups,default_groups,bool(_needs_distribution(proposal) or default_groups))
        metrics = [_choice(op+'|'+ref, label+' · '+item['label'])
                   for ref,item in fields.items() if not entity or entity not in tables or item['table']==entity
                   for op,label in ANALYSIS_MEASURES.items()
                   if (op=='count_distinct' and item['classification'] in ('public','internal','health','identifier'))
                   or (op!='count_distinct' and item['type'] in ('integer','number') and item['classification'] in ('public','internal','health'))]
        default_metrics = [item['op']+'|'+item['field'] for item in analysis.get('measures') or []
                           if isinstance(item,dict) and isinstance(item.get('op'),str)
                           and isinstance(item.get('field'),str)]
        required_metric = card['status']=='needs_context' and any(
            name!='count' for name in distribution.get('metrics',[]))
        columns('metrics','统计指标' if required_metric else '更多统计指标',metrics,default_metrics,required_metric)
        lines.extend(['按 {{groups}} 汇总。','输出 '+count_label+('，另需选择 {{metrics}}。' if required_metric
                                                               else '，可选 {{metrics}}。')])
    elif selection in ('count','count_people'):
        lines.append('输出'+('去重人数。' if selection=='count_people' else '记录数。'))
    else:
        columns('outputs','输出字段',list(fields.values()),intent.get('outputs') or [],True)
        lines.append('返回 {{outputs}}。')
    return {'template':'\n'.join(lines),'template_fields':query_fields,'initial_values':values,'selection':selection}


def _filter_value(field, value, op):
    if not _literal_present(value):
        raise DomainError('请为「'+field['label']+'」填写筛选值。')
    values = value if op in ('between','in') else [value]
    if op == 'between':
        if not isinstance(values,list) or len(values)!=2:
            raise DomainError('请选择起始和结束条件。')
    else:
        filter_values(op,value)
    for item in values:
        kind = field['type']
        if ((kind=='integer' and type(item) is not int)
                or (kind=='number' and type(item) not in (int,float))):
            raise DomainError('「'+field['label']+'」需要数值。')
        if kind in ('date','datetime'):
            try:
                (date if kind=='date' else datetime).fromisoformat(item)
            except (TypeError,ValueError):
                raise DomainError('请核对「'+field['label']+'」的日期或时间格式。') from None
    if op=='between' and values[0]>values[1]:
        raise DomainError('筛选结束值须大于或等于起始值。')
    return value


def configured(row, template, options, *, ready):
    """Validate posted options against the current template, then bind them to the actual plan."""
    specs = {spec['key']:spec for spec in template['template_fields']}
    if not isinstance(options,dict) or options.keys()-specs.keys():
        raise DomainError('查询选项已变化，请重新打开候选服务。',409)
    for key, spec in specs.items():
        value = options.get(key)
        if spec.get('required') and (value is None or value==[] or value==''):
            raise DomainError('请选择或补充「'+spec['label']+'」。')
        if key=='filters' or value is None:
            continue
        choices = spec.get('choices')
        if choices is not None:
            permitted = [item['value'] for item in choices]
            items = value if spec.get('multiple') else [value]
            if (not isinstance(items,list) or len(items)>200
                    or any(item not in permitted for item in items) and not spec.get('allow_custom')):
                raise DomainError('「'+spec['label']+'」包含当前不可用的选项。')

    proposal = row['proposal']
    original = proposal.get('intent') or {}
    if row.get('preview_field') and row['preview_field'] not in (options.get('outputs') or []):
        raise DomainError('查看影像需要返回「影像序列标识」，请勾选该字段再生成方案。')
    unchanged = options == template['initial_values']
    if ready and unchanged:
        return original, proposal['steps'], True
    if proposal['operation']=='modules':
        steps = []
        for position, step in enumerate(proposal['steps']):
            arguments = [arg for arg in step['arguments'] if 'from_step' in arg]
            for key,value in options.items():
                prefix = f'step{position}:'
                if key.startswith(prefix) and key!=prefix+'outputs':
                    arguments.append({'name':key[len(prefix):],'value':value})
            steps.append({**step,'arguments':arguments,'outputs':options.get(f'step{position}:outputs',step['outputs'])})
        return None,steps,False

    selection = template['selection']
    filters = options.get('filters',[])
    fields = {field['value']:field for field in specs['filters']['choices']}
    if not isinstance(filters,list) or len(filters)>20:
        raise DomainError('请选择最多 20 个筛选条件。')
    for condition in filters:
        if (not isinstance(condition,dict) or set(condition)!={'field','op','value'}
                or not isinstance(condition['field'],str) or condition['field'] not in fields
                or not isinstance(condition['op'],str) or condition['op'] not in FILTER_OPS):
            raise DomainError('筛选条件包含当前不可用的字段或比较方式。')
        _filter_value(fields[condition['field']],condition['value'],condition['op'])
    entity = options.get('entity',original.get('entity'))
    if selection=='analysis':
        groups = options.get('groups',[])
        stats = options.get('metrics',[])
        if len(groups)>4 or len(stats)>6 or not (groups or stats):
            raise DomainError('请选择至少一个分组字段或计算指标，最多四个分组和六个指标。')
    intent = {**original,'summary':proposal['name'],'entity':entity,'selection':selection,
              'outputs':options.get('outputs',[]),'filters':filters,'questions':[],'order_by':original.get('order_by') or [],
              'limit':original['limit'] if type(original.get('limit')) is int and 1<=original['limit']<=200 else 200}
    for key in ('choices','question_keys'):
        intent.pop(key,None)
    if selection=='analysis':
        intent['analysis'] = {'groups':groups,'measures':[{'op':op,'field':field}
             for op,field in (item.split('|',1) for item in stats)]}
    return intent,[],False


def require_selected_scope(binding, flow):
    """Ensure free-text planning does not silently discard explicit inline choices."""
    if steps:=binding.get('module_steps'):
        actual_steps=(flow.get('draft',{}).get('execution_constraints') or {}).get('service_steps')
        if steps!=actual_steps:
            raise DomainError('查询方案与输入框选定的模块、参数或输出列不一致。请调整后重新运行。',409)
    expected = binding.get('selection')
    if not expected:
        return
    actual = flow.get('semantic_intent') or {}
    fields = ('entity','selection','outputs','analysis')
    if any(actual.get(key)!=expected[key] for key in fields if key in expected) or any(
            condition not in actual.get('filters',[]) for condition in expected.get('filters',[])):
        raise DomainError('查询方案与输入框选定的字段、分组或筛选条件不一致。请返回输入框调整后重新运行。',409)
