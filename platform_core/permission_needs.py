"""Resolve missing operations against the current, signed query result."""
from execution.result_downloads import download_permissions, release
from management.catalog.grading import decide, switches
from management.catalog.products import assess
from platform_core.access import level_for
from platform_core.resource_acl import (ACTIONS, TEMP, current, expired, has_explicit_view,
                                        lineage, plan_keys, plan_rights)
from platform_core.residency import guard_plan
from platform_core.storage import DomainError


def blocked(scope,user,key,action):
    for rid in lineage(scope,key):
        for subject in ('user:'+user['id'],'level:'+str(level_for(user))):
            rule=scope.rules.get((rid,subject))
            if not rule or rule.get('removed') or expired(rule) or rule['mode']!='deny':
                continue
            ops=rule['actions']
            if action in ops or (action=='product' and 'download' in ops) or (action=='sandbox' and 'compute' in ops):
                return True
    return False


def gaps(scope,user,keys,requirements,pending,explicit=False):
    missing={}
    waiting={}
    for k in keys:
        rights=scope.rights(user,k)
        for action in requirements:
            if action in rights and not (action=='view' and explicit and not has_explicit_view(scope,user,k)):
                continue
            if blocked(scope,user,k,action):
                return dict(reason=ACTIONS[action]+'受资源策略禁止，请联系管理员核对。')
            active=any(k in q['resources'] and action in q.get('requested_fields',{}).get(k,q['requested']) for q in pending)
            (waiting if active else missing).setdefault(k,[]).append(action)
    return dict(missing=missing,waiting=waiting)


def options(runtime,user,flow,plan,delivery,grant,body):
    scope=current(runtime)
    keys=sorted(plan_keys(runtime,plan))
    rights=plan_rights(runtime,user,plan)
    if not keys or any(k not in scope.resources or not scope.discoverable(user,k) for k in keys):
        raise DomainError('数据范围发生变化，请重新查询。',403)
    grade=decide(runtime,plan)
    aggregate=plan.get('output_mode')=='aggregate'
    decision=grade['decision']=assess(runtime,plan,grade,rights,user)
    raw=delivery['result']
    if grade['level']==5 or decision['code']=='special':
        raise DomainError('当前组合需专项审批。',403)
    channels=[switches(scope.store,l) for l in {grade['level'],decision['product_level']}]
    pending=[q for q in scope.store.list(TEMP) if q['owner']==user['id'] and q['status']=='待审批'
             and q.get('flow')==flow['id']]
    goals={}
    constraints={}
    def add(action,ops,reason=''):
        goals[action]=dict(reason=reason) if reason else gaps(scope,user,keys,list(dict.fromkeys(ops)),pending,
            explicit=grade['level']>=3 and not (level_for(user)==4 and grade['level']==3))
    compute=['compute']+(['sandbox'] if grade['level']>=3 else [])
    if not all(c['sandbox'] for c in channels):
        constraints['sandbox']='该等级未开放受控分析。'
    def channel(op):
        if not all(c[op] for c in channels):
            return '当前交付策略未开放'+ACTIONS[op]+'。'
        try:guard_plan(runtime,plan,op)
        except DomainError as exc:return str(exc)
        return ''
    if aggregate and raw.get('suppressed'):
        raise DomainError('没有可交付的分组。可扩大查询范围，申请权限不会解除分组保护。',409)
    summary=decision if aggregate else assess(runtime,plan,grade,rights,user,sandbox=True)
    need_summary=compute+(['summary'] if level_for(user)<summary['product_level'] else [])
    summary_reason=constraints.get('sandbox','') or (summary['message'] if summary['code'] in ('policy','unsupported') else '')
    add('summary',need_summary,summary_reason)
    add('compute',compute,summary_reason)
    if not aggregate:
        add('view',['view'])
        add('mask',['mask'])
        add('sandbox',['sandbox',*need_summary],summary_reason)
        add('model',['model','sandbox',*need_summary],summary_reason)
    permitted=release(runtime,plan,user,grant=grant,flow=flow)
    action='product' if aggregate else 'download'
    reason=channel(action)
    if not permitted['can_download'] and not permitted.get('missing_action'):
        if decision['allowed'] or not download_permissions(plan,user)['can_download']:
            reason=reason or '当前交付约定不允许直接导出，普通资源授权无法解除。'
    if aggregate:reason=reason or summary_reason
    file_ops=(need_summary if aggregate else ['view'])+[action]
    add(action,file_ops,reason)
    add('qr',file_ops+['qr'],reason or channel('qr'))
    if not aggregate:
        sandbox=release(runtime,plan,user,grant=grant,sandbox=True)
        limit=summary_reason or channel('product')
        if summary['allowed'] and not sandbox['can_download'] and not sandbox.get('missing_action'):
            limit=limit or sandbox['download_reason']
        add('product',['sandbox',*need_summary,'product'],limit)
    result=dict(goals=goals,labels=ACTIONS,names={k:scope.resources[k]['name'] for k in keys},exportable=[])
    # Only direct, independently authorized scalar columns can be exported separately.
    if (not aggregate and not reason and not raw.get('suppressed') and raw.get('rows')
            and (plan.get('output_policy') or {}).get('origin')=='catalog'
            and len(grade['sources'])==1 and not grade.get('identity') and not grade.get('unverified')
            and not grant.get('contract_id') and not flow.get('skill') and not flow.get('dataset_service')):
        from management.catalog.partial import projection
        from management.catalog.products import check_subjects
        allowed=raw if permitted['can_download'] else None
        if not allowed and len(raw['rows'])>=max(5,grant['min_group_size']):
            try:
                check_subjects(raw,max(5,grant['min_group_size']))
                allowed=projection(runtime,user,plan,grade,raw,flow,for_download=True)
            except DomainError:pass
        if allowed:
            rules=plan['output_policy']['columns']
            for name in allowed['columns']:
                rule=rules.get(name,{})
                refs=rule.get('source_fields',[])
                if (len(refs)==1 and not rule.get('transform') and rule.get('classification') in ('public','internal','health')
                        and refs[0].get('id') in keys and 'download' in scope.rights(user,refs[0]['id'])):
                    result['exportable'].append(name)
            if body.get('columns') is not None:
                selected=body['columns']
                if (not isinstance(selected,list) or not selected or any(n not in result['exportable'] for n in selected)
                        or len(set(selected))!=len(selected)):
                    raise DomainError('所选列没有独立下载权限，请重新核对。',403)
                indices=[allowed['columns'].index(n) for n in selected]
                return dict(columns=selected,rows=[[r[i] for i in indices] for r in allowed['rows']])
    if body.get('columns') is not None:
        raise DomainError('当前结果不能按列导出。',403)
    return result
