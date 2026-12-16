"""Bind a structured group-and-measure query to catalog fields."""
from sqlglot import exp

from contracts.execution.constraints import ANALYSIS_MEASURES, validate_calculation
from execution.security.output_policy import field_classification, field_type
from platform_core.storage import DomainError


SQL_MEASURES = {'avg': exp.Avg, 'sum': exp.Sum, 'min': exp.Min, 'max': exp.Max}


def normalize_analysis_intent(intent):
    """Accept redundant field references and an omitted limit from the model."""
    if intent.get('selection')!='analysis':
        if intent.get('analysis')=={'groups':[],'measures':[]}:
            return {key:value for key,value in intent.items() if key!='analysis'}
        return intent
    composition = intent.get('analysis')
    if not isinstance(composition,dict):
        return intent
    groups,measures = composition.get('groups'),composition.get('measures')
    if not isinstance(groups,list) or not isinstance(measures,list):
        return intent
    references = [*groups,*(item.get('field') for item in measures if isinstance(item,dict))]
    references = {field.casefold() for field in references if isinstance(field,str)}
    outputs = intent.get('outputs')
    if isinstance(outputs,list) and outputs and all(isinstance(field,str) and field.casefold() in references
                                                  for field in outputs):
        intent = {**intent,'outputs':[]}
    if type(intent.get('limit')) is int and intent['limit']==0:
        intent = {**intent,'limit':200 if groups else 1}
    return intent


def measure_sql(operation, column):
    if operation == 'count_distinct':
        return exp.Count(this=exp.Distinct(expressions=[column]))
    constructor = SQL_MEASURES.get(operation)
    if constructor is None:
        raise DomainError('统计方式不支持，请选择去重数、平均值、合计、最小值或最大值')
    return constructor(this=column)


def analysis_projection(tree, resolve, table_id, definitions):
    """Read only exact catalog groups and the supported measure AST shapes."""
    grouping = tree.args.get('group')
    group_columns = grouping.expressions if grouping else []
    if grouping and any(value for key, value in grouping.args.items() if key != 'expressions'):
        raise DomainError('分组需要明确的目录字段')
    groups = [resolve(column) for column in group_columns]
    expressions = tree.expressions
    if len(expressions) <= len(groups) or tree.args.get('distinct') or tree.args.get('order'):
        raise DomainError('统计需要记录数或计算量，按分组字段排序')
    for item, field in zip(expressions, groups):
        column = item.this if isinstance(item, exp.Alias) else item
        if resolve(column)['id'] != field['id']:
            raise DomainError('输出维度必须与分组字段及顺序一致')
        if field_classification(field) not in ('public', 'internal', 'health'):
            raise DomainError('该字段的交付分类不允许作统计分组：'+field['name'],403)
    anchor = expressions[len(groups)]
    if (not isinstance(anchor, exp.Alias) or anchor.alias != 'count' or type(anchor.this) is not exp.Count
            or type(anchor.this.this) is not exp.Star or any(anchor.this.this.args.values())
            or any(value for key, value in anchor.this.args.items() if key not in ('this','big_int'))):
        raise DomainError('组合统计需要保留基础记录数 COUNT(*) AS count')

    names = [field['name'].casefold() for field in groups]
    if len(set(names)) != len(names) or any(name=='count' or name.startswith('metric_') for name in names):
        raise DomainError('分组字段的名称与其他输出列重叠，请选择唯一的分组字段')
    measures = []
    fields = {field['id']:field for field in groups}
    for index, item in enumerate(expressions[len(groups)+1:],1):
        if not isinstance(item, exp.Alias) or item.alias != f'metric_{index}':
            raise DomainError('统计量需要使用顺序编号 metric_1、metric_2')
        metric = item.this
        if any(value for key, value in metric.args.items() if key not in ('this','big_int')):
            raise DomainError('统计量包含未支持的参数')
        op = next((name for name, constructor in SQL_MEASURES.items() if type(metric) is constructor), None)
        argument = metric.this
        if (type(metric) is exp.Count and type(argument) is exp.Distinct and len(argument.expressions)==1
                and not any(value for key,value in argument.args.items() if key!='expressions')):
            op, argument = 'count_distinct', argument.expressions[0]
        if not op:
            raise DomainError('请选择去重数、平均值、合计、最小值或最大值')
        field = resolve(argument)
        if field['parent_id'] != table_id:
            raise DomainError('请选择统计量所属表作为基础表，避免多表组合重复计算')
        if field_classification(field) not in ('public','internal','health','identifier'):
            raise DomainError('统计字段的用途或分类需要确认：'+field['name'],403)
        if op != 'count_distinct' and (field_type(field) not in ('integer','number')
                or field_classification(field)=='identifier'):
            raise DomainError('数值统计量需要已登记的数值字段：'+field['name'])
        fields[field['id']] = field
        measures.append({'op':op,'field':field['id']})

    calculation = validate_calculation({'kind':'analysis','table':table_id,'field':None,
                                       'groups':[field['id'] for field in groups],'measures':measures})
    labels = {fid:definitions.get(fid,{}).get('label') or field['name'] for fid,field in fields.items()}
    columns = [{'name':field['name'],'label':labels[field['id']], 'field':field['id'],
                'classification':field_classification(field)} for field in groups]
    columns.append({'name':'count','label':'基础记录数','classification':'aggregate'})
    columns.extend({'name':f'metric_{i}','label':labels[item['field']]+' · '+ANALYSIS_MEASURES[item['op']],
                    'classification':'aggregate','source_classification':field_classification(fields[item['field']]),
                    'operation':item['op']}
                   for i,item in enumerate(measures,1))
    origins = [field['id'] for field in groups] + [None] + [item['field'] for item in measures]
    for col, fid in zip(columns, origins):
        field = fields.get(fid, {})
        unit=field.get('structure',{}).get('unit')
        if unit and col.get('operation')!='count_distinct':col['unit']=unit
    return calculation, columns
