"""Field alerts from observed source metadata and the daily catalog check."""

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
import json
import logging
from pathlib import Path
from threading import Event, Thread
from zoneinfo import ZoneInfo

import medsim
from management.catalog.source_changes import EVENT, REVIEW, diff_tables, structural_fields
from management.store import DomainError, new_id


LOG = logging.getLogger(__name__)
SHANGHAI = ZoneInfo('Asia/Shanghai')
CHECK_TIME = time(9)
HIGHLIGHT_DURATION = timedelta(days=1)
RETENTION = timedelta(days=7)
CHECK_INTERVAL = 30


def _timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


def _field_type(field):
    kind = (field.get('structure') or {}).get('type')
    return kind.strip() if isinstance(kind, str) and kind.strip() else 'unknown'


def _same_type(first, second):
    return ' '.join(first.split()).casefold() == ' '.join(second.split()).casefold()


def _definition(structure):
    return {'unit':structure.get('unit') or '', 'description':structure.get('comment') or '',
            'key':bool(structure.get('primary_key'))}


def _field_snapshot(objects):
    tables = {row['id']: {'name':row['name'], 'label':row.get('meaning') or row['name'], 'fields':{}}
              for row in objects if row['kind'] == 'table'}
    for row in objects:
        table = tables.get(row.get('parent_id'))
        if row['kind'] == 'field' and table is not None:
            table['fields'][row['name']] = {'id':row['id'], 'type':_field_type(row),
                                          'definition':_definition(row['structure'])}
    return tables


def _changes(before, after):
    removed = {before[name]['id']:name for name in before.keys() - after.keys() if before[name]['id']}
    renamed = {name:removed[after[name]['id']] for name in after.keys() - before.keys()
               if after[name]['id'] in removed}
    for name in sorted(before.keys() | after.keys()):
        if name in renamed:
            old_name = renamed[name]
            yield {'field_id':after[name]['id'], 'kind':'renamed', 'name':name,
                   'before_name':old_name, 'after_name':name,
                   'before_type':before[old_name]['type'], 'after_type':after[name]['type']}
            continue
        if name in renamed.values():
            continue
        old = before.get(name)
        new = after.get(name)
        if old is None:
            kind = 'added'
        elif new is None:
            kind = 'removed'
        elif not _same_type(old['type'], new['type']):
            kind = 'type_changed'
        elif 'definition' in old and 'definition' in new and old['definition'] != new['definition']:
            kind = 'definition_changed'
        else:
            continue
        yield {'field_id': (new or old)['id'], 'name': name, 'kind': kind,
               'before_type': old['type'] if old else None, 'after_type': new['type'] if new else None}


