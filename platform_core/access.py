"""Shared navigation/action permissions plus server-side record ownership.

The JSON manifest is consumed by the UI and enforced here. Hiding controls is
only a presentation of this policy, never the authorization boundary itself.
"""
import json
import re
from pathlib import Path
from platform_core.storage import DomainError

POLICY = json.loads((Path(__file__).resolve().parents[1] / 'static' / 'shared' / 'access-policy.json').read_text(encoding='utf-8'))
READ_ACTIONS = {'read', 'history', 'impact', 'export', 'candidates', 'suggest',
                'resolve', 'gaps', 'metrics', 'reference', 'download', 'verify'}

from platform_core import resource_acl as acl

LEVEL_VISIBILITY={1:'公开数据可查看，内部产品需授权',2:'内部数据可查看，受限数据按授权分析',3:'受限数据脱敏预览，敏感数据受控分析',4:'受限明细与敏感数据脱敏预览',5:'平台管理员，高度敏感数据需专项审批'}


def level_for(user):
    if not isinstance(user,dict):return 1
    value=user.get('level',{'platform':5,'provider':2,'auditor':3}.get(user.get('role'),1))
    return value if type(value)==int and 1<=value<=5 else 1


def canonical_table_name(table):
    if isinstance(table, dict):
        value = table.get('table') or table.get('name') or ''
    else:
        value = table or ''
    text = str(value).strip().casefold()
    # Display labels such as dossier(病历文书) are normalized to the physical name.
    text = re.sub(r'\s*\([^)]*\)\s*$', '', text)
    return text


def can_access_table(user, table):
    if isinstance(table, dict) and table.get('source_id') == 'logical-workbench':
        scopes = table.get('source_scopes', [])
        return bool(scopes) and all(can_access_table(user, scope) for scope in scopes)
    if level_for(user)==5:return True
    scope=acl.current()
    if not scope:return isinstance(table,dict) and table.get('source_id')=='openalex'
    return scope.visible(user,scope.resolve(table))


def require_table_scope(user,tables):
    for table in tables:
        if not can_access_table(user,table):
            scope=acl.current()
            if scope:raise acl.Missing(scope,user,[],'discover')
            raise DomainError('当前账户无法访问数据表，请申请资源权限',403)
    return user


def account_permission(user):
    level=level_for(user)
    return {'level':level,'dataset_tables':['全部可查询表' if level==5 else '按资源授权动态确定'],
            'visibility':LEVEL_VISIBILITY[level],'can_manage_accounts':level==5,
            'scope_note':'按资源、操作与个人授权核验，数据源合同及期限仍生效。'}


def table_ids_for_fields(store, field_ids):
    ids = set()
    for field_id in field_ids or []:
        field = store.get('object', field_id)
        if not field:
            raise DomainError('查询引用了无效字段，已拒绝执行', 403)
        if field.get('kind') == 'table':
            ids.add(field['id'])
        else:
            parent = store.get('object', field.get('parent_id', ''))
            if not parent or parent.get('kind') != 'table':
                raise DomainError('字段没有有效的所属表，已拒绝执行', 403)
            ids.add(parent['id'])
    return ids


def require_object_scope(user, store, object_ids):
    scope=acl.current()
    if scope:
        scope.require(user,object_ids,'discover')
        if any(not scope.visible(user,k) for k in object_ids):
            raise acl.Missing(scope,user,[],'discover')
    table_ids = table_ids_for_fields(store, object_ids)
    tables = [store.require('object', oid) for oid in table_ids]
    return require_table_scope(user, tables)


def require_computation_only(level, plan):
    """Sensitive inputs may participate in computation without becoming outputs."""
    if level == 5:
        return
    from execution.security.output_policy import policy_for, field_classification
    policy = policy_for(plan) or {}
    if policy.get('origin') != 'catalog':
        return
    columns = policy.get('columns')
    if not isinstance(columns, dict) or not columns:
        raise DomainError('缺少可核验的输出字段分类', 403)
    for name, rule in columns.items():
        if not isinstance(rule, dict) or field_classification({**rule, 'name': name}) not in (
                'aggregate', 'public', 'internal', 'pseudonymized'):
            raise DomainError('该字段仅限计算。可用它筛选、关联或统计，请从明细输出中移除敏感字段。', 403)


