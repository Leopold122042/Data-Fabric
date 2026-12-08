"""Retire the former synthetic quality demo while keeping its version history."""

SERVICE_ID = 'SVC-DATASET-QUALITY-DEMO'


def retire_dataset_quality_demo(runtime):
    management = runtime.management
    with management.store.atomic():
        service = management.store.get('service', SERVICE_ID)
        if not service or service['lifecycle'] == 'retired':
            return
        reason = '独立演示服务已下架，质量构建已接入查询结果。'
        if service['lifecycle'] in ('published', 'adjusting'):
            management.services.transition(SERVICE_ID, {
                'target': 'retired', 'reason': reason, 'expected_version': service['version'],
            }, 'system')
        else:
            management.store.save('service', SERVICE_ID, {**service, 'lifecycle': 'retired'},
                                  service['version'], 'system', reason)
