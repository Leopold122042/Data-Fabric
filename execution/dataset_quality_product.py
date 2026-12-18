"""Preview, sign and replay dataset quality versions under the original delivery grant."""
from collections import defaultdict
from datetime import date
import hashlib
import hmac
import re

from contracts.execution.constraints import COMPLETE_DATASET_NOTICE
from execution import cleaning_product as cleaner, dataset_quality as quality
from execution.delivery import digest
from execution.security.output_policy import field_classification, policy_for
from platform_core.access import can_read_management, level_for, project_result, require_action
from platform_core.storage import DomainError


VERSION = 1
KIND = 'dataset_quality_product'
TEMPLATE = 'dataset_quality_template'


def available(plan, result, principal):
    rules=(policy_for(plan) or {}).get('columns') or {}
    columns=result.get('columns',[])
    return (level_for(principal)>=2 and plan['output_mode']=='object' and bool(rules) and not result.get('suppressed')
            and not result.get('calculation') and len(columns)==len(rules) and set(columns)==set(rules) and 'result_section' not in columns)


def unavailable_reason(plan, result, principal):
    if result.get('suppressed'):
        return '当前权限下没有可处理的明细。'
    if plan['output_mode'] != 'object' or result.get('calculation'):
        return '本次只交付汇总结果。构建和清洗需要明细。'
    if level_for(principal)<2:
        return '当前账户只有数据使用权限。构建和清洗需要明细查看权限。'
    if 'result_section' in result.get('columns',[]):
        return '本次结果包含多份明细。请对单份明细运行构建或清洗。'
    if not result.get('rows'):
        return '本次查询没有返回明细。'
    if not available(plan,result,principal):
        return '本次明细缺少可核验的输出字段定义。'
    return None


def context_for(runtime, flow_id, delivery_id, principal, *, sandbox=False, processing=False):
    from execution.result_downloads import read_active_delivery

    require_action(principal,'delivery.read')
    store=runtime.management.store
    flow=store.require('intake_flow',flow_id)
    if not can_read_management(runtime,'demand',store.require('demand',flow['demand_id']),principal):
        raise DomainError('当前账户无权读取此结果',403)
    plan,delivery,grant=read_active_delivery(runtime,flow,delivery_id,principal,controlled=sandbox or processing)
    if processing or sandbox:
        from platform_core.safeguards import channel
        channel(runtime,plan,'sandbox')
    if processing:
        from management.catalog.grading import decide,direct,grouped_product
        from platform_core.resource_acl import plan_rights
        rights=plan_rights(runtime,principal,plan)
        direct(runtime,plan,principal)
    if sandbox:
        from platform_core.resource_acl import plan_rights
        plan_rights(runtime,principal,plan,'sandbox')
        from management.catalog.grading import permit
        from platform_core.resource_acl import verified_admin
        if permit(runtime,plan,'sandbox',principal)['level']>=5 and not verified_admin(runtime,principal):
            raise DomainError('该资源仅支持专项授权或已登记的源端服务',403)
    result=project_result(delivery['result'],principal,grant['min_group_size'],authorized=True,
                          calculation=(plan.get('execution_policy') or {}).get('calculation'))
    if sandbox and plan.get('output_mode')=='aggregate':
        raise DomainError('这份结果是汇总表，请在查询结果的「继续处理」中分析已返回的分组和指标。',409)
    if processing and plan.get('output_mode')=='aggregate':
        rules=(policy_for(plan) or {}).get('columns') or {}
        if (not result.get('suppressed') and rules
                and set(result.get('columns',[]))==set(rules)):
            return cleaner.CleaningInput(runtime,flow,plan,delivery,result,principal)
        raise DomainError('本次统计结果没有可授权加工的完整输出列',403)
    if not available(plan,result,{**principal,'level':2} if sandbox and level_for(principal)==1 else principal):
        raise DomainError('数据集质量检查需要当前账户有权查看的单份明细结果',403)
    return cleaner.CleaningInput(runtime,flow,plan,delivery,result,principal)