def require_plan_scope(user, runtime, plan):
    rights=acl.plan_rights(runtime,user,plan,'overview')
    if plan.get('output_mode')=='aggregate':
        acl.plan_rights(runtime,user,plan,'compute')
    elif not rights & {'view','mask','sandbox','compute'}:
        acl.plan_rights(runtime,user,plan,'view')
    store = runtime.management.store
    table_ids = set()
    scoped_nodes = 0
    for node in plan.get('nodes', []):
        if node.get('operation') == 'view':
            scoped_nodes += 1
            view = runtime.execution.store.get('view', node.get('view_id', ''))
            if not view:
                raise DomainError('方案引用的逻辑视图不存在', 403)
            table_ids.update(table_ids_for_fields(store, view.get('fields', [])))
        elif node.get('operation') == 'service':
            scoped_nodes += 1
            service = store.get('service', node.get('service_id', ''))
            if not service:
                raise DomainError('方案引用的数据服务不存在', 403)
            sources=service.get('source_objects', [])
            if not sources and level_for(user)<5:
                raise DomainError('该数据服务没有登记来源字段，当前等级不能执行',403)
            table_ids.update(table_ids_for_fields(store, sources))
        elif node.get('operation') == 'medical' and level_for(user) < 5:
            raise DomainError('该示例服务仅对5级账户开放', 403)
    if scoped_nodes and not table_ids and level_for(user)<5:
        raise DomainError('方案未能关联到当前账户范围内的数据表，已拒绝执行',403)
    if level_for(user)<5:
        scope=acl.current(runtime)
        for oid in table_ids:
            if not scope.visible(user,oid):raise acl.Missing(scope,user,[],'discover')
    return user


def filter_catalog(tables, user):
    return [table for table in tables if can_access_table(user, table)]


def project_result(result, user, min_group_size=0, *, calculation=None,authorized=False):
    """Apply the account's output tier at every result read boundary."""
    level = level_for(user)
    if level==1 and authorized:level=2
    if level >= 5 and not calculation:
        return result
    if not isinstance(result, dict) or not isinstance(result.get('rows'), list):
        return {'columns': [], 'rows': [], 'message': '查询可能已执行，但当前权限不允许展示该结果结构；请联系管理员核对结果查看范围。'}
    rows = result['rows']
    columns = result.get('columns', [])
    if (calculation or {}).get('kind')=='analysis':
        if level==1:
            counts_allowed=['count',*(f'metric_{i}' for i,item in enumerate(calculation['measures'],1)
                                      if item['op']=='count_distinct')]
            selected=[column for column in counts_allowed if column in columns]
            indexes=[columns.index(column) for column in selected]
            counts=[[row[index] for index in indexes] for row in rows] if not calculation['groups'] and indexes else []
            return {'columns':selected,'rows':counts,'calculation':'analysis','suppressed':not counts,
                    'message':'' if counts else '当前账户可查看单值计数。请缩小范围或取消分组后重新统计。'}
        return {**result,'calculation':'analysis'}
    if calculation:
        visible=(columns==['count'] and len(rows)==1 and isinstance(rows[0],list) and len(rows[0])==1
                 and type(rows[0][0]) is int and rows[0][0]>=min_group_size)
        return {'columns':['count'],'rows':rows if visible else [],'calculation':calculation['kind'],
                'suppressed':not visible,'message':'' if visible else
                    f'统计已完成。当前口径未达到 {min_group_size} 的最小交付门槛，具体数量已隐藏。'}
    if level == 1:
        count = len(rows)
        return {'columns': ['符合条件的记录数'],
                'rows': [[count]] if count >= min_group_size else [],
                'message': '' if count >= min_group_size else
                    f'查询已执行成功；当前权限只允许展示达到最小样本阈值的计数，本次未达到阈值，因此隐藏具体数量和明细。',
                'suppressed': count < min_group_size}
    from execution.security.output_policy import name_classification
    identifier_indexes = [i for i, name in enumerate(columns)
                          if name_classification(name) == 'identifier']
    per_result = {}
    projected = []
    for row_index, row in enumerate(rows):
        values = list(row) if isinstance(row, (list, tuple)) else [row.get(name) for name in columns] if isinstance(row, dict) else []
        for index in identifier_indexes:
            if index >= len(values) or values[index] is None:
                continue
            raw = str(values[index])
            # Stable only within this returned result; no cross-query identity linkage.
            if raw not in per_result:
                per_result[raw] = f'记录-{len(per_result) + 1:03d}'
            values[index] = per_result[raw]
        projected.append(values)
    return {**result, 'rows': projected}


def resource_level(user, resource):
    return POLICY['resources'].get(resource, {}).get(user.get('role'), 'none')


def require_resource(user, resource, write=False):
    level = resource_level(user, resource)
    if level == 'none' or write and level != 'write':
        labels={'overview':'平台总览','demand':'查询工作台','object':'数据目录','delivery':'查询结果',
                'execution':'执行管理','service':'数据服务','account':'账户管理'}
        operation='修改' if write else '查看'
        raise DomainError(f"当前账户为{level_for(user)}级，当前权限下无权{operation}{labels.get(resource,resource)}。"
                          '如需使用此功能，请联系平台管理员核对账户权限。',403)
    return user


