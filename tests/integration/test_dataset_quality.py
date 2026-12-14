from contextlib import closing
from io import BytesIO
import json
import sqlite3
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from execution import dataset_quality as quality
from execution.dataset_quality_product import _interpolation
from management.catalog.field_library import FieldLibrary
from tests.integration import test_cleaning_product, test_portal, test_portal_skills


ADMIN = {'X-Demo-Role':'platform'}
BASE = '/api/portal/queries'


class DatasetQualityTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post
    execute = test_portal_skills.PortalSkillsTest.execute
    get = test_portal_skills.PortalSkillsTest.get

    def prepare_date_query(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)',[
                ('C',1,'2026/2/3'), ('D',2,'2026年02月03日'), ('E',None,'2002-'),
                ('F',4,'2026-02-03T01:00:00'), ('G',5,'2026-02-30'),
            ])
        library=FieldLibrary(self.m.store)
        field=next(item for item in library.items() if item['name']=='observed_at')
        saved=library.save(field['id'],{'expected_version':field['version'],'label':'观测日期',
            'definition':'观测发生的日期','basis':'Synthetic test fixture'},'demo-platform')
        library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'Fixture reviewed'},
                     'demo-platform',confirm=True)
        return test_cleaning_product.CleaningProductTest.query(self,
            "SELECT cohort, value, observed_at FROM observations WHERE cohort >= 'A' ORDER BY cohort, value LIMIT 100")

    def test_research_below_minimum(self):
        path,delivery=test_cleaning_product.CleaningProductTest.query(self,
            "SELECT cohort, observed_at FROM observations WHERE cohort >= 'A' ORDER BY cohort LIMIT 100")
        response=self.client.post('/api/portal/research/save',headers=ADMIN,json={
            'name':'分类日期','flow':path.split('/')[-1],'delivery':delivery['delivery_id']})
        self.assertEqual(response.status_code,403)
        self.assertIn('少于 5',response.json()['error'])

    def test_research_non_numeric_delivery(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.execute("INSERT INTO observations SELECT * FROM observations")
            db.execute("INSERT INTO observations SELECT * FROM observations")
            db.execute("INSERT INTO observations SELECT * FROM observations")

        path,delivery=test_cleaning_product.CleaningProductTest.query(self,
            "SELECT cohort, observed_at FROM observations WHERE cohort >= 'A' ORDER BY cohort LIMIT 100")
        base='/api/portal/research/'
        project=self.post(base+'save',{'name':'分类日期','flow':path.split('/')[-1],
                                      'delivery':delivery['delivery_id']})
        self.assertNotIn('summary',project['methods'])
        self.assertNotIn('cross',project['methods'])
        for method,x in [('frequency','cohort'),('month','observed_at'),('weekday','observed_at'),
                         ('season','observed_at'),('day','observed_at'),('year','observed_at'),
                         ('classify','cohort')]:
            with self.subTest(method=method):
                result=self.post(base+'run',{'id':project['id'],'method':method,'x':x,'rules':'甲：A'})
                self.assertEqual(result['metrics']['有效行数'],32)
                self.assertEqual(sum(r[-2] for r in result['table']['rows']),32)
                if method=='frequency':
                    self.assertEqual(result['table']['rows'],[['A',24,75],['B',8,25]])
        self.assertEqual(self.client.post(base+'run',json={'id':project['id'],'method':'summary','x':'cohort'},
                                         headers=ADMIN).status_code,422)

    def test_research_reference(self):
        path, delivery = self.prepare_date_query()
        base='/api/portal/research/'
        saved=self.post(base+'save',{'name':'demo','flow':path.split('/')[-1],
                                      'delivery':delivery['delivery_id']})
        self.assertIn('value',saved['fields'])
        key={'id':saved['id']}
        self.assertEqual(self.post(base+'open',key),saved)
        self.assertNotIn('rows',self.e.store.require('research_reference',saved['id']))
        spec={**key,'method':'summary','x':'value'}
        result=self.post(base+'run',spec)
        self.assertIn('metrics',result)
        self.assertNotIn('rows',result)
        self.assertEqual(self.client.post(base+'run',json=spec,headers={'X-Demo-Role':'requester'}).status_code,403)
        self.post(base+'archive',key)
        self.assertFalse(self.post(base+'list',{})['items'])
        self.assertEqual(self.client.post(base+'run',json=spec,headers={'X-Demo-Role':'platform'}).status_code,403)

    def test_research_revocation(self):
        path, delivery = self.prepare_date_query()
        base='/api/portal/research/'
        flow_id=path.split('/')[-1]
        saved=self.post(base+'save',{'name':'test','flow':flow_id,'delivery':delivery['delivery_id']})
        flow=self.m.store.require('intake_flow',flow_id)
        self.e.security.revoke(flow['grant_id'],'demo-platform')
        for action in ('open','run','export'):
            response=self.client.post(base+action,json={'id':saved['id'],'method':'summary','x':'value'},
                                      headers={'X-Demo-Role':'platform'})
            self.assertIn(response.status_code,[403,409,410],response.text)

    def test_automatic_version_uses_the_same_rules_as_manual_editor(self):
        path,delivery=self.prepare_date_query()
        endpoint=path+'/dataset-quality'
        params={'delivery_id':delivery['delivery_id']}
        self.assertFalse(delivery['flow'].get('skill'))
        self.assertTrue(delivery['can_build_dataset'])
        self.assertTrue(delivery['can_clean'])
        options=self.client.get(endpoint,params=params,headers=ADMIN).json()
        self.assertEqual(options['repair']['rules'],[{'field':'observed_at','op':'date_iso'}])
        self.assertFalse(self.e.store.list('dataset_quality_product'))
        saved=self.post(endpoint+'/auto',params)
        self.assertEqual(self.post(endpoint+'/auto',params)['id'],saved['id'])
        self.assertEqual(saved['report']['repair']['changed_rows'],2)
        self.assertEqual(saved['report']['repair']['deleted_missing'],0)
        self.assertIn(['E',None,'2002-'],saved['sample']['rows'])
        self.assertIn(['C',1,'2026-02-03'],saved['sample']['rows'])
        self.assertIn(['F',4,'2026-02-03T01:00:00'],saved['sample']['rows'])
        self.assertEqual(self.post(path+'/result',{})['result'],delivery['result'])
        preview=self.post(endpoint+'/preview',{**params,'spec':options['spec'],'repair':{'rules':[]}})
        self.assertIn(['C',1,'2026/2/3'],preview['sample']['rows'])
        rejected=self.client.post(endpoint+'/auto',json=params,headers={'X-Demo-Role':'requester'})
        self.assertEqual(rejected.status_code,403)

    def test_skill_keeps_original_input_and_delivers_confirmed_quality_version(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)',[
                ('A',1,'2026-01-01'),(' A ',1,'2026-01-01'),('A',None,'2026-01-02'),
            ])
        intent={'entity':'observations','selection':'records','summary':'体检和修补',
                'outputs':['observations.cohort','observations.value'],'order_by':[],
                'filters':[{'field':'observations.observed_at','op':'>=','value':'2026-01-01'}],
                'limit':200,'questions':[],'distinct':True,
                'quality_profile':{'purpose':'analysis','modality':'series'},
                'cleaning':[{'op':'drop_missing','field':'observations.value'}]}
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            flow=self.post(BASE,{'text':'检查数据并整行去重，生成高质量数据集','skill':'auto','dataset':True})['flow']
        self.assertEqual(flow['skill']['id'],quality.SKILL_ID)
        self.assertNotIn('cleaning',flow['semantic_intent'])
        self.assertNotIn('distinct',flow['semantic_intent'])
        delivery=self.execute(flow)
        self.assertTrue(delivery['can_build_dataset'])
        self.assertEqual(len(delivery['result']['rows']),7)
        path=BASE+'/'+flow['id']
        prefix=path+'/dataset-quality'
        options=self.client.get(prefix,params={'delivery_id':delivery['delivery_id']},headers=ADMIN)
        self.assertEqual(options.status_code,200,options.text)
        self.assertEqual(options.json()['initial']['duplicates'],1)
        self.assertEqual(options.json()['spec']['purpose'],'analysis')
        self.assertEqual(options.json()['spec']['modality'],'series')
        self.assertTrue(options.json()['repair']['deduplicate'])
        args={'delivery_id':delivery['delivery_id'],
              'spec':{'name':'观测质量','purpose':'analysis','modality':'table','grain':'一次观测',
                      'required':['value'],'group':['cohort'],'expected':['A','B'],
                      'checks':[{'op':'range','field':'value','min':0,'max':10}]},
              'repair':{'deduplicate':True,'rules':[{'field':'cohort','op':'trim'}],
                        'maps':[{'field':'value','from':None,'to':6,'basis':'测试参考'}]}}
        refused=self.client.post(prefix+'/preview',json=args,headers=ADMIN)
        self.assertEqual(refused.status_code,422)
        args['repair']['maps']=[{'field':'cohort','from':' A ','to':'A','basis':'合成数据编码字典'}]
        args['repair']['rules']=[]
        args['repair']['rules'].append({'field':'value','op':'fill_missing','value':6})
        preview=self.post(prefix+'/preview',args)
        self.assertEqual((preview['report']['before']['rows'],preview['report']['after']['rows']),(7,5))
        self.assertTrue(any(item['label']=='按已登记映射修补' for item in preview['report']['repair']['rules']))
        self.assertEqual(preview['report']['after']['profile'][1]['missing'],0)
        tampered={**args,'repair':{**args['repair'],'deduplicate':False},
                  'confirmed':True,'preview_token':preview['preview_token']}
        self.assertEqual(self.client.post(prefix+'/apply',json=tampered,headers=ADMIN).status_code,409)
        self.assertFalse(self.e.store.list('dataset_quality_product'))
        confirmed={'delivery_id':delivery['delivery_id'],**preview['options'],
                   'confirmed':True,'preview_token':preview['preview_token'],'template_name':'观测规整'}
        version=self.post(prefix+'/apply',confirmed)
        self.assertEqual(self.post(prefix+'/apply',confirmed)['id'],version['id'])
        self.assertEqual(self.post(path+'/result',{})['result'],delivery['result'])
        download=self.client.get(path+'/download',headers=ADMIN,
                                 params={'delivery_id':delivery['delivery_id'],'quality_id':version['id']})
        self.assertEqual(download.status_code,200)
        with ZipFile(BytesIO(download.content)) as archive:
            self.assertEqual(set(archive.namelist()),{'manifest.json','quality-report.json','field-dictionary.json','data.jsonl','README.txt'})
            rows=[json.loads(line) for line in archive.read('data.jsonl').splitlines()]
            self.assertIn({'cohort':'A','value':6},rows)
            self.assertEqual(len(rows),5)
            manifest=json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['source_delivery'],delivery['delivery_id'])
            self.assertEqual(manifest['dataset_id'],version['id'])
            self.assertTrue(manifest['field_versions'])
            self.assertEqual(json.loads(archive.read('quality-report.json'))['after']['rows'],5)
        accounts=self.app.state.accounts
        accounts.register_account('demo-platform','Fixture-Quality-Download!','质量交付验收')
        accounts.update_account('demo-platform',level=5)
        token,_=accounts.authenticate('demo-platform','Fixture-Quality-Download!')
        with (TestClient(self.app,client=('127.0.0.1',20001),cookies={'mf_session':token}) as owner,
              TestClient(self.app,client=('192.168.1.24',20002)) as guest):
            link=owner.post(path+'/download-link',json={'delivery_id':delivery['delivery_id'],'quality_id':version['id']})
            self.assertEqual(link.status_code,200,link.text)
            self.assertTrue(link.json()['requires_login'])
            self.assertEqual(guest.get(link.json()['url'],follow_redirects=False).status_code,303)
            self.assertEqual(owner.get(link.json()['url']).content,download.content)

        converted_args={**args,'repair':{'rules':[{'field':'value','op':'scale','factor':0.5,'offset':-1,
                                                    'target_unit':'单位 B','basis':'样例参考换算'}]}}
        conversion=self.post(prefix+'/preview',converted_args)
        converted=self.post(prefix+'/apply',{'delivery_id':delivery['delivery_id'],**conversion['options'],
                            'confirmed':True,'preview_token':conversion['preview_token']})
        self.assertNotEqual(converted['id'],version['id'])
        response=self.client.get(path+'/download',headers=ADMIN,
                                 params={'delivery_id':delivery['delivery_id'],'quality_id':converted['id']})
        self.assertEqual(response.status_code,200)
        with ZipFile(BytesIO(response.content)) as archive:
            dictionary=json.loads(archive.read('field-dictionary.json'))
            self.assertEqual(next(field for field in dictionary if field['name']=='value')['unit'],'单位 B')
            records=[json.loads(line) for line in archive.read('data.jsonl').splitlines()]
            self.assertIn({'cohort':'B','value':1},records)

    def test_quality_checks_unknown_reference_group_coverage_and_split_overlap(self):
        names=['device','observed','value','split','target','asset_hash']
        types=['string','string','number','string','string','string']
        fields={name:{'type':kind} for name,kind in zip(names,types)}
        result={'columns':names,'rows':[
            ['A','2026-01-01T00:00:00',1.0,'train','normal','a'*64],
            ['A','2026-01-01T00:01:00',None,'test','fault','truncated'],
            ['B','2026-01-01T00:00:00',3.0,'test',None,'b'*64],
        ]}
        spec=quality.parse_spec({'purpose':'evaluation','modality':'mixed','grain':'设备观测',
            'required':['value'],'entity':['device'],'split':['split'],'label':['target'],
            'group':['device'],'expected':['A','B','C'],'checks':[{'op':'format','field':'asset_hash','format':'hash'}]},fields)
        report=quality.assess(result,fields,spec)
        rows={item['title']:item for item in report['checks']}
        self.assertEqual(rows['按对象检查跨集合重叠']['failed'],1)
        self.assertEqual(rows['已登记类别覆盖']['failed'],1)
        self.assertEqual(rows['asset_hash · 格式校验']['failed'],1)
        self.assertEqual(rows['参考值一致性']['status'],'unverified')
        self.assertEqual(rows['素材内容或标注质量']['status'],'unverified')
        empty=quality.assess({'columns':names,'rows':[]},fields,spec)
        self.assertEqual(empty['rows'],0)
        self.assertEqual(next(item for item in empty['checks'] if item['title']=='完全重复行')['status'],'unverified')

    def test_short_gap_interpolation_keeps_series_boundaries_and_unbounded_gaps(self):
        indexed=list(enumerate([
            ['A','2026-01-01T00:00:00',10.0],['A','2026-01-01T00:01:00',None],
            ['A','2026-01-01T00:02:00',20.0],['A','2026-01-01T00:20:00',None],
            ['B','2026-01-01T00:01:00',None],['B','2026-01-01T00:02:00',50.0],
        ]))
        slots={'series':0,'time':1,'value':2}
        spec={'time':['time'],'entity':['series']}
        action={'field':'value','max_seconds':180}
        self.assertEqual(list(_interpolation(indexed,slots,spec,action)),
                         [(1,2,15.0,'短时缺口线性插值')])
        indexed[0][1][1]+='Z'
        self.assertEqual(list(_interpolation(indexed,slots,spec,action)),[])