def fields_for(context):
    rules=policy_for(context.plan)['columns']
    catalog=context.runtime.management.store
    fields={}
    for name,field in context.fields().items():
        rule=rules[name]
        sources=rule.get('source_fields',[])
        definition=catalog.get('field_definition',sources[0]['id']) if len(sources)==1 else None
        fields[name]={
            'name':name,'label':(definition or {}).get('label') or name,'type':rule['type'],
            'definition':(definition or {}).get('definition',''),'unit':context.result.get('units',{}).get(name,{}).get('unit') or (definition or {}).get('unit',''),
            'classification':field_classification(field),'sources':sources,
            'operations':[op for op in cleaner.operations_for(field) if op in quality.REPAIR_OPS],
        }
    return fields


def _coverage(context):
    job=context.store.get('job',context.delivery['receipt']['run_id']) or {}
    trace=((job.get('nodes') or {}).get(context.plan.get('output_node'),{}).get('trace') or {})
    return trace.get('join_coverage')


def _scope(context):
    dataset=context.flow.get('dataset_service') or {}
    return {'complete':context.result.get('notice')==COMPLETE_DATASET_NOTICE,
            'description':dataset.get('grain'),
            'authorization_expires_at':context.delivery['receipt']['expires_at']}


def _versions(context):
    return [{'id':item['id'],'created_at':item['updated_at'],'name':item['options']['spec']['name'],
             'purpose':item['options']['spec']['purpose'],'rows':item['rows'],'status':item['status']}
            for item in context.store.list(KIND) if (
                item['actor']==context.principal['id'] and item['delivery_id']==context.delivery['id']
                and item['level']==level_for(context.principal))]


def _suggested_checks(fields, modality):
    names={name.casefold():name for name in fields}
    formats={
        'geo':{'lat':'latitude','latitude':'latitude','lon':'longitude','lng':'longitude','longitude':'longitude',
               '纬度':'latitude','经度':'longitude'},
        'media':{'sha256':'hash','file_sha256':'hash','asset_sha256':'hash'},
        'mixed':{'sha256':'hash','file_sha256':'hash','asset_sha256':'hash'},
    }
    checks=[{'op':'format','field':name,'format':fmt,'basis':'根据字段语义推荐，请核对字段口径'}
            for key,fmt in formats.get(modality,{}).items() if (name:=names.get(key))]
    if modality=='graph':
        for left,right in (('source_node_id','target_node_id'),('from_id','to_id')):
            if left in names and right in names:
                checks.append({'op':'paired','field':names[left],'other':names[right],
                               'basis':'边的起点和终点应成对存在'})
                break
    return checks


def _initial_spec(context, fields):
    text=context.flow.get('request_text','')
    purpose=next((purpose for pattern,purpose in (
        ('评测集|测试集|基准评估','evaluation'), ('训练集|训练模型','training'),
        ('统计分析|统计推断|趋势分析','analysis'),
    ) if re.search(pattern,text)), 'explore')
    modality=next((mode for pattern,mode in (
        ('多模态','mixed'), ('时序|时间序列|采样间隔','series'),
        ('影像|图片|音频|视频','media'), ('地理空间|坐标|空间范围','geo'),
        ('关系网络|节点和边','graph'), ('文档|全文|扫描件','text'),
    ) if re.search(pattern,text)), 'table')
    profile=(context.flow.get('semantic_intent') or {}).get('quality_profile')
    if isinstance(profile,dict):
        if isinstance(profile.get('purpose'),str) and profile['purpose'] in quality.PURPOSES and purpose=='explore':
            purpose=profile['purpose']
        if isinstance(profile.get('modality'),str) and profile['modality'] in quality.MODALITIES and modality=='table':
            modality=profile['modality']
    if modality=='table':
        names={c.lower() for c in fields}
        if names & {'lat','latitude','纬度'} and names & {'lng','lon','longitude','经度'}:
            modality='geo'
        elif {'from_id','to_id'}<=names or {'source_node_id','target_node_id'}<=names:
            modality='graph'
        elif names & {'asset_sha256','file_sha256'}:
            modality='media'
        elif names & {'timestamp','event_time','采集时间'} and names & {'device_id','sensor_id','station_id','设备编号'}:
            modality='series'
    raw={'purpose':purpose,'modality':modality,'grain':_scope(context)['description'] or '',
         'checks':_suggested_checks(fields,modality)}
    time=[field for field in fields if field.casefold() in ('timestamp','observed_at','event_time','采集时间')]
    if modality=='series' and len(time)==1:
        raw['time']=time
    return quality.parse_spec(raw,fields)