class FieldChangeMonitor:
    def __init__(self, runtime):
        self.runtime = runtime
        self.catalog = runtime.management.catalog
        self.store = self.catalog.store
        self.stop = Event()
        self.thread = None
        with self.store.connection() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS field_change_baselines (
                    environment TEXT NOT NULL, source_id TEXT NOT NULL, tables TEXT NOT NULL,
                    PRIMARY KEY (environment, source_id));
                CREATE TABLE IF NOT EXISTS field_change_alerts (
                    environment TEXT NOT NULL, id TEXT NOT NULL, detected_at TEXT NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY (environment, id));
                CREATE INDEX IF NOT EXISTS field_change_alert_time
                    ON field_change_alerts(environment, detected_at);
                CREATE TABLE IF NOT EXISTS field_change_check_state (
                    environment TEXT PRIMARY KEY, local_date TEXT NOT NULL, checked_at TEXT NOT NULL,
                    failed_sources TEXT NOT NULL);
            """)
        self.catalog.field_changes = self

    def start(self):
        if self.thread is not None:
            return
        self.thread = Thread(target=self._run, daemon=True, name='daily-field-changes')
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=3)

    def _run(self):
        try:
            self.check_now()
        except Exception:
            LOG.exception('Initial field comparison failed')
        while not self.stop.is_set():
            try:
                self.check_due()
            except Exception:
                LOG.exception('Daily field comparison failed')
            if self.stop.wait(CHECK_INTERVAL):
                return

    def _state(self, connection):
        return connection.execute(
            'SELECT * FROM field_change_check_state WHERE environment=?',
            (self.store.environment,)).fetchone()

    def _cloud_checks(self, stamp):
        governance = getattr(self.runtime, 'external_governance', None)
        if governance is None:
            return {}
        ready = {}
        for row in governance.store.list('external_metadata'):
            try:
                checked = datetime.fromisoformat(row['checked_at'])
                if checked.tzinfo is None or not stamp - HIGHLIGHT_DURATION <= checked <= stamp:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            if row.get('state') == 'available' and row.get('owner') and row.get('table_id'):
                ready.setdefault(row['owner'], set()).add(row['table_id'])
        return ready

    def _source_snapshots(self, stamp):
        registrations = {row['id']: row for row in self.store.list('source')}
        scans = {row['id']: row for row in self.store.list('scan')}
        engine = getattr(self.runtime, 'engine', None)
        builtin = {row['id']: row['name'] for row in medsim.SOURCE_DEFS
                   if row['id'] in scans or row['id'] in getattr(engine, 'adapters', {})}
        doris = self.catalog.doris
        configured = {row['id']: row for row in doris.statuses()} if doris else {}
        cloud = {row['id']: row for row in self.store.list('external_registration')}
        cloud_checks = self._cloud_checks(stamp) if cloud else {}
        sources = {**builtin, **{key: row.get('name') or key for key, row in registrations.items()},
                   **{key: row['name'] for key, row in configured.items()},
                   **{key: '云盘资源' for key in cloud}}
        objects = defaultdict(list)
        for row in self.store.list('object'):
            if row.get('source_id') in sources and row.get('status') == 'active':
                objects[row['source_id']].append(row)

        for source_id, name in sorted(sources.items()):
            if self.catalog.source_removed(source_id):
                continue
            rows = objects[source_id]
            tables = _field_snapshot(rows)
            if source_id in cloud:
                registration = cloud[source_id]
                selected = set(registration.get('table_ids', [])) - self.catalog.hidden_tables(source_id)
                checked = cloud_checks.get(registration.get('owner_hash'), set())
                success = bool(selected) and selected <= checked and selected <= {
                    row['name'] for row in tables.values()}
            else:
                scan = scans.get(source_id, {})
                success = scan.get('status') == 'success' and isinstance(scan.get('tables'), dict)
                if source_id.startswith('doris-'):
                    success = success and configured.get(source_id, {}).get('status') == 'connected'
                elif registrations.get(source_id, {}).get('managed_connector'):
                    state = self.store.get('connector_scan', source_id) or {}
                    success = success and state.get('status') in ('ready', 'empty')
                elif success:
                    success = self._local_available(source_id, registrations.get(source_id), builtin)
                    if source_id in builtin:
                        # Built-in adapters may return an empty catalog when their expected files
                        # disappear or the document sample becomes unreadable.
                        success = success and any(table.get('columns') for table in scan['tables'].values())
            if not success:
                yield source_id, name, None
                continue
            yield source_id, name, tables

    def _local_available(self, source_id, registration, builtin):
        if source_id in builtin:
            root = Path(medsim.DATA_DIR)
            if source_id == 'emr':
                return (root / 'emr').is_dir()
            return (root / (source_id + '.db')).is_file()
        path = registration.get('path') if registration else None
        if path and self.catalog.sources is not None:
            try:
                self.catalog.sources.resolve_path(path)
            except (DomainError, OSError, TypeError, ValueError):
                return False
        return True

    def _record(self, connection, source_id, tables, detected_at, first_seen=None, table_renames=None):
        environment = self.store.environment
        alerts = 0
        row = connection.execute(
            'SELECT tables FROM field_change_baselines WHERE environment=? AND source_id=?',
            (environment, source_id)).fetchone()
        if row is not None:
            previous = json.loads(row['tables'])
            for table_id in sorted(previous.keys() | tables.keys()):
                old, new = previous.get(table_id, {}), tables.get(table_id, {})
                table_name = (new or old)['name']
                rename = (table_renames or {}).get(table_name)
                if not rename and old.get('label') and new.get('label') and old['label'] != new['label']:
                    rename = {'before':old['label'], 'after':new['label']}
                fields = list(_changes(old.get('fields', {}), new.get('fields', {})))
                if not fields and not rename:
                    continue
                seen_at = (first_seen or {}).get(table_name, detected_at)
                expires = _timestamp(seen_at + HIGHLIGHT_DURATION)
                stamp = _timestamp(seen_at)
                alert = {'id': new_id('FIELDCHANGE'), 'table_id': table_id,
                         'table_name': table_name, 'source_id': source_id,
                         'detected_at': stamp, 'expires_at': expires, 'fields': fields}
                if rename:
                    alert['table_renamed'] = rename
                connection.execute('INSERT INTO field_change_alerts VALUES (?, ?, ?, ?)',
                                   (environment, alert['id'], stamp, json.dumps(alert, ensure_ascii=False)))
                alerts += 1
        connection.execute("""
            INSERT INTO field_change_baselines VALUES (?, ?, ?)
            ON CONFLICT(environment, source_id) DO UPDATE SET tables=excluded.tables
        """, (environment, source_id, json.dumps(tables, ensure_ascii=False)))
        return alerts

    def observe_scan(self, source_id, before, after, revision=None, now=None, *, table_renames=None):
        """Compare a successful scan immediately when its field structure differs."""
        stamp = now if now is not None else datetime.now(timezone.utc)
        with self.store.connection() as connection:
            exists = connection.execute('SELECT 1 FROM field_change_baselines WHERE environment=? AND source_id=?',
                                        (self.store.environment, source_id)).fetchone()
            if exists and not table_renames and {name:(structural_fields(table), table.get('logical_label'))
                    for name, table in before.items()} == {name:(structural_fields(table), table.get('logical_label'))
                    for name, table in after.items()}:
                return
            objects = self.catalog.objects(source_id=source_id, status='active')
            pending = self.store.get(REVIEW, source_id) if revision else None
            first_seen = {}
            if pending and pending['status'] == 'pending' and pending['digest'] == revision:
                candidate = {change['table']:(change['kind'], change['fields']) for change in pending['changes']}
                observed_at = self._pending_time(pending)
                for change in diff_tables(before, after):
                    name = change['table']
                    if candidate.get(name) == (change['kind'], change['fields']):
                        first_seen[name] = observed_at
            self._record(connection, source_id, _field_snapshot(objects), stamp, first_seen, table_renames)

    def _pending_time(self, pending):
        event = self.store.get(EVENT, pending.get('event_id')) or {}
        return datetime.fromisoformat(event.get('detected_at') or pending['updated_at'])

    def _pending_alerts(self, pending, cutoff, stamp):
        if pending['status'] != 'pending' or self.catalog.source_removed(pending['id']):
            return
        source_id = pending['id']
        first_seen = self._pending_time(pending)
        if not cutoff < first_seen <= stamp:
            return
        hidden = self.catalog.hidden_tables(source_id)
        tables = _field_snapshot(self.catalog.objects(source_id=source_id, status='active'))
        by_name = {table['name']:(oid, table['fields']) for oid, table in tables.items()}
        for change in pending['changes']:
            name = change['table']
            if name in hidden or name not in by_name:
                continue
            oid, known = by_name[name]
            # A candidate can remove an entire table. Its current fields remain available
            # to readers until the new source version is published.
            if change['kind'] == 'removed_table':
                fields = list(_changes(known, {}))
            else:
                before, after = {}, {}
                for field in change['fields']:
                    field_name = field['name']
                    field_id = known.get(field_name, {}).get('id')
                    for side, values in (('before', before), ('after', after)):
                        value = field.get(side)
                        if value is not None:
                            values[field_name] = {'id':field_id, 'type':value['type'],
                                'definition':{key:value.get(key) for key in ('unit', 'description', 'key')}}
                fields = list(_changes(before, after))
            if fields:
                yield {'id':f"{pending.get('event_id') or source_id}-{oid}", 'table_id':oid,
                       'table_name':name, 'source_id':source_id, 'pending_review':True,
                       'detected_at':_timestamp(first_seen), 'expires_at':_timestamp(first_seen + HIGHLIGHT_DURATION),
                       'fields':[{**field, 'pending_review':True} for field in fields]}

    def check_due(self, now=None):
        """Compare each available source once per Shanghai date, and purge old alerts."""
        return self._check(now, scheduled=True) is not None

    def check_now(self, now=None):
        """Compare the published catalog immediately without setting the daily check date."""
        return self._check(now, scheduled=False)

    def _check(self, now, *, scheduled):
        stamp = now if now is not None else datetime.now(timezone.utc)
        here = stamp.astimezone(SHANGHAI)
        day = here.date().isoformat()
        environment = self.store.environment
        with self.store.atomic(), self.store.connection() as connection:
            connection.execute('DELETE FROM field_change_alerts WHERE environment=? AND detected_at<=?',
                               (environment, _timestamp(stamp - RETENTION)))
            state = self._state(connection)
            last_daily = state['local_date'] if state else ''
            if scheduled and (here.time() < CHECK_TIME or last_daily >= day):
                return None
            failed = []
            checked = alerts = 0
            for source_id, name, tables in self._source_snapshots(stamp):
                if tables is None:
                    failed.append({'source_id': source_id, 'name': name})
                else:
                    alerts += self._record(connection, source_id, tables, stamp)
                    checked += 1
            connection.execute("""
                INSERT INTO field_change_check_state VALUES (?, ?, ?, ?)
                ON CONFLICT(environment) DO UPDATE SET local_date=excluded.local_date,
                    checked_at=excluded.checked_at, failed_sources=excluded.failed_sources
            """, (environment, day if scheduled else last_daily, _timestamp(stamp),
                  json.dumps(failed, ensure_ascii=False)))
            return {'checked_at': _timestamp(stamp), 'checked_sources': checked,
                    'new_alerts': alerts, 'failed_sources': failed}

    def recent(self, now=None):
        stamp = now if now is not None else datetime.now(timezone.utc)
        with self.store.connection() as connection:
            rows = connection.execute("""
                SELECT payload FROM field_change_alerts
                WHERE environment=? AND detected_at>? AND detected_at<=?
                ORDER BY detected_at DESC, id
            """, (self.store.environment, _timestamp(stamp - RETENTION), _timestamp(stamp))).fetchall()
        alerts = [json.loads(row['payload']) for row in rows]
        for pending in self.store.list(REVIEW):
            alerts.extend(self._pending_alerts(pending, stamp - RETENTION, stamp))
        return sorted(alerts, key=lambda alert: (alert['detected_at'], alert['id']), reverse=True)

    def notification_revision(self):
        with self.store.connection() as connection:
            return connection.execute('SELECT coalesce(max(rowid),0) FROM field_change_alerts WHERE environment=?',
                                      (self.store.environment,)).fetchone()[0]

    def count_since(self, revision):
        with self.store.connection() as connection:
            return connection.execute('SELECT count(*) FROM field_change_alerts WHERE environment=? AND rowid> ?',
                                      (self.store.environment, revision)).fetchone()[0]

    def status(self, now=None):
        stamp = now if now is not None else datetime.now(timezone.utc)
        today = stamp.astimezone(SHANGHAI).date()
        with self.store.connection() as connection:
            state = self._state(connection)
        target = today
        if state is not None and state['local_date'] >= today.isoformat():
            target = datetime.fromisoformat(state['local_date']).date() + timedelta(days=1)
        return {'last_checked_at': state['checked_at'] if state else None,
                'next_check_at': _timestamp(datetime.combine(target, CHECK_TIME, tzinfo=SHANGHAI)),
                'failed_sources': json.loads(state['failed_sources']) if state else []}
