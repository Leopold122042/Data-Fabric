from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from management.catalog.field_library import FieldLibrary
from management.catalog.sources import SQLiteSource
from tests.integration import test_portal, test_portal_skills


ADMIN = {'X-Demo-Role':'platform'}
ROOT = '/api/portal/queries'


class QueryRevisionTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post
    get = test_portal_skills.PortalSkillsTest.get
    execute = test_portal_skills.PortalSkillsTest.execute

    def options(self, flow):
        response = self.client.get(f"{ROOT}/{flow['id']}/revision", headers=ADMIN)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def ask(self, text, intent, **inputs):
        with patch('management.intake.semantic_query.interpret', return_value=intent):
            flow = self.post(ROOT,{'text':text, **inputs})['flow']
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation',flow.get('query_error'))
        return flow

    def medical_fixture(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("""
                CREATE TABLE patient (patient_id TEXT PRIMARY KEY, name TEXT, gender TEXT);
                CREATE TABLE encounter (visit_no INTEGER PRIMARY KEY, person_key TEXT REFERENCES patient(patient_id), dept TEXT);
                CREATE TABLE unlinked (category TEXT);
                INSERT INTO patient VALUES ('P001','唐军','男'),('P002','唐军','女');
                INSERT INTO encounter VALUES (1,'P001','内科'),(2,'P002','外科');
            """)
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        labels={'name':'患者姓名','patient_id':'患者编号','gender':'性别','dept':'科室'}
        for field in library.items():
            if field['status']=='confirmed':
                continue
            obj=self.m.store.require('object',field['id'])
            self.m.catalog.annotate(field['id'],{'expected_version':obj['version'],'classification':'public'},'demo-platform')
            saved=library.save(field['id'],{'expected_version':field['version'],
                        'label':labels.get(obj['name'],obj['name']),'definition':'合成测试字段','basis':'Fixture'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'已核对'},
                         'demo-platform',confirm=True)

    def test_revised_name_query_matches_preview_and_forks_completed_delivery(self):
        self.medical_fixture()
        intent={'entity':'patient','summary':'查询唐军的性别和科室','outputs':['patient.gender','encounter.dept'],
                'filters':[{'field':'patient.patient_id','op':'=','value':'唐军'}],'order_by':[],'limit':20,'questions':[]}
        draft=self.ask('查询唐军的性别和科室',intent)
        model=self.options(draft)
        fields={field['table']+'.'+field['name']:field['id'] for field in model['fields']}
        self.assertEqual(model['filters'][0]['field'],fields['patient.name'])
        self.assertIn(fields['patient.patient_id'],model['outputs'])
        payload={'expected_version':model['version'],'filters':[
            {'field':fields['patient.name'],'op':'=','value':'唐军'},
            {'field':fields['encounter.dept'],'op':'=','value':'外科'}],
            'outputs':[fields['encounter.dept'],fields['patient.patient_id']],'groups':[],'measures':[]}
        path=ROOT+'/'+draft['id']
        unlinked={**payload,'outputs':[*payload['outputs'],fields['unlinked.category']]}
        refused=self.client.post(path+'/revision',json=unlinked,headers=ADMIN)
        self.assertEqual(refused.status_code,409)
        self.assertIn('已登记关联',refused.json()['error'])
        self.assertEqual(self.options(draft)['version'],payload['expected_version'])
        with patch('management.intake.semantic_query.interpret',side_effect=AssertionError('用户选择不交给模型')):
            revised=self.post(path+'/revision',payload)['flow']
        self.assertEqual(revised['id'],draft['id'])
        self.assertEqual(revised['state'],'waiting_manual_spec_confirmation')
        self.assertFalse(self.e.store.list('job'))
        self.assertEqual([field['name'] for field in revised['professional_preview']['output_fields']],['dept','patient_id'])
        stale=self.client.post(path+'/revision',json=payload,headers=ADMIN)
        self.assertEqual(stale.status_code,409)
        self.assertEqual(self.client.get(path+'/revision',headers={'X-Demo-Role':'requester'}).status_code,403)
        # This test checks detailed delivery. A role header alone cannot authorize L5 data.
        admin={'id':'demo-platform','role':'platform','level':5,'enabled':True}
        account=patch.object(self.runtime.account_store,'account',return_value=admin)
        account.start()
        self.addCleanup(account.stop)
        original=self.execute(revised)
        self.assertEqual(original['result']['rows'],[['外科','P002']])

        payload['expected_version']=self.options(revised)['version']
        payload['filters'][1]['value']='不存在的科室'
        next_flow=self.post(path+'/revision',payload)['flow']
        self.assertNotEqual(next_flow['id'],revised['id'])
        self.assertEqual(next_flow['manual_revision']['flow_id'],revised['id'])
        self.assertEqual(self.execute(next_flow)['result']['rows'],[])
        self.assertEqual(self.post(path+'/result',{})['delivery_id'],original['delivery_id'])

    def test_statistical_revision_checks_fields_and_delivers_selected_metrics(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES (?,?,'2026-01-05')",[('A',2.5)]*3+[('B',4)]*4)
        intent={'entity':'observations','selection':'analysis','summary':'按组汇总',
                'outputs':[],'filters':[],'order_by':[],'limit':20,'questions':[],
                'analysis':{'groups':['observations.cohort'],'measures':[]}}
        draft=self.ask('按组汇总',intent)
        model=self.options(draft)
        fields={field['name']:field['id'] for field in model['fields']}
        payload={'expected_version':model['version'],'filters':[
            {'field':fields['value'],'op':'between','value':['2','4']}],
            'outputs':[],'groups':[fields['cohort']],'measures':[{'field':fields['value'],'op':'avg'}]}
        path=ROOT+'/'+draft['id']+'/revision'
        invalid={**payload,'groups':['not-visible-field']}
        self.assertEqual(self.client.post(path,json=invalid,headers=ADMIN).status_code,403)
        invalid={**payload,'filters':[{'field':fields['value'],'op':'>','value':'无效数字'}]}
        self.assertEqual(self.client.post(path,json=invalid,headers=ADMIN).status_code,422)
        revision=self.post(path,payload)['flow']
        delivery=self.execute(revision)
        self.assertTrue(delivery['is_aggregate'])
        result=delivery['result']
        url=ROOT+'/'+revision['id']+'/analysis/'
        body={'delivery_id':delivery['delivery_id']}
        self.assertEqual(self.post(url+'options',body)['rows'],2)
        plan=self.post(url+'plan',{**body,'steps':[{'input':0,'op':'chart','fields':['cohort','count']}]})
        run=self.post(url+'run',{**body,**plan,'confirmed':True})
        self.assertEqual(run['records'][0]['preview'],result['rows'])
        row=next(f for f in self.post('/api/portal/data-access/center',{})['fields'] if f['meta']['field']=='value')
        self.post('/api/portal/data-access/change',{'id':row['id'],'level':5,'version':row['version'],'note':'受控汇总'})
        admin={'id':'demo-platform','role':'platform','level':5,'enabled':True}
        with patch.object(self.runtime.account_store,'account',return_value=admin), patch.object(self.app.state.identity,'principal',return_value=admin):
            self.assertEqual(self.client.post(url+'options',json=body,headers=ADMIN).status_code,409)
        self.assertEqual(self.client.post(url+'options',json=body,headers=ADMIN).status_code,409)
        self.assertEqual(result['columns'],['cohort','count','metric_1'])
        self.assertEqual(result['rows'],[['A',5,2.5],['B',5,4.0]])

    def test_registered_service_revision_uses_declared_parameters_and_outputs(self):
        from management.catalog.openalex import SEARCH

        works=[{'id':'https://openalex.org/W101','display_name':'Fixture work','publication_year':2026,
                'publication_date':'2026-02-01','cited_by_count':7}]
        with patch.object(self.runtime.openalex,'_request_page',return_value={'results':works}):
            self.runtime.openalex.refresh()
        intent={'summary':'查看文献标题','operation':'services','questions':[],
                'service_steps':[{'id':'search','service_id':SEARCH,'arguments':[],'outputs':['title']}]}
        draft=self.ask('查询文献标题',intent,service_id=SEARCH)
        editor=self.options(draft)
        self.assertEqual(editor['steps'][0]['outputs'],['title'])
        revision=self.post(ROOT+'/'+draft['id']+'/revision',{'expected_version':editor['version'],'steps':[
            {'id':'search','params':{'publication_year':2026},'outputs':['publication_year','cited_by_count']}]})['flow']
        self.assertEqual(revision['state'],'waiting_manual_spec_confirmation')
        result=self.execute(revision)['result']
        self.assertEqual(result['columns'],['publication_year','cited_by_count'])
        self.assertEqual(result['rows'],[[2026,7]])