def _assessment(context, result, fields, spec, coverage):
    report=quality.assess(result,fields,spec,coverage)
    if not _scope(context)['complete'] and report['status']=='checked':
        report['status']='limited'
    return report


def describe(context):
    fields=fields_for(context)
    bindings=context.bindings()
    templates=[{'id':item['id'],'name':item['name'],'options':item['options']} for item in context.store.list(TEMPLATE)
               if item['actor']==context.principal['id'] and item['bindings']==bindings
               and all(bindings.values())]
    options, actions = _automatic_options(context,fields)
    initial=options['spec']
    legacy=cleaner.describe(context) if cleaner.can_clean(context.plan,context.result,context.principal) else {}
    return {'fields':list(fields.values()),'purposes':quality.PURPOSES,'modalities':quality.MODALITIES,
            'checks':quality.TESTS,'formats':quality.FORMATS,'scope':_scope(context),
            'initial':_assessment(context,context.result,fields,initial,_coverage(context)),
            'spec':initial,'repair':options['repair'],'automatic_actions':actions,
            'versions':_versions(context),'templates':templates,
            'has_legacy_cleaning':bool(legacy.get('products') or any(item['applicable'] for item in legacy.get('templates',[]))),
            'can_save_template':bool(bindings) and all(bindings.values()),
            'suggested_checks':{mode:_suggested_checks(fields,mode) for mode in quality.MODALITIES},
            'recommendations':{mode:quality.recommend(fields,mode,'explore') for mode in quality.MODALITIES}}


def _repair_field(name, fields):
    name=quality.checked_fields([name],fields,1)[0]
    if 'fill_missing' not in fields[name]['operations']:
        raise DomainError('该字段在当前交付策略下不支持修补',403)
    return name


