from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from management.catalog.field_changes import FieldChangeMonitor, SHANGHAI
from management.catalog.service import Catalog
from management.catalog.sources import SourceRegistry
from management.store import Store


class FieldChangeMonitorTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.path = root / 'source.sqlite'
        self._replace_table('stable TEXT, converted INTEGER, missing TEXT')
        self.catalog = Catalog(Store(root / 'control.db'))
        self.catalog.sources = SourceRegistry(self.catalog.store, root)
        self.catalog.sources.register({'source_id': 'enrollment', 'name': '登记系统',
                                       'connector': 'sqlite', 'path': self.path.name}, 'test')
        self.runtime = SimpleNamespace(management=SimpleNamespace(catalog=self.catalog),
                                       engine=SimpleNamespace(adapters={}))
        self.monitor = FieldChangeMonitor(self.runtime)
        self.first_check = datetime(2026, 12, 1, 9, 5, tzinfo=SHANGHAI)

    def _replace_table(self, columns):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('DROP TABLE IF EXISTS records')
            connection.execute(f'CREATE TABLE records ({columns})')

    def _scan(self):
        self.catalog.scan_engine(self.runtime.engine)

    def test_scan_alert_is_immediate_and_daily_check_deduplicates_across_restart(self):
        self._scan()
        earlier = self.first_check - timedelta(minutes=6)
        self.assertFalse(self.monitor.check_due(earlier))
        self.assertEqual(self.monitor.status(earlier)['next_check_at'], '2026-12-01T01:00:00.000000+00:00')
        self.assertTrue(self.monitor.check_due(self.first_check))
        self.assertEqual(self.monitor.recent(self.first_check), [])
        self._replace_table('stable TEXT, converted TEXT, extra REAL')
        check = self.first_check + timedelta(days=1)
        with patch('management.catalog.field_changes.datetime', wraps=datetime) as clock:
            clock.now.return_value = check
            self._scan()
        alert, = self.monitor.recent(check)
        self.assertTrue(alert['id'].startswith('FIELDCHANGE-'))
        self.assertEqual(alert['table_id'], self.catalog.objects(kind='table', status='active')[0]['id'])
        self.assertEqual(alert['expires_at'], (datetime.fromisoformat(alert['detected_at'])
                                              + timedelta(days=1)).isoformat(timespec='microseconds'))
        self.assertEqual({field['name']: (field['kind'], field['before_type'], field['after_type'])
                          for field in alert['fields']}, {
            'converted': ('type_changed', 'INTEGER', 'TEXT'),
            'extra': ('added', None, 'REAL'),
            'missing': ('removed', 'TEXT', None),
        })
        self.assertTrue(self.monitor.check_due(check))
        self.assertEqual(self.monitor.recent(check), [alert])

        restarted = FieldChangeMonitor(self.runtime)
        self.assertFalse(restarted.check_due(check + timedelta(hours=2)))
        self.assertTrue(restarted.check_due(check + timedelta(days=1)))
        self.assertEqual(restarted.recent(check + timedelta(days=6)), [alert])
        self.assertEqual(restarted.recent(check + timedelta(days=7)), [])
        restarted.check_due(check + timedelta(days=7))
        with self.catalog.store.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM field_change_alerts').fetchone()[0], 0)

    def test_failed_scan_preserves_baseline_and_row_growth_does_not_alert(self):
        self._scan()
        self.monitor.check_due(self.first_check)
        saved = self.path.with_suffix('.backup')
        self.path.rename(saved)
        self._scan()
        failed = self.first_check + timedelta(days=1)
        self.monitor.check_due(failed)
        self.assertEqual(self.monitor.recent(failed), [])
        self.assertEqual(self.monitor.status(failed)['failed_sources'],
                         [{'source_id': 'enrollment', 'name': '登记系统'}])

        saved.rename(self.path)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("INSERT INTO records VALUES ('data', 1, 'only a row')")
        self._scan()
        recovered = self.first_check + timedelta(days=2)
        self.monitor.check_due(recovered)
        self.assertEqual(self.monitor.recent(recovered), [])
        self.assertEqual(self.monitor.status(recovered)['failed_sources'], [])
