"""Online projections of an already verified delivery. Never authorize the parent file."""
from platform_core.access import level_for
from platform_core.resource_acl import current, plan_keys, has_explicit_view


def projection(runtime, user, plan, grade, raw, flow, *, for_download=False):
    from sqlglot import exp, parse_one
    from sqlglot.errors import SqlglotError
    from management.catalog.grading import grouped_product

    policy = plan.get('output_policy') or {}
    decision = grade['decision']
    aggregate = plan.get('output_mode') == 'aggregate'
    if (policy.get('origin') != 'catalog' or grade['level'] >= 5 or grade.get('identity')
            or grade.get('unverified') or len(grade['sources']) != 1 or raw.get('suppressed')
            or not raw.get('rows') or (not for_download and decision['code'] not in ('permission','sandbox','unsupported'))):
        return
    try:
        query = parse_one(flow.get('query_draft') or '')
    except (SqlglotError, ValueError, TypeError):
        return
    if (not isinstance(query, exp.Select) or len(list(query.find_all(exp.Table))) != 1
            or any(query.args.get(k) for k in ('distinct','joins','having','order','qualify','offset'))
            or len(list(query.find_all(exp.Select))) != 1):
        return
    columns = policy['columns']
    names = raw['columns']
    if set(names) != set(columns) or len(names) != len(columns):
        return
    scope = current(runtime)
    keys = plan_keys(runtime,plan)
    if not keys or any(scope.resources.get(k,{}).get('kind')!='field' for k in keys):
        return
    rights = {k:scope.rights(user,k) for k in keys}
    if any(not {'discover','overview'} <= r for r in rights.values()):
        return
    deps = {name:{s['id'] for s in rule.get('source_fields',[])} for name,rule in columns.items()}
    if any(not ids <= keys for ids in deps.values()):
        return
    if aggregate:
        if decision.get('action') != 'summary' and decision['code'] != 'unsupported':
            return
        common = set.intersection(*rights.values())
        if not {'compute','sandbox'} <= common:
            return
        calc = (plan.get('execution_policy') or {}).get('calculation') or {}
        if calc.get('kind')!='analysis' or 'count' not in names:
            return
        # Keep all grouping keys and the count. Never regroup or recompute suppressed cells.
        measures = calc.get('measures',[])
        metric_names = [f'metric_{i+1}' for i in range(len(measures))]
        base = [n for n in names if n not in metric_names]
        if not set(metric_names)<=set(names):
            return
        def checked(selected):
            subset = {n:columns[n] for n in base}
            subset.update({f'metric_{j+1}':columns[metric_names[i]] for j,i in enumerate(selected)})
            execution = {**plan['execution_policy'],'calculation':{**calc,'measures':[measures[i] for i in selected]}}
            reduced = {**plan,'execution_policy':execution,'output_policy':{**policy,'columns':subset}}
            return grouped_product(runtime,reduced,grade,common)
        if not checked([]):
            return
        entitled = {k for k,r in rights.items() if 'summary' in r or level_for(user)>=decision['product_level']}
        selected = [n for i,n in enumerate(metric_names) if deps[n]<=entitled and checked([i])]
        keep = set(base+selected)
        if not selected and not calc.get('groups') and len(names)==1:
            return
    else:
        if plan.get('output_mode')!='object' or (not for_download and decision.get('action') not in ('view','summary','sandbox','compute')):
            return
        entitled = {k for k,r in rights.items() if 'view' in r and
                    (scope.resources[k]['grade']<=2 or has_explicit_view(scope,user,k))}
        if for_download:
            entitled={k for k in entitled if 'download' in rights[k]}
        keep = {n for n in names if deps[n] and deps[n]<=entitled and not columns[n].get('transform')
                and columns[n]['classification'] in ('public','internal','health')}
    excluded = set(names)-keep
    if not excluded or not keep or any(not deps[n]<=entitled for n in keep):
        return
    # A hidden column may still determine membership or ordering. Fail closed on ambiguous use.
    if keys-entitled:
        if not (keys-entitled)<=set().union(*(deps[n] for n in excluded)):
            return
        where = query.args.get('where')
        filters = list(((plan.get('execution_policy') or {}).get('scope') or {}).get('filters') or [])
        if where:
            allowed_names = {scope.resources[k]['name'].split('/')[-1].strip() for k in entitled}
            if any(c.name not in allowed_names for c in where.find_all(exp.Column)):
                return
        for vid,version in (plan.get('view_versions') or {}).items():
            view=runtime.execution.store.get('view',vid,version) or {}
            if not view or any(view.get(k) for k in ('order_by','distinct','projections','cleaning')):
                return
            filters.extend(view.get('filters') or [])
        if (grade.get('filtered') or where) and not filters:
            return
        if any(not isinstance(f,dict) or (f.get('field_id') or f.get('field')) not in entitled for f in filters):
            return
    indexes = [i for i,n in enumerate(names) if n in keep]
    return dict(columns=[names[i] for i in indexes],rows=[[r[i] for i in indexes] for r in raw['rows']],
                withheld=[n for n in names if n not in keep])