def _repair(body, context, fields, spec):
    if not isinstance(body,dict):
        raise DomainError('请提交有效的修补方案')
    rules=body.get('rules',[])
    deduplicate=body.get('deduplicate',False)
    if not isinstance(rules,list) or type(deduplicate) is not bool:
        raise DomainError('请核对清洗规则和去重选项')
    conversions=[]
    ordinary=[]
    for rule in rules:
        if not isinstance(rule,dict) or rule.get('op')!='scale':
            ordinary.append(rule)
            continue
        field=_repair_field(rule.get('field'),fields)
        factor,offset=rule.get('factor'),rule.get('offset',0)
        unit=quality._text(rule.get('target_unit',''),'换算后单位',80)
        basis=quality._text(rule.get('basis',''),'换算依据')
        from platform_core.units import factors, symbol
        source_unit=fields[field].get('unit')
        standard=rule.get('standard') is True
        if standard:
            source_unit=symbol(source_unit)
            unit=symbol(unit)
            factor,offset=factors(source_unit,unit)
            basis=f'标准单位换算 {source_unit} → {unit}'
        elif context.result.get('units',{}).get(field):
            raise DomainError('本列已登记单位，请使用标准换算，避免手填系数与单位不符')
        decimals=rule.get('decimals')
        if (fields[field]['type']!='number' or not quality.number(factor) or factor<=0
                or not quality.number(offset) or not unit or not basis):
            raise DomainError('单位换算需要数值列、有效系数、目标单位和依据')
        if decimals is not None and (type(decimals) is not int or not 0<=decimals<=12):
            raise DomainError('请填写 0 至 12 位的小数精度')
        conversions.append({'op':'scale','field':field,'factor':factor,'offset':offset,
                            'target_unit':unit,'basis':basis,**({'standard':True,'source_unit':source_unit} if standard else {}),**({'decimals':decimals} if decimals is not None else {})})
    if len(rules)>30 or len({rule['field'] for rule in conversions})!=len(conversions):
        raise DomainError('每次最多配置 30 项清洗规则，同一字段只可换算一次')
    operations=(cleaner.normalize_options({'rules':ordinary,'deduplicate':deduplicate},context.fields())
                if ordinary or deduplicate else {'rules':[],'deduplicate':False})
    operations['rules'].extend(conversions)
    if any(rule['op'] not in quality.REPAIR_OPS for rule in operations['rules']):
        raise DomainError('缺失和异常标记请从检查规则配置')
    maps=body.get('maps',[])
    if not isinstance(maps,list) or len(maps)>12:
        raise DomainError('每次最多添加 12 个编码或缺失标记的映射规则')
    mapping=[]
    seen=set()
    for entry in maps:
        if not isinstance(entry,dict):
            raise DomainError('映射需要字段、原值、新值和来源依据')
        field=_repair_field(entry.get('field'),fields)
        source,target=entry.get('from'),entry.get('to')
        basis=quality._text(entry.get('basis',''),'映射依据')
        if (not basis or source is None or not quality._is_value(source)
                or target is not None and (not quality._is_value(target) or not quality._typed(target,fields[field]['type']))):
            raise DomainError('映射必须注明依据，新值须符合列类型；缺失标记可映射为空值')
        key=(field,quality.value_key(source))
        if key in seen:
            raise DomainError('同一字段的同一个原值只可映射一次')
        seen.add(key)
        mapping.append({'field':field,'from':source,'to':target,'basis':basis})
    interpolate=body.get('interpolate')
    if interpolate is not None:
        if not isinstance(interpolate,dict) or spec['modality']!='series' or not spec['time']:
            raise DomainError('插值需要选择时间序列类型和时间字段')
        if spec['purpose'] in ('training','evaluation'):
            raise DomainError('训练和评测请保留时间缺口，按划分后的训练方案处理插补')
        field=_repair_field(interpolate.get('field'),fields)
        gap=interpolate.get('max_seconds')
        if (fields[field]['type']!='number' or not quality.number(gap) or not 0<gap<=31536000
                or field in spec['time']+spec['entity']):
            raise DomainError('插值需要小数型观测值字段和明确的最大间隔')
        if any(rule['field']==field and rule['op'] in ('fill_missing','drop_missing') for rule in operations['rules']):
            raise DomainError('同一字段请选择一种缺失修补方式')
        interpolate={'field':field,'max_seconds':gap}
    return {**operations,'maps':mapping,'interpolate':interpolate}


def _options(context, body, fields):
    if not isinstance(body,dict):
        raise DomainError('请提交有效的质量方案')
    spec=quality.parse_spec(body.get('spec'),fields)
    return {'spec':spec,'repair':_repair(body.get('repair',{}),context,fields,spec)}


DATE_VALUE = re.compile(r'([0-9]{4})[-/.年]([0-9]{1,2})[-/.月]([0-9]{1,2})日?')
CATEGORY_NAME = re.compile(r'(?:^|_)(?:status|category|type|unit)$')
UNIT_SPELLING = {'μg':'µg','μg/mL':'µg/mL','μmol/L':'µmol/L',
                 'μL':'µL','μm':'µm','℃':'°C','℉':'°F'}


def _date_changes(value):
    match=DATE_VALUE.fullmatch(value.strip(' '))
    if not match:
        return False
    try:
        return date(*map(int,match.groups())).isoformat()!=value
    except ValueError:
        return False


