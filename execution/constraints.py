"""Compile confirmed rules into supported executors; unsupported handlers never run."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from contracts.execution.constraints import fingerprint, instant, normalize
from platform_core.storage import DomainError


def check_window(policy, stage):
    now = datetime.now(timezone.utc)
    if now >= instant(policy['deadline_at']):
        raise DomainError('已超过规格约定的交付时限', 403)
    if policy['window_kind'] == 'execution' and now < instant(policy['time_start']):
        start = instant(policy['time_start']).astimezone(ZoneInfo('Asia/Shanghai'))
        current = now.astimezone(ZoneInfo('Asia/Shanghai'))
        raise DomainError(
            f'执行时间窗从北京时间 {start:%Y-%m-%d %H:%M} 开始；'
            f'当前为 {current:%Y-%m-%d %H:%M}，尚未开始', 403)


def compile_node(policy, node, view=None, service=None):
    if policy['scope']['kind'] == 'service_chain':
        expected = next((step for step in policy['service_steps'] if step['id'] == node['id']), None)
        if (expected is None or not service or service['id'] != expected['service_id']
                or any(node.get(key) != value for key, value in expected.items())):
            raise DomainError('服务节点参数、引用或输出与已确认规格不一致', 403)
        return None
    if policy['scope']['kind'] in ('rows', 'lookup', 'aggregate_lookup'):
        if node['operation'] != 'view':
            raise DomainError('该服务尚不能落实对象范围和时间窗，请使用绑定字段的逻辑视图', 409)
        if node['params'] or node['inputs']:
            raise DomainError('受控视图不接受覆盖范围的节点参数或上游输入')
        if policy.get('calculation')!=view.get('calculation'):
            raise DomainError('视图统计口径与已确认规格不一致',403)
        complete_dataset = policy.get('complete_dataset') is True
        if complete_dataset != (view.get('complete_dataset') is True):
            raise DomainError('视图的数据集完整交付要求与已确认规格不一致',403)
        if complete_dataset and (view.get('row_limit') != policy['max_rows']
                or view.get('filters') or view.get('output_fields') != policy['field_outputs']):
            raise DomainError('数据集视图的输出字段、范围或行数预算与已确认规格不一致',403)
        required = {c['field'] for c in policy['scope']['filters']}
        if policy.get('time_field'):
            required.add(policy['time_field'])
        if policy.get('field_output'):
            required.add(policy['field_output'])
        required.update(policy.get('field_outputs', []))
        measure=(policy.get('calculation') or {}).get('field')
        if measure:required.add(measure)
        calculation=policy.get('calculation') or {}
        if calculation.get('kind')=='analysis':
            if view['group_by']!=calculation['groups']:
                raise DomainError('视图分组与已确认规格不一致',403)
            required.update(calculation['groups'])
            required.update(item['field'] for item in calculation['measures'])
        if not required <= set(view['field_versions']):
            raise DomainError('视图缺少规格要求的范围字段或时间字段，不能执行', 409)
        return {'filters': policy['scope']['filters'], 'time_field': policy.get('time_field'),
                'time_start': policy['time_start'], 'time_end_exclusive': policy['time_end_exclusive'],
                **({'cleaning': policy['cleaning']} if policy.get('cleaning') else {}),
                **({'complete_dataset': True} if complete_dataset else {})}
    if node['operation'] != 'service' or (service or {}).get('handler_id', node.get('service_id')) != 'SVC-META-CATALOG':
        raise DomainError('当前元数据快照规则只能调用目录服务，不能替代业务数据查询', 409)
    if node['params'] or set(node['inputs']) - {'previous'}:
        raise DomainError('目录服务不接受范围覆盖参数')
    return None


def metadata_result(result):
    # Only structural source names and table counts cross the delivery boundary.
    if not isinstance(result, dict) or not isinstance(result.get('sources'), list):
        raise DomainError('目录服务未返回支持的结构摘要', 409)
    rows = []
    for source in result['sources']:
        if not isinstance(source, dict) or not isinstance(source.get('id'), str) or not isinstance(source.get('name'), str) or type(source.get('tables')) is not int or source['tables'] < 0:
            raise DomainError('目录结构摘要格式不正确', 409)
        rows.append([source['id'], source['name'], source['tables']])
    return {'columns': ['source', 'source_name', 'table_count'], 'rows': rows}


def verify_plan_policy(plan, specification=None, *, catalog_store=None):
    policy = plan.get('execution_policy')
    if not policy:
        raise DomainError('方案缺少执行条件，请重新生成并确认方案', 409)
    if plan.get('execution_policy_digest') != fingerprint(policy):
        raise DomainError('方案执行条件摘要不一致', 409)
    if specification is not None and policy != normalize(specification):
        raise DomainError('方案与确认规格的执行条件不一致', 409)
    if plan['purpose'] != policy['purpose'] or plan['output_mode'] != policy['output_mode'] or plan['circulation_mode'] not in policy['circulation_modes']:
        raise DomainError('方案放宽了用途、粒度或交付限制', 403)
    if plan['quality_min_complete'] < policy['quality_min_complete']:
        raise DomainError('方案降低了质量阈值', 403)
    if (policy['scope']['kind'] in ('lookup', 'aggregate_lookup', 'service_chain')
            and plan['circulation_mode'] == 'download'):
        from execution.result_downloads import file_output_allowed

        if not file_output_allowed(plan):
            raise DomainError('本次输出字段含受限信息，只允许受控查看', 403)
    if policy['scope']['kind'] == 'service_chain':
        from execution.service_chain import service_chain_output_policy

        steps = policy['service_steps']
        if (plan['nodes'] != [{**step, 'retries': 0, 'query_constraints': None} for step in steps]
                or plan['order'] != [step['id'] for step in steps]
                or plan['output_node'] != steps[-1]['id']
                or set(plan['service_versions']) != {step['service_id'] for step in steps}
                or plan['output_policy'] != service_chain_output_policy(steps, catalog_store)):
            raise DomainError('服务方案与已确认流程或交付范围不一致', 403)
    check_window(policy, 'execution')
    return policy
