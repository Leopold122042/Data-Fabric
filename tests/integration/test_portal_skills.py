"""Exercise Skill selection, versioning and authorized outputs through portal routes."""
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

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

    def submit(self,selection,*,intent=None,trial=False,text=None,auto_execute=False):
        body = {'text':text or self.text,'skill':selection,'skill_trial':trial,'auto_execute':auto_execute}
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

    def test_automatic_research_visualization_waits_for_confirmation(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES (?,?,'2026-01-05')",[('A',2)]*2+[('B',4)]*4)
        self.assertEqual([item['id'] for item in self.get('/skills')['skills']],
                         ['analysis-flow','dataset-quality','data-quality','scientific-visualization','xlsx'])
        intent = {'entity':'observations','selection':'analysis','summary':'按组统计',
                  'outputs':[],'filters':[],'order_by':[],'limit':200,'questions':[],
                  'analysis':{'groups':['observations.cohort'],'measures':[{'op':'avg','field':'observations.value'}]},
                  'delivery_summary':{'groups':['observations.cohort']}}
        with patch('management.intake.ollama.IntakeLLM.complete_json',return_value={'id':'scientific-visualization'}) as model:
            flow = self.submit('auto',intent=intent,auto_execute=True)
        model.assert_called_once()
        self.assertEqual(flow['skill']['id'],'scientific-visualization')
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',flow)
        result = self.execute(flow)
        self.assertEqual(result['result']['rows'],[['A',5,2],['B',5,4]])
        chart = next(item for item in result['skill_report']['charts'] if item['column']=='metric_1')
        self.assertEqual([bucket['count'] for bucket in chart['bins']],[2,4])

    def test_skillhub_dashboard_download_and_qr_follow_delivery_permissions(self):
        from fastapi.testclient import TestClient
        from management.intake import skillhub
        from management.intake.skills import control_root

        skill_id = 'data-visualization'
        root = control_root(self.m.store)
        data = BytesIO()
        with ZipFile(data, 'w') as archive:
            archive.writestr('SKILL.md', '# Dashboard fixture')
            archive.writestr('assets/chart.umd.min.js', 'class Chart {}')
        archive = skillhub.archive_path(root, skill_id)
        archive.parent.mkdir()
        archive.write_bytes(data.getvalue())
        namespace, _ = skillhub.PACKAGES[skill_id]
        with patch.dict(skillhub.PACKAGES, {skill_id:(namespace, sha256(data.getvalue()).hexdigest())}):
            item, = [item for item in self.get('/skills')['skills'] if item['id']==skill_id]
            self.assertEqual(item['source'], {'coordinate':f'@{namespace}/{skill_id}', 'version':'1.0.0'})
            with closing(sqlite3.connect(self.data/'his.db')) as db:
                db.executemany('INSERT INTO observations VALUES (?, ?, ?)', [('</script><script>bad()</script>', 8, '2026-01-06')]*5)
                db.commit()
            intent = {'entity':'observations','selection':'analysis','summary':'按组统计',
                      'outputs':[],'filters':[],'order_by':[],'limit':20,'questions':[],
                      'analysis':{'groups':['observations.cohort'],'measures':[{'op':'avg','field':'observations.value'}]}}
            flow = self.submit(skill_id, intent=intent, auto_execute=True)
            self.assertEqual(flow['state'], 'waiting_manual_spec_confirmation')
            delivery = self.execute(flow)
            self.assertEqual(delivery['skill_report']['charts'][0]['kind'], 'grouped')
            url = ROOT+'/queries/'+flow['id']
            download = self.client.get(url+'/download',headers=PLATFORM,
                                       params={'delivery_id':delivery['delivery_id'],'file_format':'html'})
            self.assertEqual(download.status_code,200,download.text[:300])
            self.assertIn('attachment;', download.headers['content-disposition'])
            self.assertIn('default-src', download.headers['content-security-policy'])
            self.assertNotIn('</script><script>bad()', download.text)
            self.assertIn(r'\u003c/script>', download.text)
            accounts = self.app.state.accounts
            accounts.register_account('demo-platform','Fixture-SkillHub!','SkillHub owner')
            accounts.update_account('demo-platform',level=5)
            token,_ = accounts.authenticate('demo-platform','Fixture-SkillHub!')
            with (TestClient(self.app,client=('127.0.0.1',20001),cookies={'mf_session':token}) as owner,
                  TestClient(self.app,client=('192.168.1.24',20002)) as guest):
                link = owner.post(url+'/download-link',json={'delivery_id':delivery['delivery_id'],'file_format':'html'})
                self.assertEqual(link.status_code,200,link.text)
                self.assertTrue(link.json()['requires_login'])
                target = link.json()['url']
                self.assertEqual(guest.get(target,follow_redirects=False).status_code,303)
                scanned = owner.get(target)
                self.assertEqual(scanned.status_code,200,scanned.text[:300])
                self.assertEqual(scanned.content,download.content)

    def test_combined_task_uses_deduplicated_detail_for_summary_and_workbook(self):
        with closing(sqlite3.connect(self.data/'his.db')) as con:
            con.execute("INSERT INTO observations VALUES ('A',1,'2026-01-01')")
            con.commit()
        intent = {'entity':'observations','selection':'records','summary':'按组统计并交付明细',
                  'outputs':['observations.cohort','observations.value'],'order_by':[],'limit':200,'questions':[],
                  'filters':[{'field':'observations.cohort','op':'=','value':'A'}],
                  'delivery_summary':{'groups':['observations.cohort']}}
        flow = self.submit('xlsx',intent=intent,text='查询 A 组，返回组别和数值，整行去重后按组计数并导出完整明细')
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation',flow.get('query_error'))
        self.assertTrue(flow['professional_preview']['distinct'])
        self.assertEqual(flow['skill_summary'],{'groups':['cohort'],'distinct_field':None})
        result = self.execute(flow)
        self.assertCountEqual(result['result']['rows'],[['A',1],['A',2],['A',3]])
        self.assertEqual(result['skill_summary']['rows'],[])
        report = result['skill_report']
        value = next(field for field in report['profile'] if field['column']=='value')
        self.assertEqual((value['missing'],value['distinct'],value['min'],value['max']),(0,3,1,3))
        self.assertFalse(report['charts'])
        url = ROOT+'/queries/'+flow['id']+'/download'
        response = self.client.get(url,params={'delivery_id':result['delivery_id']},headers=PLATFORM)
        self.assertEqual(response.status_code,200)
        workbook = load_workbook(BytesIO(response.content))
        self.assertEqual(len(list(workbook['分组汇总'].values)),2)
        self.assertFalse(workbook['数值分布']._charts)
        self.assertEqual(workbook['数据体检']['B3'].value,0)
        self.assertIn(('Skill 版本',1),list(workbook['取数说明'].values))
        workbook.close()

    def test_selected_service_can_use_skill_and_download_authorized_report(self):
        from fastapi.testclient import TestClient
        from management.catalog.openalex import SEARCH

        works = [{'id':'https://openalex.org/W101','display_name':'Publication fixture',
                  'publication_year':2026,'publication_date':'2026-02-01','cited_by_count':7}]
        with patch.object(self.runtime.openalex, '_request_page', return_value={'results': works}):
            self.runtime.openalex.refresh()
        intent = {'summary':'查文献标题和引用次数','operation':'services','questions':[],
                  'service_steps':[{'id':'search','service_id':SEARCH,'arguments':[],
                                    'outputs':['title','cited_by_count']}]}
        with patch('management.intake.semantic_query.interpret', return_value=intent) as model:
            flow = self.post(ROOT+'/queries',{
                'text':'查 OpenAlex 文献标题和引用次数，生成 Excel 工作簿',
                'service_id':SEARCH,'skill':'xlsx','auto_execute':True,
            })['flow']
        self.assertEqual(model.call_args.kwargs['requested_service_id'],SEARCH)
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',flow)
        self.assertEqual(flow['requested_service_id'],SEARCH)
        self.assertEqual(set(flow['service_versions']),{SEARCH})
        self.assertEqual((flow['skill']['id'],flow['skill']['version']),('xlsx',1))

        delivery = self.execute(flow)
        self.assertEqual(delivery['result']['rows'],[['Publication fixture',7]])
        self.assertEqual(delivery['skill_report']['skill_version'],1)
        self.assertFalse(delivery['skill_report']['charts'])
        self.assertTrue(delivery['can_download'])
        self.assertTrue(delivery['can_qr_download'])
        self.assertFalse(delivery['can_share'])
        download = self.client.get(ROOT+'/queries/'+flow['id']+'/download', headers=PLATFORM,
                                   params={'delivery_id':delivery['delivery_id']})
        self.assertEqual(download.status_code,200,download.text if not download.is_success else '')
        with closing(load_workbook(BytesIO(download.content),read_only=True)) as workbook:
            self.assertIn('数据体检',workbook.sheetnames)
            self.assertIn(('Skill 版本',1),list(workbook['取数说明'].values))

        username, password = 'demo-platform', 'Fixture-Skill-Workbook!'
        accounts = self.app.state.accounts
        accounts.register_account(username,password,'Workbook test')
        accounts.update_account(username,level=5)
        token,_ = accounts.authenticate(username,password)
        owner = TestClient(self.app,client=('127.0.0.1',20001),cookies={'mf_session':token})
        guest = TestClient(self.app,client=('192.168.1.24',20002))
        self.addCleanup(owner.close)
        self.addCleanup(guest.close)
        link = owner.post(ROOT+'/queries/'+flow['id']+'/download-link',json={'delivery_id':delivery['delivery_id']})
        self.assertEqual(link.status_code,200,link.text)
        self.assertTrue(link.json()['requires_login'])
        target = link.json()['url']
        self.assertEqual(guest.get(target,follow_redirects=False).status_code,303)
        scanned = owner.get(target)
        self.assertEqual(scanned.status_code,200)
        with closing(load_workbook(BytesIO(scanned.content))) as workbook:
            self.assertEqual(list(workbook.active.values)[1],('Publication fixture',7))
            self.assertIn('数据体检',workbook.sheetnames)
            self.assertFalse(workbook['数值分布']._charts)
            self.assertIn(('Skill 版本',1),list(workbook['取数说明'].values))

    def test_old_skills_are_hidden_and_history_still_loads(self):
        from management.intake.skills import built_in
        from management.store import new_id

        for skill_id in ('catalog','join','statistics','trend','clean','export','imaging','impact'):
            response = self.client.post(ROOT+'/queries',json={'text':self.text,'skill':skill_id},headers=PLATFORM)
            self.assertEqual(response.status_code,422)
        self.assertFalse(self.m.store.list('intake_flow'))
        table = self.get('/catalog')['tables'][0]
        demand = self.m.intake.save({'title':self.text,'entry':'goal','portal_mode':'natural'},'demo-platform')
        flow = self.m.store.save('intake_flow',new_id('FLOW'),{
            'demand_id':demand['id'],'state':'metadata_completed','query_mode':'metadata_skill',
            'created_by':'demo-platform','skill':{**built_in('catalog'),'trial':False},
            'skill_metadata':{'selections':[{'table_id':table['id'],'fields':['cohort']}],'all':False},
        },0,'demo-platform','fixture')
        historical = self.get('/queries/'+flow['id'])['flow']
        self.assertEqual(historical['skill_result']['tables'][0]['fields'][0]['name'],'cohort')

    def test_profile_handles_missing_fields_and_respects_projection_level(self):
        from execution.skill_report import build_skill_report
        from management.intake.skills import built_in

        flow={'skill':built_in('data-quality')}
        result={'columns':['value','patient_id'],'rows':[[1,'A'],[None,'B'],[' ','C'],[4,'D']]}
        self.assertIsNone(build_skill_report(flow,result,{'level':1}))
        report=build_skill_report(flow,result,{'level':4})
        value, identifier = report['profile']
        self.assertEqual((value['missing'],value['numeric_count'],value['min'],value['max']),(2,2,1,4))
        self.assertIsNone(identifier['distinct'])
        self.assertIsNone(report['charts'])

    def test_data_profile_preserves_missing_and_duplicate_rows(self):
        with closing(sqlite3.connect(self.data/'his.db')) as con:
            con.executemany('INSERT INTO observations VALUES (?,?,?)',[
                ('A', None, '2026-01-06'), ('A', 1, '2026-01-07'),
            ])
            con.commit()
        intent = {'entity':'observations','selection':'records','summary':'A 组数值体检',
                  'outputs':['observations.value'],'order_by':[],'questions':[],'limit':20,
                  'filters':[{'field':'observations.cohort','op':'=','value':'A'}]}
        flow = self.submit('data-quality',intent=intent)
        self.assertFalse(flow['professional_preview'].get('distinct'))
        result = self.execute(flow)
        self.assertCountEqual(result['result']['rows'],[[1],[2],[3],[1],[None]])
        self.assertEqual(result['skill_report']['row_count'],5)
        self.assertEqual(result['skill_report']['profile'][0]['missing'],1)

    def test_published_revision_invalidates_unexecuted_flow(self):
        intent={'entity':'observations','selection':'records','summary':'A 组',
                'outputs':['observations.cohort'],'order_by':[],'questions':[],'limit':20,
                'filters':[{'field':'observations.cohort','op':'=','value':'A'}]}
        flow = self.submit('data-quality',intent=intent)
        payload = {'expected_version':0,'name':'清洗查询','description':'按规则清洗',
                   'instructions':'按确认规则比对完整输出'}
        self.post(ROOT+'/skills/data-quality/draft',payload)
        trial = self.submit('data-quality',trial=True,intent=intent)
        self.execute(trial)
        self.post(ROOT+'/skills/data-quality/publish',{'flow_id':trial['id'],'expected_version':1})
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
