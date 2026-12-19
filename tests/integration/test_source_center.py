"""Exercise source onboarding at the same routes used by the admin page."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook

import external_discovery
from management.catalog.external import publish as publish_external
from management.catalog.source_changes import REVIEW, diff_tables
from management.catalog.source_uploads import _map_selected, _parse_tables, observed_rows, table_snapshot
from management.catalog.sources import SQLiteSource
from platform_core.bootstrap import create_app
from platform_core.storage import DomainError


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

    def test_admin_removes_one_sqlite_table_and_rescans_do_not_restore_it(self):
        database = self.data / 'source.db'
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE keep_table (label TEXT);
                CREATE TABLE remove_table (label TEXT);
                INSERT INTO keep_table VALUES ('still registered');
                INSERT INTO remove_table VALUES ('still in source');
            """)
        connection = {'connector': 'sqlite', 'path': database.name}
        preview = self.client.post(BASE+'/inspect', json=connection)
        self.assertEqual(preview.status_code, 200, preview.text)
        result = self.client.post(BASE+'/publish', json={**connection,
            'revision': preview.json()['revision'], 'source_id': 'delete-fixture',
            'name': '本地接入表', 'tables': ['keep_table', 'remove_table']})
        self.assertEqual(result.status_code, 200, result.text)

        path = BASE+'/delete-fixture/tables'
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        tables = {table['name']: table for table in response.json()['items']}
        self.assertEqual(set(tables), {'keep_table', 'remove_table'})
        table = tables['remove_table']
        removed_fields = self.catalog.objects(source_id='delete-fixture', kind='field', status='active')
        removed_field, = [field for field in removed_fields if field['parent_id'] == table['id']]
        self.catalog.annotate(removed_field['id'], {'expected_version': removed_field['version'],
                                                   'classification': 'public'}, 'demo-platform')
        queries = self.client.app.state.runtime.execution.queries
        view = queries.define({'fields': [removed_field['id']], 'output_mode': 'object'}, 'demo-platform')
        result, _ = queries.execute(view, 'object')
        self.assertEqual(result['rows'], [['still in source']])
        delete_path = path+'/'+table['id']
        selection = {'expected_version': table['version']}
        self.assertEqual(self.client.get(path, headers={'X-Demo-Role':'provider'}).status_code, 403)
        denied = self.client.request('DELETE', delete_path, json=selection,
                                     headers={'X-Demo-Role':'provider'})
        self.assertEqual(denied.status_code, 403, denied.text)
        stale = self.client.request('DELETE', delete_path,
                                    json={'expected_version':table['version'] + 1})
        self.assertEqual(stale.status_code, 409, stale.text)
        absent = self.client.request('DELETE', path+'/OBJ-unknown', json=selection)
        self.assertEqual(absent.status_code, 404, absent.text)
        self.assertEqual(len(self.client.get(path).json()['items']), 2)

        deleted = self.client.request('DELETE', delete_path, json=selection)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json()['table_count'], 1)
        self.assertEqual(self.catalog.store.require('object',removed_field['id'])['status'], 'deleted')
        self.assertEqual(self.catalog.store.require('field_definition',removed_field['id'])['status'], 'retired')
        with self.assertRaises(DomainError) as blocked:
            queries.execute(view, 'object')
        self.assertEqual(blocked.exception.status, 409)
        rescanned = self.client.post(BASE+'/delete-fixture/scan', json={})
        self.assertEqual(rescanned.status_code, 200, rescanned.text)
        self.catalog.scan_engine(SimpleNamespace(adapters={}))
        remaining, = self.client.get(path).json()['items']
        self.assertEqual(remaining['name'], 'keep_table')

        last = self.client.request('DELETE', path+'/'+remaining['id'],
                                   json={'expected_version':remaining['version']})
        self.assertEqual(last.status_code, 200, last.text)
        self.assertEqual(last.json()['table_count'], 0)
        self.catalog.scan_engine(SimpleNamespace(adapters={}))
        self.assertEqual(self.client.get(path).json()['items'], [])
        registration = next(item for item in self.client.get(BASE).json()['items']
                            if item['id']=='delete-fixture')
        self.assertEqual(registration['table_count'], 0)
        self.assertTrue(registration['can_remove_source'])
        source_path = BASE+'/delete-fixture'
        removed_source = self.client.request('DELETE', source_path, json={'expected_version':registration['version']})
        self.assertEqual(removed_source.status_code, 200, removed_source.text)
        self.assertEqual((removed_source.json()['id'], removed_source.json()['table_count']), ('delete-fixture', 0))
        self.catalog.scan_engine(SimpleNamespace(adapters={}))
        self.assertNotIn('delete-fixture', {item['id'] for item in self.client.get(BASE).json()['items']})
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.post(source_path+'/scan', json={}).status_code, 404)
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('SELECT label FROM remove_table').fetchall(), [('still in source',)])
            self.assertEqual(db.execute('SELECT label FROM keep_table').fetchall(), [('still registered',)])

    def test_builtin_table_and_source_removal_survive_full_scan(self):
        database = self.data/'his.db'
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE drop_me (label TEXT);
                CREATE TABLE keep_me (label TEXT);
                INSERT INTO drop_me VALUES ('untouched');
                INSERT INTO keep_me VALUES ('also untouched');
            """)
        engine = SimpleNamespace(adapters={'his': SQLiteSource(database)})
        self.catalog.scan_engine(engine)
        self.assertIsNone(self.catalog.store.get('source', 'his'))
        source_path = BASE+'/his'
        tables_path = source_path+'/tables'
        response = self.client.get(tables_path)
        self.assertEqual(response.status_code, 200, response.text)
        removed = next(table for table in response.json()['items'] if table['name']=='drop_me')
        response = self.client.request('DELETE', tables_path+'/'+removed['id'],
                                       json={'expected_version':removed['version']})
        self.assertEqual(response.status_code, 200, response.text)
        self.catalog.scan_engine(engine)
        self.assertEqual([table['name'] for table in self.client.get(tables_path).json()['items']], ['keep_me'])

        registration = next(item for item in self.client.get(BASE).json()['items'] if item['id']=='his')
        source_version = {'expected_version':registration['version']}
        denied = self.client.request('DELETE', source_path, json=source_version,
                                     headers={'X-Demo-Role':'provider'})
        self.assertEqual(denied.status_code, 403, denied.text)
        stale = self.client.request('DELETE', source_path, json={'expected_version':registration['version'] + 1})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual([table['name'] for table in self.client.get(tables_path).json()['items']], ['keep_me'])
        removed = self.client.request('DELETE', source_path, json=source_version)
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual((removed.json()['id'], removed.json()['table_count']), ('his', 0))
        self.catalog.scan_engine(engine)
        self.assertNotIn('his', {item['id'] for item in self.client.get(BASE).json()['items']})
        self.assertEqual(self.client.get(tables_path).status_code, 404)
        self.assertEqual(self.client.post(source_path+'/scan', json={}).status_code, 404)
        self.assertEqual(self.catalog.objects(source_id='his', status='active'), [])
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('SELECT label FROM drop_me').fetchall(), [('untouched',)])
            self.assertEqual(db.execute('SELECT label FROM keep_me').fetchall(), [('also untouched',)])

    def test_cloud_catalog_scan_keeps_removed_table_unpublished(self):
        records = {'stations':{'name':'站点','columns':['code'],'types':['TEXT']},
                   'observations':{'name':'观测','columns':['value'],'types':['INTEGER']}}
        with patch('external_discovery.DIRECTORY', self.data/'external'):
            external_discovery.save_registry('fixture', records)
            source = publish_external(self.catalog, 'fixture', list(records), 'demo-platform')['source_id']
            source_path = BASE+'/'+source
            path = source_path+'/tables'
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, response.text)
            tables = {table['name']:table for table in response.json()['items']}
            self.assertEqual(set(tables), set(records))
            removed = tables['stations']
            result = self.client.request('DELETE', path+'/'+removed['id'],
                                         json={'expected_version':removed['version']})
            self.assertEqual(result.status_code, 200, result.text)
            self.catalog.scan_engine(SimpleNamespace(adapters={}))
            self.assertEqual([item['name'] for item in self.client.get(path).json()['items']], ['observations'])
            registration = next(item for item in self.client.get(BASE).json()['items'] if item['id']==source)
            result = self.client.request('DELETE', source_path, json={'expected_version':registration['version']})
            self.assertEqual(result.status_code, 200, result.text)
            self.catalog.scan_engine(SimpleNamespace(adapters={}))
            self.assertNotIn(source, {item['id'] for item in self.client.get(BASE).json()['items']})
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(external_discovery.read_registry('fixture'), records)

    def test_public_table_removal_preserves_other_changes_in_legacy_pending_version(self):
        url = 'https://raw.githubusercontent.com/example/data/main/environment.json'
        source_id = 'weather-remove'

        def bundle(station_code, reading):
            code_type = 'TEXT' if isinstance(station_code, str) else 'INTEGER'
            reading_type = 'REAL' if isinstance(reading, float) else 'INTEGER'
            return json.dumps({'format':'data-fabric-tabular/v1', 'tables': {
                'stations': {'label':'站点', 'columns':[{'name':'code','type':code_type}],
                             'rows':[{'code':station_code}]},
                'observations': {'label':'观测', 'columns':[{'name':'reading','type':reading_type}],
                                 'rows':[{'reading':reading}]},
            }}).encode()

        connection = {'connector':'github', 'path':url}
        with patch('api.source_center.fetch', return_value=bundle('S01', 7)):
            preview = self.client.post(BASE+'/inspect', json=connection)
            self.assertEqual(preview.status_code, 200, preview.text)
            publication = self.client.post(BASE+'/publish', json={**connection,
                'source_id':source_id, 'name':'环境监测', 'keep_snapshot':True, 'tables':['stations','observations'],
                'revision': preview.json()['revision']})
        self.assertEqual(publication.status_code, 200, publication.text)

        candidate = bundle(1, 12.5)
        digest = sha256(candidate).hexdigest()
        store = self.catalog.store
        original = store.require('source', source_id)
        current_scan = store.require('scan', source_id)
        available, raw_metadata = _parse_tables('environment.json', candidate)
        physical, metadata, _ = _map_selected(self.catalog, original, available, raw_metadata,
                                               original['origin_tables'])
        candidate_tables = table_snapshot(physical, metadata)
        detected = self.catalog.source_changes.observe(source_id, observed_rows(self.catalog, candidate_tables, physical),
                                                       revision=digest, status='pending', origin=url)
        store.save(REVIEW, source_id, {'digest':digest,'status':'pending','event_id':detected['id'],
            'changes':diff_tables(current_scan['tables'], candidate_tables),
            'baseline_version':current_scan['version']}, 0, 'fixture')

        source_path = BASE+'/'+source_id
        path = source_path+'/tables'
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        registered = {item['label']:item for item in response.json()['items']}
        removed = registered['站点']
        active_name = registered['观测']['name']
        select_readings = f'SELECT reading FROM "{active_name}"'
        changes_path = source_path+'/changes'
        result = self.client.request('DELETE', path+'/'+removed['id'],
                                     json={'expected_version':removed['version']})
        self.assertEqual(result.status_code, 200, result.text)
        history = self.client.get(changes_path).json()
        latest = history['items'][0]
        self.assertEqual(latest['state'], 'removed')
        self.assertEqual([(change['label'],change['kind']) for change in latest['changes']],
                         [('站点', 'removed_table')])
        pending = history['pending']
        change, = pending['changes']
        self.assertEqual((change['label'], change['fields'][0]['kinds']), ('观测', ['type']))

        with (patch('management.catalog.source_uploads._github_file_version', return_value=(url, None)),
              patch('external_sources.fetch', return_value=candidate) as fetch):
            scan = self.client.post(source_path+'/scan', json={})
            self.assertEqual(scan.status_code, 200, scan.text)
            self.assertEqual(scan.json()['state'], 'ready')
            self.assertIsNone(self.client.get(changes_path).json()['pending'])
            source = store.require('source', source_id)
            with closing(sqlite3.connect(self.data/source['path'])) as db:
                self.assertEqual(db.execute(select_readings).fetchall(), [(12.5,)])
            fetch.return_value = bundle(1, 15.5)
            scan = self.client.post(source_path+'/scan', json={})
            self.assertEqual(scan.status_code, 200, scan.text)
            self.assertEqual(scan.json()['state'], 'ready')

        self.assertEqual([item['label'] for item in self.client.get(path).json()['items']], ['观测'])
        source = store.require('source', source_id)
        with closing(sqlite3.connect(self.data/source['path'])) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall(),
                             [(active_name,)])
            self.assertEqual(db.execute(select_readings).fetchall(), [(15.5,)])

    def test_document_uses_shared_catalog(self):
        from execution.materials import example
        headers={'Content-Type':'application/octet-stream'}
        for i,(filename,data) in enumerate(example('工业制造','2026-01-01')[1:]):
            sid='document'+str(i)
            info=self.client.post(BASE+'/inspect-upload',params={'filename':filename},content=data,headers=headers)
            self.assertEqual(info.status_code,200,info.text)
            item=info.json()['tables'][0]
            self.assertEqual(item['rows'],120)
            published=self.client.post(BASE+'/publish-upload',params={'filename':filename,'source_id':sid,'name':filename,'table':item['name']},content=data,headers=headers)
            self.assertEqual(published.status_code,200,published.text)
            record=next(s for s in self.client.get(BASE).json()['items'] if s['id']==sid)
            for route in ['catalog','resident/flow-catalog']:
                endpoint='/api/portal/'+route
                result=self.client.get(endpoint) if route=='catalog' else self.client.post(endpoint,json={})
                self.assertIn(sid,result.text)
                self.assertIn('entity_id',result.text)
            self.assertEqual(record['asset_group'],'文档')
            table,=self.catalog.objects(source_id=sid,kind='table',status='active')
            with closing(sqlite3.connect(self.data/self.catalog.store.require('source',sid)['path'])) as db:
                self.assertEqual(db.execute(f'SELECT entity_id FROM "{table["name"]}" LIMIT 1').fetchone()[0],'E0000')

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

    def test_public_table_and_field_rename_preserves_existing_bindings(self):
        url = 'https://raw.githubusercontent.com/example/data/main/environment.json'
        source_id = 'weather-rename'
        sites = {'label':'站点','columns':[{'name':'site_id','type':'TEXT','key':True}],
                 'rows':[{'site_id':'S01'}]}
        samples = {'label':'观测','columns':[{'name':'site_id','type':'TEXT'},{'name':'value','type':'INTEGER'}],
                   'foreign_keys':[{'from':'site_id','table':'site_records','to':'site_id'}],
                   'rows':[{'site_id':'S01','value':7}]}

        def bundle(site_key, site_table):
            return json.dumps({'format':'data-fabric-tabular/v1','tables':{site_key:site_table,'samples':samples}}).encode()

        connection = {'connector':'github','path':url}
        with patch('api.source_center.fetch', return_value=bundle('site_records', sites)):
            preview = self.client.post(BASE+'/inspect', json=connection)
            self.assertEqual(preview.status_code, 200, preview.text)
            result = self.client.post(BASE+'/publish', json={**connection,'source_id':source_id,'keep_snapshot':True,'name':'观测数据',
                                      'tables':['site_records','samples'],'revision':preview.json()['revision']})
        self.assertEqual(result.status_code, 200, result.text)
        tables = {table['meaning']:table for table in self.catalog.objects(source_id=source_id,kind='table')}
        station = tables['站点']
        station_field = next(field for field in self.catalog.objects(source_id=source_id,kind='field')
                             if field['parent_id']==station['id'])
        queries = self.client.app.state.runtime.execution.queries
        view = queries.define({'fields':[station_field['id']],'output_mode':'object'}, 'demo-platform')

        new_sites = {**sites,'columns':[{'name':'siteid','type':'TEXT','key':True}]}
        updated = bundle('siterecords', new_sites)
        with (patch('management.catalog.source_uploads._github_file_version', return_value=(url, None)),
              patch('external_sources.fetch', return_value=updated)):
            # This saved query is the first operation to discover the changed origin.
            queried, _ = queries.execute(view, 'object', fresh=True)
            self.assertEqual((queried['columns'], queried['rows']), (['siteid'],[['S01']]))
            for _ in range(2):
                scan = self.client.post(f'{BASE}/{source_id}/scan', json={})
                self.assertEqual(scan.status_code, 200, scan.text)
                self.assertEqual(scan.json()['state'], 'ready')

        store = self.catalog.store
        binding = store.require('source', source_id)
        self.assertEqual(binding['origin_tables'][station['table']], 'siterecords')
        renamed = store.require('object', station_field['id'])
        self.assertEqual((renamed['name'],renamed['status'],renamed['parent_id']), ('siteid','active',station['id']))
        sample_table = store.require('object', tables['观测']['id'])
        key, = sample_table['structure']['foreign_keys']
        self.assertEqual((key['from'],key['table'],key['to']), ('site_id',station['table'],'siteid'))
        with closing(sqlite3.connect(self.data/binding['path'])) as db:
            self.assertEqual(db.execute(f'SELECT siteid FROM "{station["table"]}"').fetchall(), [('S01',)])
