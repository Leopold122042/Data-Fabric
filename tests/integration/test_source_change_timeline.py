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


def bundle(count, unit='°C', humidity=False, *, temperature_type='REAL'):
    fields = [{'name':'reading_id','type':'TEXT','key':True},
              {'name':'temperature','type':temperature_type,'unit':unit,'definition':'环境温度'}]
    if humidity:
        fields.append({'name':'humidity','type':'REAL','unit':'%'})
    cast_temperature = int if temperature_type == 'INTEGER' else float
    rows = [{'reading_id':f'R{i}','temperature':cast_temperature(i if unit=='°C' else i*9/5+32)}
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

    def test_public_bundle_discovers_fields_present_only_in_records(self):
        source = json.loads(bundle(2, humidity=True))
        entry = source['tables']['observations']
        entry['columns'].pop()
        entry['rows'][1].pop('humidity')
        data = json.dumps(source, ensure_ascii=False).encode()
        with patch('api.source_center.fetch', return_value=data):
            preview = self.post(ROOT+'/inspect', {'connector':'github', 'path':ORIGIN})
            column = preview['tables'][0]['columns'][-1]
            self.assertEqual((column['name'], column['type'], column['inferred']), ('humidity', 'REAL', True))
            self.post(ROOT+'/publish', {'connector':'github', 'path':ORIGIN, 'source_id':'weather-fixture',
                'name':'环境样本', 'tables':['observations'], 'revision':preview['revision']})
        record = self.m.store.require('source', 'weather-fixture')
        physical, = record['origin_tables']
        with closing(sqlite3.connect(self.data/record['path'])) as db:
            self.assertEqual(db.execute(f'SELECT humidity FROM {physical} ORDER BY reading_id').fetchall(),
                             [(50.0,), (None,)])
        humidity = next(item for item in self.m.catalog.objects(source_id='weather-fixture', kind='field')
                        if item['name']=='humidity')
        self.assertEqual(self.m.store.require('field_definition', humidity['id'])['status'], 'draft')

    @patch('management.catalog.source_uploads._github_file_version', return_value=(ORIGIN, None))
    def test_top_check_scans_other_sources_when_one_fails(self, _revision):
        bad_path = self.data/'missing-after-publish.db'
        local_path = self.data/'local.db'
        for source_id,path,table in [('failed-fixture',bad_path,'failed_records'),
                                     ('local-fixture',local_path,'records')]:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f'CREATE TABLE {table} (value INTEGER)')
            connection = {'connector':'sqlite','path':path.name}
            preview = self.post(ROOT+'/inspect', connection)
            self.post(ROOT+'/publish', {**connection,'source_id':source_id,'name':source_id,
                'tables':[table],'revision':preview['revision']})
        with patch('api.source_center.fetch', return_value=bundle(2)):
            preview = self.post(ROOT+'/inspect', {'connector':'github','path':ORIGIN})
            self.post(ROOT+'/publish', {'connector':'github','path':ORIGIN,'source_id':'weather-fixture',
                'name':'环境样本','tables':['observations'],'revision':preview['revision']})
        cohort = next(item for item in self.m.catalog.objects(source_id='his', kind='field') if item['name']=='cohort')
        self.post('/api/management/logical-tables/publish', {'name':'现有逻辑表',
                                                            'columns':[{'source':cohort['id'],'label':'组别'}]})

        bad_path.unlink()
        with closing(sqlite3.connect(local_path)) as db, db:
            db.execute('ALTER TABLE records ADD quality TEXT')
        with patch('external_sources.fetch', return_value=bundle(2, temperature_type='INTEGER')):
            response = self.post(ROOT+'/user-field-changes/check', {})

        results = {item['id']:item for item in response['results']}
        self.assertEqual(results['failed-fixture']['state'], 'failed')
        self.assertTrue(results['failed-fixture']['error'])
        self.assertEqual(results['local-fixture']['state'], 'ready')
        self.assertEqual(results['weather-fixture']['state'], 'ready')
        self.assertEqual(results['weather-fixture']['name'], '环境样本')
        self.assertEqual(results['logical-workbench']['state'], 'skipped')
        self.assertGreaterEqual(response['new_alerts'], 2)
        alerts = self.client.get('/api/portal/field-changes', headers=ADMIN).json()['field_changes']
        changes = {(alert['source_id'],field['name'],field['kind']) for alert in alerts for field in alert['fields']}
        self.assertIn(('local-fixture','quality','added'), changes)
        self.assertIn(('weather-fixture','temperature','type_changed'), changes)
        self.assertNotIn('failed-fixture', {alert['source_id'] for alert in alerts})
        self.assertTrue(self.m.catalog.objects(source_id='failed-fixture', kind='table', status='active'))

    @patch('management.catalog.source_uploads._github_file_version', return_value=(ORIGIN, None))
    def test_portal_shows_scan_alert_after_daily_check_without_manual_check(self, _revision):
        sid = 'weather-fixture'
        manual = ROOT+'/user-field-changes/check'
        with patch('api.source_center.fetch', return_value=bundle(2)):
            preview = self.post(ROOT+'/inspect', {'connector':'github','path':ORIGIN})
            self.post(ROOT+'/publish', {'connector':'github','path':ORIGIN,'source_id':sid,
                'name':'环境样本','tables':['observations'],'revision':preview['revision']})
        denied = self.client.post(manual,json={},headers={'X-Demo-Role':'requester'})
        self.assertEqual(denied.status_code,403,denied.text)

        monitor = self.runtime.field_changes
        self.assertEqual(monitor.check_now()['new_alerts'],0)
        due = datetime.now(SHANGHAI).replace(hour=9,minute=0,second=0,microsecond=0)
        self.assertTrue(monitor.check_due(now=due))
        next_due = monitor.status(now=due)['next_check_at']
        with patch('external_sources.fetch', return_value=bundle(2, humidity=True)):
            self.post(ROOT+'/'+sid+'/scan',{})
        self.assertFalse(monitor.check_due(now=due))
        self.assertEqual(monitor.status(now=due)['next_check_at'],next_due)
        changes = self.client.get('/api/portal/field-changes',headers=ADMIN).json()['field_changes']
        changes = [change for change in changes if change['source_id']==sid]
        self.assertEqual([(field['name'],field['kind']) for change in changes for field in change['fields']],
                         [('humidity','added')])
        self.assertEqual(monitor.check_now()['new_alerts'],0)

    @patch('management.catalog.source_uploads._github_file_version', return_value=(ORIGIN, None))
    def test_public_type_and_field_name_changes_publish_automatically(self, _revision):
        sid = 'weather-fixture'
        source = f'{ROOT}/{sid}'
        with patch('api.source_center.fetch', return_value=bundle(2, humidity=True)):
            preview = self.post(ROOT+'/inspect', {'connector':'github','path':ORIGIN})
            self.post(ROOT+'/publish', {'connector':'github','path':ORIGIN,'source_id':sid,
                'name':'环境样本','tables':['observations'],'revision':preview['revision']})
        fields = {item['name']:item for item in self.m.catalog.objects(source_id=sid, kind='field')}
        field = fields['temperature']
        queries = self.runtime.execution.queries
        saved_view = queries.define({'fields':[fields['reading_id']['id']],'output_mode':'object'}, 'demo-platform')
        initial, _ = queries.execute(saved_view, 'object')
        self.assertEqual((initial['columns'], initial['rows']), (['reading_id'], [['R0'],['R1']]))
        candidate = json.loads(bundle(2, humidity=True, temperature_type='INTEGER'))
        observations = candidate['tables']['observations']
        observations['columns'][0]['name'] = 'readingid'
        observations['columns'][-1]['name'] = 'relative_humidity'
        for row in observations['rows']:
            row['readingid'] = row.pop('reading_id')
            row['relative_humidity'] = row.pop('humidity')

        def alerts(endpoint='/api/portal/field-changes', headers=ADMIN):
            response = self.client.get(endpoint, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return [item for item in response.json()['field_changes'] if item['source_id']==sid]

        self.assertEqual(alerts(), [])
        with patch('external_sources.fetch', return_value=json.dumps(candidate).encode()):
            self.m.catalog.connected.refresh_due()
            alert, = alerts('/api/portal/overview')
            self.assertFalse(alert.get('pending_review'))
            changes = {change['name']:change for change in alert['fields']}
            self.assertEqual(changes['humidity']['kind'], 'removed')
            self.assertEqual(changes['relative_humidity']['kind'], 'added')
            change = changes['temperature']
            self.assertEqual((change['field_id'], change['kind'], change['before_type'], change['after_type']),
                             (field['id'], 'type_changed', 'REAL', 'INTEGER'))
            self.assertEqual(alerts('/api/portal/catalog?include_relations=true'), [alert])
            self.assertEqual(alerts(headers={'X-Demo-Role':'requester'}), [])
            self.assertEqual(self.post(source+'/scan', {})['state'], 'ready')
            self.assertEqual(alerts(), [alert])
            reused, _ = queries.execute(saved_view, 'object', fresh=True)
            self.assertEqual((reused['columns'], reused['rows']), (['readingid'], [['R0'],['R1']]))

        history = self.history(sid)
        self.assertIsNone(history['pending'])
        self.assertEqual([item['state'] for item in history['items']], ['published'])
        renamed = self.m.store.require('object', fields['reading_id']['id'])
        self.assertEqual((renamed['status'], renamed['name'], renamed['structure']['primary_key']),
                         ('active', 'readingid', True))
        self.assertEqual(self.m.store.require('object', fields['humidity']['id'])['status'], 'deleted')
        self.assertEqual(self.m.store.require('object', field['id'])['structure']['type'], 'INTEGER')
        published = self.m.store.require('source', sid)
        invalid = json.loads(json.dumps(candidate))
        invalid['tables']['observations']['rows'][0]['temperature'] = 'invalid-integer'
        with patch('external_sources.fetch', return_value=json.dumps(invalid).encode()):
            failed = self.client.post(source+'/scan', headers=ADMIN, json={})
            self.assertEqual(failed.status_code, 422, failed.text)
        after_failure = self.m.store.require('source', sid)
        self.assertEqual((after_failure['origin_digest'], after_failure['path']),
                         (published['origin_digest'], published['path']))
        table, = after_failure['origin_tables']
        with closing(sqlite3.connect(self.data/after_failure['path'])) as db:
            self.assertEqual(db.execute(f'SELECT temperature FROM "{table}" ORDER BY readingid').fetchall(), [(0,), (1,)])
        self.assertEqual(alerts(), [alert])

    @patch('management.catalog.source_uploads._github_file_version', return_value=(ORIGIN, None))
    def test_public_file_additive_updates_and_unit_change(self, _revision):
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
            self.assertEqual(self.post(ROOT+'/'+sid+'/scan',{})['state'],'ready')
            self.post(ROOT+'/'+sid+'/scan',{})
            history = self.history()
            self.assertIsNone(history['pending'])
            self.assertEqual(history['items'][0]['changes'][0]['fields'][0]['kinds'],['unit'])
            self.assertIn(logical['id'], [item['id'] for item in history['items'][0]['impact']])
            self.assertEqual(self.m.store.require('object',field['id'])['structure']['unit'],'°F')
        registered = self.m.store.require('source', sid)
        table, = registered['origin_tables']
        with closing(sqlite3.connect(self.data/registered['path'])) as db:
            self.assertEqual(db.execute(f'SELECT temperature FROM "{table}" ORDER BY reading_id').fetchall(),
                             [(32.0,), (33.8,), (35.6,)])

        with patch('external_sources.fetch', side_effect=SourceReadUnavailable('fixture unavailable')):
            failed = self.client.post(ROOT+'/'+sid+'/scan',headers=ADMIN,json={})
        self.assertEqual(failed.status_code,503,failed.text)
        self.assertEqual(len(self.history()['items']),3)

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
