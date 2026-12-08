from contextlib import closing
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from management.catalog.field_library import FieldLibrary
from management.catalog.query_links import executable_links
from management.catalog.sources import SQLiteSource
from tests.integration import test_cleaning_product, test_portal, test_portal_skills


ADMIN={'X-Demo-Role':'platform'}
PATH='/api/management/join-review'


class JoinReviewTest(TestCase):
    setUp=test_portal.PortalTest.setUp
    tearDown=test_portal.PortalTest.tearDown
    post=test_portal.PortalTest.post
    get=test_portal_skills.PortalSkillsTest.get
    execute=test_portal_skills.PortalSkillsTest.execute
    query=test_cleaning_product.CleaningProductTest.query

    def catalog_source(self,source,table,script,*,draft_fields=()):
        path=self.data/(source+'.sqlite')
        with closing(sqlite3.connect(path)) as db,db:
            db.executescript(script)
        store=self.m.store
        store.save('source',source,{'source_id':source,'connector':'sqlite','path':path.name,
                                  'selected_tables':[table]},0,'demo-platform')
        changes=self.m.catalog.ingest(source,SQLiteSource(path).snapshot())
        library=FieldLibrary(store)
        for obj in self.m.catalog.objects(source_id=source,kind='field',status='active'):
            self.m.catalog.annotate(obj['id'],{'expected_version':obj['version'],'classification':'public'},'demo-platform')
            row=store.require('field_definition',obj['id'])
            confirmed=library.save(obj['id'],{'expected_version':row['version'],'label':obj['name'],
                'definition':'验证目录中的 '+obj['name'],'basis':'隔离验证定义'},'demo-platform')
            if obj['name'] not in draft_fields:
                library.save(obj['id'],{'expected_version':confirmed['version'],'confirmation_note':'核对测试字段'},
                             'demo-platform',confirm=True)
        tables=[c['id'] for c in changes if store.require('object',c['id'])['kind']=='table']
        return tables[0],{obj['name']:obj['id'] for obj in self.m.catalog.objects(source_id=source,kind='field')}

    def test_publication_discovers_actual_overlap_then_admin_confirms_shared_executable_edge(self):
        equipment,asset=self.catalog_source('asset-registry','equipment',"""
            CREATE TABLE equipment(asset_id TEXT PRIMARY KEY, site TEXT);
            INSERT INTO equipment VALUES ('SYNTH-LOCAL-KEY-01','North'),('SYNTH-LOCAL-KEY-02','South');
        """)
        repair,orders=self.catalog_source('order-snapshot','repair_order',"""
            CREATE TABLE repair_order(device_code TEXT, task_state TEXT);
            INSERT INTO repair_order VALUES ('SYNTH-LOCAL-KEY-01','open'),('SYNTH-LOCAL-KEY-01','closed');
        """,draft_fields=('device_code',))
        _,different=self.catalog_source('supplier-register','supplier',"""
            CREATE TABLE supplier(asset_id TEXT PRIMARY KEY);
            INSERT INTO supplier VALUES ('UNRELATED-LOCAL-KEY-01');
        """)
        store=self.m.store
        queued=next(row for row in store.list('join_scan') if row['table_ids']==[equipment])
        self.assertEqual(queued['trigger'],'publication')
        pair=tuple(sorted((asset['asset_id'],orders['device_code'])))
        self.assertNotIn(pair,executable_links(store)[2])
        checked=[]
        def complete(messages,**parameters):
            raw=messages[1]['content']
            self.assertNotIn('SYNTH-LOCAL-KEY',raw)
            self.assertNotIn('UNRELATED-LOCAL-KEY',raw)
            payload=json.loads(raw)
            if 'checks' in payload:
                candidates=[]
                for item in payload['checks']:
                    checked.append(item['evidence'])
                    self.assertNotEqual(item['right'],different['asset_id'])
                    candidates.append({'id':item['id'],'reason':'两侧均登记的是统一设备编号'})
                return {'candidates':candidates}
            if payload['anchor']['table']=='equipment':
                fields={field['id'] for table in payload['tables'] for field in table['fields']}
                return {'pairs':[{'left':asset['asset_id'],'right':oid} for oid in
                                 (orders['device_code'],different['asset_id']) if oid in fields]}
            return {'pairs':[]}
        review=self.m.catalog.join_review
        with patch('management.catalog.join_review.IntakeLLM.complete_json',side_effect=complete):
            while review.run_once():
                pass
            self.post(PATH+'/scan',{'table_ids':[repair]})
            self.assertEqual(review.run_once()['trigger'],'manual')
        self.assertGreaterEqual(len(checked),1)
        self.assertEqual((checked[0]['matched_keys'],checked[0]['joined_rows'],checked[0]['cardinality']),(1,2,'1:N'))
        dashboard=self.client.get(PATH,headers=ADMIN).json()
        candidate,=dashboard['candidates']
        self.assertEqual(candidate['status'],'pending')
        self.assertEqual(candidate['right_field']['definition_status'],'draft')
        self.assertNotIn(pair,executable_links(store)[2])
        self.assertEqual(self.client.get(PATH,headers={'X-Demo-Role':'requester'}).status_code,403)
        self.post(f'{PATH}/{candidate["id"]}/review',{'decision':'confirm','expected_version':candidate['version'],
                  'note':'管理员核对设备号来自同一编码域',
                  'definitions':{orders['device_code']:'来自设备登记系统的统一设备编号'}})
        self.assertIn(orders['device_code'],FieldLibrary(store).confirmed())
        self.assertIn(pair,executable_links(store)[2])
        graph=self.client.get('/api/portal/catalog?include_relations=true',headers=ADMIN).json()['relations']
        self.assertTrue(any(row['kind']=='confirmed' and {m['field_id'] for m in row['members']}==set(pair)
                            for row in graph))
        _,delivery=self.query("SELECT e.site, r.task_state FROM equipment e JOIN repair_order r "
                              "ON e.asset_id = r.device_code WHERE r.task_state = 'open' LIMIT 50")
        self.assertEqual(delivery['result']['rows'],[['North','open']])
        definition=store.require('field_definition',asset['asset_id'])
        FieldLibrary(store).save(asset['asset_id'],{'expected_version':definition['version'],
            'definition':'设备编号口径已变更'},'demo-platform')
        self.assertNotIn(pair,executable_links(store)[2])
        self.assertFalse(self.client.get(PATH,headers=ADMIN).json()['relations'][0]['current'])

    def test_admin_registers_bridge_and_semantic_query_finds_both_hops(self):
        _,asset=self.catalog_source('device-base','machine',"""
            CREATE TABLE machine(asset_id TEXT PRIMARY KEY, site TEXT);
            INSERT INTO machine VALUES ('A03','West');
        """)
        _,bridge=self.catalog_source('device-map','sensor_mapping',"""
            CREATE TABLE sensor_mapping(sensor_code TEXT, machine_ref TEXT);
            INSERT INTO sensor_mapping VALUES ('T20','A03');
        """)
        _,reading=self.catalog_source('device-observations','temperature_log',"""
            CREATE TABLE temperature_log(sensor_key TEXT, alert_status TEXT);
            INSERT INTO temperature_log VALUES ('T20','high');
        """)
        pairs=[[reading['sensor_key'],bridge['sensor_code']],[bridge['machine_ref'],asset['asset_id']]]
        preview=self.post(PATH+'/preview',{'pairs':pairs})
        self.assertEqual([step['matched_keys'] for step in preview['checks']],[1,1])
        self.post(PATH+'/save',{'pairs':pairs,'binding':preview['binding'],'note':'设备登记表提供编码对照'})
        intent={'summary':'查告警设备园区','entity':'temperature_log','selection':'records',
                'outputs':['machine.site'],'filters':[{'field':'temperature_log.alert_status','op':'=','value':'high'}],
                'order_by':[],'limit':200,'questions':[]}
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            flow=self.post('/api/portal/queries',{'text':'查高温告警设备所在园区','skill':'none'})['flow']
        self.assertEqual(len(flow['professional_preview']['join_path']),2)
        result=self.execute(flow)
        self.assertEqual(result['result']['rows'],[['West']])
