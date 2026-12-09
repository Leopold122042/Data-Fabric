"""Source observations and change history shared by the catalog connectors."""
from collections import Counter
from hashlib import sha256
import hmac
import json
import secrets

from platform_core.storage import DomainError, new_id, now


EVENT = 'source_change'
REVIEW = 'source_change_pending'
UNIT_RULES = {('°F', '°C'): (5 / 9, -32 * 5 / 9), ('°C', '°F'): (9 / 5, 32),
              ('m', 'cm'): (100, 0), ('cm', 'm'): (.01, 0),
              ('kg', 'g'): (1000, 0), ('g', 'kg'): (.001, 0)}


def content_key(store):
    with store.atomic():
        existing = store.get('source_change_key', 'row-digests')
        if not existing:
            existing = store.save('source_change_key', 'row-digests',
                                  {'key': secrets.token_hex(32)}, reason='生成数据变化指纹密钥')
        return bytes.fromhex(existing['key'])


def row_fingerprints(key, rows, key_indices=()):
    """Inspect all supplied rows. Persist keyed fingerprints, never source values."""
    def digest(value):
        payload = json.dumps(value, ensure_ascii=False, default=repr, separators=(',', ':')).encode()
        return hmac.new(key, payload, sha256).hexdigest()

    keyed = {} if key_indices else None
    multiset = Counter()
    for row in rows:
        fingerprint = digest(tuple(row))
        multiset[fingerprint] += 1
        if keyed is not None:
            identity = tuple(row[index] for index in key_indices)
            row_id = digest(identity)
            if any(value is None or value == '' for value in identity) or row_id in keyed:
                keyed = None
            else:
                keyed[row_id] = fingerprint
    return {'keys': keyed, 'rows': multiset}


def structural_fields(table):
    details = table.get('column_details') or [{'name': column} for column in table.get('columns', [])]
    return {field['name']: {'type': str(field.get('type') or 'unknown').strip(),
                            'unit': field.get('unit') or '',
                            'description': field.get('comment') or '',
                            'key': bool(field.get('primary_key'))}
            for field in details}


def diff_tables(before, after):
    output = []
    for name in sorted(before.keys() | after.keys()):
        previous, current = before.get(name), after.get(name)
        if previous is None or current is None:
            table = current or previous
            output.append({'table': name, 'kind': 'added_table' if previous is None else 'removed_table',
                           'label': table.get('logical_label', name), 'fields': [],
                           'before_rows': (previous or {}).get('rows'), 'after_rows': (current or {}).get('rows')})
            continue
        old_fields, new_fields = structural_fields(previous), structural_fields(current)
        fields = []
        for field in sorted(old_fields.keys() | new_fields.keys()):
            old, new = old_fields.get(field), new_fields.get(field)
            if old is None or new is None:
                changes = ['added' if old is None else 'removed']
            else:
                changes = [key for key in ('type', 'unit', 'description', 'key')
                           if (old[key].casefold() != new[key].casefold() if key == 'type' else old[key] != new[key])]
            if changes:
                fields.append({'name': field, 'kinds': changes, 'before': old, 'after': new})
        rows = row_delta(previous, current, fields)
        if fields or rows:
            output.append({'table': name, 'label': current.get('logical_label', name), 'kind': 'changed_table',
                           'fields': fields, 'rows': rows,
                           'before_rows': previous.get('rows'), 'after_rows': current.get('rows')})
    return output


def row_delta(previous, current, changes):
    before, after = previous.get('content'), current.get('content')
    same_columns = list(structural_fields(previous)) == list(structural_fields(current))
    if before and after and same_columns and not any('key' in field['kinds'] for field in changes):
        left, right = before.get('keys'), after.get('keys')
        if left is not None and right is not None:
            delta = {'mode': 'key', 'added': len(right.keys() - left.keys()),
                     'removed': len(left.keys() - right.keys()),
                     'modified': sum(left[key] != right[key] for key in left.keys() & right.keys())}
        else:
            left, right = Counter(before['rows']), Counter(after['rows'])
            delta = {'mode': 'multiset', 'added': sum((right - left).values()),
                     'removed': sum((left - right).values()), 'modified': None}
        return delta if delta['added'] or delta['removed'] or delta['modified'] else None
    old_n, new_n = previous.get('rows'), current.get('rows')
    if type(old_n) is int and type(new_n) is int and old_n != new_n:
        return {'mode': 'count', 'difference': new_n - old_n}
    return None


def breaking(changes):
    return any(item['kind'] == 'removed_table' or any(set(field['kinds']) - {'added'} for field in item['fields'])
               for item in changes)


