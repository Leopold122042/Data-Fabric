"""Measure possible joins without returning the source values."""
from collections import Counter
from contextlib import closing
import sqlite3
from time import monotonic

from execution.security.output_policy import field_type
from management.catalog.connectors.sql import SQLSource
from management.catalog.live_read import scoped
from platform_core.storage import DomainError


KEY_TYPES = {'string', 'integer'}
ROW_LIMIT = 5000
MAX_PROFILES = 32


def compatible(left, right):
    return left['parent_id'] != right['parent_id'] and field_type(left) == field_type(right) \
        and field_type(left) in KEY_TYPES


@scoped
def profile(runtime, field):
    """Return ephemeral key counts to the verifier. Nothing here is sent to the model."""
    from execution.query.engine import load_emr, quote

    sources=runtime.execution.queries.sources({'field_versions':{field['id']:field['version']},
                                               'mapping_versions':{}})
    source_id,table,source,fields=sources[0]
    deadline=monotonic()+6
    from management.catalog.logical_tables import SOURCE, logical_record

    if source_id == SOURCE:
        design = logical_record(runtime.execution.queries, fields)
        result, _ = runtime.execution.queries.execute(design['view'], 'object', fresh=True, logical_input=True)
        column = result['columns'].index(field['name'])
        rows = [(row[column],) for row in result['rows']]
    elif isinstance(source,SQLSource):
        rows=source.read(source.physical,fields,[],[],None,ROW_LIMIT+1)
    elif source_id.startswith('doris-'):
        rows=source.read(table,fields,[],[],None,ROW_LIMIT+1)
    else:
        uri=':memory:' if source_id=='emr' else source.as_uri()+'?mode=ro'
        with closing(sqlite3.connect(uri,uri=True,timeout=5)) as connection:
            connection.set_progress_handler(lambda:int(monotonic()>deadline),1000)
            if source_id=='emr':
                load_emr(connection,source,table,fields,deadline)
            rows=connection.execute(f'SELECT {quote(field["name"])} FROM {quote(table)} LIMIT ?',
                                    (ROW_LIMIT+1,)).fetchall()
    value_type=str if field_type(field)=='string' else int
    counts=Counter(row[0] for row in rows[:ROW_LIMIT] if type(row[0]) is value_type
                   and (not isinstance(row[0],str) or row[0].strip()))
    return min(len(rows),ROW_LIMIT),counts,len(rows)<=ROW_LIMIT


def compare(left,right):
    left_rows,left_counts,left_full=left
    right_rows,right_counts,right_full=right
    common=left_counts.keys() & right_counts.keys()
    left_matches=sum(left_counts[key] for key in common)
    right_matches=sum(right_counts[key] for key in common)
    left_unique=all(value==1 for value in left_counts.values())
    right_unique=all(value==1 for value in right_counts.values())
    return {
        'left_rows':left_rows,'right_rows':right_rows,
        'left_distinct':len(left_counts),'right_distinct':len(right_counts),
        'left_missing':left_rows-sum(left_counts.values()),'right_missing':right_rows-sum(right_counts.values()),
        'matched_keys':len(common),'left_matched':left_matches,'right_matched':right_matches,
        'joined_rows':sum(left_counts[key]*right_counts[key] for key in common),
        'cardinality':('1' if left_unique else 'N')+':'+('1' if right_unique else 'N'),
        'complete':left_full and right_full,
    }


def measure(runtime,left,right,cache):
    for field in (left,right):
        oid=field['id']
        if oid in cache:
            cache[oid]=cache.pop(oid)
            continue
        try:
            cache[oid]=profile(runtime,field)
        except (DomainError,sqlite3.Error,OSError):
            cache[oid]=None
        if len(cache)>MAX_PROFILES:
            cache.pop(next(iter(cache)))
    result=[cache[field['id']] for field in (left,right)]
    if not all(item is not None for item in result):
        return None
    return compare(*result)