def require_action(user, action):
    if user.get('role') not in POLICY['actions'].get(action, []):
        level=level_for(user)
        if action=='demand.create':
            message=f'当前账户为{level}级，没有新建查询的权限；请联系平台管理员核对账户权限。'
        elif action=='demand.understand':
            message=f'当前账户为{level}级，没有使用自然语言理解的权限；请联系平台管理员调整权限。'
        elif action=='demand.confirm':
            message=f'当前账户为{level}级，没有确认查询方案的权限；请联系管理员处理。'
        elif action=='delivery.read':
            message=f'查询状态与结果查看权限相互独立；当前账户为{level}级，当前权限下无法查看这次查询结果。请联系管理员核对结果查看范围。'
        elif action=='delivery.download':
            message=f'当前账户为{level}级，当前权限下无法导出查询结果；可以查看允许展示的结果，或联系管理员核对导出权限。'
        else:
            message=f'当前账户为{level}级，当前权限下无权执行“{action}”操作；请联系平台管理员核对权限。'
        raise DomainError(message, 403)
    resource, operation = action.split('.', 1)
    # Creating a plan from a specification never edits that immutable record.
    require_resource(user, resource, write=operation not in READ_ACTIONS and action != 'spec.plan')
    return user


def access_snapshot(user):
    return {'version': POLICY['version'], 'principal': dict(user),
            'resources': {key: resource_level(user, key) for key in POLICY['resources']},
            'actions': {key: user.get('role') in roles for key, roles in POLICY['actions'].items()}}


def _provider_service(runtime, service_id, user):
    service = runtime.management.store.get('service', service_id or '')
    return bool(service and service.get('provider') == user['id'])


def can_read_execution(runtime, kind, item, user):
    if resource_level(user, kind) == 'none':
        return False
    if user['role'] in ('platform', 'auditor'):
        return True
    if kind == 'contract':
        return user['id'] in item.get('parties', []) or item.get('created_by') == user['id']
    if kind == 'facility' and user['role'] == 'requester':
        return True  # Published local facility descriptions contain no credentials.
    owner = item.get('subject') if kind == 'grant' else item.get('actor') or item.get('created_by')
    if owner == user['id']:
        return True
    if kind == 'workflow' or kind == 'run' and not owner:
        plan = runtime.execution.store.get('plan', item.get('plan_id', ''), item.get('plan_version'))
        if plan and plan.get('created_by') == user['id']:
            return True
    if kind == 'run' and user['role'] == 'provider':
        if item.get('object_kind') == 'service':
            return _provider_service(runtime, item.get('object_id'), user)
        plan = runtime.execution.store.get('plan', item.get('plan_id', ''), item.get('plan_version'))
        # A provider's participation in one node does not expose another
        # provider's node trace or a private view in the same plan.
        service_ids = list((plan or {}).get('service_versions', {}))
        nodes = (plan or {}).get('nodes', [])
        return bool(service_ids and nodes
                    and all(_provider_service(runtime, sid, user) for sid in service_ids)
                    and all(n.get('operation') == 'service' and n.get('service_id') in service_ids for n in nodes))
    return False


def can_read_management(runtime, kind, item, user):
    if resource_level(user, kind) == 'none':
        return False
    if user['role'] in ('platform', 'auditor'):
        return True
    store = runtime.management.store
    if kind == 'demand':
        requester_id=item.get('requester_id') or ('demo-requester' if item.get('created_by')=='demo-platform' else None)
        return item.get('created_by') == user['id'] or requester_id == user['id']
    if kind == 'spec':
        demand = store.get('demand', item.get('demand_id', ''))
        requester_id=(demand or {}).get('requester_id') or (
            'demo-requester' if (demand or {}).get('created_by')=='demo-platform' else None)
        return bool(demand and (demand.get('created_by') == user['id'] or requester_id == user['id']))
    if kind == 'service':
        scope=acl.current()
        if scope and level_for(user)<5:
            if not item.get('source_objects') or not all(scope.visible(user,k) for k in item['source_objects']):return False
        if user['role'] == 'provider':
            return item.get('provider') == user['id']
        return item.get('lifecycle') == 'published' and (item.get('visibility') != 'specified' or user['id'] in item.get('allowed_subjects', []))
    if kind == 'validation':
        return _provider_service(runtime, item.get('service_id'), user)
    if kind == 'notice':
        if user['role'] == 'provider':
            return _provider_service(runtime, item.get('service_id'), user)
        return any((store.get('demand', did) or {}).get('created_by') == user['id'] for did in item.get('affected_demands', []))
    if kind == 'feedback':
        if item.get('evaluated_by') == user['id']:
            return True
        run = runtime.execution.store.get('run', item.get('run_id', ''))
        return bool(run and can_read_execution(runtime, 'run', run, user))
    if kind == 'improvement':
        runs = [runtime.execution.store.get('run', rid) for rid in item.get('before', []) + item.get('after', [])]
        return bool(runs) and all(run and can_read_execution(runtime, 'run', run, user) for run in runs)
    return True


def management_record(runtime, kind, item, user):
    if kind == 'notice' and user['role'] == 'requester':
        return {**item, 'affected_demands': [did for did in item.get('affected_demands', [])
                if (runtime.management.store.get('demand', did) or {}).get('created_by') == user['id']]}
    return item
