"""End-to-end tests for managed sources, their catalog and the regular query engine."""

import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from platform_core.bootstrap import create_app
from platform_core.storage import DomainError


BASE = '/api/management/data-sources/connectors'


class ConnectedSourcesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / 'data'
        self.data.mkdir()
        self.enterContext(patch('medsim.DATA_DIR', self.data))
        self.config = self.root / 'endpoints.json'
        self.enterContext(patch.dict(os.environ, {'MEDFABRIC_SOURCE_ENDPOINTS':str(self.config)}))
        self.client = self.enterContext(TestClient(create_app(self.root / 'control', start_runtime=False),
                                                   headers={'X-Demo-Role':'platform'}))
        self.runtime = self.client.app.state.runtime
        self.catalog = self.runtime.management.catalog

    def endpoints(self, configs):
        self.config.write_text(json.dumps(configs))

    def onboard(self, connection, source_id):
        preview = self.client.post(BASE+'/inspect', json=connection)
        self.assertEqual(preview.status_code, 200, preview.text)
        discovery = preview.json()
        self.assertNotIn(connection.get('secret') or 'no-secret', preview.text)
        publication = self.client.post(BASE+'/publish', json={**connection, 'name':'验证数据', 'source_id':source_id,
            'tables':[table['name'] for table in discovery['tables']], 'revision':discovery['revision']})
        self.assertEqual(publication.status_code, 200, publication.text)
        return discovery

    def view(self, source_id, fields, **options):
        by_name = {field['name']:field['id'] for field in self.catalog.objects(source_id=source_id, kind='field', status='active')}
        query = self.runtime.execution.queries
        return query, query.define({'fields':[by_name[name] for name in fields], 'output_mode':'object', **options}, 'demo-platform')

    def test_rest_pagination_catalog_query_refresh_and_failed_scan(self):
        state = {'mode':'normal', 'requests':[]}

        class MockRest(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                request = urlsplit(self.path)
                if request.path != '/v1/projects' or self.headers.get('Authorization') != 'Bearer sample-token-test':
                    self.send_error(401)
                    return
                if state['mode'] == 'failed':
                    self.send_error(503)
                    return
                cursor = parse_qs(request.query).get('page', [None])[0]
                state['requests'].append(cursor)
                second = cursor == 'next'
                items = [{'code':'002','amount':12}] if second else [{'code':'001','amount':7}]
                if state['mode'] == 'changed':
                    items[0]['division'] = '产品'
                response = json.dumps({'data': {'items':items, 'next':None if second else 'next'}}).encode()
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(('127.0.0.1',0), MockRest)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.endpoints({'demo':{'kind':'rest','url':f'http://127.0.0.1:{server.server_port}/v1',
                                'scopes':['projects'],'classification':'internal'}})
        connection = {'endpoint':'demo', 'scope':'projects', 'auth':'bearer', 'secret':'sample-token-test',
                      'records_path':'data.items', 'cursor_path':'data.next', 'cursor_param':'page'}
        unauthorized = self.client.post(BASE+'/inspect', json=connection, headers={'X-Demo-Role':'provider'})
        self.assertEqual(unauthorized.status_code, 403)
        unregistered = self.client.post(BASE+'/inspect', json={**connection,'scope':'other'})
        self.assertEqual(unregistered.status_code, 403)
        self.onboard(connection, 'rest-source')
        self.assertEqual(state['requests'], [None, 'next', None, 'next'])
        self.assertNotIn('sample-token-test', json.dumps(self.catalog.store.list('source')))
        query, view = self.view('rest-source',['code','amount'])
        result, _ = query.execute(view,'object',min_group=0)
        self.assertEqual(sorted(result['rows']), [['001',7],['002',12]])
        field = self.catalog.store.require('field_definition', view['fields'][0])
        self.assertEqual(field['status'], 'confirmed')
        from management.catalog.field_library import FieldLibrary
        FieldLibrary(self.catalog.store).save(field['id'], {'expected_version':field['version'],
            'label':'项目编号', 'definition':'对外项目编号'}, 'demo-platform')
        state['mode'] = 'changed'
        refresh = self.client.post(BASE+'/rest-source/refresh')
        self.assertEqual(refresh.status_code, 200, refresh.text)
        self.assertEqual(self.catalog.store.require('field_definition', field['id'])['label'], '项目编号')
        self.assertIn('division', [field['name'] for field in self.catalog.objects(source_id='rest-source',kind='field')])
        state['mode'] = 'failed'
        failed = self.client.post(BASE+'/rest-source/refresh')
        self.assertEqual(failed.status_code, 503)
        status = next(item for item in self.client.get(BASE.rsplit('/',1)[0]).json()['items'] if item['id']=='rest-source')
        self.assertEqual((status['status'],status['table_count']), ('failed',1))
        with self.assertRaisesRegex(DomainError, '扫描未完成'):
            query.execute(view,'object',min_group=0)

    def test_direct_endpoint_publishes_without_server_configuration(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('MEDFABRIC_SOURCE_ENDPOINTS', None)
        self.assertEqual(self.client.get(BASE).json()['items'], [])
        connection = {'direct':{'kind':'rest','url':'https://192.0.2.40/v1','classification':'internal'},
                      'scope':'projects','auth':'bearer','secret':'fixture-secret'}
        def snapshot(endpoint, config, previous_columns):
            self.assertEqual(endpoint['url'], 'https://192.0.2.40/v1')
            self.assertEqual(config['scope'], 'projects')
            return {'records':('API 记录',['amount'],['INTEGER'],[['8']])}, {}
        with patch('management.catalog.connectors.service.discover_rest', snapshot):
            self.onboard(connection, 'direct-rest')
            refreshed = self.client.post(BASE+'/direct-rest/refresh')
            self.assertEqual(refreshed.status_code, 200, refreshed.text)
        query, view = self.view('direct-rest',['amount'])
        self.assertEqual(query.execute(view,'object',min_group=0)[0]['rows'], [[8]])
        invalid = self.client.post(BASE+'/inspect', json={**connection,
            'direct':{**connection['direct'], 'url':'https://169.254.169.254'}})
        self.assertEqual(invalid.status_code, 403)
        remote_loopback = self.client.post(BASE+'/inspect', json={**connection,
            'direct':{**connection['direct'], 'url':'https://127.0.0.1'}})
        self.assertEqual(remote_loopback.status_code, 403)

    def test_s3_partitioned_parquet_uses_one_table_and_preserves_partitions(self):
        part = BytesIO()
        pq.write_table(pa.table({'code':['001'], 'amount':[8]}), part)
        payload = part.getvalue()
        files = {'sales/year=2025/one.parquet':payload,'sales/year=2026/two.parquet':payload,'notes.pdf':b'a'}

        @contextmanager
        def objects(endpoint, config):
            yield ((name,len(data),name) for name,data in files.items()), lambda name, _: files[name]

        self.endpoints({'demo':{'kind':'s3','url':'https://storage.example.test', 'classification':'internal'}})
        with patch('management.catalog.connectors.files.s3_objects', objects):
            discovery = self.onboard({'endpoint':'demo','database':'warehouse','scope':'incoming',
                                      'username':'test','secret':'sample-secret'}, 'parquet-source')
        self.assertEqual(discovery['ignored_objects'],1)
        self.assertEqual(len(discovery['tables']),1)
        query, view = self.view('parquet-source',['year','code','amount'])
        result, _ = query.execute(view,'object',min_group=0)
        self.assertEqual(sorted(result['rows']), [[2025,'001',8],[2026,'001',8]])