def _automatic_options(context, fields):
    """Use only field meaning, scoped observations and lossless registered rules."""
    from management.intake.semantic_query import requested_distinct

    spec=_initial_spec(context,fields)
    rules,maps,actions=[],[],[]
    rows=context.result['rows']
    for index,name in enumerate(context.result['columns']):
        field=fields[name]
        if 'trim' not in field['operations'] or len(field['sources'])!=1:
            continue
        source_name=field['sources'][0].get('name',name).rsplit('.',1)[-1].casefold()
        label=field['label'].strip()
        values={row[index] for row in rows if isinstance(row[index],str)}
        if (source_name=='date' or source_name.endswith('_date') or label.endswith('日期')
                or (source_name.endswith('_at') and values and all(DATE_VALUE.fullmatch(v.strip()) for v in values))):
            if len(rules)<30 and any(_date_changes(value) for value in values):
                rules.append({'op':'date_iso','field':name})
                actions.append({'field':name,'label':'统一可识别日期格式',
                                'basis':'目录字段为日期，只转换有效的完整年月日；保留不完整日期和时间戳。'})
            continue
        if CATEGORY_NAME.search(source_name) or label.endswith(('状态','类别','类型','单位','分类')):
            if len(rules)<30 and any(value.strip(' ') and value.strip(' ')!=value for value in values):
                # Blank-only category cells stay missing. Converting them to an empty
                # string does not introduce any business value.
                rules.append({'op':'trim','field':name})
                actions.append({'field':name,'label':'去除类别或单位首尾空格',
                                'basis':'目录字段为类别、状态或单位，只整理首尾空格。'})
        if source_name=='unit' or source_name.endswith('_unit') or label.endswith('单位'):
            for value in sorted(values):
                target=UNIT_SPELLING.get(value.strip(' '))
                if target and len(maps)<12:
                    basis='计量符号的等义书写形式，数值和实际计量单位保持一致。'
                    maps.append({'field':name,'from':value,'to':target,'basis':basis})
                    actions.append({'field':name,'label':value.strip(' ')+' → '+target,'basis':basis})
    def without_count(wording):
        return re.sub(r'去重\s*(?:患者|人员|对象)?(?:人数|计数)', '', wording)

    answers=[{'answer':without_count(item['answer'])} for item in context.flow.get('clarification_answers') or []]
    deduplicate=(requested_distinct(without_count(context.flow.get('request_text','')),answers) is True
                 and bool(rows)
                 and rows==context.delivery['result']['rows']
                 and (bool(rules or maps) or len({tuple(map(quality.value_key,row)) for row in rows})<len(rows)))
    if deduplicate:
        actions.append({'label':'按全部交付列整行去重','basis':'查询明确要求去重，按修补后的全部交付列比较。'})
    return _options(context,{'spec':spec,'repair':{'rules':rules,'maps':maps,'deduplicate':deduplicate}},fields),actions


def _interpolation(indexed, slots, spec, rule):
    target=slots[rule['field']]
    time_index=slots[spec['time'][0]]
    groups=defaultdict(list)
    for index,row in indexed:
        timestamp=quality.timestamp_info(row[time_index])
        key=[row[slots[name]] for name in spec['entity']]
        if timestamp is not None and not any(cleaner.missing(value) for value in key):
            time,aware=timestamp
            groups[tuple(map(quality.value_key,key))].append((time,index,aware))
    for group in groups.values():
        ordered=sorted(group)
        if len({time for time,_,_ in ordered})!=len(ordered) or len({aware for _,_,aware in ordered})>1:
            continue
        left=None
        pending=[]
        for time,index,_ in ordered:
            value=indexed[index][1][target]
            if cleaner.missing(value):
                pending.append((time,index))
            elif quality.number(value):
                if left is not None and 0<time-left[0]<=rule['max_seconds']:
                    for instant,row in pending:
                        fraction=(instant-left[0])/(time-left[0])
                        estimated=(1-fraction)*left[1]+fraction*value
                        yield row,target,estimated,'短时缺口线性插值'
                left=(time,value)
                pending=[]
            else:
                left=None
                pending=[]


