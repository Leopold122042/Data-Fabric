"""Role-scoped user workbench projections and explicit query preparation."""
import asyncio
from hashlib import sha256
import json
import re
from datetime import datetime, timedelta, timezone
from time import perf_counter
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Query, Request, BackgroundTasks
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from platform_core.storage import DomainError, new_id
from platform_core.dataset_quality_demo import SERVICE_ID as LEGACY_QUALITY_DEMO
from platform_core.access import (require_action, require_resource, require_object_scope, can_read_management, table_ids_for_fields,
    can_read_execution, can_access_table, require_table_scope, require_plan_scope,
    project_result, level_for, account_permission)
from management.intake.flow import IntakeFlow
from management.catalog.field_library import FieldLibrary
from management.catalog import imaging_delivery
from management.intake.professional import bind_cleaning, professional_shape, workbench_policy
from management.intake.calculations import CALCULATION_LABELS
from management.intake import query_revision, skills
from management.intake.diagnosis_statistics import diagnosis_fields
from management.intake.assistant_services import SERVICE_QUERY_TEMPLATES, available_tools, template_fields
from management.catalog.cohort_coverage import COVERAGE_SERVICE, HBA1C_DATASET_SERVICE
from management.catalog.openalex import SEARCH as OPENALEX_SEARCH, STATS as OPENALEX_STATS
from management.catalog.operations_statistics import OPERATIONS_RECIPES
from management.services.datasets import (check_dataset_definition, dataset_metadata, dataset_service_shape,
    save_dataset_service)
from management.services import custom
from management.services import candidate_templates, discovery
from execution.security.output_policy import field_classification, policy_for


CAPABILITIES = (
    {'id':'query','kind':'query','name':'查询与关联',
     'description':'按目录字段筛选、排序，并沿已登记的关系组合不同表中的字段。',
     'query_text':'查【数据范围】，返回【所需字段】。'},
    {'id':'deduplicate','kind':'cleaning','name':'整行去重',
     'description':'比较所有输出列。完全相同的行合并，有一列不同就保留。',
     'query_text':'查【数据范围】，返回【所需字段】，按全部输出列整行去重，返回完整结果。'},
    {'id':'clean','kind':'cleaning','name':'数据清洗',
     'description':'检查缺失和异常，可按确认的规则去空格、统一日期、处理空值或换算。',
     'query_text':'查【数据范围】，返回【所需字段】，按【字段和规则】清洗，返回完整结果。'},
    {'id':'statistics','kind':'analysis','name':'统计分析',
     'description':'支持记录数、按字段去重计数、分组、均值、合计和最值。',
     'query_text':'对【数据范围】按【维度】分组，统计【指标及计算方式】。'},
)


def plan_preview(shape, plan):
    calculation=shape.get('calculation')
    analysis=shape.get('analysis_columns')
    columns=([item['name'] for item in analysis] if analysis else
             ['count'] if calculation else [field['name'] for field in shape['output_fields']])
    return {'output_columns':columns,
            'output_description':CALCULATION_LABELS[calculation['kind']] if calculation else '、'.join(columns),
            'table':' + '.join(table['name'] for table in shape['tables']),
            'filters':shape['filters'],'output_mode':plan['output_mode'],
            'join_path':shape.get('join_path',[]),'cleaning':shape.get('cleaning',[])}


