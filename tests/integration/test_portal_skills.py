"""Exercise Skill selection, versioning and authorized outputs through portal routes."""
import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook

from tests.integration import test_portal


ROOT = '/api/portal'
PLATFORM = {'X-Demo-Role':'platform'}
REQUESTER = {'X-Demo-Role':'requester'}


class PortalSkillsTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post

    text = '查询并核对数据'

    def get(self,url,headers=PLATFORM):
        response = self.client.get(ROOT+url, headers=headers)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def submit(self,selection,*,intent=None,trial=False,text=None):
        body = {'text':text or self.text,'skill':selection,'skill_trial':trial}
        if intent is None:
            return self.post(ROOT+'/queries',body)['flow']
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            return self.post(ROOT+'/queries',body)['flow']

    def execute(self,flow):
        url = ROOT+'/queries/'+flow['id']
        flow = self.post(url+'/execute',{'confirmed':True,'expected_version':flow['version']})['flow']
        job = self.e.run(self.e.store.require('job',flow['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.get('/queries/'+flow['id'])
        return self.post(url+'/result',{})

    def test_automatic_skill_runs_grouped_statistics(self):
        self.assertEqual(len(self.get('/skills')['skills']),8)
        intent = {'entity':'observations','selection':'analysis','summary':'按组统计',
                  'outputs':[],'filters':[],'order_by':[],'limit':200,'questions':[],
                  'analysis':{'groups':['observations.cohort'],'measures':[{'op':'avg','field':'observations.value'}]}}
        with patch('management.intake.ollama.IntakeLLM.complete_json',return_value={'id':'trend'}) as model:
            flow = self.submit('auto',intent=intent)
        model.assert_called_once()
        self.assertEqual(flow['skill']['id'],'trend')
        self.assertEqual(self.execute(flow)['result']['rows'],[['A',3,2],['B',1,4]])

    def test_combined_task_uses_deduplicated_detail_for_summary_and_workbook(self):
        with closing(sqlite3.connect(self.data/'his.db')) as con:
            con.execute("INSERT INTO observations VALUES ('A',1,'2026-01-01')")
            con.commit()
        intent = {'entity':'observations','selection':'records','summary':'按组统计并交付明细',
                  'outputs':['observations.cohort','observations.value'],'order_by':[],'limit':200,'questions':[],
                  'filters':[{'field':'observations.cohort','op':'=','value':'A'}],
                  'delivery_summary':{'groups':['observations.cohort']}}
        flow = self.submit('export',intent=intent,text='查询 A 组，返回组别和数值，整行去重后按组计数并导出完整明细')
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation',flow.get('query_error'))
        self.assertTrue(flow['professional_preview']['distinct'])
        self.assertEqual(flow['skill_summary'],{'groups':['cohort'],'distinct_field':None})
        result = self.execute(flow)
        self.assertCountEqual(result['result']['rows'],[['A',1],['A',2],['A',3]])
        self.assertEqual(result['skill_summary']['rows'],[['A',3]])
        url = ROOT+'/queries/'+flow['id']+'/download'
        response = self.client.get(url,params={'delivery_id':result['delivery_id']},headers=PLATFORM)
        self.assertEqual(response.status_code,200)
        workbook = load_workbook(BytesIO(response.content),read_only=True)
        self.assertEqual(list(workbook['分组汇总'].values)[2],('A',3))
        workbook.close()

    def test_metadata_trial_publication_and_scope(self):
        table = self.get('/catalog')['tables'][0]
        model = {'matches':[{'table_id':table['id'],'fields':['cohort']}],'all':False}
        draft_path = ROOT+'/skills/catalog/draft'
        payload = {'expected_version':0,'name':'字段与路径核对','description':'查目录',
                   'instructions':'匹配相关表和字段'}
        denied=self.client.post(draft_path,json=payload,headers=REQUESTER)
        self.assertEqual(denied.status_code,403)
        draft = self.post(draft_path,payload)['draft']
        self.assertEqual(draft['version'],2)
        self.assertEqual(self.get('/skills')['skills'][0]['version'],1)
        with patch('management.intake.ollama.IntakeLLM.complete_json',return_value=model):
            flow = self.submit('catalog',trial=True)
        self.assertEqual(flow['state'],'metadata_completed')
        self.assertNotIn('job_id',flow)
        self.assertEqual([f['name'] for f in flow['skill_result']['tables'][0]['fields']],['cohort'])
        published = self.post(ROOT+'/skills/catalog/publish',{'flow_id':flow['id'],'expected_version':1})
        self.assertEqual(published['published']['name'],payload['name'])
        self.assertEqual(self.get('/skills')['skills'][0]['version'],2)

    def test_impact_skill_follows_registered_dependencies(self):
        table = self.get('/catalog')['tables'][0]
        changed = next(f for f in table['fields'] if f['name']=='cohort')
        dependent = next(f for f in table['fields'] if f['name']=='value')
        self.m.store.save('relation','fixture-impact', {
            'source':changed['id'],'target':dependent['id'],'type':'depends_on',
        })
        detected = {'table_id':table['id'],'source_id':table['source'],'field_id':changed['id'],
                    'name':'cohort','kind':'type_changed'}
        model = {'matches':[{'table_id':table['id'],'fields':['cohort']}],'all':False}
        with patch('management.intake.ollama.IntakeLLM.complete_json',return_value=model), \
                patch.object(self.runtime.field_changes,'recent',return_value=[detected]):
            flow = self.submit('impact')
            changes = self.get('/queries/'+flow['id'])['flow']['skill_result']['changes']
        self.assertEqual(changes[0]['downstream'],[table['label']+' · '+dependent['label']])

    def test_published_revision_invalidates_unexecuted_flow(self):
        intent={'entity':'observations','selection':'records','summary':'A 组',
                'outputs':['observations.cohort'],'order_by':[],'questions':[],'limit':20,
                'filters':[{'field':'observations.cohort','op':'=','value':'A'}]}
        flow = self.submit('clean',intent=intent)
        payload = {'expected_version':0,'name':'清洗查询','description':'按规则清洗',
                   'instructions':'按确认规则比对完整输出'}
        self.post(ROOT+'/skills/clean/draft',payload)
        trial = self.submit('clean',trial=True,intent=intent)
        self.execute(trial)
        self.post(ROOT+'/skills/clean/publish',{'flow_id':trial['id'],'expected_version':1})
        changed = self.get('/queries/'+flow['id'])['flow']
        self.assertEqual(changed['state'],'attention')
        response = self.client.post(ROOT+'/queries/'+flow['id']+'/execute',
            json={'confirmed':True,'expected_version':flow['version']},headers=PLATFORM)
        self.assertEqual(response.status_code,409)
        self.assertIn('Skill 版本已变化',response.json()['error'])

    def test_unavailable_or_unknown_model_skill_is_rejected(self):
        with patch('management.intake.ollama.IntakeLLM.complete_json',return_value={'id':'arbitrary'}):
            response=self.client.post(ROOT+'/queries',json={'text':self.text,'skill':'auto'},headers=PLATFORM)
        self.assertEqual(response.status_code,502)
        self.assertFalse(self.m.store.list('intake_flow'))
