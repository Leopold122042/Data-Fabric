"""Daily field alerts based on the platform's successful metadata scans."""

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
import json
import logging
from pathlib import Path
from threading import Event, Thread
from zoneinfo import ZoneInfo

import medsim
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


def _changes(before, after):
    for name in sorted(before.keys() | after.keys()):
        old = before.get(name)
        new = after.get(name)
        if old is None:
            kind = 'added'
        elif new is None:
            kind = 'removed'
        elif not _same_type(old['type'], new['type']):
            kind = 'type_changed'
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
            rows = objects[source_id]
            tables = {row['id']: {'name': row['name'], 'fields': {}}
                      for row in rows if row.get('kind') == 'table'}
            if source_id in cloud:
                registration = cloud[source_id]
                selected = set(registration.get('table_ids', []))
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
            for row in rows:
                table = tables.get(row.get('parent_id'))
                if table is not None and row.get('kind') == 'field':
                    table['fields'][row['name']] = {'id': row['id'], 'type': _field_type(row)}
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

    def _record(self, connection, source_id, tables, detected_at):
        environment = self.store.environment
        alerts = 0
        row = connection.execute(
            'SELECT tables FROM field_change_baselines WHERE environment=? AND source_id=?',
            (environment, source_id)).fetchone()
        if row is not None:
            previous = json.loads(row['tables'])
            expires = _timestamp(detected_at + HIGHLIGHT_DURATION)
            stamp = _timestamp(detected_at)
            for table_id in sorted(previous.keys() | tables.keys()):
                old, new = previous.get(table_id, {}), tables.get(table_id, {})
                fields = list(_changes(old.get('fields', {}), new.get('fields', {})))
                if not fields:
                    continue
                alert = {'id': new_id('FIELDCHANGE'), 'table_id': table_id,
                         'table_name': (new or old)['name'], 'source_id': source_id,
                         'detected_at': stamp, 'expires_at': expires, 'fields': fields}
                connection.execute('INSERT INTO field_change_alerts VALUES (?, ?, ?, ?)',
                                   (environment, alert['id'], stamp, json.dumps(alert, ensure_ascii=False)))
                alerts += 1
        connection.execute("""
            INSERT INTO field_change_baselines VALUES (?, ?, ?)
            ON CONFLICT(environment, source_id) DO UPDATE SET tables=excluded.tables
        """, (environment, source_id, json.dumps(tables, ensure_ascii=False)))
        return alerts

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
            """, (self.store.environment, _timestamp(stamp - RETENTION), _timestamp(stamp)))
            return [json.loads(row['payload']) for row in rows]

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
