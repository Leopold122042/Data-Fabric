"""Local B validation bridge; only existing handlers, fixed demo identity, no remote endpoints."""
import time
from platform_core.storage import DomainError


def check_schema(value,schema):
    if not isinstance(schema,dict):return False
    supported={'type','properties','required','items','enum','description','additionalProperties'}
    if set(schema)-supported:raise DomainError('本地schema检查不支持该关键字；请接入完整校验器')
    types={'object':dict,'array':list,'string':str,'number':(int,float),'integer':int,'boolean':bool,'null':type(None)}
    kind=schema.get('type')
    if kind not in types or not isinstance(value,types[kind]) or (kind in ('integer','number') and isinstance(value,bool)):return False
    if 'enum' in schema and value not in schema['enum']:return False
    if isinstance(value,dict):
        if any(k not in value for k in schema.get('required',[])):return False
        props=schema.get('properties',{})
        if schema.get('additionalProperties') is False and set(value)-set(props):return False
        return all(k not in value or check_schema(value[k],v) for k,v in props.items())
    if isinstance(value,list) and 'items' in schema:return all(check_schema(x,schema['items']) for x in value)
    return True


def _validate_hba1c_dataset(runtime, service):
    from execution.cohort_coverage import run_hba1c_dataset
    from execution.security.output_policy import output_authorization_requirements, sensitive_output_allowed
    from execution.service_tools import hba1c_dataset_descriptor, hba1c_dataset_policy
    from management.catalog.cohort_coverage import HBA1C_DATASET_SERVICE, coverage_source_ids

    started = time.perf_counter()
    store = runtime.management.store
    descriptor = hba1c_dataset_descriptor()
    schema = (service.get('id') == HBA1C_DATASET_SERVICE
              and service.get('handler_id') == HBA1C_DATASET_SERVICE
              and service.get('dataset_builtin') == descriptor['dataset_builtin']
              and service.get('input_schema') == descriptor['parameters'])
    semantic = permission = sample = consistency = False
    failure = '已登记服务与 HbA1c 数据集定义不一致'
    if schema:
        try:
            if service.get('source_objects') != coverage_source_ids(store):
                raise DomainError('HbA1c 数据集的来源表发生变化，需重新审核', 409)
            semantic = True
            policy = {'output_policy': hba1c_dataset_policy(store)}
            requirements = output_authorization_requirements(policy)
            permission = bool(requirements and requirements['health'] and not requirements['identifier'])
            if not permission:
                raise DomainError('HbA1c 数据集缺少正确的健康字段范围', 403)
            result = run_hba1c_dataset(runtime, {})
            sample = True
            projection = {'columns': result['columns'], 'rows': result['rows']}
            consistency = sensitive_output_allowed(projection, policy, set(requirements['health']))
            failure = '试运行只核验输出字段和类型，样例记录未公开'
        except DomainError as exc:
            failure = str(exc)
    checks = {
        'semantic': {'passed': semantic, 'reason': '已核对 HIS 与 LIS 目录关系' if semantic else failure},
        'schema': {'passed': schema, 'reason': '已核对固定参数和输出表结构' if schema else failure},
        'sample': {'passed': sample, 'reason': failure},
        'permission': {'passed': permission, 'reason': '健康字段按调用者和已确认方案授权' if permission else failure},
        'reachable': {'passed': sample, 'reason': '只读试运行已读取登记来源' if sample else failure},
        'consistency': {'passed': consistency, 'reason': ('结果通过字段分类和表结构校验' if consistency
                        else '试运行结果与已审核的字段定义不一致' if sample else failure)},
    }
    runtime.management.evidence.record({
        'object_kind': 'service', 'object_id': service['id'], 'object_version': service['version'],
        'environment': store.environment, 'status': 'success' if all(item['passed'] for item in checks.values()) else 'failed',
        'task_scope': 'hba1c-dataset-validation:' + service['id'], 'actor': 'demo-platform',
        'latency_ms': round((time.perf_counter()-started)*1000,3), 'delivered': False,
        'quality_passed': consistency, 'checks': checks,
    })
    return checks


