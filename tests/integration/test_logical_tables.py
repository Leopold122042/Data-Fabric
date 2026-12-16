"""Workbench operations reach the same catalog and governed query executor."""
from contextlib import closing
import sqlite3
import unittest

from management.catalog.logical_tables import DESIGN
from management.catalog.query_links import executable_links
from tests.integration import test_cleaning_product, test_join_review, test_portal


PATH = '/api/management/logical-tables'
JOIN = '/api/management/join-review'
ADMIN = {'X-Demo-Role':'platform'}


class LogicalTablesTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post
    query = test_cleaning_product.CleaningProductTest.query
    catalog_source = test_join_review.JoinReviewTest.catalog_source

    def test_table_metadata_sizes(self):
        fields = {field['name']: field['id'] for field in self.m.catalog.objects(kind='field')}
        body = {'name':'整理后的观测',
                'columns':[{'source':fields['cohort'],'label':'观测组'},
                           {'source':fields['value'],'label':'绝对值','operator':'abs'}],
                'cleaning':[{'field':fields['cohort'],'op':'trim'}],
                'distinct':True}
        published = self.post(PATH+'/publish',body)
        oid = published['id']

        def sizes():
            return self.client.get('/api/management/items/object?include_sizes=true',headers=ADMIN).json()['table_sizes']

        original = sizes()[oid]
        self.assertGreater(original,0)
        self.assertEqual(sizes()[oid],original)
        edit = {**body,'id':oid,'expected_version':published['version'],'columns':published['columns'][:1]}
        updated = self.post(PATH+'/publish',edit)
        self.assertLess(sizes()[oid],original)
        self.post(f'{PATH}/{oid}/retire',{'expected_version':updated['version']})
        self.assertNotIn(oid,sizes())

    def test_publish_query_live_remove_field_restore_and_retire(self):
        fields = {field['name']: field['id'] for field in self.m.catalog.objects(kind='field')}
        body = {'name':'整理后的观测',
                'columns':[{'source':fields['cohort'],'label':'观测组'},
                           {'source':fields['value'],'label':'绝对值','operator':'abs'}],
                'cleaning':[{'field':fields['cohort'],'op':'trim'}],
                'distinct':True}
        pre = self.post(PATH+'/preview',body)
        self.assertEqual(pre['columns'], ['观测组','绝对值'])
        self.assertIn(['A',3], pre['rows'])
        self.assertFalse(self.m.store.list(DESIGN))
        published = self.post(PATH+'/publish',body)
        oid = published['id']
        obj = self.m.store.require('object', oid)
        catalog = '/api/portal/catalog'
        for role, visible in [('platform',True),('requester',False)]:
            result = self.client.get(catalog, headers={'X-Demo-Role':role}).json()
            self.assertEqual(oid in {t['id'] for t in result['tables']}, visible)
        self.assertEqual(self.client.get(PATH,headers={'X-Demo-Role':'requester'}).status_code,403)
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.execute('INSERT INTO observations VALUES (?,?,?)', (' A ',-7,'2026-01-07'))
            db.execute('INSERT INTO observations VALUES (?,?,?)', ('A',7,'2026-01-07'))
        _, result = self.query(f"SELECT c1, c2 FROM {obj['name']} WHERE c1 = 'A' LIMIT 25")
        self.assertEqual(sorted(result['result']['rows']), [['A',1.0],['A',2.0],['A',3.0],['A',7.0]])

        old_col, removed = published['columns']
        edit = {**body,'id':oid,'expected_version':published['version'],'columns':[old_col]}
        updated = self.post(PATH+'/publish',edit)
        self.assertEqual(updated['columns'][0]['id'],old_col['id'])
        self.assertEqual(self.m.store.require('object',removed['id'])['status'],'deleted')
        conflict = self.client.post(PATH+'/publish',headers=ADMIN,json=edit)
        self.assertEqual(conflict.status_code,409,conflict.text)
        restored = self.post(f'{PATH}/{oid}/restore',{'expected_version':updated['version'],'from_version':1})
        self.assertEqual(self.m.store.require('object',removed['id'])['status'],'active')
        self.post(f'{PATH}/{oid}/retire',{'expected_version':restored['version']})
        self.assertEqual(self.m.store.require('object',oid)['status'],'deleted')

    def test_association_and_cleaned_cross_source_view(self):
        left, hardware = self.catalog_source('hardware-registry','equipment',"""
            CREATE TABLE equipment(asset_id TEXT, site TEXT);
            INSERT INTO equipment VALUES (' S3 ', 'North');
        """)
        _, tickets = self.catalog_source('ticket-registry','tickets',"""
            CREATE TABLE tickets(device_code TEXT, state TEXT);
            INSERT INTO tickets VALUES ('S3', 'Open'),('UNKNOWN', 'Closed');
        """)
        pair = [hardware['asset_id'],tickets['device_code']]
        request = {'name':'检修单所在地点',
                   'columns':[{'source':hardware['site'],'label':'安装位置'},
                              {'source':tickets['state'],'label':'工单状态'}],
                   'joins':[pair],
                   'cleaning':[{'field':hardware['asset_id'],'op':'trim'}]}
        rejected = self.client.post(PATH+'/publish',headers=ADMIN,json=request)
        self.assertEqual(rejected.status_code,409,rejected.text)
        binding = self.post(JOIN+'/preview',{'pairs':[pair]})['binding']
        relation, = self.post(JOIN+'/save',{'pairs':[pair], 'binding':binding, 'note':'检查统一设备编码'})
        view = self.client.get(PATH,params={'table':left},headers=ADMIN).json()
        self.assertIn(relation['id'],{edge.get('relation_id') for edge in view['edges']})
        published = self.post(PATH+'/publish',request)
        name = self.m.store.require('object',published['id'])['name']
        _, result = self.query(f"SELECT c1, c2 FROM {name} WHERE c1 = 'North' LIMIT 25")
        self.assertEqual(result['result']['rows'],[['North','Open']])
        self.post(JOIN+'/'+relation['id']+'/retire',{'expected_version':relation['version']})
        self.assertNotIn(tuple(sorted(pair)),executable_links(self.m.store)[2])
        error = self.client.post(PATH+'/preview',headers=ADMIN,json=request)
        self.assertEqual(error.status_code,409,error.text)

    def test_data_sources_removal_retires_workbench_table(self):
        raw = next(field for field in self.m.catalog.objects(kind='field') if field['name']=='value')
        published = self.post(PATH+'/publish', {'name':'观测逻辑表',
                              'columns':[{'source':raw['id'],'label':'观测值'}]})
        tables_path = '/api/management/data-sources/logical-workbench/tables'
        response = self.client.get(tables_path, headers=ADMIN)
        self.assertEqual(response.status_code, 200, response.text)
        item, = response.json()['items']
        self.assertEqual(item['id'], published['id'])
        response = self.client.request('DELETE', tables_path+'/'+item['id'], headers=ADMIN,
                                       json={'expected_version':item['version']})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['table_count'], 0)
        self.assertEqual(self.m.store.require(DESIGN, item['id'])['status'], 'retired')
        self.assertEqual(self.m.store.require('object', published['columns'][0]['id'])['status'], 'deleted')
        self.assertEqual(self.m.store.require('object', raw['id'])['status'], 'active')
        self.assertEqual(self.client.get(tables_path, headers=ADMIN).json()['items'], [])

    def test_derived_input_is_live_and_rejects_cycles(self):
        raw = next(field for field in self.m.catalog.objects(kind='field') if field['name']=='value')
        first = self.post(PATH+'/publish',{'name':'观测层',
                          'columns':[{'source':raw['id'],'label':'观测值'}]})
        second = self.post(PATH+'/publish',{'name':'应用层',
                           'columns':[{'source':first['columns'][0]['id'],'label':'展示值'}]})
        name = self.m.store.require('object',second['id'])['name']
        _, result = self.query(f'SELECT c1 FROM {name} WHERE c1 > 2 LIMIT 25')
        self.assertEqual(sorted(result['result']['rows']),[[3.0],[4.0]])
        cycle = self.client.post(PATH+'/publish',headers=ADMIN,json={
            'id':first['id'],'expected_version':first['version'],'name':'错误引用',
            'columns':[{'source':second['columns'][0]['id'],'label':'循环字段'}]})
        self.assertEqual(cycle.status_code,422,cycle.text)
        self.assertIn('引用自己',cycle.json()['error'])
