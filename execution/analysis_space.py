"""Personal index of references. Opening results always goes through delivery authorization."""
from platform_core.storage import DomainError
from execution.delivery import digest
from execution.analysis_ops import OPS

PIN = 'analysis_bookmark'


def handle(runtime, user, action, body):
    owner = user['id']
    db = runtime.execution.store
    management = runtime.management.store
    if action != 'list':
        key = body.get('flow')
        flow = management.get('intake_flow', key) if isinstance(key, str) else None
        if not flow or flow.get('created_by') != owner:
            raise DomainError('找不到本人的查询记录', 403)
        delivery = flow.get('delivery_id')
        if not delivery or delivery != body.get('delivery'):
            raise DomainError('交付版本已变化，请刷新我的分析', 409)
        if action == 'draft':
            sql = flow.get('query_mode') == 'professional'
            text = flow.get('query_draft') if sql else flow.get('request_text')
            if not isinstance(text, str) or not text.strip():
                raise DomainError('没有保留查询文本，请打开原查询核对条件')
            return dict(sql=sql, text=text, dataset=bool(flow.get('dataset_service')))
        if action == 'recipe':
            return recipe_for(runtime, user, flow, body)
        if action not in ('save', 'remove'):
            raise DomainError('未知分析操作')
        name = body.get('name', '')
        if action == 'save' and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 60):
            raise DomainError('请输入 1 至 60 字的分析名称')
        oid = digest([owner, key, delivery])
        prior = db.get(PIN, oid) or {}
        db.save(PIN, oid, dict(owner=owner, flow=key, delivery=delivery,
                               name=name.strip() if action=='save' else '', removed=action=='remove'),
                prior.get('version', 0), owner, '更新个人分析引用')
        return {'saved': action=='save'}

    flows = {f['delivery_id']: f for f in management.list('intake_flow')
             if f.get('created_by') == owner and f.get('delivery_id')}
    tasks = {did:dict(flow=f['id'],delivery=did,title=(f.get('request_text') or '原始查询')[:90],
        page='query' if f.get('query_mode')=='professional' else 'ask',updated=f['updated_at'],versions=[],projects=[])
        for did,f in flows.items() if f.get('state')=='query_completed'}
    for kind in (PIN, 'analysis_run', 'dataset_quality_product', 'sandbox_version',
                 'analysis_task', 'analysis_report', 'research_run', 'research_reference'):
        for entry in db.list(kind):
            actor = entry.get('owner', entry.get('actor', entry['updated_by']))
            if actor != owner or entry.get('removed') or entry.get('archived'):
                continue
            delivery = entry.get('delivery') or entry.get('delivery_id')
            flow = flows.get(delivery)
            if not flow:
                continue
            task = tasks.setdefault(delivery, dict(flow=flow['id'], delivery=delivery,
                title=(flow.get('request_text') or '未命名查询')[:90],
                page='query' if flow.get('query_mode')=='professional' else 'ask',
                updated='', versions=[], projects=[]))
            stamp = entry['updated_at']
            task['updated'] = max(task['updated'], stamp)
            if kind == PIN:
                task['name'] = entry['name']
            elif kind == 'research_reference':
                task['projects'].append(dict(id=entry['id'], name=entry['name']))
            elif kind == 'analysis_task':
                if stamp >= task.get('job_time', ''):
                    task.update(job_time=stamp, status=entry['status'], message=entry.get('message'))
            else:
                label = {'analysis_report':'分析报告', 'research_run':'统计分析',
                         'dataset_quality_product':'质量检查与清洗'}.get(kind, entry.get('label'))
                if kind == 'analysis_run':
                    label = ' → '.join(OPS.get(s['op'], ('分析步骤',))[0] for s in entry['steps'])
                task['versions'].append(dict(id=entry['id'], kind=kind, updated=stamp, label=label,
                    parent=entry.get('parent') or entry.get('run_id') or entry.get('product') or '',
                    product=entry.get('product') or ''))
    for task in tasks.values():
        task['versions'].sort(key=lambda v:v['updated'])
    # Only project receipt metadata, never load result rows for the index.
    if tasks:
        with db.connection() as con:
            for row in con.execute("""SELECT id,json_extract(payload,'$.receipt.expires_at') AS expiry,
                    json_extract(payload,'$.receipt.data_read.mode') AS mode,
                    json_extract(payload,'$.state') AS state FROM versions v
                    WHERE environment=? AND kind='delivery' AND actor=? AND version=(
                    SELECT max(version) FROM versions WHERE environment=v.environment AND kind=v.kind AND id=v.id)""",
                    (db.environment,owner)):
                if row['id'] in tasks:
                    tasks[row['id']].update(expires=row['expiry'],mode=row['mode'],state=row['state'])
    return {'items':sorted(tasks.values(), key=lambda t:t['updated'], reverse=True)}


def recipe_for(runtime, user, flow, body):
    """Recover operations only. A new delivery must pass its own policy and schema checks."""
    from execution.analysis_flow import authorize
    from execution.dataset_quality_product import context_for
    from execution.security.output_policy import policy_for
    from execution.sandbox_products import handle as controlled

    db = runtime.execution.store
    owner = user['id']
    source = flow['delivery_id']
    target = body.get('target', flow['id'])
    delivery = body.get('target_delivery', source)
    kind = body.get('kind', 'analysis_run')
    key = body.get('run')
    if kind not in ('analysis_run','sandbox_version','dataset_quality_product') or not all(
            isinstance(k,str) and k for k in (key, target, delivery)):
        raise DomainError('请选择有效的分析步骤')
    run = db.require(kind, key)
    if run.get('owner',run.get('actor')) != owner or run.get('delivery',run.get('delivery_id')) != source:
        raise DomainError('只能复用本人的分析步骤',403)
    sandbox = kind == 'sandbox_version'
    if sandbox:
        controlled(runtime,user,'options',dict(flow=target,delivery=delivery))
        ctx = context_for(runtime,target,delivery,user,sandbox=True)
    elif kind == 'dataset_quality_product':
        ctx = context_for(runtime,target,delivery,user)
    else:
        ctx, _ = authorize(runtime,user,target,delivery)
    if ctx.flow.get('created_by') != owner:
        raise DomainError('只能处理本人的查询',403)
    old = db.require('plan',flow['execution_plan_id'])
    def schema(plan):
        return [(k,v.get('source_fields'),v.get('type')) for k,v in policy_for(plan)['columns'].items()]
    if schema(old) != schema(ctx.plan):
        raise DomainError('查询字段或来源已变化，请重新选择分析方法和字段。',409)
    result = dict(steps=[], controlled=[], columns=ctx.result['columns'])
    product = key if kind=='dataset_quality_product' else run.get('product')
    if product:
        quality = db.require('dataset_quality_product',product)
        if quality['actor']!=owner or quality['delivery_id']!=source:
            raise DomainError('清洗版本不属于此交付',403)
        if 'automatic_actions' not in quality:
            raise DomainError('这份分析包含人工修补规则，请在新结果中重新预览并确认清洗范围。',409)
        result['automatic'] = True
    if kind=='analysis_run':
        result['steps'] = run['steps']
    if sandbox:
        while True:
            if len(result['controlled']) >= 40:
                raise DomainError('历史链路较长，请拆分重跑')
            result['controlled'].insert(0,dict(method=run['method'],fields=run['selected'],label=run['label']))
            if not run['parent']:
                break
            parent = db.require(kind,run['parent'])
            if parent['binding']!=run['binding'] or parent['owner']!=owner:
                raise DomainError('上游版本已变化，请重新选择方法',409)
            run = parent
    return result
