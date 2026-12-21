"""Bound grants use server-stored query and versioned service identities."""
from copy import copy
from platform_core.storage import DomainError


def service_key(store, candidate):
    if not candidate or not candidate.get('id'):
        return None
    row=store.get('service_candidate',candidate['id'])
    if not row or row.get('superseded_by') or row['version']!=candidate.get('version'):
        return None
    return {'id':row['id'],'version':row['version']}


def flow_service(store,flow):
    ref=flow.get('candidate_query') or {}
    if ref.get('fixed'):
        return service_key(store,ref)
    custom=flow.get('custom_service') or {}
    if custom.get('id') and custom.get('trial') is False:
        row=store.get('custom_service',custom['id'])
        if row and row['version']==custom.get('version'):
            return {'id':row['id'],'version':row['version'],'type':'custom'}
    return None


def context(store, request):
    if request.get('training'):
        return {'training':request['training']}
    flow=store.get('intake_flow',request['flow']) if request.get('flow') else None
    if flow and flow.get('created_by')!=request['owner']:
        raise DomainError('查询归属已变化',409)
    service=flow_service(store,flow) if flow else service_key(store,request.get('candidate'))
    result={}
    if flow and flow.get('state')=='query_completed' and flow.get('delivery_id'):
        result['query']={'flow':flow['id'],'delivery':flow['delivery_id']}
    if service:
        result['service']=service
    result['resource']={}
    return result


def matches(grant, binding):
    kind=grant.get('scope','resource')
    return kind=='resource' or (kind in ('query','service','training') and bool(grant.get('binding'))
                                 and grant['binding']==binding.get(kind))


def scoped(scope,binding):
    result=copy(scope)
    result.grants={key:[r for r in rows if matches(r,binding)] for key,rows in scope.all_grants.items()}
    return result


def bind(runtime, *, flow=None, candidate=None):
    from platform_core.resource_acl import state,current
    ctx=state.get()
    if not ctx or ctx['runtime'] is not runtime:
        return
    base=current(runtime)
    binding={}
    if flow:
        binding['query']={'flow':flow['id'],'delivery':flow.get('delivery_id')}
        binding['service']=flow_service(base.store,flow)
    if candidate:
        binding['service']=service_key(base.store,candidate)
    state.set({**ctx,'scope':scoped(base,binding)})


def review_context(scope,request,account,body):
    from platform_core.resource_acl import expired,lineage
    options=context(scope.store,request)
    kind=body.get('scope') or next(iter(options))
    if not isinstance(kind,str) or kind not in options:
        raise DomainError('授权范围已变化，请刷新申请',409)
    keys=request['resources'] or body.get('resources',[])
    if not isinstance(keys,list) or any(not isinstance(k,str) or k not in scope.resources for k in keys):
        raise DomainError('资源已变化，请重新申请',409)
    selected=body.get('resources',keys)
    actions=body.get('actions',request['requested'])
    if not isinstance(selected,list) or any(k not in keys for k in selected):
        raise DomainError('请检查审批内容')
    grants=allocation(request,selected,actions,body)
    keys=list(dict.fromkeys(keys))
    # Expand table and source grants so inherited exceptions remain visible.
    fields=scope.baseline(keys)
    targets=list(fields) or keys
    before=scoped(scope,options)
    after=scoped(scope,options)
    proposal=dict(baseline=fields,owner=request['owner'])
    for key in selected:
        if key in keys:
            after.grants.setdefault((key,request['owner']),[]).append(dict(proposal,actions=grants[key]))
    existing={}
    matrix=[]
    for key in targets:
        for rid in lineage(before,key):
            for grant in before.grants.get((rid,request['owner']),[]):
                if not expired(grant) and before.valid(grant,key):
                    actions_all=sorted({a for ops in grant.get('granted_fields',{}).values() for a in ops}) or grant['actions']
                    existing[grant['id']]=dict(id=grant['id'],version=grant['version'],actions=actions_all,
                        scope=grant.get('scope','resource'),expires=grant.get('expires'),resources=grant['approved'])
        matrix.append(dict(id=key,before=sorted(before.rights(account,key)),after=sorted(after.rights(account,key))))
    service=options.get('service')
    name=(scope.store.get('service_candidate',service['id']) or {}).get('proposal',{}).get('name') if service else None
    if service and service.get('type')=='custom':
        name=scope.store.require('custom_service',service['id'])['name']
    return dict(grants=grants,scope=kind,options=list(options),binding=options[kind],service=name,
                service_version=service and service['version'],matrix=matrix,existing=list(existing.values()))


def download_sources(runtime,user,plan,action):
    from platform_core.resource_acl import current,plan_keys,lineage,expired
    scope=current(runtime)
    labels={'query':'仅本次查询','service':'指定服务版本','resource':'数据资源'}
    sources=set()
    base=scoped(scope,{})
    base.grants={}
    for key in plan_keys(runtime,plan):
        if action in base.rights(user,key):
            sources.add('账户等级或管理员配置')
        for rid in lineage(scope,key):
            for r in scope.grants.get((rid,user['id']),[]):
                if action in r['actions'] and not expired(r) and scope.valid(r,key):
                    sources.add(labels[r.get('scope','resource')]+'授权（'+r['id']+'）')
    return sorted(sources)


def allocation(request, selected, actions, body):
    """Preserve per-field decisions unless the reviewer explicitly expands them."""
    from platform_core.resource_acl import ACTIONS
    if not isinstance(actions,list) or any(not isinstance(a,str) or a not in ACTIONS for a in actions):
        raise DomainError('请选择有效权限')
    override=body.get('grants')
    if override is not None and (not isinstance(override,dict) or set(override)!=set(selected)):
        raise DomainError('授权字段与勾选范围不一致')
    result={}
    for key in selected:
        requested=request.get('requested_fields',{}).get(key,request['requested'])
        ops=override[key] if override is not None else [
            a for a in actions if a in requested or a not in request['requested'] or body.get('uniform') is True]
        if not isinstance(ops,list) or any(a not in actions for a in ops):
            raise DomainError('存在未确认的字段权限')
        if body.get('mask') is True and 'view' in ops:
            ops=[a for a in ops if a!='view']+['mask']
        result[key]=list(dict.fromkeys(ops))
    return result