def create_router(runtime, identity):
    router=APIRouter(prefix='/api/portal',tags=['用户工作台'])
    store=runtime.management.store
    def removed(uid):
        rec=store.get('personal_history_filter',sha256(uid.encode()).hexdigest())
        return rec.get('items',[]) if rec else []

    @router.get('/maintenance/history-filter')
    @router.get('/history-filter')
    def personal_history(request:Request):
        return JSONResponse(dict(items=removed(user(request)['id'])),headers={'Cache-Control':'no-store'})

    @router.post('/maintenance/history-filter')
    @router.post('/history-filter')
    def delete_history(request:Request,body:dict):
        uid=user(request)['id']
        key=body.get('key')
        if not isinstance(key,str) or not re.fullmatch(r'[a-z_]+:.{1,300}',key):
            raise DomainError('请选择要删除的记录')
        oid=sha256(uid.encode()).hexdigest()
        with store.atomic():
            rec=store.get('personal_history_filter',oid) or {}
            keys=rec.get('items',[])
            if key not in keys:
                store.save('personal_history_filter',oid,dict(items=keys+[key]),rec.get('version',0),uid,'从个人列表删除记录')
        return {'deleted':True}

    @router.get('/lineage-history')
    def lineage_history(request: Request, offset: int = 0):
        from execution.lineage_history import history
        return JSONResponse(history(runtime, user(request, 'delivery.read'), max(offset, 0)),
                            headers={'Cache-Control':'private, no-store'})

    intake=IntakeFlow(runtime)
    dataset_card_note='dataset_card_description'
    def user(request, action=None):
        principal=identity.principal(request)
        if action: require_action(principal,action)
        return principal
    def check_shape(principal,shape):
        from platform_core.resource_acl import current,Missing
        require_table_scope(principal,shape['tables'])
        if level_for(principal)==5:return
        scope=current(runtime)
        fields=shape.get('fields',[])
        scope.require(principal,fields,'discover')
        if any(not scope.visible(principal,k) for k in fields):
            raise Missing(scope,principal,[],'discover')
        checks=['overview']
        if len(shape['tables'])>1:checks.append('join')
        if shape.get('calculation'):checks.append('compute')
        missing={a:[k for k in fields if a not in scope.rights(principal,k)] for a in checks}
        if not shape.get('calculation') and fields:
            rights=set.intersection(*(scope.rights(principal,k) for k in fields))
            if not rights & {'view','mask','compute','sandbox'}:
                missing['view']=[k for k in fields if 'view' not in scope.rights(principal,k)]
        missing={a:keys for a,keys in missing.items() if keys}
        if missing:
            err=Missing(scope,principal,[k for keys in missing.values() for k in keys],next(iter(missing)))
            err.operations=list(missing)
            raise err

    def owned(flow_id, principal):
        flow=store.require('intake_flow',flow_id)
        demand=store.require('demand',flow['demand_id'])
        if not can_read_management(runtime,'demand',demand,principal):
            raise DomainError('无权查看这次查询',403)
        return flow
    def visible(principal):
        demands={d['id'] for d in store.list('demand') if can_read_management(runtime,'demand',d,principal)}
        return [f for f in store.list('intake_flow') if f.get('demand_id') in demands]
    def brief(flow):
        return {k:flow.get(k) for k in ('id','demand_id','request_text','state','query_mode','updated_at','created_by')}
    def query_permission_context(principal, available_tables):
        permission=account_permission(principal)
        return {'level':permission['level'],'visibility':permission['visibility'],
                'allowed_tables':[table['name'] for table in available_tables],
                'scope_limited':permission['level']<5}

    def can_recount(flow,principal):
        shape=flow.get('professional_preview') or {}
        policy=(flow.get('draft') or {}).get('execution_constraints') or {}
        return (flow['state']=='query_completed' and flow.get('created_by')==principal['id']
                and policy.get('min_group_size',5)>0 and bool(shape.get('calculation')))

    def dataset_template(service):
        return '运行「'+service['name']+'」并生成科研数据集'

    def dataset_card(service, principal, reason=None, in_scope=True):
        definition=service.get('dataset_definition') or service['dataset_builtin']
        note=store.get(dataset_card_note,service['id']) or {}
        owned=bool(service.get('dataset_definition') and service.get('provider')==principal['id'])
        editable=False
        if owned and service['lifecycle']!='retired':
            try:
                require_action(principal,'service.update')
                editable=True
            except DomainError:
                pass
        details=({'source_label':service.get('source_scope'),'dataset_grain':definition['grain'],
                  'output_fields':[column.get('label') or column['name'] for column in definition.get('columns',[])],
                  'parameter_labels':[parameter['label'] for parameter in definition['parameters']]}
                 if in_scope else {})
        return {'id':service['id'],'name':service['name'],'category':'科研数据集',
                'description':note.get('description',service['description']),'status':reason or '确认后运行',
                'input':'可调整已登记的筛选条件' if definition['parameters'] else '按已登记范围取数',
                'owned':owned,'edit_description':editable,'version':service['version'],
                'description_version':note.get('version',0),
                'dataset_service':True,'preview_before_execute':True,**details,
                'query_text':dataset_template(service)}

    def dataset_option(service):
        definition=service.get('dataset_definition') or service['dataset_builtin']
        return {'id':service['id'],'name':service['name'],'category':'科研数据集',
                'dataset_service':True,'template':dataset_template(service),
                'input_hint':'核对取数方案后运行。可预览结果，具备权限时下载完整数据集。',
                'parameters':[{key:param[key] for key in ('key','label','default','type') if key in param}
                              for param in definition['parameters']]}

    def can_register_dataset(flow, principal):
        if (flow.get('created_by')!=principal['id'] or flow.get('state')!='query_completed'
                or not flow.get('dataset_service') or not flow.get('query_draft')):
            return False
        try:
            require_action(principal,'service.create')
        except DomainError:
            return False
        return True

    def can_prepare_custom_service(principal):
        try:
            require_action(principal,'demand.create')
            require_action(principal,'demand.understand')
        except DomainError:
            return False
        return True

    def custom_service_kind(flow):
        if flow.get('dataset_service'):
            return 'dataset'
        shape=flow.get('professional_preview') or {}
        constraints=(flow.get('draft') or {}).get('execution_constraints') or {}
        if shape.get('calculation') or constraints.get('output_mode')=='aggregate':
            return 'analysis'
        return 'query'

    @router.get('/services')
    def services(request:Request):
        principal=user(request);require_resource(principal,'demand')
        can_prepare=can_prepare_custom_service(principal)
        tools=available_tools(runtime,principal)
        tool_by_id={tool['id']:tool for tool in tools}
        registered=[]
        owned_pending=[]
        for item in store.list('service'):
            if item['id']==LEGACY_QUALITY_DEMO:
                continue
            source_objects=item.get('source_objects') or []
            in_scope=True
            if source_objects:
                try:
                    require_object_scope(principal,store,source_objects)
                except DomainError:in_scope=False
            elif level_for(principal)<5:in_scope=False
            publishable=item.get('lifecycle')=='published' and can_read_management(runtime,'service',item,principal) and in_scope
            if item.get('dataset_definition'):
                reason=None
                if not in_scope:
                    reason='当前数据范围有变化'
                elif not publishable:
                    reason={'draft':'待发布','review':'审核中','trial':'试运行中','adjusting':'调整中',
                            'retired':'已下线'}.get(item.get('lifecycle'),'暂不可用')
                else:
                    try:
                        check_dataset_definition(store,item)
                    except DomainError:
                        reason='来源已变化，需重新核对'
                card=dataset_card(item,principal,reason,in_scope)
                if publishable and not reason:
                    registered.append(card)
                elif card['owned'] and in_scope:
                    owned_pending.append(card)
                continue
            if publishable:
                if item.get('dataset_builtin'):
                    if item['id'] in tool_by_id:
                        registered.append(dataset_card(item,principal))
                elif item['id']==COVERAGE_SERVICE or item['id'] in OPERATIONS_RECIPES:
                    tool=tool_by_id.get(item['id'])
                    if not tool:continue
                    recipe=OPERATIONS_RECIPES.get(item['id'])
                    example=(recipe['example'] if recipe else
                             '用现有数据查询2型糖尿病就诊的HbA1c检验覆盖率与结果分布，按同一次就诊计算。')
                    registered.append({'id':item['id'],'name':item['name'],
                        'category':recipe['service_category'] if recipe else '科研统计',
                        'description':item['description'],'status':'可调用',
                        'input':f'可选日期和{recipe["filter_field"]}' if recipe else '诊断编码、检验项目、可选日期及科室',
                        'source_label':tool['source_label'],'preview_before_execute':True,'query_text':example})
                else:
                    registered.append({'id':item['id'],'name':item.get('name',item['id']),'category':'已发布数据服务','description':item.get('description',''),'status':'已发布','input':'按服务规格'})
        level=level_for(principal)
        doris=runtime.management.catalog.doris
        from management.intake.semantic_query import people_count_options, supported_diabetes_services
        available=catalog(principal)
        diagnosis_tables=[table for table in available if any(diagnosis_fields(table))]
        if diagnosis_tables or supported_diabetes_services(available):
            registered.append({'id':'fn.stats','name':'统计服务','category':'实时统计',
                'description':'按诊断名称或 ICD‑10 编码统计去重患者人数和诊断记录数。也可按可用字段发起分组统计。',
                'status':'可调用' if any(table['connected'] for table in diagnosis_tables) else '请核对数据范围',
                'input':'统计指标、诊断名称或编码、筛选条件',
                'query_text':'统计普通感冒患者人数' if diagnosis_tables else '糖尿病患者人数'})
        people_options=people_count_options(available)
        if people_options:
            connected_tables={(table['source'],table['name']) for table in available if table['connected']}
            registered.append({'id':'fn.people_count','name':'数据集人数统计','category':'实时统计',
                'description':'选择数据集，在医疗数据中统计去重患者，在 OpenAlex 中统计去重作者。',
                'status':'可调用' if any(option[:2] in connected_tables for option in people_options) else '待连接',
                'input':'选择数据集和人员口径','query_text':'统计人数'})
        if level==5 and doris:
            for source,alias,service_id in doris.services():
                _, table=source.tables[alias]
                registered.append({'id':service_id,'name':f'{table} 记录数',
                    'category':'实时统计','description':'实时统计记录数。',
                    'status':'可调用' if doris.status(source.id)=='connected' else '待连接',
                    'input':'无参数','live_call':True})
        connected_ids={table['id'] for table in available if table.get('connected')}
        registered_by_id={item['id']:item for item in registered}
        openalex_examples={OPENALEX_SEARCH:'在 OpenAlex 查 5 篇开放获取的糖尿病论文，返回标题和 DOI。',
                           OPENALEX_STATS:'统计 OpenAlex 在 2026 年的文献数和引用次数。'}
        query_tools=[]
        for tool in tools:
            if tool.get('dataset_builtin') or not set(tool['source_objects'])<=connected_ids:
                continue
            item=registered_by_id.get(tool['id'],{})
            example=item.get('query_text') or openalex_examples.get(tool['id'])
            query_tools.append({'id':tool['id'],'name':tool['name'],
                                'category':item.get('category','已发布数据服务') if tool['output_mode']=='aggregate' else 'OpenAlex 文献',
                                **({'example':example} if example else {}),
                                'template_fields':template_fields(tool,runtime),
                                **SERVICE_QUERY_TEMPLATES.get(tool['id'],{})})
        for item in registered:
            if item.get('dataset_service'):
                service=store.require('service',item['id'])
                if set(service['source_objects'])<=connected_ids:
                    query_tools.append(dataset_option(service))
        query_tool_by_id={tool['id']:tool for tool in query_tools}
        cards=[]
        for service in [*registered,*owned_pending]:
            sid=service['id']
            option=query_tool_by_id.get(sid)
            tool=tool_by_id.get(sid)
            if service.get('dataset_service'):
                kind='dataset'
                runnable=option is not None
                if not runnable and service['status']=='确认后运行':
                    service={**service,'status':'来源暂不可用'}
            elif (service['category'] in ('实时统计','医疗运营统计','科研统计')
                  or sid==OPENALEX_STATS or (tool or {}).get('output_mode')=='aggregate'):
                kind='analysis'
                runnable=option is not None if tool else service['status']=='可调用'
            else:
                kind='query'
                runnable=option is not None
            runnable=runnable and can_prepare
            if runnable or service.get('owned'):
                cards.append({**service,'kind':kind,'runnable':runnable,
                    'description':(service.get('description') or (tool or {}).get('description','')),
                    'source_label':service.get('source_label') or (tool or {}).get('source_label'),
                    'output_fields':service.get('output_fields') or list((tool or {}).get('column_labels',{}).values()),
                    'query_text':service.get('query_text') or (option or {}).get('example') or (option or {}).get('template')})
        custom_cards=[]
        saved_custom=store.list(custom.KIND)
        signatures=discovery.DiscoveryCatalog(runtime) if any(
            service.get('source_signatures') for service in saved_custom) else {}
        for service in saved_custom:
            try:
                require_object_scope(principal,store,service.get('source_objects') or [])
            except DomainError:
                continue
            if not (card:=custom.service_card(store,service,principal)):
                continue
            if any(not signatures.matches(oid,digest) for oid,digest in service.get('source_signatures',{}).items()):
                card['status']='来源已变化 · 运行时重新核对'
            kind=service.get('kind') or custom_service_kind(store.get('intake_flow',service.get('trial_flow') or '') or {})
            card.update(owned=card['editable'],kind=kind,
                        runnable=card['runnable'] and can_prepare and set(service['source_objects'])<=connected_ids,
                        shared_label='工作台共享' if card['shared'] else '仅自己可用')
            if card['owned'] and not card['runnable'] and card['status']==card['shared_label']:
                card['status']='来源暂不可用'
            if card['owned'] or card['runnable']:
                custom_cards.append(card)
        return {'services':cards+custom_cards,
                'capabilities':list(CAPABILITIES) if can_prepare and connected_ids else [],
                'query_tools':query_tools,
                'can_prepare_custom_service':can_prepare,
                'openalex_sync':runtime.openalex.status() if runtime.openalex is not None and any(t['source']=='openalex' for t in available) else None,
                'doris_sources':doris.statuses() if level==5 and doris else [],
                'doris_config_error':doris.config_error if level==5 and doris else None,
                'permission':{'level':level,'label':f'{level}级 · '+principal.get('visibility','按账户权限提供服务'),
                              'dataset_tables':principal.get('dataset_tables',[])},
                'composition':{'enabled':True,'message':'确认查询意图后，自动按账户等级和数据范围执行；每一步保留来源、版本和运行记录。'}}

    @router.post('/services/{service_id}/description')
    async def edit_dataset_card(service_id:str, request:Request):
        principal=user(request,'service.update')
        body=await request.json()
        if not isinstance(body,dict):
            raise DomainError('请填写数据集用途说明')
        description=custom.text_value(body,'description','数据集用途说明',800)
        with store.atomic():
            service=store.require('service',service_id)
            if (not service.get('dataset_definition') or service.get('provider')!=principal['id']
                    or service.get('lifecycle')=='retired'):
                raise DomainError('只有创建者可以修改这项数据集的卡片说明',403)
            current=store.get(dataset_card_note,service_id) or {}
            version=current.get('version',0)
            if (type(body.get('expected_version')) is not int or body['expected_version']!=service['version']
                    or type(body.get('description_version')) is not int or body['description_version']!=version):
                raise DomainError('服务说明已变化，请刷新后修改',409)
            note=store.save(dataset_card_note,service_id,{'description':description},version,
                            principal['id'],'修改科研数据集卡片说明')
        return {'description':note['description'],'description_version':note['version']}

    @router.post('/services/{service_id}/run-live')
    def run_live_service(service_id:str,request:Request):
        principal=user(request,'demand.create')
        if level_for(principal)!=5:
            raise DomainError('当前账户等级无权调用此实时数据服务',403)
        doris=runtime.management.catalog.doris
        service=next((item for item in doris.services() if item[2]==service_id),None) if doris else None
        if service is None:
            raise DomainError('实时服务未发布或已撤回',404)
        source,alias,_=service
        table=next((item for item in runtime.management.catalog.objects(source_id=source.id,kind='table',status='active')
                    if item['name']==alias),None)
        if table is None:
            raise DomainError('实时服务尚未完成目录扫描，请检查数据源和 VPN 连接',503)
        require_table_scope(principal,[table])
        from platform_core.residency import restricted_source
        if restricted_source(store,source.id):raise DomainError('请通过源端计算执行',403)
        doris.for_table(source.id,alias,[table])
        evidence={'object_kind':'service','object_id':service_id,'object_version':table['version'],
                  'environment':store.environment,'actor':principal['id'],
                  'task_scope':{'source_id':source.id,'table_id':table['id'],'operation':'count'}}
        runtime.management.evidence.record({**evidence,'status':'started'})
        started=perf_counter()
        try:
            count=source.count(alias)
            if restricted_source(store,source.id):raise DomainError("策略已变更",403)
            current=user(request)
            if current['id']!=principal['id'] or level_for(current)!=5:
                raise DomainError('账户权限已变化，未返回服务结果',403)
            latest=store.require('object',table['id'])
            if latest['version']!=table['version'] or latest['status']!='active':
                raise DomainError('数据源结构发生变化，请重新调用服务',409)
        except DomainError as exc:
            runtime.management.evidence.record({**evidence,'status':'failed','error':str(exc)})
            raise
        record=runtime.management.evidence.record({**evidence,'status':'success',
            'latency_ms':round((perf_counter()-started)*1000,2),'suppressed':count is None})
        return {'service_id':service_id,'count':count,'suppressed':count is None,
                'source_id':source.id,'evidence_id':record['id']}
    def catalog(principal, objects=None):
        from platform_core.resource_acl import current
        scope=current(runtime)
        from management.catalog.grading import catalog_rows
        grades={r['id']:r['level'] for r in catalog_rows(store)}
        definitions={r['field_id']:r for r in FieldLibrary(store).items() if r['status']!='retired'}
        source_names={source['id']:source['name'].strip() or None for source in store.list('source')
                      if isinstance(source.get('name'), str)}
        if objects is None:
            objects=[o for o in store.list('object') if o.get('status')=='active']
        from collections import defaultdict
        fields_by_table=defaultdict(list)
        for obj in objects:
            if obj.get('kind')=='field':
                fields_by_table[obj.get('parent_id')].append(obj)
        tables=[]
        for table in objects:
            if table.get('kind')!='table' or not can_access_table(principal,table):continue
            fields=[]
            for field in fields_by_table[table['id']]:
                allowed=scope.rights(principal,field['id'])
                if not scope.visible(principal,field['id']):continue
                definition=definitions.get(field['id'],{})
                conversion=field.get('structure',{}).get('conversion') or {}
                fields.append({'unit':field.get('structure',{}).get('unit') or definition.get('unit',''),
                    'unit_mode':conversion.get('mode',''),'source_unit':conversion.get('source',''),
                    'permissions':sorted(allowed),'grade':grades.get(field['id'],3),'id':field['id'],'name':field['name'],'label':definition.get('label') or field['name'],
                    'definition':definition.get('definition',''),'aliases':definition.get('aliases',[]) if definition.get('status')=='confirmed' else [],
                    'status':definition.get('status','draft'),
                    'classification':field_classification(field),'type':field.get('structure',{}).get('type','unknown')})
            if not fields and level_for(principal)<5:continue
            tables.append({'permissions':sorted(scope.rights(principal,table['id'])),'grade':max((f['grade'] for f in fields),default=3),'id':table['id'],'name':table.get('table') or table['name'],'source':table.get('source_id'),
                'source_label':source_names.get(table.get('source_id')),
                'connected':intake._source_connection_status(table)=='connected','fields':fields,
                'label':table.get('meaning') or table['name'],
                'physical_name':table.get('structure',{}).get('physical_name')})
        return tables

    def field_change_view(principal, tables):
        from medsim import SOURCE_DEFS

        monitor = runtime.field_changes
        visible_tables = {table['id']: table for table in tables}
        source_names = {source['id']: source['name'] for source in SOURCE_DEFS}
        for table in tables:
            if table.get('source_label'):
                source_names[table['source']] = table['source_label']
        changes = []
        for change in monitor.recent():
            table = visible_tables.get(change['table_id'])
            if not table or table['source'] != change['source_id']:
                continue
            if level_for(principal)<5:
                from platform_core.resource_acl import current
                scope=current(runtime)
                if not all(scope.visible(principal,f) for f in scope.children.get(table['id'],[])):continue
            changes.append({**change, 'table_label': table['label'],
                            'source_label': source_names.get(table['source'], table['source'])})
        visible_sources = {table['source'] for table in tables}
        status = monitor.status()
        failed = [source for source in status['failed_sources']
                  if level_for(principal) == 5 or source['source_id'] in visible_sources]
        return {'field_changes': changes, 'field_change_status': {**status, 'failed_sources': failed}}

    @router.get('/maintenance/status')
    def maintenance_status(request:Request):
        skill_admin(request)
        return runtime.service_discovery.status()

    @router.get('/maintenance/skills')
    @router.get('/skills')
    def list_skills(request:Request):
        principal=user(request,'demand.understand')
        can_manage=level_for(principal)==5 and '/maintenance/' in request.url.path
        return {'skills':skills.definitions(store,can_manage),'can_manage':can_manage}

    def skill_admin(request):
        principal=user(request,'service.update')
        if level_for(principal)!=5:
            raise DomainError('只有 5 级账户可以维护 Skill',403)
        return principal

    @router.post('/skills/{skill_id}/draft')
    async def draft_skill(skill_id:str,request:Request):
        principal=skill_admin(request)
        body=await request.json()
        if not isinstance(body,dict):
            raise DomainError('请提交有效的 Skill 草稿')
        return {'draft':skills.save_draft(store,skill_id,body,principal['id'])}

    @router.post('/skills/{skill_id}/publish')
    async def publish_skill(skill_id:str,request:Request):
        principal=skill_admin(request)
        body=await request.json()
        if not isinstance(body,dict):
            raise DomainError('请提交有效的发布信息')
        with runtime.execution.lock,store.atomic():
            if isinstance(body.get('flow_id'),str):
                flow=owned(body['flow_id'],principal)
                flow=intake.reconcile_execution(flow,principal['id'])
                if flow.get('delivery_id') and flow.get('state')=='query_completed':
                    plan=runtime.execution.get(flow['execution_plan_id'],flow['execution_plan_version'])
                    require_plan_scope(principal,runtime,plan)
                    runtime.execution.current(plan)
                    runtime.execution.delivery.read(flow['delivery_id'],principal['id'],plan)
            return {'published':skills.publish(store,skill_id,body,principal['id'])}

    def skill_execution(flow,principal,plan):
        if not plan or not can_read_execution(runtime,'plan',plan,principal):
            return None
        job=runtime.execution.store.get('job',flow.get('job_id',''))
        if not job:
            return None
        evidence=runtime.execution.evidence.store.get('run',job['id']) or {}
        return {'elapsed_ms':evidence.get('latency_ms'),'state':job['state']}

    def metadata_skill_result(flow,principal,available):
        selection=flow['skill_metadata']
        matches=selection['selections']
        if flow['skill']['id']=='catalog':
            return skills.catalog_result(store,available,matches)
        observed=field_change_view(principal,available)
        fields_by_table={item['table_id']:set(item['fields']) for item in matches}
        changes=[]
        allowed_nodes={t['id']:t['label'] for t in available}
        allowed_nodes.update({f['id']:t['label']+' · '+f['label'] for t in available for f in t['fields']})
        for service in store.list('service'):
            sources=service.get('source_objects') or []
            if (sources and set(sources)<=allowed_nodes.keys()
                    and can_read_management(runtime,'service',service,principal)):
                allowed_nodes[service['id']]=service['name']
        for change in observed['field_changes']:
            matched=fields_by_table.get(change['table_id'])
            if not selection['all'] and (matched is None or matched and change['name'] not in matched):
                continue
            downstream = (runtime.management.catalog.impact(change['field_id'])['downstream']
                          if change['field_id'] else [])
            changes.append({**change,'downstream':[allowed_nodes[node] for node in downstream if node in allowed_nodes]})
            if len(changes)>=101:
                break
        return {'changes':changes[:100],'more':len(changes)>100,'status':observed['field_change_status'],
                'matched':bool(selection['all'] or any(t['id'] in fields_by_table for t in available))}

    def metadata_skill_response(flow,principal,available):
        # Reproject on every read, so account downgrades apply to history as well.
        require_resource(principal,'object')
        result=metadata_skill_result(flow,principal,available)
        public={k:v for k,v in flow.items() if k!='skill_metadata'}
        return {'flow':{**public,'skill_result':result},'demand':store.require('demand',flow['demand_id'])}

    @router.get('/overview')
    def overview(request:Request):
        principal=user(request);require_resource(principal,'overview');require_resource(principal,'demand')
        latest={}
        for flow in sorted(visible(principal),key=lambda f:f.get('updated_at','')):
            latest[flow['demand_id']]=flow
        rows=sorted(latest.values(),key=lambda f:f.get('updated_at',''),reverse=True)
        hidden=set(removed(principal['id']))
        rows=[f for f in rows if 'recent:'+f['id'] not in hidden]
        for j in store.list('editable_workflow'):
            if j['owner']!=principal['id'] or 'recent:'+j['id'] in hidden:continue
            rows.append(dict(id=j['id'],request_text=j['goal'],query_mode='composer',updated_at=j['updated_at'],
                             state={'done':'query_completed','pending':'待确认','partial':'部分完成','running':'执行中'}.get(j['status'],j['status'])))
        rows.sort(key=lambda r:r['updated_at'],reverse=True)
        today=datetime.now(ZoneInfo('Asia/Shanghai')).date()
        trend=[]
        for offset in range(6,-1,-1):
            day=today-timedelta(days=offset);count=0
            for flow in rows:
                date=datetime.fromisoformat(flow['updated_at']).astimezone(ZoneInfo('Asia/Shanghai')).date()
                count+=date==day
            trend.append({'date':day.isoformat(),'count':count})
        tables=catalog(principal)
        return {'tables':len(tables),'fields':sum(len(t['fields']) for t in tables),
                'sources':len({t['source'] for t in tables if t['connected']}),
                'completed':sum(f.get('state')=='query_completed' for f in rows),
                'query_count':len(rows),'trend':trend,'recent':[brief(f) for f in rows[:8]],
                'scope':'我的可见查询' if principal['role']=='requester' else '当前角色可见查询',
                **field_change_view(principal,tables)}

    @router.get('/field-changes')
    def get_field_changes(request:Request):
        principal=user(request);require_resource(principal,'object')
        tables=[{'id':row['id'],'source':row['source_id'],'label':row.get('meaning') or row['name']}
                for row in store.list('object')
                if row.get('status')=='active' and row.get('kind')=='table' and can_access_table(principal,row)]
        source_names={row['id']:row.get('name') for row in store.list('source')}
        for table in tables:
            table['source_label']=source_names.get(table['source'])
        return field_change_view(principal,tables)

    @router.get('/field-changes/stream')
    async def field_change_stream(request: Request):
        def visible_revision():
            changes = get_field_changes(request)['field_changes']
            return sha256(json.dumps(changes, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

        scan_revision = runtime.field_changes.notification_revision()
        prepared = await run_in_threadpool(visible_revision)

        async def updates():
            current, seen = prepared, scan_revision
            yield f'event: field-changes\ndata: {current}\n\n'
            for tick in range(1, 31):
                await asyncio.sleep(2)
                if await request.is_disconnected():
                    return
                revision = await run_in_threadpool(runtime.field_changes.notification_revision)
                if revision != seen:
                    seen = revision
                    try:
                        updated = await run_in_threadpool(visible_revision)
                    except DomainError:
                        return
                    if updated != current:
                        current = updated
                        yield f'event: field-changes\ndata: {current}\n\n'
                if tick % 8 == 0:
                    yield ': heartbeat\n\n'

        return StreamingResponse(updates(), media_type='text/event-stream',
                                 headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})

    @router.get('/catalog')
    def get_catalog(request:Request, include_relations:bool=False):
        principal=user(request);require_resource(principal,'object')
        if not include_relations:
            return {'tables':catalog(principal)}
        from management.catalog.graph import graph_relationships
        from management.catalog.query_links import ENTITY_BASIS, executable_links
        objects=[obj for obj in store.list('object') if obj.get('status')=='active']
        tables=catalog(principal, objects)
        _,_,edges=executable_links(store,{table['id'] for table in tables})
        return {'tables':tables, 'relations':graph_relationships(tables, objects, store.list('relation'),
                    intake._has_confirmed_patient_id_link,
                    lambda left,right:edges.get(tuple(sorted((left,right))))==ENTITY_BASIS),
                **field_change_view(principal,tables)}

    @router.get('/ai/providers')
    def ai_providers(request:Request):
        principal=user(request,'demand.understand')
        from management.intake.ollama import IntakeLLM
        return IntakeLLM.provider_options()

    @router.get('/queries/{flow_id}')
    def get_query(flow_id:str,request:Request):
        principal=user(request);flow=owned(flow_id,principal)
        flow=intake.reconcile_execution(flow,principal['id'])
        if flow.get('query_mode')=='metadata_skill':
            return metadata_skill_response(flow,principal,catalog(principal))
        if flow.get('skill') and flow['state']=='waiting_manual_spec_confirmation':
            try:
                skills.require_current(store,flow)
            except DomainError as exc:
                flow={**flow,'state':'attention','query_error':str(exc),'user_guidance':None}
        if (flow.get('query_mode')=='semantic' and flow['state']=='awaiting_chain_confirmation'
                and flow.get('created_by')==principal['id'] and level_for(principal)==5
                and 'clarification_answers' not in flow and '\n用户补充：' in flow.get('request_text','')):
            from management.intake.semantic_query import prepare, query_dialogue, legacy_diabetes_choice
            available=catalog(principal)
            with store.atomic():
                flow=store.require('intake_flow',flow_id)
                selected=legacy_diabetes_choice(flow,available)
                if selected:
                    require_action(principal,'demand.understand')
                    text,history=query_dialogue(flow)
                    flow=prepare(runtime,text,principal['id'],available,flow,selected_intent=selected,
                                 clarifications=history,permission_context=query_permission_context(principal,available))
        plan=runtime.execution.store.get('plan',flow.get('execution_plan_id',''),flow.get('execution_plan_version'))
        if plan:
            require_plan_scope(principal,runtime,plan)
        elif flow.get('service_versions'):
            stale=stale_service_plan(flow, principal)
            if stale:
                flow={**flow,'state':'attention','query_error':stale,'user_guidance':None}
            elif (COVERAGE_SERVICE in flow['service_versions']
                  and flow['state']=='waiting_manual_spec_confirmation'):
                assistant_plan=flow.get('assistant_plan') or {}
                steps=assistant_plan.get('steps') or []
                if len(steps)==1 and not steps[0].get('method_steps'):
                    from execution.service_tools import coverage_descriptor

                    step={**steps[0],'method_steps':coverage_descriptor()['method_steps']}
                    flow={**flow,'assistant_plan':{**assistant_plan,'steps':[step]}}
        elif flow.get('query_draft'):
            shape=professional_shape(flow['query_draft'],store,complete_dataset=bool(flow.get('dataset_service')))
            check_shape(principal,shape)
        timing=skill_execution(flow,principal,plan) if flow.get('skill') else None
        if timing:
            flow={**flow,'skill_execution':timing}
        from management.catalog.grading import decide, switches
        grade=decide(runtime,plan) if plan else None
        from platform_core.resource_acl import plan_rights
        from management.catalog.products import assess
        rights=plan_rights(runtime,principal,plan) if plan else set()
        from execution.result_downloads import release
        downloads=bool(plan and release(runtime,plan,principal,flow=flow)['can_download'])
        return {'flow':flow,'can_recount':can_recount(flow,principal),
                'can_edit_query':can_edit_query(flow,principal),
                'can_register_dataset_service':can_register_dataset(flow,principal),
                'can_download':bool(downloads and plan.get('circulation_mode')=='download'
                and can_read_execution(runtime,'plan',plan,principal)),
                'demand':store.require('demand',flow['demand_id'])}

    @router.get('/queries/{flow_id}/cleaning')
    def get_cleaning(flow_id: str, delivery_id: str, request: Request):
        from execution.cleaning_product import cleaning_input, describe

        principal = user(request, 'delivery.read')
        with runtime.execution.lock, store.lock:
            context = cleaning_input(runtime, flow_id, delivery_id, principal)
            return JSONResponse(describe(context), headers={'Cache-Control':'no-store'})

    @router.get('/queries/{flow_id}/cleaning/{product_id}')
    def get_cleaned(flow_id: str, product_id: str, delivery_id: str, request: Request):
        from execution.cleaning_product import cleaning_input, public_report, read_product, subset

        principal = user(request, 'delivery.read')
        with runtime.execution.lock, store.lock:
            context = cleaning_input(runtime, flow_id, delivery_id, principal)
            product, result, report = read_product(context, product_id)
            return JSONResponse({'id':product['id'],'sample':subset(result),'report':public_report(report)}, headers={'Cache-Control':'no-store'})

    @router.post('/queries/{flow_id}/cleaning/{action}')
    async def prepare_cleaning(flow_id: str, action: str, request: Request):
        from execution.cleaning_product import apply, cleaning_input, preview

        principal = user(request, 'delivery.read')
        try:
            body = await request.json()
        except ValueError:
            raise DomainError('请提交有效的清洗参数') from None
        if action not in ('preview','apply'):
            raise DomainError('所选清洗操作不存在', 404)
        delivery_id = body.get('delivery_id') if isinstance(body, dict) else None
        if not isinstance(delivery_id, str) or not delivery_id:
            raise DomainError('请先读取需要清洗的查询结果')

        def run():
            with runtime.execution.lock, store.lock:
                context = cleaning_input(runtime, flow_id, delivery_id, principal)
                return (preview if action == 'preview' else apply)(context, body)

        return JSONResponse(await run_in_threadpool(run), headers={'Cache-Control':'no-store'})

    @router.get('/queries/{flow_id}/previous-result')
    def previous_query_result(flow_id:str, delivery_id:str, request:Request):
        from execution.result_downloads import read_active_delivery
        from platform_core.access import project_result

        principal=user(request,'delivery.read')
        execution=runtime.execution
        with execution.lock, store.lock:
            flow=store.require('intake_flow',flow_id)
            if not can_read_management(runtime,'demand',store.require('demand',flow['demand_id']),principal):
                raise DomainError('当前账户无权读取此结果',403)
            _,delivery,grant=read_active_delivery(runtime,flow,delivery_id,principal)
            previous=execution.store.get('delivery',delivery['receipt'].get('comparison_delivery_id') or '')
            if not previous or previous['state']!='available':
                raise DomainError('上一版交付已失效或不可用',410)
            plan=execution.get(previous['plan_id'],previous['plan_version'])
            require_plan_scope(principal,runtime,plan)
            from management.catalog.grading import direct
            from platform_core.resource_acl import plan_rights
            plan_rights(runtime,principal,plan,'view')
            direct(runtime,plan,principal)
            previous=execution.delivery.read(previous['id'],principal['id'],plan)
            result=project_result(previous['result'],principal,grant['min_group_size'],
                                  calculation=(plan.get('execution_policy') or {}).get('calculation'))
            response={'columns':result['columns'],'rows':result['rows'][:20],
                      'row_count':len(result['rows']),'read_at':previous['receipt']['data_read']['read_at']}
        return JSONResponse(response,headers={'Cache-Control':'no-store'})

    @router.get('/queries/{flow_id}/dataset-quality')
    def dataset_quality_options(flow_id:str, delivery_id:str, request:Request):
        from execution.dataset_quality_product import context_for, describe

        principal=user(request,'delivery.read')
        with runtime.execution.lock, store.lock:
            result=describe(context_for(runtime,flow_id,delivery_id,principal))
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.get('/queries/{flow_id}/dataset-quality/version/{product_id}')
    def dataset_quality_version(flow_id:str, product_id:str, delivery_id:str, request:Request):
        from execution.dataset_quality_product import context_for, read_version

        principal=user(request,'delivery.read')
        with runtime.execution.lock, store.lock:
            result=read_version(context_for(runtime,flow_id,delivery_id,principal),product_id)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.post('/federation/{action}')
    def federation(action:str, body:dict, request:Request):
        from execution.federation import handle
        result=handle(runtime,user(request,'delivery.read'),action,body)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    from execution.product_view import FileQueue
    files=FileQueue()

    @router.post('/queries/{flow_id}/product-file')
    def product_file(flow_id:str,body:dict,request:Request,tasks:BackgroundTasks):
        result=files.request(runtime,user(request,'delivery.read'),flow_id,body,tasks)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.post('/queries/{flow_id}/version-table')
    def version_table(flow_id:str, body:dict, request:Request):
        from execution.result_downloads import read_download,quality_download
        from execution.dataset_quality_product import context_for, read_product
        principal=user(request,'delivery.read')
        delivery_id=body.get('delivery_id')
        product=body.get('product')
        if not isinstance(delivery_id,str) or not isinstance(product,str) or len(product)>100:
            raise DomainError('请选择有效的结果版本')
        with runtime.execution.lock, store.lock:
            if body.get('export') is True:
                delivery,result,labels=read_download(runtime,flow_id,delivery_id,principal)
                if product:
                    pack,result,_=quality_download(runtime,flow_id,delivery,labels,principal,product)
                runtime.execution.store.save('table_export',new_id('EXPORT'),dict(delivery=delivery_id,product=product),0,principal['id'],'导出已授权结果表')
                if body.get('parquet') is True:
                    from execution.product_view import parquet
                    return JSONResponse(parquet(result),headers={'Cache-Control':'no-store'})
                if product and body.get('report') is True:
                    report=pack['dataset_quality_report']
                    return JSONResponse({'report':{k:report[k] for k in ('before','after','scope','recommendations')}},
                                        headers={'Cache-Control':'no-store'})
            else:
                page=body.get('page',0)
                if type(page)!=int or not 0<=page<4 or not product:raise DomainError('请选择版本和页码')
                ctx=context_for(runtime,flow_id,delivery_id,principal)
                _,table,_=read_product(ctx,product)
                result=dict(columns=table['columns'],units=table.get('units',{}),rows=len(table['rows']),preview=table['rows'][page*50:page*50+50])
        return JSONResponse(dict(columns=result['columns'],rows=result['rows'],**({'units':result['units']} if result.get('units') else {}),**({'preview':result['preview']} if 'preview' in result else {})),headers={'Cache-Control':'no-store'})

    @router.post('/queries/{flow_id}/analysis/{action}')
    def analyze_delivery(flow_id:str, action:str, body:dict, request:Request, tasks:BackgroundTasks):
        from execution.analysis_flow import handle, authorize
        principal=user(request,'delivery.read')
        owner=principal['id']
        db=runtime.execution.store
        if action=='submit' and runtime.account_store.account(owner):
            delivery=body.get('delivery_id')
            authorize(runtime,principal,flow_id,delivery)
            if body.get('confirmed') is not True:raise DomainError('请先确认分析步骤')
            job=new_id('ANJOB')
            info=dict(owner=owner,flow=flow_id,delivery=delivery,status='queued')
            db.save('analysis_task',job,info,0,owner,'已提交分析任务')
            def execute():
                from platform_core.resource_acl import state
                token=state.set(None)
                try:
                    db.save('analysis_task',job,{**info,'status':'running'},1,owner,'正在执行分析')
                    account=runtime.account_store.account(owner)
                    if not account or account.get('must_change_password') or level_for(account)!=level_for(principal):
                        raise DomainError('账户权限已变化，请重新登录')
                    run=handle(runtime,account,flow_id,'run',body)
                    info.update(status='done',run_id=run['id'])
                except Exception as exc:
                    info.update(status='failed',message=str(exc) if isinstance(exc,DomainError) else '分析失败，请重试')
                finally:
                    state.reset(token)
                db.save('analysis_task',job,info,2,owner,'分析任务结束')
            tasks.add_task(execute)
            result={'job':job}
        elif action=='status':
            job=db.require('analysis_task',body.get('job',''))
            if (owner,flow_id,body.get('delivery_id'))!=(job['owner'],job['flow'],job['delivery']):
                raise DomainError('任务不属于当前交付',403)
            result={k:job[k] for k in ('status','message','run_id') if k in job}
        else:
            result=handle(runtime,principal,flow_id,'run' if action=='submit' else action,body)
            if action=='export' and body.get('parquet') is True and body.get('format')=='table':
                from execution.product_view import parquet
                result=parquet(result)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.post('/my-analysis/{action}')
    def personal_analysis(action:str, body:dict, request:Request):
        from execution.analysis_space import handle
        result=handle(runtime,user(request,'delivery.read'),action,body)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.post('/sandbox/{action}')
    def sandbox(action:str,body:dict,request:Request):
        from execution.sandbox_products import handle
        return JSONResponse(handle(runtime,user(request,'delivery.read'),action,body),
                            headers={'Cache-Control':'no-store'})

    @router.post('/research/{action}')
    def research(action:str, body:dict, request:Request):
        from execution.research import handle
        result=handle(runtime,user(request,'delivery.read'),action,body)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.post('/queries/{flow_id}/dataset-quality/{action}')
    def build_dataset_quality(flow_id:str, action:str, body:dict, request:Request):
        from execution.dataset_quality_product import apply, automatic, context_for, preview

        principal=user(request,'delivery.read')
        delivery_id=body.get('delivery_id')
        if not isinstance(delivery_id,str) or not delivery_id:
            raise DomainError('请先选择需要检查的查询结果')
        handlers = {'preview': preview, 'apply': apply, 'auto': automatic}
        if action not in handlers:
            raise DomainError('所选数据集操作不存在',404)
        with runtime.execution.lock, store.lock:
            context=context_for(runtime,flow_id,delivery_id,principal)
            result=handlers[action](context,body)
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    @router.get('/queries/{flow_id}/image')
    def read_image(flow_id:str,request:Request,delivery_id:str,column:str,key:str,
                   frame:int|None=Query(default=None,ge=1),overlay:str|None=None):
        principal=user(request)
        args=imaging_delivery.delivery_assets(runtime,principal,flow_id,delivery_id,column,[key])
        payload=imaging_delivery.preview(runtime,*args,key,frame,overlay)
        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}
        if frame is None:
            plan_id=store.require('intake_flow',flow_id)['execution_plan_id']
            plan=runtime.execution.store.require('plan',plan_id)
            from execution.result_downloads import release
            payload['can_bundle']=payload['can_bundle'] and release(runtime,plan,principal)['can_download']
            return JSONResponse(payload,headers=headers)
        png,overlaid=payload
        runtime.management.evidence.record({'object_kind':'source','object_id':args[0]['id'],
            'object_version':args[0]['version'],'environment':store.environment,'status':'success',
            'task_scope':'imaging_preview','actor':principal['id'],'delivery_id':delivery_id})
        return Response(png,media_type='image/png',headers={**headers,'X-MedFabric-Overlay':'1' if overlaid else '0'})

    @router.get('/queries/{flow_id}/image-bundle')
    def download_images(flow_id:str,request:Request,delivery_id:str,column:str,key:list[str]=Query()):
        principal=user(request)
        source,snapshot,_=imaging_delivery.delivery_assets(runtime,principal,flow_id,delivery_id,column,key,export=True)
        archive=imaging_delivery.bundle(runtime,source,snapshot,key)
        try:
            imaging_delivery.delivery_assets(runtime,principal,flow_id,delivery_id,column,key,export=True)
            runtime.management.evidence.record({'object_kind':'source','object_id':source['id'],
                'object_version':source['version'],'environment':store.environment,'status':'success',
                'task_scope':'imaging_bundle','actor':principal['id'],'delivery_id':delivery_id,'series_count':len(set(key))})
        except BaseException:
            archive.close()
            raise

        def blocks():
            with archive:
                yield from iter(lambda:archive.read(1024*1024),b'')

        return StreamingResponse(blocks(),media_type='application/zip',headers={
            'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
            'Content-Disposition':'attachment; filename="medfabric-imaging-dataset.zip"'})

    @router.post('/queries/{flow_id}/dataset-service')
    async def register_dataset_from_query(flow_id:str,request:Request):
        principal=user(request,'service.create')
        flow=owned(flow_id,principal)
        if not can_register_dataset(flow,principal):
            raise DomainError('请从已完成且属于当前账户的科研数据集登记服务',403)
        body=await request.json()
        if not isinstance(body,dict) or body.get('id'):
            raise DomainError('请填写新的数据集服务定义')
        return save_dataset_service(runtime,body,principal,sql=flow['query_draft'])

    def planning_catalog(principal, context=None):
        available=catalog(principal)
        if context:
            service=custom.current_service(store,context,principal)
            if not context['trial']:
                source_ids=set(service['source_objects'])
                available=[table for table in available if table['id'] in source_ids]
            elif 'candidate_scope' in context:
                source_ids=set(context['candidate_scope'])
                available=[table for table in available if table['id'] in source_ids]
        return available

    def planning_inputs(principal, context=None):
        available=planning_catalog(principal,context)
        tools=available_tools(runtime,principal)
        if context and (not context['trial'] or 'candidate_scope' in context):
            source_ids={table['id'] for table in available}
            tools=[tool for tool in tools if set(tool['source_objects'])<=source_ids]
        return available,tools

    def can_edit_query(flow, principal):
        return (flow.get('created_by')==principal['id'] and query_revision.editable(flow)
                and can_prepare_custom_service(principal))

    def revision_context(flow_id, principal):
        flow=owned(flow_id,principal)
        if not can_edit_query(flow,principal):
            raise DomainError('当前账户或查询状态不支持修改此方案',403)
        skills.require_current(store,flow,principal)
        candidate=flow.get('candidate_query')
        available,tools=candidate_planning(principal,candidate) if candidate else planning_inputs(principal)
        if flow['query_mode']=='assistant_service':
            require_current_tools(flow,principal)
            current={tool['id']:tool for tool in tools}
            if not flow['service_versions'].keys()<=current.keys():
                raise DomainError('当前方案中的服务已超出可用范围',403)
            connected={table['id'] for table in available if table.get('connected')}
            if any(not set(current[sid]['source_objects'])<=connected for sid in flow['service_versions']):
                raise DomainError('当前方案所需服务的数据源未连接，请恢复后重试',503)
        elif not any(table['name']==flow['semantic_intent']['entity'] for table in available):
            raise DomainError('查询基础表已超出当前账户的可用目录范围',403)
        return flow,available,tools

    @router.get('/queries/{flow_id}/revision')
    def query_revision_options(flow_id:str,request:Request):
        principal=user(request,'demand.understand')
        flow,available,tools=revision_context(flow_id,principal)
        if flow['query_mode']=='assistant_service':
            return query_revision.service_editor(flow,tools)
        return query_revision.editor(flow,available)

    @router.post('/queries/{flow_id}/revision')
    def update_query_revision(flow_id:str,body:dict,request:Request):
        principal=user(request,'demand.understand')
        from management.intake.semantic_query import prepare, query_dialogue

        with store.atomic():
            flow,available,tools=revision_context(flow_id,principal)
            if type(body.get('expected_version')) is not int or body['expected_version']!=flow['version']:
                raise DomainError('当前方案已有更新，请重新打开修改面板',409)
            text,history=query_dialogue(flow)
            demand=store.require('demand',flow['demand_id'])
            existing=flow if flow['state']=='waiting_manual_spec_confirmation' and demand['state']!='confirmed' else None
            revision={'flow_id':flow['id'],'version':flow['version']}
            if flow['query_mode']=='assistant_service':
                from management.intake.assistant_services import save_flow
                from management.intake.ollama import IntakeLLM

                steps=query_revision.revised_service_steps(flow,body)
                client=IntakeLLM(provider=flow.get('ai_provider'))
                updated=save_flow(runtime,text,principal['id'],client,{'summary':'按已修改的参数与字段运行服务。',
                                  'execution_preference':'review'},steps,tools,existing,history,None,
                                  requested_service_id=flow.get('requested_service_id'),
                                  skill=flow.get('skill'),candidate_query=flow.get('candidate_query'),
                                  manual_revision=revision)
            else:
                intent=query_revision.revised_intent(flow,available,body)
                updated=prepare(runtime,text,principal['id'],available,existing,provider=flow.get('ai_provider'),
                                permission_context=query_permission_context(principal,available),
                                selected_intent=intent,clarifications=history,complete_dataset=bool(flow.get('dataset_service')),
                                skill=flow.get('skill'),candidate_query=flow.get('candidate_query'),
                                fixed_intent=True,manual_revision=revision)
                require_table_scope(principal,(updated.get('professional_preview') or {}).get('tables',[]))
        return {'flow':updated}

    async def prepare_custom(context, principal, provider, decisions=()):
        from management.intake.semantic_query import prepare, requests_complete_result

        available,tools=planning_inputs(principal,context)
        flow=await run_in_threadpool(prepare,runtime,context['description'],principal['id'],available,
                                     provider=provider,permission_context=query_permission_context(principal,available),
                                     clarifications=decisions,tools=tools,custom_service=context,
                                     complete_dataset=requests_complete_result(context['description']))
        require_table_scope(principal,(flow.get('professional_preview') or {}).get('tables',[]))
        return {'flow':flow}

    def discovery_access(principal):
        tools=available_tools(runtime,principal)
        allowed={table['id'] for table in store.list('object') if table.get('kind')=='table'
                 and can_access_table(principal,table)}
        return allowed,tools

    def scope_candidates(snapshot,principal):
        # Filter only the request-local view, never the discovery worker or its fingerprints.
        from platform_core.resource_acl import current
        if level_for(principal)==5:return set()
        acl=current(runtime)
        hidden={ref for key,(_,ref) in snapshot.field_index.items() if not acl.visible(principal,key)}
        for oid,fields in snapshot.fields.items():
            snapshot.fields[oid]=[f for f in fields if f['ref'] not in hidden]
        for oid,links in snapshot.links.items():
            snapshot.links[oid]=[link for link in links if not hidden.intersection(link['fields'])]
        return hidden

    def hidden_dependency(row,hidden):
        if not hidden:return False
        def includes(value):
            if isinstance(value,str):return value in hidden
            if isinstance(value,dict):return any(map(includes,value.values()))
            if isinstance(value,list):return any(map(includes,value))
            return False
        return includes(row['proposal']) or includes(row.get('plan')) or includes(row.get('hints'))

    def candidate_output_blocker(card, principal, *, listing=False):
        from platform_core.resource_acl import state
        from platform_core.grant_scope import bind
        previous=state.get()
        bind(runtime,candidate=card)
        try:
            return candidate_access(card,principal,listing=listing)
        finally:
            state.set(previous)

    def candidate_access(card, principal, *, listing=False):
        from platform_core.resource_acl import Missing, ACTIONS
        if card['status']!='ready':
            return None
        row=store.require(discovery.CANDIDATE,card['id'])
        proposal=row['proposal']
        try:
            if proposal['operation']=='modules':
                refs=set()
                for sid in card['plan']['service_versions']:
                    refs.update(store.require('service',sid)['source_objects'])
                shape={'tables':[store.require('object',oid) for oid in refs],
                       'fields':list(refs),'calculation':bool(card['plan'].get('metrics'))}
            else:
                shape=discovery.compile_intent(proposal['intent'],store,set(row['table_ids']),
                                               complete_dataset=proposal['operation']=='dataset')
            check_shape(principal,shape)
            if shape.get('fields'):
                from platform_core.resource_acl import current
                scope=current(runtime)
                rights=set.intersection(*(scope.rights(principal,k) for k in shape['fields']))
                card['sandbox_only']='view' not in rights and 'sandbox' in rights
                from management.catalog.products import rules
                high=max((scope.resources.get(k,{}).get('grade',3) for k in shape['fields']),default=3)
                settings=rules(store,high)
                calculation=shape.get('calculation') if isinstance(shape.get('calculation'),dict) else {}
                grouped=bool(card['plan'].get('groups') or calculation.get('groups') or calculation.get('measures'))
                aggregate=bool(shape.get('calculation'))
                target=settings['grouped' if grouped else 'total'] if aggregate else high
                if high>=5:target=5
                elif aggregate and any(scope.resources.get(k,{}).get('manual') for k in shape['fields']):target=max(high,target)
                elif aggregate and shape.get('filters'):target=max(target,min(3,high))
                if high>=3 and high<5:
                    from management.catalog.grading import switches
                    if not switches(store,high)['sandbox'] and (aggregate or card['sandbox_only']):
                        if listing:card['status']='needs_review'
                        return '管理员已关闭该等级的受控计算，请联系管理员核对交付策略。'
                if high==5:route='专项审批，普通查询仅提供结构'
                elif aggregate:route='查看汇总结果，交付时复核分组保护'
                elif card['sandbox_only']:route='受控分析，不展示原始明细'
                else:route='按授权查看，交付时复核'
                card['grading_hint']=f'使用字段最高 L{high} · 预计产品 L{target} · {route}'
        except Missing as exc:
            if not listing:raise
            if exc.action=='discover':
                card['hidden']=True
                return str(exc)
            actions=getattr(exc,'operations',[exc.action])
            card['permission_request']={'resources':exc.resources,
                'actions':list(dict.fromkeys(['discover','overview',*actions]))}
            if set(actions)<={'compute','sandbox','join'}:
                return '本次缺少'+ '、'.join(ACTIONS[a] for a in actions)+'权限。申请后可按批准范围计算。'
            return '当前账户缺少'+ '、'.join(ACTIONS[a] for a in actions)+'权限，授权后可运行。'
        except DomainError as exc:
            if not listing:raise
            return str(exc)
        return None

    @router.get('/service-discovery')
    def service_discovery(request:Request):
        principal=user(request);require_resource(principal,'demand')
        allowed,tools=discovery_access(principal)
        snapshot=discovery.DiscoveryCatalog(runtime)
        runtime.service_discovery.reconcile_distributions(snapshot)
        runtime.service_discovery.reconcile_imaging_preview(snapshot)
        runtime.service_discovery.reconcile_parameter_templates(snapshot,tools)
        can_manage=False
        hidden=scope_candidates(snapshot,principal)
        cards=[card for row in store.list(discovery.CANDIDATE)
               if not hidden_dependency(row,hidden)
               if (card:=discovery.candidate_card(row,snapshot,allowed,tools,can_review_all=can_manage))]
        from management.catalog.grading import catalog_rows
        ratings={(row['meta']['source'],row['meta']['table'],row['meta']['field']):row['level']
                 for row in catalog_rows(store)
                 if row['meta']['table']+'.'+row['meta']['field'] not in hidden}
        for card in cards:
            if card.get('mode')=='recommendation':continue
            candidate=store.require(discovery.CANDIDATE,card['id'])
            tables=[store.require('object',t) for t in candidate['table_ids']]
            used={(t['source_id'],t.get('table') or t['name']) for t in tables}
            high=max((v for (sid,table,_),v in ratings.items() if (sid,table) in used),default=3)
            card['grading_hint']='来源最高 L'+str(high)+'，执行查询时按输出字段和授权确定交付范围。'
            if blocker:=candidate_output_blocker(card,principal,listing=True):
                card.update(status='restricted' if card.get('permission_request') else 'needs_review',gap=blocker)
        cards=[card for card in cards if not card.get('hidden')]
        if not can_prepare_custom_service(principal):
            for card in cards:
                if card['status'] in ('ready','needs_context'):card.update(status='restricted',gap='当前账户不能创建查询。')
        cards.sort(key=lambda item:(item['status']!='ready',item['name']))
        return {**runtime.service_discovery.status(),'candidates':cards,
                'can_manage':can_manage,
                'can_run':can_prepare_custom_service(principal)}

    @router.post('/service-discovery/run')
    def run_service_discovery(request:Request):
        principal=user(request,'object.scan')
        runtime.service_discovery.queue(principal['id'])
        return runtime.service_discovery.status()

    @router.post('/service-discovery/schedule')
    async def schedule_service_discovery(request:Request):
        principal=user(request,'object.scan')
        body=await request.json()
        if not isinstance(body,dict):
            raise DomainError('请填写每日检查时间')
        runtime.service_discovery.configure(body.get('daily_time'),principal['id'])
        return runtime.service_discovery.status()

    def checked_candidate(candidate_id, version, principal, *, complete=False):
        row=store.require(discovery.CANDIDATE,candidate_id)
        allowed,tools=discovery_access(principal)
        if not set(row['discovery_scope'])<=allowed:
            raise DomainError('当前账户无法使用这项候选服务',403)
        if row.get('superseded_by') or type(version) is not int or version!=row['version']:
            raise DomainError('候选方案已变化，请返回候选服务使用当前版本。',409)
        snapshot=discovery.DiscoveryCatalog(runtime)
        if hidden_dependency(row,scope_candidates(snapshot,principal)):
            raise DomainError('此服务已不在当前数据使用范围内，请刷新服务列表。',403)
        scope=set(row['table_ids'])
        tools=[tool for tool in tools if set(tool['source_objects'])<=scope]
        card=discovery.candidate_card(row,snapshot,allowed,tools)
        if not card:
            raise DomainError('当前账户无法使用这项候选服务或其中的模块',403)
        if card.get('mode')!='recommendation' and (blocker:=candidate_output_blocker(card,principal)):
            raise DomainError(blocker,403)
        if complete and card.get('mode')=='recommendation':
            raise DomainError('这是一条查询推荐，请编辑问题后生成查询方案。',409)
        if card['status'] not in (('ready',) if complete else ('needs_context','ready')):
            raise DomainError(card['gap'] or '请补充查询条件后提交',503 if card['status']=='offline' else 409)
        return row, card, snapshot, tools

    def candidate_planning(principal, binding):
        row,_,_,tools=checked_candidate(binding['id'],binding['version'],principal)
        scope=set(row['table_ids'])
        return [table for table in catalog(principal) if table['id'] in scope],tools

    @router.get('/service-discovery/{candidate_id}/draft')
    def discovered_service_draft(candidate_id:str,expected_version:int,request:Request):
        principal=user(request,'demand.create');require_action(principal,'demand.understand')
        row,card,snapshot,tools=checked_candidate(candidate_id,expected_version,principal)
        if card.get('mode')=='recommendation':
            from management.services.recommendations import draft
            return draft(row,card,snapshot)
        proposal=row['proposal']
        intent=proposal.get('intent') or {}
        fields={field['ref']:field['label'] for oid in row['table_ids'] for field in snapshot.fields[oid]
                if field['status']=='confirmed'}
        def matching(items):
            return [item for item in items if isinstance(item,str) and item in fields] if isinstance(items,list) else []

        composition=intent.get('analysis')
        groups=matching(composition.get('groups',[]) if isinstance(composition,dict) else [])
        outputs=matching(intent.get('outputs',[]))
        matched=matching(proposal['fields'])
        filters=[{**item,'label':fields[item['field']]} for item in intent.get('filters',[])
                 if isinstance(item,dict) and set(item)=={'field','op','value'}
                 and isinstance(item['field'],str) and item['field'] in fields and discovery._literal_present(item['value'])]
        lines=[proposal['name'], '主题说明：'+proposal['description']]
        if matched:
            lines.append('已匹配字段（可调整）：'+'、'.join(matched))
        if proposal['operation']=='modules':
            index={tool['id']:tool for tool in tools}
            for step in proposal['steps']:
                tool=index.get(step.get('service_id')) if isinstance(step,dict) else None
                if not tool:
                    continue
                arguments=[f"{arg['name']} = {arg['value']}" for arg in step.get('arguments',[])
                           if isinstance(arg,dict) and arg.get('name') in tool['parameters']['properties']
                           and discovery._literal_present(arg.get('value'))]
                columns=[tool.get('column_labels',{}).get(col,col) for col in step.get('outputs',[])
                         if isinstance(col,str) and col in tool['columns']]
                lines.append('候选模块：'+tool['name']+
                             ('，已有条件 '+ '；'.join(arguments) if arguments else '')+
                             ('，已选输出 '+'、'.join(columns) if columns else ''))
        if groups:
            lines.append('按以下字段分组：'+'、'.join(groups))
        if outputs:
            lines.append('输出字段：'+'、'.join(outputs))
        if filters:
            lines.append('已知筛选条件：'+'；'.join(f"{item['field']} {item['op']} {item['value']}" for item in filters))
        return {'id':card['id'],'version':card['version'],'name':card['name'],'gap':card['gap'],
                'text':'\n'.join(lines),'fields':fields,'matched_fields':matched,
                'outputs':outputs,'filters':filters,'status':card['status'],
                'composer':candidate_templates.build(row,card,snapshot,tools)}

    def prepare_candidate_template(candidate_id,version,principal,text,skill,options=None):
        from management.intake.semantic_query import prepare
        from management.intake.assistant_services import save_flow, validate_proposal

        with runtime.execution.lock, store.atomic():
            row,card,snapshot,tools=checked_candidate(candidate_id,version,principal,complete=True)
            proposal=row['proposal']
            if options is None:
                intent,steps,unchanged=proposal['intent'],proposal['steps'],True
            else:
                template=candidate_templates.build(row,card,snapshot,tools)
                intent,steps,unchanged=candidate_templates.configured(row,template,options,ready=card['status']=='ready')
            binding={key:card[key] for key in ('id','version','name')}
            binding.update(fixed=unchanged,editor_options=options)
            if unchanged:
                from platform_core.grant_scope import bind
                bind(runtime,candidate=binding)
            if unchanged:
                binding['column_labels']=card['plan']['column_labels']
                binding['group_columns']=card['plan'].get('group_columns',[])
            elif proposal['operation']!='modules' and intent['selection']=='analysis':
                binding['column_labels']=row.get('reviewed_distribution') or {}
            text=text or proposal['name']
            if proposal['operation']=='modules':
                module_intent={'summary':proposal['name'],'questions':[],'execution_preference':'review',
                               'service_steps':steps}
                steps=validate_proposal(module_intent,tools)
                if len(steps)==1:
                    tool=next(tool for tool in tools if tool['id']==steps[0]['service_id'])
                    dimensions=tool.get('group_columns',[])
                    if set(dimensions)<=set(steps[0]['outputs']):
                        binding['group_columns']=dimensions
                flow=save_flow(runtime,text,principal['id'],None,module_intent,steps,tools,None,(),None,
                               candidate_query=binding,skill=skill)
            else:
                scope=set(row['table_ids'])
                available=[table for table in catalog(principal) if table['id'] in scope]
                flow=prepare(runtime,text,principal['id'],available,selected_intent=intent,
                             complete_dataset=proposal['operation']=='dataset',fixed_intent=True,
                             candidate_query=binding,skill=skill)
            return flow

    @router.post('/service-discovery/{candidate_id}/run')
    async def run_discovered_service(candidate_id:str,request:Request):
        principal=user(request,'demand.create');require_action(principal,'demand.understand')
        body=await request.json()
        if not isinstance(body,dict) or body.get('confirmed') is not True:
            raise DomainError('请先核对并确认候选方案',409)

        flow=await run_in_threadpool(prepare_candidate_template,candidate_id,body.get('expected_version'),
                                    principal,None,None)
        if flow['state']=='awaiting_chain_confirmation':
            return {'flow':flow}
        return await run_in_threadpool(execute_ready_flow,flow,principal)

    @router.post('/service-discovery/{candidate_id}/preview')
    def obsolete_candidate_preview(candidate_id:str,request:Request):
        user(request,'demand.create')
        raise DomainError('请在可用服务中打开候选，生成查询方案后核对执行。',409)

    @router.post('/custom-services/preview')
    async def preview_custom_service(request:Request):
        principal=user(request,'demand.create');require_action(principal,'demand.understand')
        body=await request.json()
        context=custom.trial_context(store,body,principal)
        return await prepare_custom(context,principal,body.get('provider'))

    @router.post('/custom-services/{service_id}/prepare')
    async def prepare_custom_service(service_id:str,request:Request):
        principal=user(request,'demand.create');require_action(principal,'demand.understand')
        body=await request.json()
        if not isinstance(body,dict):
            raise DomainError('请填写本次服务条件')
        service=store.require(custom.KIND,service_id)
        custom.require_service_scope(store,service,principal)
        if type(body.get('expected_version')) is not int or body['expected_version']!=service['version']:
            raise DomainError('服务说明已更新，请刷新后再运行',409)
        conditions=custom.text_value(body,'conditions','补充条件',800,optional=True)
        context={key:service[key] for key in ('id','version','name','description','shared')}
        context.update(trial=False,conditions=conditions)
        decisions=list(service.get('decisions',[]))
        if conditions:
            decisions.append({'question':'本次调用追加的筛选条件（与服务说明同时满足）',
                              'answer':conditions,'decision_key':'custom.run_conditions'})
        return await prepare_custom(context,principal,body.get('provider'),decisions)

    @router.post('/queries/{flow_id}/custom-service')
    async def save_custom_service(flow_id:str,request:Request):
        principal=user(request,'demand.create');require_action(principal,'delivery.read')
        body=await request.json()
        with store.atomic():
            flow=owned(flow_id,principal)
            context=flow.get('custom_service') or {}
            if not context.get('trial') or flow.get('created_by')!=principal['id']:
                raise DomainError('请从自己成功试运行的查询保存服务',403)
            existing=store.get(custom.KIND,context['id'])
            if existing and existing.get('trial_flow')==flow_id:
                return {'service':custom.service_card(store,existing,principal)}
            if not isinstance(body,dict) or type(body.get('expected_version')) is not int or body['expected_version']!=flow['version']:
                raise DomainError('试运行记录已更新，请刷新后保存',409)
            custom.current_service(store,context,principal)
            job=runtime.execution.store.get('job',flow.get('job_id') or '')
            if (flow.get('state')!='query_completed' or not job or job.get('state')!='success'
                    or job.get('actor')!=principal['id'] or not job.get('delivery_id')):
                raise DomainError('完成试运行后才能保存自定义服务',409)
            plan=runtime.execution.store.require('plan',job['plan_id'],job['plan_version'])
            require_plan_scope(principal,runtime,plan)
            source_ids=sorted(table_ids_for_fields(store,[item['id'] for item in flow['resources']]))
            if not source_ids:
                raise DomainError('试运行没有可核对的数据来源，无法保存服务',409)
            signatures=discovery.DiscoveryCatalog(runtime).signatures
            service=store.save(custom.KIND,context['id'],{
                **{key:context[key] for key in ('name','description','shared')},
                'owner':principal['id'],'source_objects':source_ids,'trial_flow':flow_id,
                'source_signatures':{oid:signatures[oid] for oid in source_ids if oid in signatures},
                'decisions':flow.get('clarification_answers',[]),
                'kind':custom_service_kind(flow),
            },context['version'],principal['id'],'保存已成功试运行的自定义服务')
        return {'service':custom.service_card(store,service,principal)}

    @router.post('/queries')
    async def ask(request:Request):
        principal=user(request,'demand.create');require_action(principal,'demand.understand')
        body=await request.json();text=body.get('text')
        if not isinstance(text,str) or not 1<=len(text.strip())<=4000:raise DomainError('请填写 1 至 4000 字的查询需求')
        service_id=body.get('service_id')
        if service_id is not None and (not isinstance(service_id,str) or not 1<=len(service_id)<=100):
            raise DomainError('所选服务编号无效，请重新选择')
        from management.intake.semantic_query import prepare, requested_steps, requests_complete_result
        available=catalog(principal)
        binding=body.get('candidate')
        scoped_tools=None
        candidate_options=None
        manual_candidate=False
        if binding is not None:
            if (not isinstance(binding,dict) or not isinstance(binding.get('id'),str)
                    or not re.fullmatch(r'CAND-[0-9a-f]{24}',binding['id'])):
                raise DomainError('候选服务编号无效，请重新打开候选卡片')
            row,card,snapshot,scoped_tools=checked_candidate(binding['id'],binding.get('version'),principal)
            if card.get('mode')=='recommendation':
                # Legacy clients may still submit a candidate envelope. Use only the visible text.
                binding=scoped_tools=None
            else:
                candidate_options=binding.get('options')
                manual_candidate=binding.get('manual',False)
                if type(manual_candidate) is not bool or (candidate_options is not None and not isinstance(candidate_options,dict)):
                    raise DomainError('候选查询选项无效，请重新打开编辑。')
                binding={key:card[key] for key in ('id','version','name')}
                if candidate_options is not None and manual_candidate:
                    template=candidate_templates.build(row,card,snapshot,scoped_tools)
                    expected,steps,_=candidate_templates.configured(row,template,candidate_options,ready=card['status']=='ready')
                    binding.update(editor_options=candidate_options,manual=True)
                    if expected:
                        binding['selection']={key:expected[key] for key in
                                              ('entity','selection','outputs','filters','analysis') if key in expected}
                    else:
                        from management.intake.assistant_services import validate_proposal

                        binding['module_steps']=validate_proposal({'service_steps':steps},scoped_tools)

                available=[table for table in available if table['id'] in row['table_ids']]
        dataset=body.get('dataset',False)
        if type(dataset) is not bool:
            raise DomainError('请选择是否返回完整查询结果')
        dataset=dataset or (not service_id and requests_complete_result(text))
        operations=requested_steps(text)
        if service_id and operations-{'missing_report'}:
            raise DomainError('本次包含清洗步骤，请在数据服务中选择「自动选择」，平台会按目录安排清洗与查询。')
        selection=body.get('skill','none')
        trial=body.get('skill_trial',False)
        if not isinstance(selection,str) or type(trial) is not bool:
            raise DomainError('请选择有效的 Skill')
        if trial:
            skill_admin(request)
        if candidate_options is not None and not manual_candidate:
            if service_id:
                raise DomainError('请先返回可用服务更换查询模板。')
            skill=await run_in_threadpool(skills.choose,store,text.strip(),body.get('provider'),
                                         selection,trial=trial,fixed_dataset=True)
            flow=await run_in_threadpool(prepare_candidate_template,binding['id'],binding['version'],
                                         principal,text.strip(),skill,candidate_options)
            return {'flow':flow}
        selected=store.get('service',service_id) if service_id else None
        if binding is None and not service_id and not dataset:
            exact=[item for item in store.list('service')
                   if (item.get('dataset_definition') or item.get('dataset_builtin'))
                   and item.get('lifecycle')=='published'
                   and can_read_management(runtime,'service',item,principal)
                   and text.strip() in (dataset_template(item), '生成'+item['name'], item['name'])]
            if len(exact)==1:
                selected=exact[0]
                service_id=selected['id']
        fixed_dataset=bool(selected and (selected['id']==HBA1C_DATASET_SERVICE or selected.get('dataset_definition')))
        if dataset and service_id and not fixed_dataset:
            raise DomainError('此固定服务有自己的交付范围。返回完整匹配明细时，请选择按目录查询。')
        if binding and fixed_dataset:
            raise DomainError('请在候选来源内调整筛选或输出字段，再提交查询')
        tools=[] if fixed_dataset else (scoped_tools if binding else available_tools(runtime,principal))
        if service_id and not fixed_dataset and not any(tool['id']==service_id for tool in tools):
            raise DomainError('所选服务当前不可用或超出账户范围，请重新选择',403)
        skill=await run_in_threadpool(skills.choose,store,text.strip(),body.get('provider'),
                                     selection,trial=trial,fixed_dataset=fixed_dataset)
        if service_id and 'missing_report' in operations:
            from execution.skill_report import PROFILE_SKILLS
            if not skill or skill['id'] not in PROFILE_SKILLS:
                raise DomainError('查看服务结果的缺失值统计时，请选择数据体检或 Excel 科研交付。')
        if selected and selected['id']==HBA1C_DATASET_SERVICE:
            from execution.service_chain import validate_service_steps
            from management.intake.assistant_services import save_flow

            with store.atomic():
                tool=next((entry for entry in available_tools(runtime,principal)
                           if entry['id']==service_id),None)
                if not tool:
                    raise DomainError('当前账户无权调用这项数据集服务，或该服务已下架',403)
                if not set(tool['source_objects'])<={table['id'] for table in available if table['connected']}:
                    raise DomainError('此数据集服务的来源当前未连接',503)
                params=body.get('dataset_parameters',{})
                steps=validate_service_steps([{'id':'dataset','operation':'service','service_id':service_id,
                                              'params':params,'outputs':list(tool['columns'])}])
                intent={'summary':'一行对应一次符合范围的就诊，保留没有同次有效 HbA1c 的就诊。',
                        'questions':[],'execution_preference':'review'}
                flow=save_flow(runtime,text.strip(),principal['id'],None,intent,steps,[tool],None,(),None,
                               requested_service_id=service_id,skill=skill,template_parameters=params)
                return {'flow':flow}
        if selected and selected.get('dataset_definition'):
            with store.atomic():
                selected=store.require('service',service_id)
                shape=dataset_service_shape(runtime,selected,principal,body.get('dataset_parameters',{}))
                if not {table['id'] for table in shape['tables']}<={table['id'] for table in available if table['connected']}:
                    raise DomainError('此数据集服务的来源当前未连接',503)
                info=dataset_metadata(shape,store,name=selected['name'],
                                      grain=selected['dataset_definition']['grain'],service=selected)
                return {'flow':save_professional_flow(shape,principal,True,dataset_info=info,
                            dataset_parameters=body.get('dataset_parameters',{}),skill=skill)}
        planning_text=text.strip()
        if binding and manual_candidate:
            scope=binding.get('selection') or binding.get('module_steps')
            planning_text+='\n本次输入框所选口径（保留已选字段和条件）：'+json.dumps(scope,ensure_ascii=False)
        flow=await run_in_threadpool(prepare,runtime,planning_text,principal['id'],available,
                                     provider=body.get('provider'),
                                     permission_context=query_permission_context(principal,available),
                                     tools=tools,requested_service_id=service_id,
                                     complete_dataset=dataset,skill=skill,
                                     template_parameters=body.get('template_parameters'),candidate_query=binding)
        shape=flow.get('professional_preview') or {}
        if shape.get('tables') and shape.get('fields'):check_shape(principal,shape)
        else:require_table_scope(principal,shape.get('tables') or ([shape['table']] if shape.get('table') else []))
        return {'flow':flow}

    @router.post('/queries/{flow_id}/clarify')
    async def clarify_query(flow_id:str,request:Request):
        principal=user(request,'demand.understand');flow=owned(flow_id,principal)
        body=await request.json()
        if flow.get('query_mode') not in ('semantic','assistant_service') or flow['state']!='awaiting_chain_confirmation':
            raise DomainError('当前查询不在操作澄清阶段',409)
        if body.get('expected_version')!=flow['version']:raise DomainError('查询已变化，请刷新',409)
        answers=body.get('answers')
        if not isinstance(answers,list) or len(answers)!=len(flow['field_bindings']):raise DomainError('请回答必要的查询问题')
        byid={a['intent_id']:a for a in answers if isinstance(a,dict) and isinstance(a.get('intent_id'),str)}
        from management.intake.semantic_query import prepare, query_dialogue
        text,history=query_dialogue(flow)
        additions=[]
        selected_intent=None
        for binding in flow['field_bindings']:
            response=byid.get(binding['intent_id'],{})
            if binding.get('options'):
                choice=next((item for item in binding['options'] if item['id']==response.get('option_id')),None)
                if choice is None:raise DomainError('请选择页面列出的查询口径')
                answer=choice['label']
                selected_intent=choice.get('intent') or selected_intent
            else:
                answer=response.get('answer')
            if not isinstance(answer,str) or not 1<=len(answer.strip())<=2000:raise DomainError('请填写查询口径')
            additions.append({'question':binding['question'],'answer':answer.strip(),
                              **({'decision_key':binding['decision_key']} if binding.get('decision_key') else {})})
        history=[*history,*additions]
        if len(text)+sum(len(item['question'])+len(item['answer']) for item in history)>12000:
            raise DomainError('补充内容过长，请重新描述需求')
        binding=flow.get('candidate_query')
        if binding and binding.get('fixed'):
            raise DomainError('请返回可用服务，重新打开候选并核对查询方案。',409)
        available,tools=(candidate_planning(principal,binding) if binding else
                         planning_inputs(principal,flow.get('custom_service')))
        updated=await run_in_threadpool(prepare,runtime,text,principal['id'],available,flow,
                                        provider=flow.get('ai_provider'),
                                        permission_context=query_permission_context(principal,available),
                                        selected_intent=selected_intent,clarifications=history,
                                        tools=tools)
        shape=updated.get('professional_preview') or {}
        if shape.get('tables') and shape.get('fields'):check_shape(principal,shape)
        else:require_table_scope(principal,shape.get('tables') or ([shape['table']] if shape.get('table') else []))
        return {'flow':updated}

    @router.post('/queries/{flow_id}/retry-understanding')
    async def retry_understanding(flow_id:str,request:Request):
        principal=user(request,'demand.understand')
        flow=owned(flow_id,principal)
        body=await request.json()
        mode=flow.get('query_mode')
        retryable=flow['state']=='attention'
        if flow.get('skill') and flow['state']=='waiting_manual_spec_confirmation':
            try:
                skills.require_current(store,flow)
            except DomainError:
                retryable=True
        if mode=='assistant_service':
            retryable=(retryable or flow['state']=='query_failed' or
                       (flow['state']=='waiting_manual_spec_confirmation' and stale_service_plan(flow, principal)))
        if (mode not in ('semantic','assistant_service') or not retryable
                or flow.get('created_by')!=principal['id'] or body.get('expected_version')!=flow['version']):
            raise DomainError('请刷新当前查询后重试',409)
        from management.intake.semantic_query import prepare, query_dialogue
        text,history=query_dialogue(flow)
        binding=flow.get('candidate_query')
        if binding and binding.get('fixed'):
            raise DomainError('请返回可用服务，重新打开候选并核对查询方案。',409)
        available,tools=(candidate_planning(principal,binding) if binding else
                         planning_inputs(principal,flow.get('custom_service')))
        updated=await run_in_threadpool(prepare,runtime,text,principal['id'],available,flow,
                                        provider=flow.get('ai_provider'),
                                        permission_context=query_permission_context(principal,available),
                                        clarifications=history,tools=tools)
        shape=updated.get('professional_preview') or {}
        require_table_scope(principal,shape.get('tables',[]))
        return {'flow':updated}

    @router.post('/professional/preview')
    async def preview(request:Request):
        principal=user(request,'demand.create');require_resource(principal,'object')
        body=await request.json()
        dataset=body.get('dataset',False)
        if type(dataset) is not bool:raise DomainError('请选择是否返回完整查询结果')
        shape=professional_shape(body.get('sql'),store,complete_dataset=dataset)
        check_shape(principal,shape)
        definitions=FieldLibrary(store).confirmed()
        calculation=shape.get('calculation')
        outputs=([{'name':'count','label':CALCULATION_LABELS[calculation['kind']],'classification':'aggregate'}]
                 if calculation else [{'name':f['name'],'label':definitions[f['id']]['label'],
                    'classification':field_classification(f)} for f in shape['output_fields']])
        if shape.get('analysis_columns'):
            outputs=shape['analysis_columns']
        from management.catalog.grading import decide
        from management.catalog.grading import LABELS as grading_labels
        preview_rules={f['name']:{'classification':field_classification(f),'source_fields':[{'id':f['id']}]}
                       for f in shape['output_fields']}
        if calculation and not preview_rules:
            from management.catalog.grading import LABELS as grading_labels
        preview_rules={'count':{'classification':'aggregate','transform':'count'}}
        preview_grade=decide(runtime,{'output_policy':{'origin':'catalog','columns':preview_rules},
              'execution_policy':{'scope':{'filters':shape['filters'],'kind':'aggregate_lookup' if calculation else 'lookup'},
                                  'calculation':calculation},
              'output_mode':'aggregate' if calculation else 'object'})
        if level_for(principal)<5 and shape.get('fields'):
            from platform_core.resource_acl import current
            scope=current(runtime)
            rights=set.intersection(*(scope.rights(principal,k) for k in shape['fields']))
            if 'view' not in rights and 'sandbox' in rights:
                preview_grade['route']='可受控分析，不提供原始明细'
        if shape.get('fields'):
            from management.catalog.products import rules
            from platform_core.resource_acl import current
            acl=current(runtime)
            high=max([preview_grade['level']]+[acl.resources.get(k,{}).get('grade',3) for k in shape['fields']])
            settings=rules(store,high)
            preview_grade.update(level=high,label=grading_labels[high])
            if high==5:preview_grade['route']='专项审批，普通查询只提供结构'
            elif calculation:
                target=settings['grouped' if calculation.get('groups') or calculation.get('measures') else 'total']
                preview_grade['route']=f'预计汇总产品 L{target}，最小分组 {max(5,settings["minimum"])}'
            elif high>=3 and level_for(principal)<high:
                preview_grade['route']='受控分析，不提供原始明细'
        return {'sql':shape['sql'],'outputs':outputs,'calculation':calculation,'analysis_columns':shape.get('analysis_columns',[]),'grading':preview_grade,
            'filters':shape['filters'],'max_rows':shape['max_rows'],'tables':[t['name'] for t in shape['tables']],
            'order_by':shape['order_by'],'complete_dataset':dataset}

    @router.post('/queries/{flow_id}/recount')
    async def recount(flow_id:str,request:Request):
        principal=user(request,'demand.create')
        flow=owned(flow_id,principal)
        body=await request.json()
        if body.get('expected_version')!=flow['version'] or not can_recount(flow,principal):
            raise DomainError('请刷新后重新核对统计范围及账户权限',409)
        shape=professional_shape(flow['query_draft'],store)
        check_shape(principal,shape)
        if flow['query_mode']=='semantic':
            require_action(principal,'demand.understand')
            from management.intake.semantic_query import prepare, compile_intent, query_dialogue
            intent=flow.get('semantic_intent')
            checked=compile_intent(intent,store,{t['id'] for t in catalog(principal)}) if intent else None
            if not checked or checked['sql']!=shape['sql']:
                raise DomainError('保存的查询意图已变化，请重新描述需求',409)
            available=catalog(principal)
            text,history=query_dialogue(flow)
            updated=await run_in_threadpool(prepare,runtime,text,principal['id'],available,
                provider=flow.get('ai_provider'),permission_context=query_permission_context(principal,available),
                selected_intent=intent,clarifications=history)
        else:
            require_resource(principal,'object')
            updated=save_professional_flow(shape,principal)
        return {'flow':updated}

    @router.post('/professional')
    async def save_professional(request:Request):
        principal=user(request,'demand.create');require_resource(principal,'object')
        body=await request.json()
        if body.get('confirmed') is not True:raise DomainError('请先核对查询范围与输出字段')
        allow_missing=body.get('allow_missing',False)
        if type(allow_missing) is not bool:raise DomainError('请选择是否保留空值')
        dataset=body.get('dataset',False)
        if type(dataset) is not bool:raise DomainError('请选择是否返回完整查询结果')
        shape=professional_shape(body.get('sql'),store,complete_dataset=dataset)
        check_shape(principal,shape)
        if dataset:
            info=dataset_metadata(shape,store,name='完整查询结果',grain='每行是一条满足筛选和关联条件的结果')
            return {'flow':save_professional_flow(shape,principal,True,dataset_info=info)}
        return {'flow':save_professional_flow(shape,principal,allow_missing)}

    def save_professional_flow(shape,principal,allow_missing=False,*,dataset_info=None,dataset_parameters=None,skill=None):
        today=datetime.now(ZoneInfo('Asia/Shanghai')).date();end=today+timedelta(days=7)
        policy=workbench_policy(shape,allow_missing)
        definitions=FieldLibrary(store).confirmed()
        calculation=shape.get('calculation')
        title=('统计'+CALCULATION_LABELS[calculation['kind']] if calculation else
               '查询 '+'、'.join(definitions[f['id']]['label'] for f in shape['output_fields']))
        scope=title if calculation else '按已确认 SQL 的条件筛选，最多返回 '+str(shape['max_rows'])+' 条'
        if dataset_info:
            title=dataset_info['name']
            scope=dataset_info['grain']+'。在已确认范围内交付完整数据集。'
        draft={'title':title,'entry':'goal','object_scope':scope,
               'time_start':today.isoformat(),'time_end':end.isoformat(),'deadline':end.isoformat(),
               'purpose':'交付完整查询结果' if dataset_info else '自主数据查询',
               'quality':'完整率' if allow_missing or shape.get('analysis_columns') else '完整',
               'delivery':'汇总' if calculation else '对象级','execution_constraints':policy,
               'cost':'','attachments':[],'service_ids':[dataset_info['id']] if dataset_info and dataset_info['id'] else [],
               'query_draft':shape['sql']}
        demand=runtime.management.intake.save({**draft,'portal_mode':'professional'},principal['id'])
        resources=[{**store.require('object',oid),'review_status':'human_confirmed'}
                   for oid in dict.fromkeys([t['id'] for t in shape['tables']]+shape['fields'])]
        flow=store.save('intake_flow',new_id('FLOW'),{'demand_id':demand['id'],'created_by':principal['id'],
            'request_text':title,'query_mode':'professional','draft':draft,'resources':resources,
            **({'skill':skill} if skill else {}),
            **({'dataset_service':dataset_info,'dataset_parameters':dataset_parameters or {},
                'requested_service_id':dataset_info['id']} if dataset_info else {}),
            'state':'waiting_manual_spec_confirmation','query_draft':shape['sql'],'field_bindings':[],
            'clarification_questions':[],'query_validation':{'status':'valid_pending_human_confirmation','normalized_sql':shape['sql'],'errors':[]},
            'steps':[{'id':'query','capability':'data_query','label':'查询数据','status':'waiting_manual_spec_confirmation'}],
            'output_preference':'catalog_field','execution_authorized':False,'professional_preview':shape},0,principal['id'],'用户确认专业查询草案')
        return flow

    def current_dataset_query(flow,principal):
        dataset=flow.get('dataset_service') or {}
        if dataset.get('id'):
            service=store.require('service',dataset['id'])
            if service['version']!=dataset['version'] or not service.get('dataset_definition'):
                raise DomainError('数据集服务版本已变化，请重新选择服务并核对条件',409)
            shape=dataset_service_shape(runtime,service,principal,flow.get('dataset_parameters',{}))
            if shape['sql']!=flow['query_draft']:
                raise DomainError('数据集方案与已登记的条件不一致，请重新准备',409)
            return shape
        shape=professional_shape(flow.get('query_draft'),store,complete_dataset=bool(dataset))
        rules=(flow.get('draft',{}).get('execution_constraints') or {}).get('cleaning')
        return bind_cleaning(shape,rules,store)

    @router.post('/queries/{flow_id}/confirm')
    @router.post('/professional/{flow_id}/confirm')
    async def confirm_professional(flow_id:str,request:Request):
        principal=user(request,'demand.confirm');flow=owned(flow_id,principal);body=await request.json()
        if flow.get('query_mode') not in ('professional','semantic') or flow['state']!='waiting_manual_spec_confirmation':
            raise DomainError('当前查询不在规格确认阶段',409)
        if body.get('confirmed') is not True or body.get('expected_version')!=flow['version']:
            raise DomainError('请刷新后确认本次查询范围',409)
        checked=current_dataset_query(flow,principal)
        if flow.get('query_mode')=='semantic':
            from management.intake.semantic_query import compile_intent
            available=planning_catalog(principal,flow.get('custom_service'))
            intent_shape=compile_intent(flow['semantic_intent'],store,{t['id'] for t in available},
                                   complete_dataset=bool(flow.get('dataset_service')))
            if (not intent_shape or intent_shape['sql']!=flow['query_draft']
                    or intent_shape.get('cleaning')!=checked.get('cleaning')
                    or skills.summary_config(flow['semantic_intent'],intent_shape)!=flow.get('skill_summary')):
                raise DomainError('查询意图与草案不一致，请重新理解查询',409)
        require_table_scope(principal,checked['tables'])
        flow={**flow,'resources':[{**r,'review_status':'human_confirmed'} for r in flow['resources']]}
        with runtime.execution.lock, store.atomic():
            skills.require_current(store,flow,principal)
            demand=store.require('demand',flow['demand_id'])
            spec=runtime.management.intake.confirm(demand['id'],{'expected_version':demand['version'],
                'confirmations':{'content':True,'attachments':True,'gaps':True,'execution_constraints':True},
                'note':'在用户工作台核对专业查询字段、条件、排序和返回条数','query_sql_confirmed':True,'query_draft':flow['query_draft']},principal['id'])
            from execution.query.intake_plan import create_field_plan
            view,plan,shape=create_field_plan(runtime,flow,spec,principal['id'])
            updated=store.save('intake_flow',flow['id'],{**flow,'state':'awaiting_plan_confirmation',
                'spec_id':spec['id'],'spec_version':spec['version'],'execution_plan_id':plan['id'],
                'execution_plan_version':plan['version'],'execution_view_id':view['id'],
                'execution_plan_preview':plan_preview(shape,plan),
                'steps':[{'id':'query','capability':'data_query','label':'查询数据','status':'awaiting_plan_confirmation'}]},
                flow['version'],principal['id'],'专业查询规格已确认并建立固定方案')
        return {'flow':updated}

    @router.post('/queries/{flow_id}/execute')
    async def confirm_intent_and_execute(flow_id:str,request:Request):
        principal=user(request,'demand.create')
        flow=owned(flow_id,principal)
        body=await request.json()
        if not isinstance(body,dict) or body.get('confirmed') is not True:
            raise DomainError('请先确认页面展示的查询意图')
        if type(body.get('expected_version')) is not int or body['expected_version']!=flow['version']:
            raise DomainError('查询意图已变化，请刷新后确认',409)
        return await run_in_threadpool(execute_ready_flow, flow, principal)

    def require_current_tools(flow, principal):
        current = {tool['id']: tool['version'] for tool in available_tools(runtime, principal)}
        for sid, version in flow.get('service_versions', {}).items():
            if sid not in current:
                service = store.get('service', sid)
                if not service or service.get('lifecycle') != 'published':
                    raise DomainError('原计划使用的服务已下线，请重新安排查询', 409)
                raise DomainError('本次服务当前不可用或超出账户可见范围，请重新安排查询', 403)
            if current[sid] != version:
                raise DomainError('服务版本已变化，请重新安排查询', 409)

    def stale_service_plan(flow, principal):
        try:
            require_current_tools(flow, principal)
        except DomainError as exc:
            if (exc.status == 409 and flow['state'] == 'waiting_manual_spec_confirmation'
                    and flow.get('created_by') == principal['id']):
                return str(exc)
            raise
        return None

    def execute_ready_flow(flow, principal):
        flow_id = flow['id']
        if flow.get('state') not in ('waiting_manual_spec_confirmation','awaiting_plan_confirmation'):
            raise DomainError('当前查询尚未形成可执行意图；请先补充必要的意图说明',409)
        if flow.get('query_validation',{}).get('status') not in ('valid_pending_human_confirmation','valid'):
            raise DomainError('查询范围未通过结构校验，请重新描述需求',409)
        if flow.get('query_mode') == 'assistant_service':
            return execute_service_chain(flow, principal)
        shape=current_dataset_query(flow,principal)
        if flow.get('query_mode')=='semantic':
            from management.intake.semantic_query import compile_intent
            checked=compile_intent(flow['semantic_intent'],store,{t['id'] for t in catalog(principal)},
                                   complete_dataset=bool(flow.get('dataset_service')))
            if (not checked or checked['sql']!=shape['sql'] or checked.get('cleaning')!=shape.get('cleaning')
                    or skills.summary_config(flow['semantic_intent'],checked)!=flow.get('skill_summary')):
                raise DomainError('查询意图与草案不一致，请重新理解查询',409)
        require_table_scope(principal,shape['tables'])
        confirmed=FieldLibrary(store).confirmed()
        if any(field_id not in confirmed for field_id in shape['fields']):
            raise DomainError('当前查询引用了字段库外或结构待复核的字段，请联系管理员更新目录',409)
        resources=[{**store.require('object',oid),'review_status':'human_confirmed'}
                   for oid in dict.fromkeys([table['id'] for table in shape['tables']]+shape['fields'])]
        flow_for_plan={**flow,'resources':resources}
        with runtime.execution.lock, store.atomic():
            skills.require_current(store,flow,principal)
            if store.require('intake_flow',flow_id)['version'] != flow['version']:
                raise DomainError('查询意图已变化，请刷新后确认',409)
            if flow.get('state')=='awaiting_plan_confirmation':
                spec=store.require('spec',flow.get('spec_id',''),flow.get('spec_version'))
                if (spec.get('demand_id')!=flow['demand_id']
                        or not spec.get('query_draft_confirmed')
                        or (spec.get('specification') or {}).get('query_draft')!=flow.get('query_draft')):
                    raise DomainError('已生成方案与当前查询意图不一致，请重新描述并确认',409)
                plan=runtime.execution.get(flow.get('execution_plan_id',''),flow.get('execution_plan_version'))
                view=runtime.execution.store.get('view',flow.get('execution_view_id',''))
                if not view or plan.get('spec_id')!=spec['id'] or plan.get('spec_version')!=spec['version']:
                    raise DomainError('固定方案与已确认规格不匹配，请重新生成',409)
                if runtime.execution.store.require('plan_state',plan['id']).get('status')!='confirmed':
                    runtime.execution.confirm(plan['id'],plan['version'],principal['id'])
            else:
                demand=store.require('demand',flow['demand_id'])
                spec=store.get('spec',flow.get('spec_id') or 'SPEC-'+demand['id'])
                if demand.get('state')=='confirmed':
                    if (not spec or not spec.get('query_draft_confirmed')
                            or (spec.get('specification') or {}).get('query_draft')!=flow.get('query_draft')):
                        raise DomainError('已确认规格与当前查询不一致，请重新描述需求',409)
                else:
                    spec=runtime.management.intake.confirm(demand['id'],{
                        'expected_version':demand['version'],
                        'confirmations':{'content':True,'attachments':True,'gaps':True,
                                         'execution_constraints':True,'quality_requirement_reviewed':True},
                        'note':'用户确认查询意图；字段定义已在字段库统一确认，按当前账户等级执行。',
                        'query_sql_confirmed':True,'query_draft':flow['query_draft']},principal['id'])
                from execution.query.intake_plan import create_field_plan
                view,plan,shape=create_field_plan(runtime,flow_for_plan,spec,principal['id'])
                if runtime.execution.store.require('plan_state',plan['id']).get('status')!='confirmed':
                    runtime.execution.confirm(plan['id'],plan['version'],principal['id'])
            shape=current_dataset_query(flow,principal)
            live_query=any(table['source_id'].startswith('doris-') for table in shape['tables'])
            updated, job = queue_plan(flow_for_plan, spec, plan, principal,
                                      view=view, preview=plan_preview(shape,plan), live=live_query)
        return execution_response(updated, job, principal)

    def execute_service_chain(flow, principal):
        with runtime.execution.lock, store.atomic():
            if store.require('intake_flow', flow['id'])['version'] != flow['version']:
                raise DomainError('服务计划已变化，请刷新', 409)
            skills.require_current(store, flow, principal)
            require_current_tools(flow, principal)
            demand = store.require('demand', flow['demand_id'])
            raw = (flow.get('draft') or {}).get('execution_constraints') or {}
            if raw != demand.get('execution_constraints') or raw.get('scope', {}).get('kind') != 'service_chain':
                raise DomainError('已登记的服务范围与本次计划不一致，请重新安排', 409)
            steps = raw['service_steps']
            service_ids={step['service_id'] for step in steps}
            if service_ids != set(flow.get('service_versions', {})):
                raise DomainError('服务清单与已核对的版本不一致', 409)
            if flow.get('requested_service_id') and service_ids!={flow['requested_service_id']}:
                raise DomainError('执行方案与本次选择的服务不一致，请重新选择', 409)
            if demand['state'] == 'confirmed':
                spec = store.require('spec', demand['spec_id'], demand['spec_version'])
            else:
                spec = runtime.management.intake.confirm(demand['id'], {
                    'expected_version': demand['version'],
                    'confirmations': {'content': True, 'attachments': True, 'gaps': True,
                                      'execution_constraints': True},
                    'note':'用户确认数据服务的步骤、参数和结果范围。',
                }, principal['id'])
            plan_id = 'PLAN-' + flow['id'] + '-SERVICES'
            old = runtime.execution.store.get('plan', plan_id)
            if old and old.get('spec_version') == spec['version']:
                plan = old
            else:
                plan = runtime.execution.plan({
                    'id': plan_id, 'expected_version': old['version'] if old else 0,
                    'name': demand['title'], 'spec_id': spec['id'], 'spec_version': spec['version'],
                    'nodes': steps, 'output_mode': raw['output_mode'], 'circulation_mode': raw['circulation_modes'][0],
                }, principal['id'])
            if plan['service_versions'] != flow['service_versions']:
                raise DomainError('服务版本已变化，请重新安排查询', 409)
            if runtime.execution.store.require('plan_state', plan['id']).get('status') != 'confirmed':
                runtime.execution.confirm(plan['id'], plan['version'], principal['id'])
            updated, job = queue_plan(flow, spec, plan, principal, live=True)
        return execution_response(updated, job, principal)

    def require_candidate_skill(flow,plan,principal):
        skill=(flow.get('skill') or {}).get('id')
        if not skill:
            return
        if level_for(principal)<2:
            raise DomainError('当前账户的结果查看范围无法使用此 Skill。',403)
        if skill=='xlsx':
            from execution.result_downloads import download_permissions

            if not download_permissions(plan,principal)['can_download']:
                raise DomainError('当前结果允许查看。Excel 交付需要可导出的字段和账户权限。',403)
        elif skill=='scientific-visualization':
            columns=(policy_for(plan) or {}).get('columns',{})
            if not any(rule.get('type') in ('integer','number') and rule.get('classification')!='identifier'
                       for rule in columns.values()):
                raise DomainError('科研图表需要数值指标。请在输入框中选择计数或允许交付的数值字段。')

    def queue_plan(flow, spec, plan, principal, *, view=None, preview=None, live=False):
        if context:=flow.get('custom_service'):
            custom.current_service(store,context,principal)
        if binding:=flow.get('candidate_query'):
            row,_,_,_=checked_candidate(binding['id'],binding['version'],principal,complete=binding.get('fixed',False))
            source_ids=set(row['table_ids'])
            shape=flow.get('professional_preview') or {}
            used={table['id'] for table in shape.get('tables',[])}
            used.update(resource['id'] for resource in flow.get('resources',[]) if resource.get('kind')=='table')
            if not used<=source_ids:
                raise DomainError('执行方案的来源已超出候选范围，请重新提交。',403)
            candidate_templates.require_selected_scope(binding,flow)
            calculation=shape.get('calculation') or {}
            if binding.get('fixed'):
                from platform_core.grant_scope import bind
                bind(runtime,candidate=binding)
            require_candidate_skill(flow,plan,principal)
        require_plan_scope(principal,runtime,plan)
        plan=runtime.execution.store.require('plan',plan['id'],plan['version'])
        policy=plan.get('execution_policy') or {}
        try:
            deadline=datetime.fromisoformat(str(policy.get('deadline_at','')).replace('Z','+00:00'))
        except (TypeError,ValueError):
            raise DomainError('查询方案期限无效，不能执行',409)
        if deadline.tzinfo is None:raise DomainError('查询方案期限缺少时区，不能执行',409)
        expires_at=min(datetime.now(timezone.utc)+timedelta(days=7),deadline)
        if expires_at<=datetime.now(timezone.utc):raise DomainError('查询方案已过期，请重新描述需求',409)
        reusable_states=('queued','running') if live else ('queued','running','success')
        existing_job=None
        for candidate in runtime.execution.store.list('job'):
            if (candidate.get('plan_id')==plan['id'] and candidate.get('plan_version')==plan['version']
                    and candidate.get('actor')==principal['id']
                    and candidate.get('state') in reusable_states):
                candidate_grant=runtime.execution.store.get('grant',candidate.get('grant_id',''))
                if (candidate_grant and candidate_grant.get('authorization_basis')=='account_level'
                        and candidate_grant.get('account_level')==level_for(principal)):
                    _,grant_error=runtime.execution.security.assess(candidate_grant['id'],plan,
                        principal['id'],plan['purpose'])
                    if grant_error is None:existing_job=candidate
        if existing_job:
            job=existing_job
            grant=runtime.execution.store.require('grant',job['grant_id'])
        else:
            grant=runtime.execution.security.grant_for_account_level({
                'subject':principal['id'],'purpose':plan['purpose'],'plan_id':plan['id'],
                'plan_version':plan['version'],'expires_at':expires_at.isoformat(),
                'mode':plan['output_mode'],'max_rows':policy['max_rows'],
                'min_group_size':policy['min_group_size']},principal['id'],level_for(principal))
            require_plan_scope(principal,runtime,plan)
            job=runtime.execution.submit(plan['id'],plan['version'],grant['id'],principal['id'])
        health=(grant.get('health_output_authorization') or {}).get('field_ids',[])
        identifiers=(grant.get('identifier_output_authorization') or {}).get('field_ids',[])
        fields=sorted(set(health+identifiers))
        auth=(grant.get('health_output_authorization') or grant.get('identifier_output_authorization') or {})
        steps=[]
        for step in flow.get('steps',[]):
            item=dict(step)
            if item.get('capability') in ('data_query', 'data_service'):
                item.update(status='query_queued', detail='已核验范围并进入执行队列。')
            steps.append(item)
        updated=store.save('intake_flow',flow['id'],{**flow,'spec_id':spec['id'],
            'spec_version':spec['version'],'execution_plan_id':plan['id'],
            'execution_plan_version':plan['version'],'execution_view_id':view['id'] if view else None,
            'execution_plan_preview':preview,
            'state':'query_queued','steps':steps,'plan_confirmed_by':principal['id'],
            'plan_confirmed_version':plan['version'],'execution_authorized':True,'grant_id':grant['id'],
            'authorization_request':{'id':auth.get('request_id') or grant['id'],'status':'approved',
                'requester_id':principal['id'],'requester_role':'account_level',
                'account_level':level_for(principal),'authorization_basis':'account_level',
                'plan_id':plan['id'],'plan_version':plan['version'],'purpose':plan['purpose'],
                'field_ids':fields,'grant_id':grant['id'],'expires_at':grant['expires_at']},
            'authorization_decision':{'value':'yes','actor':'account-level-policy',
                'role':'account_level','account_level':level_for(principal),'field_ids':fields,
                'expires_at':grant['expires_at']},
            'job_id':job['id'],'job_state':job['state'],'execution_submitted_by':principal['id'],
            'execution_submitted_at':job.get('created_at') or job['updated_at']},
            flow['version'],principal['id'],'已按账户策略登记授权并入队')
        return updated, job

    def execution_response(updated, job, principal):
        updated=intake.reconcile_execution(updated,principal['id'])
        return {'flow':updated,'job':{'id':job['id'],'state':job['state']},
                'permission':{'level':level_for(principal),'visibility':principal.get('visibility')},
                'note':'已按确认的方案提交查询，结果按当前账户权限交付。'}
    return router
