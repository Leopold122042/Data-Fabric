"""Read the original, immutable execution events without loading result rows."""
import json

from execution.analysis_ops import OPS
from execution.product_view import lineage
from platform_core.storage import DomainError

LABELS = {
    'delivery': '原始查询', 'cleaning_product': '数据清洗',
    'dataset_quality_product': '高质量数据集', 'analysis_run': '复杂分析',
    'analysis_report': '分析报告', 'sandbox_version': '受控分析',
    'research_run': '科研分析',
}


def history(runtime, principal, offset=0):
    db = runtime.execution.store
    owner = principal['id']
    size = 20
    marks = ','.join('?' for _ in LABELS)
    # One event per saved output. Later expiry/cleanup writes are not new queries.
    with db.connection() as con:
        rows = con.execute(f"""
            SELECT kind,id,created_at,
                coalesce(json_extract(payload,'$.delivery'),json_extract(payload,'$.delivery_id'),
                         CASE WHEN kind='delivery' THEN id END),
                coalesce(nullif(json_extract(payload,'$.parent'),''),
                         nullif(json_extract(payload,'$.run_id'),''),
                         json_extract(payload,'$.product')),
                json_extract(payload,'$.label'),json_extract(payload,'$.steps')
            FROM versions WHERE environment=? AND actor=? AND version=1
                AND kind IN ({marks})
            ORDER BY created_at DESC,rowid DESC LIMIT ? OFFSET ?
        """, (db.environment, owner, *LABELS, size+1, offset)).fetchall()
        receipts = {}
        for did in {r[3] for r in rows[:size] if r[3]}:
            rec = con.execute("""
                SELECT json_extract(payload,'$.receipt'),json_extract(payload,'$.signature')
                FROM versions WHERE environment=? AND kind='delivery' AND id=? AND actor=?
                ORDER BY version DESC LIMIT 1
            """, (db.environment,did,owner)).fetchone()
            if rec:
                receipt = json.loads(rec[0])
                if receipt['actor']==owner and runtime.execution.delivery.verify(receipt,rec[1])['valid']:
                    receipts[did] = receipt

    # Resolve parents across page boundaries, always within this owner's query.
    parents = {}
    with db.connection() as con:
        for r in rows[:size]:
            if r[0]=='delivery' or not r[3]:
                continue
            key = r[4]
            while key and key!=r[3] and key not in parents:
                prev = con.execute(f"""
                    SELECT kind,json_extract(payload,'$.label'),
                        coalesce(nullif(json_extract(payload,'$.parent'),''),
                                 json_extract(payload,'$.product'))
                    FROM versions WHERE environment=? AND actor=? AND version=1
                      AND id=? AND kind IN ({marks})
                      AND coalesce(json_extract(payload,'$.delivery'),
                                   json_extract(payload,'$.delivery_id'))=?
                """,(db.environment,owner,key,*LABELS,r[3])).fetchone()
                if not prev:
                    break
                parents[key] = (r[3],prev[1] or LABELS[prev[0]],prev[2])
                key = prev[2]
    items = []
    traces = {}
    for kind, key, stamp, did, parent, label, steps in rows[:size]:
        title = LABELS[kind]
        if kind == 'sandbox_version' and label:
            title = label
        if kind == 'analysis_run' and steps:
            title = ' → '.join(OPS.get(s['op'], ('分析步骤',))[0] for s in json.loads(steps)) or title
        item = dict(id=key,kind=kind,title=title,at=stamp,delivery=did,
                    parent=(parent or did) if kind!='delivery' else None)
        path = []
        if kind!='delivery':
            path.append(title)
            seen = {key}
            while parent in parents and parent not in seen and parents[parent][0]==did:
                seen.add(parent)
                _, name, parent = parents[parent]
                path.append(name)
        item['path'] = path[::-1]
        items.append(item)
        receipt = receipts.get(did)
        if not receipt:
            continue
        if did not in traces:
            try:
                plan = runtime.execution.get(receipt['plan_id'],receipt['plan_version'])
                traces[did] = lineage(runtime,principal,plan,dict(receipt=receipt))
                traces[did]['pinned'] = bool(receipt.get('catalog_versions'))
            except (DomainError, KeyError):
                traces[did] = None
        item['trace'] = traces[did]
    return dict(items=items,more=len(rows)>size)
