"""Exercise source onboarding at the same routes used by the admin page."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook

from platform_core.bootstrap import create_app


BASE = '/api/management/data-sources'
PLATFORM = {'X-Demo-Role': 'platform'}


class SourceCenterTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.data = root / 'data'
        self.data.mkdir()
        data_dir = patch('medsim.DATA_DIR', self.data)
        data_dir.start()
        self.addCleanup(data_dir.stop)
        self.client = TestClient(create_app(root / 'control', start_runtime=False), headers=PLATFORM)
        self.addCleanup(self.client.close)
        self.catalog = self.client.app.state.runtime.management.catalog

    def test_selected_sqlite_tables_stay_scoped_after_rescan(self):
        with closing(sqlite3.connect(self.data / 'source.db')) as db, db:
            db.execute('CREATE TABLE orders_new (label TEXT)')
            db.execute('CREATE TABLE unpublished (label TEXT)')
        connection = {'connector': 'sqlite', 'path': 'source.db'}
        self.assertEqual(self.client.post(BASE+'/inspect', json=connection,
                         headers={'X-Demo-Role': 'provider'}).status_code, 403)
        preview = self.client.post(BASE+'/inspect', json=connection)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual({table['name'] for table in preview.json()['tables']},
                         {'orders_new', 'unpublished'})
        result = self.client.post(BASE+'/publish', json={**connection,
            'revision': preview.json()['revision'], 'source_id': 'new-sqlite',
            'name': '新来源', 'tables': ['orders_new']})
        self.assertEqual(result.status_code, 200, result.text)
        with closing(sqlite3.connect(self.data / 'source.db')) as db, db:
            db.execute('CREATE TABLE later_table (label TEXT)')
        self.catalog.scan_engine(SimpleNamespace(adapters={}))
        tables = self.catalog.objects(source_id='new-sqlite', kind='table', status='active')
        self.assertEqual([table['name'] for table in tables], ['orders_new'])
        inventory = self.client.get(BASE).json()['items']
        source = next(item for item in inventory if item['id'] == 'new-sqlite')
        self.assertEqual((source['status'], source['table_count']), ('ready', 1))

    def test_upload_publishes_only_the_chosen_workbook_sheet(self):
        workbook = Workbook()
        workbook.active.title = '人员'
        workbook.active.append(['编号', '积分'])
        workbook.active.append(['00123', 87])
        workbook.create_sheet('任务').append(['工作'])
        with BytesIO() as buffer:
            workbook.save(buffer)
            payload = buffer.getvalue()
        workbook.close()
        headers = {'Content-Type': 'application/octet-stream'}
        metadata = self.client.post(BASE+'/inspect-upload', params={'filename':'data.xlsx'},
                                    content=payload, headers=headers)
        self.assertEqual(metadata.status_code, 200, metadata.text)
        sheet, = [item for item in metadata.json()['tables'] if item['label']=='人员']
        result = self.client.post(BASE+'/publish-upload', params={
            'filename':'data.xlsx','source_id':'workbook','name':'上传文件','table':sheet['name'],
        }, content=payload, headers=headers)
        self.assertEqual(result.status_code, 200, result.text)
        table, = self.catalog.objects(source_id='workbook', kind='table', status='active')
        registration = self.catalog.store.require('source','workbook')
        with closing(sqlite3.connect(self.data / registration['path'])) as db:
            self.assertEqual(db.execute(f'SELECT * FROM "{table["name"]}"').fetchall(), [('00123',87)])
        self.assertEqual(table['meaning'], '人员')

    def test_public_file_is_hash_bound_and_keeps_the_canonical_source(self):
        connection = {'connector': 'github',
                      'path': 'https://github.com/example/data/blob/main/records.csv'}
        with patch('api.source_center.fetch',return_value=b'code,amount\n001,9\n'):
            preview = self.client.post(BASE+'/inspect', json=connection)
        self.assertEqual(preview.status_code, 200, preview.text)
        request = {**connection,'source_id':'open-file','name':'公开文件',
                   'tables':[preview.json()['tables'][0]['name']], 'revision':preview.json()['revision']}
        with patch('api.source_center.fetch',return_value=b'code,amount\n001,91\n'):
            stale = self.client.post(BASE+'/publish', json=request)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertIsNone(self.catalog.store.get('source','open-file'))
        with patch('api.source_center.fetch',return_value=b'code,amount\n001,9\n') as fetch:
            published = self.client.post(BASE+'/publish', json=request)
        self.assertEqual(published.status_code, 200, published.text)
        canonical = 'https://raw.githubusercontent.com/example/data/main/records.csv'
        fetch.assert_called_once_with(canonical)
        self.assertEqual(self.catalog.store.require('source','open-file')['origin'], canonical)
        query=self.client.app.state.runtime.execution.queries
        fields=self.catalog.objects(source_id='open-file',kind='field',status='active')
        for field in fields:
            self.catalog.annotate(field['id'],{'expected_version':field['version'],'classification':'public'},'demo-platform')
        columns={field['name']:field['id'] for field in fields}
        view=query.define({'fields':[columns['code'],columns['amount']],'output_mode':'object'},'demo-platform')
        with patch('external_sources.fetch',return_value=b'code,amount\n001,91\n') as fetch:
            data,_=query.execute(view,'object',fresh=True)
        fetch.assert_called_once_with(canonical)
        self.assertEqual(data['rows'],[['001',91]])
