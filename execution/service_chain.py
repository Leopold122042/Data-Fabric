"""Compile and connect reviewed read tools inside the normal execution queue."""
import re

from contracts.execution.constraints import COMPLETE_DATASET_NOTICE
from execution.service_tools import (COVERAGE_SERVICE, HBA1C_DATASET_SERVICE, hba1c_dataset_policy,
                                     tool_descriptor, tool_output_policy, tool_source_fields, validate_args)
from management.catalog.operations_statistics import OPERATIONS_RECIPES
from platform_core.storage import DomainError


MAX_STEPS = 8
MAX_REFERENCE_ROWS = 100
SECTION_COLUMN = 'result_section'
REFERENCE_COLUMNS = {'work_id', 'doi'}


def validate_service_steps(steps):
    """Validate the fixed sequence, projections, and scalar input bindings."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise DomainError(f'服务流程需要 1 至 {MAX_STEPS} 个步骤')
    validated = {}
    allowed_keys = {'id', 'operation', 'service_id', 'depends_on', 'params', 'inputs', 'outputs'}
    for step in steps:
        if not isinstance(step, dict) or set(step) - allowed_keys:
            raise DomainError('服务步骤格式无效')
        node_id = step.get('id')
        if not isinstance(node_id, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}', node_id):
            raise DomainError('服务步骤编号无效')
        if node_id in validated:
            raise DomainError('服务步骤编号重复')
        service_id = step.get('service_id')
        descriptor = tool_descriptor(service_id) if isinstance(service_id, str) else None
        if step.get('operation') != 'service' or descriptor is None:
            raise DomainError('流程包含未审核的数据服务')

        dependencies = step.get('depends_on', [])
        if (not isinstance(dependencies, list) or len(dependencies) > MAX_STEPS
                or any(not isinstance(dep, str) or dep not in validated for dep in dependencies)):
            raise DomainError('服务步骤只能依赖已列出的前置步骤')
        bindings = step.get('inputs', {})
        if not isinstance(bindings, dict) or len(bindings) > 1:
            raise DomainError('当前数据服务仅支持一个上游文献标识绑定')
        parsed_bindings = {}
        for parameter, binding in bindings.items():
            if parameter != 'identifier' or not isinstance(binding, dict) or set(binding) != {'node', 'column', 'row'}:
                raise DomainError('上游输入须以文献标识、来源步骤和行号绑定')
            source_id, column, row = binding['node'], binding['column'], binding['row']
            if (not isinstance(source_id, str) or source_id not in validated
                    or not isinstance(column, str) or column not in REFERENCE_COLUMNS
                    or type(row) is not int or not 0 <= row < MAX_REFERENCE_ROWS):
                raise DomainError('上游绑定只能引用前置步骤的有效文献 ID 或 DOI')
            source = tool_descriptor(validated[source_id]['service_id'])
            if source['columns'].get(column) != 'string':
                raise DomainError('上游服务不提供该文献标识')
            source_limit = validated[source_id]['params'].get('limit')
            if source_limit is not None and row >= source_limit:
                raise DomainError('上游文献引用超出已确认的检索条数')
            parsed_bindings[parameter] = {'node': source_id, 'column': column, 'row': row}

        params = validate_args(service_id, step.get('params', {}), parsed_bindings)
        outputs = step.get('outputs')
        if (not isinstance(outputs, list) or len(outputs) > len(descriptor['columns'])
                or any(not isinstance(column, str) or column not in descriptor['columns'] for column in outputs)
                or len(set(outputs)) != len(outputs)):
            raise DomainError('服务输出须明确指定该服务允许交付的字段')
        if descriptor['output_mode'] == 'aggregate':
            if len(steps) != 1 or set(outputs) != set(descriptor['columns']):
                raise DomainError('受控统计应单独执行，并交付完整的已审核汇总表')
            outputs = list(descriptor['columns'])
        if service_id == HBA1C_DATASET_SERVICE:
            if len(steps) != 1 or set(outputs) != set(descriptor['columns']):
                raise DomainError('HbA1c 就诊数据集须单独执行并交付全部已登记字段')
            outputs = list(descriptor['columns'])
        dependencies = list(dict.fromkeys([*dependencies, *(binding['node'] for binding in parsed_bindings.values())]))
        validated[node_id] = {
            'id': node_id, 'operation': 'service', 'service_id': service_id,
            'depends_on': dependencies, 'params': params, 'inputs': parsed_bindings, 'outputs': list(outputs),
        }
    needed = {node['id'] for node in validated.values() if node['outputs']}
    if not needed:
        raise DomainError('至少一个步骤需要指定交付字段')
    for node in reversed(list(validated.values())):
        if node['id'] in needed:
            needed.update(node['depends_on'])
    if len(needed) != len(validated):
        raise DomainError('流程包含不参与本次结果的服务步骤')
    result = list(validated.values())
    service_chain_columns(result)
    return result


def service_chain_columns(nodes):
    outputs = [node for node in nodes if node['outputs']]
    columns = {SECTION_COLUMN: 'string'} if len(outputs) > 1 else {}
    for node in outputs:
        descriptor = tool_descriptor(node['service_id'])
        for column in node['outputs']:
            dtype = descriptor['columns'][column]
            if column in columns and columns[column] != dtype:
                raise DomainError('多个步骤的同名输出字段类型不同，无法合并')
            columns[column] = dtype
    return columns


def service_chain_output_policy(nodes, store=None):
    if len(nodes) == 1 and nodes[0]['service_id'] == HBA1C_DATASET_SERVICE:
        if store is None:
            raise DomainError('HbA1c 数据集缺少可核对的目录字段分类', 403)
        return hba1c_dataset_policy(store)
    mode, _ = service_chain_delivery(nodes)
    return tool_output_policy(service_chain_columns(nodes), aggregate=mode == 'aggregate')


def service_chain_delivery(nodes):
    tool = tool_descriptor(nodes[0]['service_id'])
    return tool['output_mode'], tool['min_group_size']


def require_service_source(store, service_id):
    """Verify that the registered handler still points at its reviewed source tables."""
    service = store.require('service', service_id)
    source_ids = service.get('source_objects')
    if (service.get('lifecycle') != 'published' or service.get('handler_id') != service_id
            or not tool_descriptor(service_id) or not isinstance(source_ids, list) or not source_ids):
        raise DomainError('数据服务的发布状态或来源绑定已发生变化', 409)
    if service_id in (COVERAGE_SERVICE, HBA1C_DATASET_SERVICE):
        from management.catalog.cohort_coverage import coverage_source_ids

        if sorted(source_ids) != sorted(coverage_source_ids(store)):
            raise DomainError('科研统计服务的数据表绑定已变化，请重新审核', 409)
        if service_id == HBA1C_DATASET_SERVICE and service.get('dataset_builtin') != tool_descriptor(service_id)['dataset_builtin']:
            raise DomainError('科研数据集的输出定义已变化，请重新审核', 409)
        return service
    if service_id in OPERATIONS_RECIPES:
        from management.catalog.operations_statistics import operations_source_ids

        if source_ids != operations_source_ids(store, service_id):
            raise DomainError('运营统计服务的数据表绑定已变化，请重新审核', 409)
        return service
    tables = set()
    for source_id in source_ids:
        source = store.require('object', source_id)
        if source.get('status') != 'active' or source.get('kind') != 'table':
            raise DomainError('数据服务引用了不可用或未审核的来源', 409)
        tables.add((source.get('source_id'), source.get('table') or source.get('name')))
    if tables != set(tool_source_fields(service_id)) or len(source_ids) != len(tables):
        raise DomainError('数据服务的来源表发生变化，须重新审核', 409)
    return service


def resolve_service_arguments(node, prior_results):
    """Return the exact arguments or a reason to skip an unavailable dependency."""
    params = dict(node['params'])
    for dependency in node['depends_on']:
        if prior_results[dependency] is None:
            return None, '依赖的前置服务未执行'
    for key, binding in node['inputs'].items():
        result = prior_results[binding['node']]
        if binding['row'] >= len(result['rows']):
            return None, '前置服务未返回指定位置的文献'
        index = result['columns'].index(binding['column'])
        value = result['rows'][binding['row']][index]
        if value is None or value == '':
            return None, '前置服务未提供所需文献标识'
        params[key] = value
    return validate_args(node['service_id'], params), None


def combined_service_result(nodes, results, max_rows):
    snapshots = {result['synced_at'] for result in results.values()
                 if result and result.get('synced_at')}
    if len(snapshots) > 1:
        raise DomainError('执行期间 OpenAlex 快照已更新，请重试以使用同一批数据', 409)
    columns = list(service_chain_columns(nodes))
    rows = []
    for index, node in enumerate(nodes, 1):
        result = results[node['id']]
        if result is None or not node['outputs']:
            continue
        selected = {column: result['columns'].index(column) for column in node['outputs']}
        label = f"{index}. {tool_descriptor(node['service_id'])['name']}"
        for row in result['rows']:
            if len(rows) >= max_rows:
                raise DomainError('服务结果合计超过授权的交付行数，请缩小查询范围', 409)
            rows.append([
                label if column == SECTION_COLUMN else row[selected[column]] if column in selected else None
                for column in columns
            ])
    complete = (len(nodes) == 1 and nodes[0]['service_id'] == HBA1C_DATASET_SERVICE
                and results[nodes[0]['id']] is not None)
    return {'columns': columns, 'rows': rows, **({'notice': COMPLETE_DATASET_NOTICE} if complete else {})}