def _compute(context, options, fields):
    spec,repair=options['spec'],options['repair']
    coverage=_coverage(context)
    before=_assessment(context,context.result,fields,spec,coverage)
    slots={name:index for index,name in enumerate(context.result['columns'])}
    maps={(slots[rule['field']],quality.value_key(rule['from'])):rule['to'] for rule in repair['maps']}
    mapped_columns={column for column,_ in maps}
    conversions=[rule for rule in repair['rules'] if rule['op']=='scale']
    conversion_columns={slots[rule['field']]:rule for rule in conversions}

    def prepare(indexed):
        for index,row in indexed:
            for column in sorted(mapped_columns):
                lookup=(column,quality.value_key(row[column]))
                if lookup in maps:
                    yield index,column,maps[lookup],'按已登记映射修补'
            for column,rule in conversion_columns.items():
                value=row[column]
                if quality.number(value):
                    from platform_core.units import convert
                    adjusted=(convert(value,rule['source_unit'],rule['target_unit']) if rule.get('standard')
                              else rule['factor']*value+rule['offset'])
                    if not quality.number(adjusted):
                        raise DomainError(f"「{rule['field']}」换算超出可交付数值范围")
                    if 'decimals' in rule:
                        adjusted=round(adjusted,rule['decimals'])
                    yield index,column,adjusted,'单位换算为 '+rule['target_unit']
        if repair['interpolate']:
            yield from _interpolation(indexed,slots,spec,repair['interpolate'])

    if repair['rules'] or repair['deduplicate'] or maps or repair['interpolate']:
        ordinary={**repair,'rules':[rule for rule in repair['rules'] if rule['op']!='scale']}
        updated,report=cleaner.compute(context,ordinary,prepare=prepare)
    else:
        updated=context.result
        report=None
    for rule in conversions:
        if rule.get('standard'):
            updated.setdefault('units',{})
            updated['units']={**updated['units'],rule['field']:{'unit':rule['target_unit'],'source':rule['source_unit'],'mode':'fixed'}}
    after=_assessment(context,updated,fields,spec,coverage) if report else before
    return updated,{'scope':_scope(context),'before':before,'after':after,
                    'repair':report,'recommendations':quality.recommend(fields,spec['modality'],spec['purpose'])}


def _output_dictionary(fields, options):
    units={rule['field']:rule['target_unit'] for rule in options['repair']['rules'] if rule['op']=='scale'}
    return [{**field,'source_unit':field['unit'],'unit':units[name]} if name in units else field
            for name,field in fields.items()]


def _token(context, options, result):
    payload=digest([VERSION,context.principal['id'],level_for(context.principal),context.delivery['id'],
                    context.delivery['receipt']['result_digest'],context.bindings(),options,digest(result)])
    return hmac.new(context.runtime.execution.delivery.key,payload.encode(),hashlib.sha256).hexdigest()


def _public(report):
    return {**report,'repair':cleaner.public_report(report['repair']) if report['repair'] else None}


def preview(context, body):
    fields=fields_for(context)
    options=_options(context,body,fields)
    result,report=_compute(context,options,fields)
    return {'preview_token':_token(context,options,result),'options':options,'report':_public(report),
            'sample':cleaner.subset(result)}


def apply(context, body):
    if not isinstance(body,dict) or body.get('confirmed') is not True:
        raise DomainError('请审核预览后确认生成数据集版本',409)
    fields=fields_for(context)
    options=_options(context,body,fields)
    result,report=_compute(context,options,fields)
    token=_token(context,options,result)
    supplied=body.get('preview_token')
    if not isinstance(supplied,str) or not hmac.compare_digest(token,supplied):
        raise DomainError('输入版本或修补规则已变化，请重新预览',409)
    template=quality._text(body.get('template_name',''),'模板名称',80)
    return _save_version(context,fields,options,result,report,token,template=template)


