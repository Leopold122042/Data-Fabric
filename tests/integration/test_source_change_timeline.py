"""Full registered-scope changes through source scans and governed queries."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import unittest
from unittest.mock import patch

from external_sources import SourceReadUnavailable
from management.catalog.field_changes import SHANGHAI
from tests.integration import test_cleaning_product, test_portal


ROOT = '/api/management/data-sources'
ADMIN = {'X-Demo-Role':'platform'}
ORIGIN = 'https://raw.githubusercontent.com/demo/observations/main/environment.json'


def bundle(count, unit='°C', humidity=False):
    fields = [{'name':'reading_id','type':'TEXT','key':True},
              {'name':'temperature','type':'REAL','unit':unit,'definition':'环境温度'}]
    if humidity:
        fields.append({'name':'humidity','type':'REAL','unit':'%'})
    rows = [{'reading_id':f'R{i}','temperature':float(i) if unit=='°C' else i*9/5+32}
            | ({'humidity':50.0} if humidity else {}) for i in range(count)]
    return json.dumps({'format':'data-fabric-tabular/v1', 'tables':{
        'observations':{'label':'环境温度','columns':fields,'rows':rows}}}).encode()


class SourceChangeTimelineTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post
    query = test_cleaning_product.CleaningProductTest.query

    def history(self, source='weather-fixture'):
        response = self.client.get(ROOT+'/'+source+'/changes',headers=ADMIN)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    @patch('management.catalog.source_uploads._github_file_version', return_value=(ORIGIN, None))
    def test_admin_can_check_user_alerts_after_daily_check_without_duplicate_alerts(self, _revision):
        sid = 'weather-fixture'
        manual = ROOT+'/user-field-changes/check'
        with patch('api.source_center.fetch', return_value=bundle(2)):
            preview = self.post(ROOT+'/inspect', {'connector':'github','path':ORIGIN})
            self.post(ROOT+'/publish', {'connector':'github','path':ORIGIN,'source_id':sid,
                'name':'环境样本','tables':['observations'],'revision':preview['revision']})
        denied = self.client.post(manual,json={},headers={'X-Demo-Role':'requester'})
        self.assertEqual(denied.status_code,403,denied.text)
        self.assertEqual(self.post(manual,{})['new_alerts'],0)

        monitor = self.runtime.field_changes
        due = datetime.now(SHANGHAI).replace(hour=9,minute=0,second=0,microsecond=0)
        self.assertTrue(monitor.check_due(now=due))
        next_due = monitor.status(now=due)['next_check_at']
        with patch('external_sources.fetch', return_value=bundle(2, humidity=True)):
            self.post(ROOT+'/'+sid+'/scan',{})
        result = self.post(manual,{})
        self.assertEqual(result['new_alerts'],1)
        self.assertFalse(monitor.check_due(now=due))
        self.assertEqual(monitor.status(now=due)['next_check_at'],next_due)
        changes = self.client.get('/api/portal/field-changes',headers=ADMIN).json()['field_changes']
        changes = [change for change in changes if change['source_id']==sid]
        self.assertEqual([(field['name'],field['kind']) for change in changes for field in change['fields']],
                         [('humidity','added')])
        self.assertEqual(self.post(manual,{})['new_alerts'],0)

    @patch('management.catalog.source_uploads._github_file_version', return_value=(ORIGIN, None))
    def test_public_file_additive_updates_and_semantic_review(self, _revision):
        sid = 'weather-fixture'
        with patch('api.source_center.fetch', return_value=bundle(2)):
            preview = self.post(ROOT+'/inspect', {'connector':'github','path':ORIGIN})
            self.post(ROOT+'/publish',{'connector':'github','path':ORIGIN,'source_id':sid,
                      'name':'环境样本','tables':['observations'],'revision':preview['revision']})
        self.assertEqual(self.history()['items'],[])
        self.assertEqual(self.client.get(ROOT+'/'+sid+'/changes',headers={'X-Demo-Role':'requester'}).status_code,403)
        field = next(item for item in self.m.catalog.objects(source_id=sid,kind='field') if item['name']=='temperature')
        logical = self.post('/api/management/logical-tables/publish', {'name':'监测温度输出',
                    'columns':[{'source':field['id'],'label':'温度'}]})
        name = self.m.store.require('object',logical['id'])['table']
        with patch('external_sources.fetch',return_value=bundle(3)):
            self.post(ROOT+'/'+sid+'/scan',{})
            self.post(ROOT+'/'+sid+'/scan',{})
        records = self.history()['items']
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]['changes'][0]['rows'],{'mode':'key','added':1,'removed':0,'modified':0})
        with patch('external_sources.fetch', return_value=bundle(3, humidity=True)):
            self.post(ROOT+'/'+sid+'/scan',{})
            _, reply = self.query(f'SELECT c1 FROM {name} WHERE c1 >= 0 ORDER BY c1 LIMIT 5')
            self.assertEqual(reply['result']['rows'],[[0.0],[1.0],[2.0]])
        self.assertEqual(self.history()['items'][0]['changes'][0]['fields'][0]['kinds'],['added'])

        with patch('external_sources.fetch', return_value=bundle(3, '°F', humidity=True)):
            self.assertEqual(self.post(ROOT+'/'+sid+'/scan',{})['state'],'review')
            self.post(ROOT+'/'+sid+'/scan',{})
            history = self.history()
            self.assertTrue(history['can_normalize'])
            self.assertEqual(history['items'][0]['changes'][0]['fields'][0]['kinds'],['unit'])
            self.assertIn(logical['id'], [item['id'] for item in history['items'][0]['impact']])
            self.assertEqual(self.m.store.require('object',field['id'])['structure']['unit'],'°C')
            _, fallback = self.query(f'SELECT c1 FROM {name} WHERE c1 >= 0 ORDER BY c1 LIMIT 5')
            self.assertEqual(fallback['result']['rows'],[[0.0],[1.0],[2.0]])
            self.post(ROOT+'/'+sid+'/changes/review',{'decision':'normalize','digest':history['pending']['digest']})
            _, reply = self.query(f'SELECT c1 FROM {name} WHERE c1 >= 0 ORDER BY c1 LIMIT 5')
            self.assertEqual(reply['result']['rows'],[[0.0],[1.0],[2.0]])
        reviewed = self.history()
        self.assertIsNone(reviewed['pending'])
        self.assertEqual(reviewed['items'][0]['rules'][0]['from'],'°F')

        with patch('external_sources.fetch', side_effect=SourceReadUnavailable('fixture unavailable')):
            failed = self.client.post(ROOT+'/'+sid+'/scan',headers=ADMIN,json={})
        self.assertEqual(failed.status_code,503,failed.text)
        self.assertEqual(len(self.history()['items']),4)

    def test_same_timeline_scans_all_registered_sqlite_rows(self):
        db = self.data/'regional.db'
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.executescript(
                'CREATE TABLE regional(k INTEGER PRIMARY KEY, v TEXT);'
                "INSERT INTO regional VALUES(1, 'north'), (2, 'west');")
        body = {'connector':'sqlite','path':db.name}
        info = self.post(ROOT+'/inspect',body)
        self.post(ROOT+'/publish',{**body,'source_id':'regional-fixture','name':'区域数据',
                                   'tables':['regional'],'revision':info['revision']})
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.executescript(
                "UPDATE regional SET v='south' WHERE k=1; DELETE FROM regional WHERE k=2;"
                "INSERT INTO regional VALUES(3, 'east');")
        self.post(ROOT+'/regional-fixture/scan',{})
        self.assertEqual(self.history('regional-fixture')['items'][0]['changes'][0]['rows'],
                         {'mode':'key','added':1,'removed':1,'modified':1})
