"""Cleaning uses signed query results and the user's authorized projection."""

import sqlite3
import unittest
from contextlib import closing
from io import BytesIO

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from management.catalog.field_library import FieldLibrary
from management.catalog.sources import SQLiteSource
from tests.integration import test_portal


ROOT = '/api/portal'
ADMIN = {'X-Demo-Role':'platform'}


class CleaningProductTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post

    def query(self, sql):
        flow = self.post(ROOT+'/professional', {'sql':sql,'confirmed':True,'allow_missing':True})['flow']
        path = ROOT+'/queries/'+flow['id']
        flow = self.post(path+'/execute', {'confirmed':True,'expected_version':flow['version']})['flow']
        job = self.e.run(self.e.store.require('job', flow['job_id']))
        self.assertEqual(job['state'], 'success', job.get('error'))
        self.assertEqual(self.client.get(path,headers=ADMIN).json()['flow']['state'],'query_completed')
        return path, self.post(path+'/result', {})

    def test_preview_apply_template_and_workbook_use_original_delivery(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)', [
                ('A', 1, '2026-01-01'), (' A ', 1, '2026-01-01'), ('A', None, '2026-01-02')])
        path, result = self.query("SELECT cohort, value FROM observations WHERE observed_at >= '2026-01-01' LIMIT 100")
        self.assertTrue(result['can_clean'])
        original_id = result['delivery_id']
        request = {'delivery_id':original_id, 'deduplicate':True, 'rules':[
            {'field':'cohort','op':'trim'}, {'field':'value','op':'fill_missing','value':6}]}
        preview = self.post(path+'/cleaning/preview', request)
        self.assertEqual((preview['report']['input_rows'],preview['report']['output_rows']), (7,5))
        self.assertEqual(preview['report']['deduplicated_rows'],2)
        self.assertEqual(preview['report']['changed_rows'],2)
        self.assertEqual(self.e.store.list('cleaning_product'),[])
        tampered = self.client.post(path+'/cleaning/apply',headers=ADMIN,json={**request,'deduplicate':False,
            'confirmed':True,'preview_token':preview['preview_token']})
        self.assertEqual(tampered.status_code,409,tampered.text)
        confirmed = {**request,'confirmed':True,'preview_token':preview['preview_token'],'template_name':'按组规整'}
        cleaned = self.post(path+'/cleaning/apply',confirmed)
        again = self.post(path+'/cleaning/apply',confirmed)
        self.assertEqual(cleaned['id'],again['id'])
        self.assertEqual(len(self.e.store.list('cleaning_product')),1)
        self.assertEqual(self.post(path+'/result',{})['result'],result['result'])
        payload = self.client.get(path+'/download',params={'delivery_id':original_id,'cleaning_id':cleaned['id']},headers=ADMIN)
        self.assertEqual(payload.status_code,200)
        with closing(load_workbook(BytesIO(payload.content),read_only=True)) as workbook:
            self.assertEqual(workbook.sheetnames,['清洗后数据','清洗影响','清洗规则','异常与变更'])
            self.assertIn(('A',6),list(workbook.active.values))
            self.assertIn('整行去重',[row[2] for row in workbook['异常与变更'].values])
        next_path, next_result = self.query('SELECT cohort, value FROM observations WHERE cohort = \'A\' LIMIT 100')
        from_template = self.post(next_path+'/cleaning/preview',{'delivery_id':next_result['delivery_id'],
                                                                'template_id':cleaned['template']})
        self.assertEqual(from_template['options'],preview['options'])
        wrong_result = self.client.get(next_path+'/cleaning/'+cleaned['id'],headers=ADMIN,
                                       params={'delivery_id':next_result['delivery_id']})
        self.assertEqual(wrong_result.status_code,403)
        unauthorized = self.client.post(path+'/cleaning/preview',headers={'X-Demo-Role':'requester'},json=request)
        self.assertEqual(unauthorized.status_code,403)
        accounts = self.app.state.accounts
        accounts.register_account('demo-platform','Fixture-Cleaning-Workbook!','清洗文件验收')
        accounts.update_account('demo-platform',level=4)
        token, _ = accounts.authenticate('demo-platform','Fixture-Cleaning-Workbook!')
        with TestClient(self.app,client=('127.0.0.1',20001),cookies={'mf_session':token}) as owner:
            link = owner.post(path+'/download-link',json={'delivery_id':original_id,'cleaning_id':cleaned['id']})
            self.assertEqual(link.status_code,200,link.text)
            self.assertTrue(link.json()['requires_login'])
            scanned = owner.get(link.json()['url'])
            self.assertEqual(scanned.status_code,200,scanned.text if not scanned.is_success else '')
            with closing(load_workbook(BytesIO(scanned.content),read_only=True)) as exported:
                self.assertEqual(exported.active.title,'清洗后数据')

    def add_join_tables(self, location, source_id):
        with closing(sqlite3.connect(location)) as db, db:
            db.executescript('''
                CREATE TABLE event_log (event_no INTEGER PRIMARY KEY, area TEXT);
                CREATE TABLE observation (event_no INTEGER REFERENCES event_log(event_no), measure REAL);
                INSERT INTO event_log VALUES (1,'A'),(2,'A'),(3,'A'),(4,'B');
                INSERT INTO observation VALUES (1,2),(1,4),(2,6),(4,8);
            ''')
        self.m.catalog.ingest(source_id, SQLiteSource(location).snapshot())
        library = FieldLibrary(self.m.store)
        for field in self.m.catalog.objects(source_id=source_id,kind='field',status='active'):
            self.m.catalog.annotate(field['id'],{'expected_version':field['version'],'classification':'public'},'demo-platform')
            if field['table'] not in ('event_log','observation'):
                continue
            row = self.m.store.require('field_definition',field['id'])
            updated = library.save(field['id'],{'expected_version':row['version'],'label':field['name'],
                'definition':'字段说明','basis':'验收样例'},'demo-platform')
            library.save(field['id'],{'expected_version':updated['version'],'confirmation_note':'验收样例'},'demo-platform',confirm=True)

    def test_join_coverage_is_measured_before_return_limit(self):
        self.add_join_tables(self.data/'his.db','his')
        statement = "SELECT e.area, o.measure FROM event_log e JOIN observation o ON e.event_no = o.event_no WHERE e.area = 'A' LIMIT 1"
        _, result = self.query(statement)
        self.assertEqual(len(result['result']['rows']),1)
        coverage = result['join_coverage']
        self.assertEqual(coverage['table'],'event_log')
        self.assertEqual([coverage[k] for k in ('input_rows','matched_rows','unmatched_rows','joined_rows','expanded_rows')],
                         [3,2,1,3,1])

    def test_sqlite_join_coverage_counts_filtered_driver(self):
        path = self.data/'catalog.db'
        self.add_join_tables(path,'sample-source')
        self.m.store.save('source','sample-source',{'source_id':'sample-source','connector':'sqlite',
            'path':'catalog.db','selected_tables':['event_log','observation']},0,'demo-platform')
        statement = "SELECT e.area, o.measure FROM event_log e JOIN observation o ON e.event_no = o.event_no WHERE e.area = 'A' LIMIT 1"
        _, result = self.query(statement)
        report = result['join_coverage']
        self.assertEqual(report['status'],'complete')
        self.assertEqual((report['input_rows'],report['matched_rows'],report['joined_rows']),(3,2,3))
