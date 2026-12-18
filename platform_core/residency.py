"""Provider constraints are independent of account grants, including level five."""
from platform_core.storage import DomainError

POLICY='residency_rule'
MODES={'open':'开放使用','controlled':'受控使用','sandbox':'仅源端沙箱','protected':'沙箱数据','compute':'仅计算','database':'严格库内','deny':'禁止使用'}
RESTRICTED={'protected','sandbox','compute','database','deny'}

def rules(store):
    return {r['id']:r for r in store.list(POLICY) if r['mode'] in RESTRICTED}

def restricted_source(store,sid):
    return any(r['source']==sid for r in rules(store).values())

def enforce(store,objects):
    limits=rules(store)
    if not limits:return
    for obj in objects:
        if not obj:continue
        for key in (obj.get('id'),obj.get('parent_id'),'source:'+str(obj.get('source_id'))):
            if key in limits:
                if limits[key]['mode']=='protected':raise DomainError('这是沙箱数据，请在查询与加工方案中选择数据，再添加分析步骤。',403)
                raise DomainError('来源限制明细离开源端。请在自然语言查询中选择「源端计算」并确认可用算法。',403)

def guard_plan(runtime,plan,action=None):
    from platform_core.resource_acl import plan_keys
    store=runtime.management.store
    if action:
        from platform_core.safeguards import channel
        channel(runtime,plan,action)
    controlled={r['id'] for r in store.list(POLICY) if r['mode']=='controlled'} if action in ('download','qr','token') else set()
    if not controlled and not rules(store):return
    keys=plan_keys(runtime,plan)
    for node in plan.get('nodes',[]):
        if node.get('operation')=='view':
            v=runtime.execution.store.get('view',node['view_id']) or {}
            keys.update(v.get('field_versions',{}))
    if controlled or rules(store):
        # A logical table inherits the export rules of the fields it draws from.
        from platform_core.safeguards import dependencies
        keys.update(dependencies(runtime, plan)[1])
    objects=[store.get('object',key) for key in keys if isinstance(key,str)]
    enforce(store,objects)
    for obj in objects:
        if obj and controlled.intersection((obj['id'],obj.get('parent_id'),'source:'+obj['source_id'])):
            raise DomainError('受控资源禁止下载、二维码和令牌交付',403)
