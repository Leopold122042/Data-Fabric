"""One-use count at a registered SQLite source. No client SQL or row projection."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time

from contracts.execution.filters import bind_filter, OPERATORS
from execution.query.engine import quote
from platform_core.storage import DomainError


def recipe(runtime,plan):
    policy=plan.get('execution_policy') or {}
    scope=policy.get('scope') or {}
    versions=plan.get('view_versions') or {}
    if (len(versions)!=1 or len(plan.get('nodes',[]))!=1 or scope.get('kind')!='lookup'
            or policy.get('calculation') or policy.get('time_field') or policy.get('cleaning')
            or policy.get('distinct') or plan.get('output_mode')!='object'):
        return None
    vid,version=next(iter(versions.items()))
    view=runtime.execution.store.require('view',vid,version)
    if any(view.get(k) for k in ('joins','group_by','projections','distinct','mapping_versions')):
        return None
    sources=runtime.execution.queries.sources(view,verify_only=True)
    if len(sources)!=1:
        return None
    sid,table,path,fields=sources[0]
    source=runtime.management.store.get('source',sid) or {}
    if (not isinstance(path,Path) or sid=='emr' or source.get('managed_connector')
            or source.get('directory_job') or source.get('origin') or not path.is_file()):
        return None
    names={field['id']:field['name'] for field in fields}
    predicates=[]
    params=[]
    for f in [*view.get('filters',[]),*scope.get('filters',[])]:
        if f['field'] not in names or f['op'] not in OPERATORS:
            return None
        condition,bound=bind_filter('src.'+quote(names[f['field']]),f['op'],f['value'],'?')
        predicates.append(condition)
        params.extend(bound)
    if not predicates and not scope.get('all_rows'):
        return None
    where=' WHERE '+' AND '.join(predicates) if predicates else ''
    sql='SELECT COUNT(*) FROM '+quote(table)+' AS src'+where
    return path,sql,params


def run(runtime,plan):
    compiled=recipe(runtime,plan)
    if not compiled:
        raise DomainError('当前来源不支持固定的单表计数服务',409)
    path,sql,params=compiled
    deadline=time.monotonic()+6
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
            return db.execute(sql,params).fetchone()[0]
    except sqlite3.Error:
        raise DomainError('来源不可用或结构已变更，未返回结果',409) from None
