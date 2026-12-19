"""Reuse a single authorized source version or a complete prior query."""
from execution.delivery import digest
from execution.security.output_policy import policy_for
from management.catalog.sources import SourceUnavailable
from platform_core.storage import DomainError


KIND = 'last_live_query'
VIEW_KEYS = ('fields','field_versions','mapping_versions','projections','output_fields',
             'pseudonymize_fields','joins','join_validation','filters','group_by','output_mode',
             'calculation','distinct','order_by','row_limit','complete_dataset')


def version_key(execution, plan, grant):
    if not plan['nodes'] or any(node['operation']!='view' for node in plan['nodes']):
        return None
    views=[]
    store=execution.management.store
    for node in plan['nodes']:
        view=execution.get_view(plan,node)
        sources=physical_sources(store, view['fields'])
        if 'openalex' in sources or any((store.get('source',source) or {}).get('imaging_profile') for source in sources):
            return None
        views.append([node['id'],{key:view[key] for key in VIEW_KEYS if key in view},node['query_constraints']])
    return digest([grant['subject'],grant.get('account_level'),grant.get('contract_id'),
                   grant['min_group_size'],grant['max_rows'],plan['purpose'],plan['output_node'],
                   plan.get('quality_min_complete'),policy_for(plan),views])


def physical_sources(store, field_ids):
    """A workbench view may name one logical source backed by several physical sources."""
    from management.catalog.logical_tables import DESIGN, SOURCE

    sources, seen = set(), set()
    pending = list(field_ids)
    while pending:
        field = store.require('object', pending.pop())
        if field['source_id'] != SOURCE:
            sources.add(field['source_id'])
            continue
        table = field['parent_id']
        if table not in seen:
            seen.add(table)
            pending.extend(store.require(DESIGN, table)['view']['fields'])
    return sources


def prior(execution, key, actor):
    saved=execution.store.get(KIND,key) if key else None
    if not saved:
        return None
    row=execution.store.get('delivery',saved['delivery_id'])
    if not row or row['state']!='available' or row['actor']!=actor:
        return None
    if (row.get('receipt') or {}).get('data_read',{}).get('mode')!='live':
        return None
    try:
        plan=execution.get(row['plan_id'],row['plan_version'])
        return execution.delivery.read(row['id'],actor,plan)
    except DomainError:
        return None


def remember(execution, key, delivery):
    with execution.store.atomic():
        old=execution.store.get(KIND,key)
        if old is None or old['issued_at']<=delivery['receipt']['issued_at']:
            execution.store.save(KIND,key,{'delivery_id':delivery['id'],'issued_at':delivery['receipt']['issued_at'],
                                          'expires_at':delivery['receipt']['expires_at']},
                                 (old or {}).get('version',0),delivery['actor'],'登记同口径的最近实时交付')


def read_view(execution, view, plan, grant, constraints, **options):
    health=(grant.get('health_output_authorization') or {}).get('field_ids',[])
    identifiers=(grant.get('identifier_output_authorization') or {}).get('field_ids',[])
    return execution.queries.execute(view,plan['output_mode'],grant['min_group_size'],constraints,
                                     grant['max_rows'],health,identifiers,**options)


def recover(execution, plan, grant, previous, failure):
    store=execution.management.store
    reason=str(failure)
    if failure.source_id:
        source=store.get('source',failure.source_id) or {}
        name=source.get('name') or failure.source_id
        if name not in reason:
            reason=f'{name} · {reason}'
    if len(plan['nodes'])==1 and plan['nodes'][0]['operation']=='view':
        node=plan['nodes'][0]
        view=execution.get_view(plan,node)
        source_ids=physical_sources(store, view['fields'])
        if len(source_ids)==1:
            source_id=next(iter(source_ids))
            with store.lock:
                source=store.get('source',source_id) or {}
                scan=store.get('connector_scan',source_id) or {}
                captured_at=(source.get('origin_read_at') or source.get('updated_at') if source.get('origin')
                             else scan.get('last_success_at') if source.get('managed_connector') else None)
                if source.get('directory_job'):
                    captured_at=source.get('updated_at')
                if source.get('connector')=='sqlite' and captured_at and source.get('keep_snapshot'):
                    try:
                        result,trace=read_view(execution,view,plan,grant,node['query_constraints'],previous=True)
                    except SourceUnavailable:
                        pass
                    else:
                        provenance={'mode':'fallback','basis':'source_snapshot','read_at':captured_at,'reason':reason}
                        return result,trace,provenance
    if previous:
        old_result=previous['result']
        provenance={'mode':'fallback','basis':'complete_query','read_at':previous['receipt']['data_read']['read_at'],
                    'reason':reason}
        old_job=execution.store.get('job',previous['receipt']['run_id']) or {}
        output=old_job.get('nodes',{}).get(plan['output_node'],{})
        trace={key:output['trace'][key] for key in ('sources','join_coverage') if key in (output.get('trace') or {})}
        return old_result,trace,provenance
    raise SourceUnavailable(f'{reason}。缺少覆盖本次来源、字段和查询范围的可用上一版。') from None