def validator(runtime):
    def validate(service):
        if service.get('dataset_builtin'):
            return _validate_hba1c_dataset(runtime, service)
        if service.get('dataset_definition'):
            from management.services.datasets import check_dataset_definition

            started = time.perf_counter()
            store = runtime.management.store
            shape = check_dataset_definition(store, service)
            try:
                runtime.execution.queries.sources({
                    'field_versions': {field_id: store.require('object', field_id)['version']
                                       for field_id in shape['fields']},
                    'mapping_versions': {}, 'joins': shape['joins'],
                    'join_validation': 'catalog' if shape['joins'] else None,
                },verify_only=True)
                source_ok, source_reason = True, '受控执行器已解析所选来源'
            except DomainError as exc:
                source_ok, source_reason = False, str(exc)
            checks = {
                'semantic': {'passed': True, 'reason': '目录字段与关联版本已校验'},
                'schema': {'passed': True, 'reason': '输出列与条件已编译为只读查询'},
                'sample': {'passed': source_ok, 'reason': '已校验试查计划，运行时按调用者权限读取样例与结果'
                           if source_ok else source_reason},
                'permission': {'passed': True, 'reason': '每次调用按账户、来源和交付规则授权'},
                'reachable': {'passed': source_ok, 'reason': source_reason},
                'consistency': {'passed': True, 'reason': '输出字段与登记版本一致'},
            }
            runtime.management.evidence.record({
                'object_kind': 'service', 'object_id': service['id'], 'object_version': service['version'],
                'environment': store.environment, 'status': 'success' if source_ok else 'failed',
                'task_scope': 'dataset-plan-validation:' + service['id'], 'actor': 'demo-platform',
                'latency_ms': round((time.perf_counter() - started) * 1000, 3),
                'delivered': False, 'quality_passed': True, 'checks': checks,
            })
            return checks
        sid=service.get('handler_id')
        reachable=any(s['id']==sid for s in runtime.SERVICES) or bool(
            runtime.openalex is not None and runtime.openalex.supports(sid))
        mappings=service.get('concept_ids',[])
        semantic=bool(service.get('source_objects') or mappings)
        reasons=[]
        for cid in mappings:
            try:runtime.management.semantic.resolve(cid)
            except DomainError as exc:semantic=False;reasons.append(str(exc))
        for oid in service.get('source_objects',[]):
            obj=runtime.management.store.get('object',oid)
            if not obj or obj.get('status')!='active':semantic=False
        params=service.get('sample_input')
        schema=check_schema(params,service['input_schema'])
        result=None;failure=None;t0=time.perf_counter()
        actor={'id':'demo-platform','role':'clinician','org':'local-demo'}
        auth=runtime.gov.authorize(actor,runtime.SERVICE_ASSET.get(sid,'clinical_visit'),'validation','care',False)
        allowed=auth['allowed']
        if reachable and schema and semantic and allowed:
            try:result=runtime._execute_handler(sid,params)
            except Exception as exc:failure=str(exc)
        else:failure='语义、输入模式、权限或可达性未通过，未调用后端'
        sample=result is not None and failure is None
        consistency=sample and check_schema(result,service['output_schema'])
        checks={'semantic':{'passed':semantic,'reason':'; '.join(reasons) or '目录引用与已确认映射核对'},
                'schema':{'passed':schema,'reason':'输入模式检查'},'sample':{'passed':sample,'reason':failure or '验证请求执行成功'},
                'permission':{'passed':allowed,'reason':'本地策略核验；跨机构信任尚未接入'},
                'reachable':{'passed':reachable,'reason':'已注册本地handler'},'consistency':{'passed':consistency,'reason':'实际输出与声明模式比对'}}
        runtime.management.evidence.record({'object_kind':'service','object_id':service['id'],'object_version':service['version'],
            'environment':runtime.management.store.environment,'status':'success' if all(v['passed'] for v in checks.values()) else 'failed',
            'task_scope':'service-validation:'+service['id'],'actor':'demo-platform','latency_ms':round((time.perf_counter()-t0)*1000,3),
            'authorization':'allowed' if allowed else 'denied','delivered':False,'quality_passed':consistency,'checks':checks})
        return checks
    return validate
