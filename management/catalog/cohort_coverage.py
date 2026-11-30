"""Catalogue registration for controlled statistics on the built-in HIS and LIS demo sources."""

from management.catalog.field_library import FieldLibrary
from platform_core.storage import DomainError


COVERAGE_SERVICE = 'SVC-RESEARCH-VISIT-LAB-COVERAGE'
COVERAGE_NAME = '就诊检验覆盖率与结果分布'
COVERAGE_DESCRIPTION = '按诊断编码前缀筛选本地合成就诊，匹配同次就诊的检验数值并返回覆盖率及单位内分布。'
COVERAGE_MIN_GROUP_SIZE = 5
HBA1C_DATASET_SERVICE = 'SVC-RESEARCH-HBA1C-DATASET'
HBA1C_DATASET_NAME = '2 型糖尿病就诊与 HbA1c 数据集'
HBA1C_DATASET_GRAIN = '每次符合条件的 2 型糖尿病就诊一行'
COVERAGE_SOURCE_FIELDS = {
    ('his', 'visit'): ('visit_id', 'patient_id', 'diagnosis_code', 'admission_time', 'dept'),
    ('lis', 'test_order'): ('test_no', 'visit_id', 'patient_id', 'report_time'),
    ('lis', 'result'): ('test_no', 'result_id', 'item_code', 'value_num', 'unit'),
}


def coverage_source_ids(store):
    """Bind the recipe to the current, confirmed versions of its exact source fields."""
    if store.environment != 'demo':
        raise DomainError('就诊检验统计仅在本地合成数据环境发布', 403)
    if any(store.get('source', source_id) for source_id in ('his', 'lis')):
        raise DomainError('内置 HIS 或 LIS 来源已更改，需重新审核就诊检验服务', 409)

    objects = [item for item in store.list('object') if item.get('status') == 'active']
    definitions = FieldLibrary(store).confirmed()
    source_ids = []
    for (source_id, table_name), required_fields in COVERAGE_SOURCE_FIELDS.items():
        tables = [table for table in objects if table.get('kind') == 'table'
                  and table.get('source_id') == source_id and table.get('table') == table_name]
        if len(tables) != 1:
            raise DomainError(f'就诊检验服务缺少已扫描的来源表 {source_id}.{table_name}', 409)
        table = tables[0]
        structure = table.get('structure') or {}
        if structure.get('remote_binding') or structure.get('physical_name', table_name) != table_name:
            raise DomainError(f'就诊检验服务的来源绑定已变化：{source_id}.{table_name}', 409)
        confirmed = {field['name'] for field in objects
                     if field.get('kind') == 'field' and field.get('parent_id') == table['id']
                     and field.get('source_id') == source_id and field.get('table') == table_name
                     and field['id'] in definitions}
        missing = sorted(set(required_fields) - confirmed)
        if missing:
            raise DomainError(f'请先确认 {source_id}.{table_name} 的字段定义：' + '、'.join(missing), 409)
        source_ids.append(table['id'])
    return source_ids


def register_coverage_service(runtime):
    """Publish the reviewed built-in recipe once, preserving lifecycle changes by administrators."""
    catalog = runtime.management.catalog
    store = catalog.store
    if store.environment != 'demo' or store.get('service', COVERAGE_SERVICE):
        return
    from execution.service_tools import tool_descriptor

    with store.atomic():
        if store.get('service', COVERAGE_SERVICE):
            return
        try:
            source_ids = coverage_source_ids(store)
            for filename in ('his.db', 'lis.db'):
                catalog.sources.resolve_path(filename)
        except DomainError:
            return
        descriptor = tool_descriptor(COVERAGE_SERVICE)
        input_schema = descriptor['parameters']
        labels = {'diagnosis_prefix': '诊断编码前缀', 'lab_code': '检验项目编码',
                  'start_date': '就诊开始日期', 'end_date': '就诊结束日期', 'department': '科室'}
        params = [{'k': name, 'label': labels[name], 'type': 'string',
                   'req': name in input_schema['required']}
                  for name in input_schema['properties']]
        output_schema = {field: {'type': kind, 'classification': 'aggregate'}
                         for field, kind in descriptor['columns'].items()}
        store.save('service', COVERAGE_SERVICE, {
            'name': COVERAGE_NAME, 'desc': COVERAGE_DESCRIPTION, 'description': COVERAGE_DESCRIPTION,
            'handler_id': COVERAGE_SERVICE, 'source_objects': source_ids,
            'service_type': 'metric', 'mode': 'regular', 'lifecycle': 'published',
            'visibility': 'internal', 'provider': 'demo-platform',
            'purpose': '合成临床科研队列验证', 'output': '仅统计汇总', 'audience': '具备三张来源表权限的工作台用户',
            'conditions': '就诊编号与患者编号均一致，检验单号关联检验结果',
            'source_scope': '本地合成 HIS 和 LIS', 'update_period': '执行时读取本地现有数据',
            'quality_commitment': '保留全部入组就诊，按单位统计数值分布',
            'restrictions': '通过工作台受控计算交付；小样本抑制',
            'metering': '记录固定方案、运行及交付凭证',
            'min_group_size': COVERAGE_MIN_GROUP_SIZE,
            'params': params, 'input_schema': input_schema, 'output_schema': output_schema,
            'tags': ['科研数据', '合成数据', '检验覆盖率'],
        }, 0, 'demo-platform', '登记合成医疗就诊检验统计服务')


def register_hba1c_dataset_service(runtime):
    """Publish the protected encounter-level counterpart of coverage statistics once."""
    from execution.service_tools import hba1c_dataset_descriptor, hba1c_dataset_policy

    catalog = runtime.management.catalog
    store = catalog.store
    if store.environment != 'demo' or store.get('service', HBA1C_DATASET_SERVICE):
        return
    with store.atomic():
        if store.get('service', HBA1C_DATASET_SERVICE):
            return
        try:
            source_ids = coverage_source_ids(store)
            for filename in ('his.db', 'lis.db'):
                catalog.sources.resolve_path(filename)
            policy = hba1c_dataset_policy(store)
        except DomainError:
            return
        descriptor = hba1c_dataset_descriptor()
        dataset = descriptor['dataset_builtin']
        params = [{'k': item['key'], 'label': item['label'], 'type': 'string', 'req': False}
                  for item in dataset['parameters']]
        store.save('service', HBA1C_DATASET_SERVICE, {
            'name': HBA1C_DATASET_NAME, 'desc': descriptor['description'], 'description': descriptor['description'],
            'handler_id': HBA1C_DATASET_SERVICE, 'source_objects': source_ids,
            'service_type': 'query', 'mode': 'regular', 'lifecycle': 'published',
            'visibility': 'internal', 'provider': 'demo-platform',
            'purpose': '2 型糖尿病同次就诊检验研究', 'output': '就诊级科研数据集',
            'audience': '具备来源表和健康信息受控查看权限的工作台用户',
            'conditions': HBA1C_DATASET_GRAIN,
            'source_scope': '本地合成 HIS 和 LIS', 'update_period': '执行时读取本地现有数据',
            'quality_commitment': '保留全部入组就诊及缺失的检验结果，超出交付行数时要求缩小范围',
            'restrictions': '通过工作台授权后受控查看就诊明细',
            'metering': '记录固定方案、运行及交付凭证',
            'params': params, 'input_schema': descriptor['parameters'], 'output_schema': policy['columns'],
            'dataset_builtin': dataset, 'tags': ['科研数据', '合成数据', '糖化血红蛋白'],
        }, 0, 'demo-platform', '登记合成医疗 HbA1c 就诊数据集服务')