def automatic(context, _body):
    if not context.result['rows']:
        raise DomainError('本次查询没有返回明细。',409)
    fields=fields_for(context)
    options,actions=_automatic_options(context,fields)
    result,report=_compute(context,options,fields)
    return _save_version(context,fields,options,result,report,_token(context,options,result),actions=actions)


def _save_version(context, fields, options, result, report, token, *, template='', actions=None):
    actor=context.principal['id']
    automatic=actions is not None
    version_id='DQ-'+(digest(['automatic',token,actions]) if automatic else token)[:28]
    with context.store.atomic():
        if template:
            bindings=context.bindings()
            if not all(bindings.values()):
                raise DomainError('该结果缺少部分字段版本。可移除模板名称后生成本次数据集。',409)
            template_id='DQT-'+digest([actor,template,options,bindings])[:28]
            if not context.store.get(TEMPLATE,template_id):
                context.store.save(TEMPLATE,template_id,{'actor':actor,'name':template,'options':options,
                                   'bindings':bindings},0,actor,'保存数据集质量规则')
        saved=context.store.get(KIND,version_id)
        if saved is None:
            versions=context.plan.get('view_versions',{})
            field_versions={}
            for view_id,version in versions.items():
                view=context.store.require('view',view_id,version)
                field_versions.update(view.get('field_versions',{}))
            definitions=context.runtime.management.store
            saved=context.store.save(KIND,version_id,{
                'actor':actor,'level':level_for(context.principal),'flow_id':context.flow['id'],
                'delivery_id':context.delivery['id'],'input_digest':context.delivery['receipt']['result_digest'],
                'output_digest':digest(result),'engine_version':VERSION,'options':options,
                'rows':len(result['rows']),'status':report['after']['status'],
                **({'automatic_actions':actions} if automatic else {}),
                'manifest':{'plan_id':context.plan['id'],'plan_version':context.plan['version'],
                            'fields':_output_dictionary(fields,options),'field_versions':field_versions,
                            'view_versions':versions,'service_versions':context.plan.get('service_versions',{}),
                            'definition_versions':{source['id']:(definitions.get('field_definition',source['id']) or {}).get('version')
                                                   for field in fields.values() for source in field['sources']},
                            'scope':_scope(context),'source_issued_at':context.delivery['receipt']['issued_at'],
                            **({'data_read':context.delivery['receipt']['data_read']} if context.delivery['receipt'].get('data_read') else {})},
            },0,actor,'自动构建授权结果的数据集版本' if automatic else '确认基于授权交付的数据集质量版本')
    return {'id':version_id,'created_at':saved['updated_at'],'options':options,'report':_public(report),
            'sample':cleaner.subset(result),**({'automatic_actions':actions} if automatic else {})}


def read_product(context, product_id):
    product=context.store.get(KIND,product_id)
    if not product or any(product.get(key)!=value for key,value in {
        'actor':context.principal['id'],'level':level_for(context.principal),
        'flow_id':context.flow['id'],'delivery_id':context.delivery['id'],
    }.items()):
        raise DomainError('当前账户无权读取此数据集版本',403)
    if (product['engine_version']!=VERSION or
            product['input_digest']!=context.delivery['receipt']['result_digest']):
        raise DomainError('输入或规则引擎版本已变化，请重新生成',410)
    fields=fields_for(context)
    result,report=_compute(context,product['options'],fields)
    if digest(result)!=product['output_digest']:
        raise DomainError('数据集结果完整性校验失败，请从原结果重新生成',409)
    return product,result,report


def read_version(context, product_id):
    product,result,report=read_product(context,product_id)
    return {'id':product['id'],'created_at':product['updated_at'],'report':_public(report),
            'options':product['options'],'sample':cleaner.subset(result),
            **({'automatic_actions':product['automatic_actions']} if 'automatic_actions' in product else {})}