class SourceChanges:
    def __init__(self, catalog):
        self.catalog, self.store = catalog, catalog.store
        with self.store.connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS source_change_baseline (
                environment TEXT NOT NULL, source_id TEXT NOT NULL, snapshot TEXT NOT NULL,
                revision TEXT, PRIMARY KEY (environment, source_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS source_change_index (
                environment TEXT NOT NULL, source_id TEXT NOT NULL, event_id TEXT NOT NULL,
                stamp TEXT NOT NULL, PRIMARY KEY (environment, event_id))''')
            db.execute('''CREATE INDEX IF NOT EXISTS source_change_timeline
                ON source_change_index(environment, source_id, stamp DESC)''')

    def baseline(self, source_id, db):
        return db.execute('SELECT snapshot,revision FROM source_change_baseline WHERE environment=? AND source_id=?',
                          (self.store.environment, source_id)).fetchone()

    def impact(self, source_id, changes):
        changed = {row['table']: row for row in changes}
        objects = self.catalog.objects(source_id=source_id)
        targets = set()
        for obj in objects:
            update = changed.get(obj['table'])
            if not update:
                continue
            fields = {field['name'] for field in update['fields'] if field['kinds'] != ['added']}
            if (obj['kind'] == 'table' and (update['kind'] == 'removed_table' or fields)
                    or obj['kind'] == 'field' and obj['name'] in fields):
                targets.add(obj['id'])
        graph = {}
        for start, end, kind in self.catalog.edges():
            if kind != 'contains':
                graph.setdefault(start, set()).add(end)
        reached = set(targets)
        pending = list(targets)
        while pending:
            for item in graph.get(pending.pop(), ()):
                if item not in reached:
                    reached.add(item)
                    pending.append(item)
        result = []
        for oid in sorted(reached - targets):
            logical = self.store.get('logical_table_design', oid)
            service = self.store.get('service', oid)
            if logical and logical['status'] == 'active':
                result.append({'id': oid, 'kind': 'logical_table', 'name': logical['name']})
            elif service:
                result.append({'id': oid, 'kind': 'service', 'name': service.get('name', oid)})
            elif oid.startswith('VIEW-'):
                result.append({'id': oid, 'kind': 'view', 'name': oid})
        return result

    def observe(self, source_id, tables, *, revision=None, status='published', origin=None, commit=None):
        with self.store.atomic(), self.store.connection() as db:
            previous = self.baseline(source_id, db)
            old = json.loads(previous['snapshot']) if previous else None
            observed = {}
            for name, entry in tables.items():
                observed[name] = dict(entry)
                before = (old or {}).get(name, {})
                if ('content' not in entry and 'content' in before
                        and structural_fields(entry) == structural_fields(before)
                        and entry.get('rows') == before.get('rows')):
                    observed[name]['content'] = before['content']
            content = json.dumps(observed, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            if previous and content == previous['snapshot'] and revision == previous['revision']:
                return None
            changes = diff_tables(old, observed) if old is not None else []
            result = self.add(source_id, status, changes, revision, origin, commit=commit) if changes else None
            db.execute('''INSERT INTO source_change_baseline (environment,source_id,snapshot,revision)
                VALUES (?,?,?,?) ON CONFLICT(environment,source_id) DO UPDATE SET
                snapshot=excluded.snapshot,revision=excluded.revision''',
                (self.store.environment, source_id, content, revision))
            return result

    def add(self, source_id, status, changes, revision, origin=None, *, actor='system', rules=None, commit=None):
        with self.store.atomic(), self.store.connection() as db:
            item = self.store.save(EVENT, new_id('SRCCHANGE'), {
                'source_id': source_id, 'state': status, 'changes': changes, 'digest': revision,
                'origin': origin, 'impact': self.impact(source_id, changes),
                'commit': commit,
                'rules': rules or [], 'detected_at': now(),
            }, actor=actor, reason='登记来源变化')
            db.execute('INSERT INTO source_change_index VALUES (?,?,?,?)',
                       (self.store.environment, source_id, item['id'], item['detected_at']))
        return item

    def history(self, source_id, limit=30):
        with self.store.connection() as db:
            rows = db.execute('SELECT event_id FROM source_change_index WHERE environment=? AND source_id=? '
                              'ORDER BY stamp DESC LIMIT ?', (self.store.environment, source_id, limit)).fetchall()
        return [self.store.require(EVENT, row['event_id']) for row in rows]


def config_minutes(value):
    if type(value) is not int or not 0 <= value <= 7 * 24 * 60:
        raise DomainError('刷新间隔填 0 至 10080 分钟的整数，0 表示手动刷新')
    return value
