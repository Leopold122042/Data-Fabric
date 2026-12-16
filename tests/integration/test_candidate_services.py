"""Check candidate confirmation, editable drafts and delivered group columns."""

from io import BytesIO
from datetime import datetime
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from execution.service_tools import tool_descriptor
from management.catalog.openalex import DETAIL, STATS
from management.services.discovery import TZ, DiscoveryCatalog, _proposal_shape, candidate_id
from platform_core.storage import DomainError
from tests.integration import test_portal


BASE = '/api/portal/service-discovery'
QUERIES = '/api/portal/queries'
PLATFORM = {'X-Demo-Role': 'platform'}


class CandidateServicesTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post

    def propose(self, intent, *, distribution=None, gap='', name='观测分布', example=None):
        proposal = {'name': name, 'description': name, 'reason': '使用已登记的观测记录。',
                    'tables': ['observations'], 'fields': ['observations.cohort', 'observations.value'],
                    'operation': 'query', 'intent': intent, 'steps': [], 'gap': gap, 'distribution': distribution}
        if example:
            proposal.update(operation='recommendation',description=example)
        worker = self.runtime.service_discovery
        snapshot = DiscoveryCatalog(self.runtime)
        scope = {oid for oid, table in snapshot.tables.items() if table['name'] == 'observations'}
        worker.queue('demo-platform')
        claim = worker._claim(datetime.now(TZ))
        worker._record_batch(claim, sorted(scope), snapshot, snapshot.signatures, scope, [], [proposal])
        worker._save({**worker._state(), 'token': None, 'lease_until': ''})
        cards = self.client.get(BASE, headers=PLATFORM).json()['candidates']
        return next(card for card in cards if card['id'] == candidate_id(proposal))

    def intent(self, selection, filters, **extra):
        return {'entity': 'observations', 'summary': '核对观测记录', 'selection': selection,
                'outputs': [], 'filters': filters, 'order_by': [], 'limit': 200, 'questions': [], **extra}

    def result(self, flow):
        job = self.e.run(self.e.store.require('job', flow['job_id']))
        self.assertEqual(job['state'], 'success', job.get('error'))
        url = QUERIES+'/'+flow['id']
        self.client.get(url, headers=PLATFORM)
        return self.post(url+'/result', {})

    def confirm(self, flow):
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',flow)
        self.assertFalse(self.e.store.list('job'))
        return self.post(f"{QUERIES}/{flow['id']}/execute",
                         {'expected_version':flow['version'],'confirmed':True})['flow']

    def test_summary_permission_only_after_computation(self):
        import sqlite3
        from contextlib import closing
        from tests.integration.test_resource_permissions import PermissionsTest
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')", [(5,)]*15)
        member,user=PermissionsTest.login(self,2)
        root='/api/portal/permissions/'
        base='/api/portal/data-access/'
        field=next(f for f in self.post(base+'center',{})['fields'] if f['meta']['field']=='cohort')
        self.post(base+'change',dict(id=field['id'],level=4,version=field['version'],note='test'))
        self.post(root+'rule',dict(resource='source:his',subject='user:'+user['id'],
                  mode='allow',actions=['discover','overview','sandbox'],reason='受控计算'))
        intent=self.intent('analysis',[{'field':'observations.cohort','op':'=','value':'A'}],
                           analysis={'groups':['observations.cohort'],'measures':[]})
        card=self.propose(intent,distribution={'groups':['observations.cohort'],'metrics':['count']})
        item=next(c for c in member.get(BASE).json()['candidates'] if c['id']==card['id'])
        self.assertEqual(item['status'],'ready',item['gap'])
        self.assertNotIn('permission_request',item)
        def post(path,**body):
            res=member.post(path,json=body)
            self.assertEqual(res.status_code,200,res.text[:300])
            return res.json()
        flow=post(BASE+'/'+card['id']+'/run',expected_version=card['version'],confirmed=True)['flow']
        self.assertEqual(self.e.run(self.e.store.require('job',flow['job_id']))['state'],'success')
        path=QUERIES+'/'+flow['id']
        member.get(path)
        d=post(path+'/result')
        self.assertEqual(d['result']['rows'],[])
        choices=d['overview']['access']['choices']
        self.assertEqual([v['action'] for v in choices],['summary'],d['grading'])
        args=dict(flow=flow['id'],resources=choices[0]['resources'],actions=['discover','overview','summary'],reason='仅查看统计')
        oid=post(root+'apply',**args)['id']
        self.assertEqual(post(root+'apply',**args)['id'],oid)
        self.assertTrue(post(path+'/result')['overview']['access']['choices'][0]['pending'])
        req=next(q for q in post(root+'mine')['requests'] if q['id']==oid)
        self.post(root+'review',dict(id=oid,version=req['version'],approve=True,resources=args['resources'],
                                     actions=args['actions'],reason='同意汇总'))
        released=post(path+'/result')
        self.assertEqual(released['delivery_id'],d['delivery_id'])
        self.assertEqual(released['result']['rows'],[['A',18]])

        self.assertFalse(released['can_download'])
        needs=post(path+'/permission-needs',delivery_id=released['delivery_id'])
        self.assertEqual(list(needs['goals']['product']['missing'].values())[0],['product'])
        self.assertEqual(list(needs['goals']['qr']['missing'].values())[0],['product','qr'])
        def repeat():
            other=post(BASE+'/'+card['id']+'/run',expected_version=card['version'],confirmed=True)['flow']
            self.assertEqual(self.e.run(self.e.store.require('job',other['job_id']))['state'],'success')
            member.get(QUERIES+'/'+other['id'])
            return other['id']
        second=repeat()
        self.assertFalse(post(QUERIES+'/'+second+'/result')['result']['rows'])
        args['flow']=second
        req2=post(root+'apply',**args)
        preview=self.post(root+'preview',dict(id=req2['id'],version=1,scope='service'))
        self.assertEqual(preview['options'],['query','service','resource'])
        self.assertNotIn('summary',preview['matrix'][0]['before'])
        self.assertIn('summary',preview['matrix'][0]['after'])
        self.assertNotIn('product',preview['matrix'][0]['after'])
        self.post(root+'review',dict(id=req2['id'],version=1,approve=True,scope='service',
                 binding=preview['binding'],resources=args['resources'],actions=args['actions'],reason='同服务授权'))
        third=repeat()
        self.assertEqual(post(QUERIES+'/'+third+'/result')['result']['rows'],[['A',18]])
        args.update(flow=third,actions=['discover','overview','product'])
        product=post(root+'apply',**args)
        preview=self.post(root+'preview',dict(id=product['id'],version=1))
        self.assertEqual(preview['scope'],'query')
        self.assertTrue(any(g['id']==req2['id'] for g in preview['existing']))
        self.assertIn('product',preview['matrix'][0]['after'])
        self.post(root+'review',dict(id=product['id'],version=1,approve=True,scope='query',
                  resources=args['resources'],actions=args['actions'],reason='下载本次汇总'))
        def download(fid):
            url=QUERIES+'/'+fid
            return member.get(url+'/download',params={'delivery_id':post(url+'/result')['delivery_id']}).status_code
        self.assertTrue(post(QUERIES+'/'+third+'/result')['can_download'])
        self.assertEqual(download(third),200)
        self.assertEqual(download(second),403)
        self.assertFalse(post(QUERIES+'/'+second+'/result')['can_download'])
        self.post(root+'revoke',dict(id=product['id'],version=2,reason='撤回下载'))
        self.assertFalse(post(QUERIES+'/'+third+'/result')['can_download'])
        self.assertEqual(download(third),403)
        self.post(root+'revoke',dict(id=req2['id'],version=2,reason='撤回服务'))
        self.assertFalse(post(QUERIES+'/'+third+'/result')['result']['rows'])
        self.assertEqual(post(path+'/result')['result']['rows'],[['A',18]])

    def test_compute_required_before_listing_as_ready(self):
        from tests.integration.test_resource_permissions import PermissionsTest
        intent=self.intent('analysis',[],analysis={'groups':['observations.cohort'],'measures':[]})
        card=self.propose(intent,distribution={'groups':['observations.cohort'],'metrics':['count']})
        admin,_=PermissionsTest.login(self,5)
        member,user=PermissionsTest.login(self,3)
        root='/api/portal/permissions/'
        entries=admin.post(root+'center',json={}).json()['resources']
        table=next(r['id'] for r in entries if r['kind']=='table')
        field=next(r['id'] for r in entries if r['kind']=='field' and 'cohort' in r['name'])
        def rule(key,mode,actions):
            res=admin.post(root+'rule',json=dict(resource=key,subject='user:'+user['id'],actions=actions,mode=mode,reason='test'))
            self.assertEqual(res.status_code,200,res.text)
        def status():
            return next(c for c in member.get(BASE).json()['candidates'] if c['id']==card['id'])
        rule(table,'allow',['discover','overview','compute'])
        self.assertEqual(status()['status'],'ready')
        rule(field,'deny',['compute'])
        restricted=status()
        self.assertEqual(restricted['status'],'restricted')
        self.assertIn(field,restricted['permission_request']['resources'])
        self.assertIn('compute',restricted['permission_request']['actions'])
        binding={'id':card['id'],'version':card['version']}
        body={**restricted['permission_request'],'candidate':binding,'reason':'申请计算'}
        req=member.post(root+'apply',json=body)
        self.assertEqual(req.status_code,200,req.text)
        again=member.post(root+'apply',json=body).json()
        self.assertEqual(again['id'],req.json()['id'])
        self.assertEqual(member.post(root+'mine',json={}).json()['requests'][0]['candidate'],binding)
        self.assertEqual(member.get(BASE+'/'+card['id']+'/draft?expected_version='+str(card['version'])).status_code,403)

    def test_click_executes_single_group_and_empty_result_with_stable_headers(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')",[(5,),(6,)])
        from tests.integration.test_resource_permissions import PermissionsTest
        member,user=PermissionsTest.login(self,1)
        self.post('/api/portal/permissions/rule',dict(resource='source:his',subject='user:'+user['id'],
                  mode='deny',actions=['compute'],reason='验证执行时复核'))
        for value, rows in (('A', [['A', 5]]), ('B', []), ('missing', [])):
            with self.subTest(value=value):
                intent = self.intent('analysis', [{'field': 'observations.cohort', 'op': '=', 'value': value}],
                                     analysis={'groups': ['observations.cohort'], 'measures': []})
                card = self.propose(intent, distribution={'groups': ['observations.cohort'], 'metrics': ['count']})
                self.assertEqual(card['status'], 'ready', card['gap'])
                self.assertEqual(card['plan']['outputs'], ['cohort', '基础记录数'])
                endpoint = f"{BASE}/{card['id']}/run"
                unconfirmed = self.client.post(endpoint,json={'expected_version':card['version']},headers=PLATFORM)
                self.assertEqual(unconfirmed.status_code,409)
                stale = self.client.post(endpoint, json={'expected_version': card['version']-1,'confirmed':True}, headers=PLATFORM)
                self.assertEqual(stale.status_code, 409, stale.text)
                denied = member.post(endpoint, json={'expected_version': card['version'],'confirmed':True})
                self.assertEqual(denied.status_code, 403, denied.text)
                with patch('management.intake.semantic_query.interpret') as model:
                    flow = self.post(endpoint, {'expected_version': card['version'],'confirmed':True})['flow']
                model.assert_not_called()
                self.assertEqual(flow['state'], 'query_queued')
                delivery = self.result(flow)
                self.assertEqual(delivery['result']['columns'], card['plan']['output_columns'])
                self.assertEqual(delivery['result']['rows'], rows)
                download = self.client.get(QUERIES+'/'+flow['id']+'/download', headers=PLATFORM,
                                           params={'delivery_id': delivery['delivery_id']})
                self.assertEqual(download.status_code, 200, download.text if not download.is_success else '')
                with BytesIO(download.content) as buffer:
                    workbook = load_workbook(buffer, read_only=True)
                    self.assertEqual(next(workbook.active.values), tuple(card['plan']['outputs']))
                    workbook.close()

    def test_distribution_must_match_real_grouping_and_metrics(self):
        scalar = self.propose(self.intent('count', []))
        self.assertEqual(scalar['status'], 'needs_context')
        self.assertEqual(scalar['mode'], 'recommendation')
        intent = self.intent('analysis', [], analysis={'groups': ['observations.cohort'], 'measures': []})
        mismatched = self.propose(intent, distribution={'groups': ['observations.value'], 'metrics': ['count']})
        self.assertEqual(mismatched['status'], 'needs_context')
        self.assertFalse(mismatched['plan'])
        self.assertFalse(self.e.store.list('job'))

    def test_module_distribution_validates_the_returned_columns(self):
        snapshot = DiscoveryCatalog(self.runtime)
        scope = {oid for oid, table in snapshot.tables.items() if table['name'] == 'observations'}
        tool = {**tool_descriptor(STATS), 'source_objects': sorted(scope), 'version': 1}
        step = {'id': 'years', 'service_id': STATS, 'arguments': [], 'outputs': ['work_count']}
        proposal = {'name': '年度论文数量分布', 'description': '按发表年份统计论文数量',
                    'operation': 'modules', 'fields': [], 'intent': None, 'steps': [step],
                    'distribution': {'groups': ['publication_year'], 'metrics': ['work_count']}}
        with self.assertRaisesRegex(DomainError, '分组字段和统计指标'):
            _proposal_shape(proposal, snapshot, scope, [tool])
        step['outputs'] = ['publication_year', 'work_count']
        checked = _proposal_shape(proposal, snapshot, scope, [tool])
        self.assertEqual(checked['output_columns'], step['outputs'])
        self.assertEqual(checked['groups'], [tool['column_labels']['publication_year']])

    def test_recommendation_has_no_hidden_filters_or_bound_outputs(self):
        conditions = [{'field': 'observations.cohort', 'op': '=', 'value': 'A'},
                      {'field': 'observations.value', 'op': '>=', 'value': '【输入数值】'}]
        intent = self.intent('records', conditions, outputs=['observations.cohort'])
        card = self.propose(intent, name='观测记录明细')
        self.assertEqual(card['status'], 'needs_context')
        draft = self.client.get(f"{BASE}/{card['id']}/draft", params={'expected_version': card['version']},
                                headers=PLATFORM).json()
        self.assertEqual(draft['mode'],'recommendation')
        self.assertNotIn('composer',draft)
        self.assertNotIn('outputs',draft)
        self.assertNotIn('observations.',draft['text'])
        self.assertTrue(draft['suggestions'])
        text = '查询观测值不低于2的B组记录，只返回观测值'
        intent = self.intent('records', [{**conditions[0],'value':'B'}, {**conditions[1], 'value': 2}],
                             outputs=['observations.value'])
        with patch('management.intake.semantic_query.interpret', return_value=intent) as model:
            flow = self.post(QUERIES, {'text': text, 'candidate': {'id': card['id'], 'version': card['version'],
                              'options':{'filters':conditions},'manual':True}})['flow']
        self.assertEqual(model.call_args.args[0],text)
        self.assertFalse(flow.get('candidate_query'))
        self.assertEqual(flow['state'], 'waiting_manual_spec_confirmation')
        flow = self.post(QUERIES+'/'+flow['id']+'/execute', {'confirmed': True, 'expected_version': flow['version']})['flow']
        result = self.result(flow)['result']
        self.assertEqual(result['columns'], ['value'])
        self.assertCountEqual(result['rows'], [[4]])

    def test_inline_candidate_keeps_scope_with_visualization_skill(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')",[(5,),(6,)])
        filters = [{'field': 'observations.cohort', 'op': '=', 'value': 'A'}]
        intent = self.intent('analysis', filters, analysis={'groups': ['observations.cohort'], 'measures': []})
        card = self.propose(intent, distribution={'groups': ['observations.cohort'], 'metrics': ['count']})
        url = f"{BASE}/{card['id']}/draft"
        draft = self.client.get(url, params={'expected_version': card['version']}, headers=PLATFORM).json()
        self.assertFalse(self.e.store.list('job'))
        config = draft['composer']
        self.assertEqual(config['initial_values']['filters'], filters)
        self.assertEqual(config['initial_values']['groups'], ['observations.cohort'])
        choices = {item['key']:item for item in config['template_fields']}
        self.assertIn('observations.cohort', {choice['value'] for choice in choices['groups']['choices']})
        body = {'text': '观测分布', 'skill': 'scientific-visualization', 'auto_execute':True,
                'candidate': {'id': card['id'], 'version': card['version'],
                              'options': config['initial_values'], 'manual': False}}
        with patch('management.intake.semantic_query.interpret') as model:
            flow = self.post(QUERIES, body)['flow']
        model.assert_not_called()
        self.assertTrue(flow['candidate_query']['fixed'])
        result = self.result(self.confirm(flow))
        self.assertEqual(result['result']['rows'], [['A',5]])
        self.assertEqual(result['skill_report']['charts'][0]['bins'], [{'label':'A','count':5}])

    def test_legacy_recommendation_is_only_a_prompt_and_can_change_source(self):
        from tests.integration.test_join_review import JoinReviewTest
        JoinReviewTest.catalog_source(self,'environment','weather',
            "CREATE TABLE weather(city TEXT, rain INT); INSERT INTO weather VALUES ('N',7);")
        intent = self.intent('records',[{'field':'observations.value','op':'>=','value':'【值】'}],
                             outputs=['observations.cohort'])
        card = self.propose(intent, name='观测记录明细')
        store=self.m.store
        row=store.require('service_candidate',card['id'])
        old={**row,'proposal':{**row['proposal'],'intent':intent,'operation':'query','gap':'缺少条件'}}
        legacy=store.save('service_candidate',row['id'],old,row['version'])
        draft=self.client.get(f"{BASE}/{row['id']}/draft",params={'expected_version':legacy['version']},
                              headers=PLATFORM).json()
        self.assertNotIn('composer',draft)
        self.assertEqual(draft['mode'],'recommendation')
        result=self.client.post(f"{BASE}/{row['id']}/run",headers=PLATFORM,
                                json={'confirmed':True,'expected_version':legacy['version']})
        self.assertEqual(result.status_code,409)
        changed=self.intent('records',[{'field':'weather.city','op':'=','value':'N'}],
                            entity='weather',outputs=['weather.rain'])
        with patch('management.intake.semantic_query.interpret',return_value=changed) as model:
            flow=self.post(QUERIES,{'text':'查询N市降雨量','candidate':
                    {'id':row['id'],'version':legacy['version'],'options':{}}})['flow']
        self.assertFalse(flow.get('candidate_query'))
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertFalse(self.e.store.list('job'))
        self.assertIn('weather',str(model.call_args))
        self.assertEqual(self.result(self.confirm(flow))['result']['rows'],[[7]])

    def test_model_recommendation_is_editable_without_execution_plan(self):
        example='不同观测组的测量值有什么变化？'
        card=self.propose(None,name='观测变化',example=example)
        self.assertEqual(card['mode'],'recommendation')
        url=f"{BASE}/{card['id']}/draft"
        draft=self.client.get(url,params={'expected_version':card['version']},headers=PLATFORM).json()
        self.assertEqual(draft['text'],example)
        self.assertEqual(set(draft),{'id','version','name','mode','text','suggestions'})
        self.assertEqual(self.client.get(url,params={'expected_version':0},headers=PLATFORM).status_code,409)
        self.assertFalse(self.e.store.list('job'))

    def test_trend_recommendation_drops_predefined_sort_and_metrics(self):
        intent=self.intent('analysis',[],order_by=[{'field':'observations.observed_at','direction':'asc'}],
            analysis={'groups':['observations.observed_at'],'measures':[{'op':'avg','field':'observations.value'}]})
        card=self.propose(intent,name='观测趋势分析')
        self.assertEqual(card['mode'],'recommendation')
        row=self.m.store.require('service_candidate',card['id'])
        self.assertIsNone(row['proposal']['intent'])
        self.assertFalse(row['plan'])
        draft=self.client.get(f"{BASE}/{card['id']}/draft",params={'expected_version':card['version']},
                              headers=PLATFORM).json()
        self.assertNotIn('排序',draft['text'])
        self.assertNotIn('composer',draft)
        with patch('management.intake.semantic_query.interpret',return_value=self.intent('count',[])) as model:
            flow=self.post(QUERIES,{'text':'改为统计观测记录数'})['flow']
        self.assertTrue(model.called)
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertFalse(self.e.store.list('job'))

    def test_existing_candidate_with_empty_options_is_rechecked(self):
        intent = self.intent('analysis', [], limit=None, cleaning=None,
                             analysis={'groups':['observations.cohort'],'measures':[]})
        card = self.propose(intent, distribution={'groups':['observations.cohort'],'metrics':['count']})
        self.assertEqual(card['status'],'ready')
        store = self.m.store
        row = store.require('service_candidate',card['id'])
        store.save('service_candidate',row['id'],{**row,'status':'needs_context','plan':{},
                   'gap':'请为每项清洗规则指定一个目录字段'},row['version'],'demo-platform')
        cards = self.client.get(BASE,headers=PLATFORM).json()['candidates']
        refreshed = next(item for item in cards if item['id']==row['id'])
        self.assertEqual(refreshed['status'],'ready')
        self.assertEqual(refreshed['gap'],'')

    def test_published_module_draft_is_available_when_model_discovery_failed(self):
        works = [{'id':'https://openalex.org/W101','display_name':'Publication fixture',
                  'publication_year':2026,'publication_date':'2026-02-01'}]
        with patch.object(self.runtime.openalex, '_request_page', return_value={'results': works}):
            self.runtime.openalex.refresh()
        worker = self.runtime.service_discovery
        worker._save({'phase':'failed','message':'候选发现未完成'})
        service_name = tool_descriptor(DETAIL)['name']
        with patch.object(worker, '_propose', side_effect=AssertionError('列表不能调用模型')):
            cards = self.client.get(BASE, headers=PLATFORM).json()['candidates']
            card, = [item for item in cards if item['name'] == service_name]
            repeat = self.client.get(BASE, headers=PLATFORM).json()['candidates']
        self.assertEqual(next(item for item in repeat if item['id'] == card['id'])['version'], card['version'])
        self.assertEqual(card['status'], 'needs_context')
        self.assertIn('DOI',card['reason'])
        draft = self.client.get(f"{BASE}/{card['id']}/draft", params={'expected_version':card['version']},
                                headers=PLATFORM).json()
        self.assertEqual(draft['mode'],'recommendation')
        self.assertNotIn('composer',draft)
        self.assertNotIn('steps',draft)
        self.assertFalse(self.e.store.list('job'))

    def test_free_text_cannot_discard_a_selected_filter(self):
        selected = {'field':'observations.cohort','op':'=','value':'A'}
        intent = self.intent('records',[selected],outputs=['observations.value'])
        card = self.propose(intent,name='观测记录明细')
        draft = self.client.get(f"{BASE}/{card['id']}/draft",
                                params={'expected_version':card['version']},headers=PLATFORM).json()
        different = {**intent,'filters':[{**selected,'value':'B'}]}
        body = {'text':'观测记录明细，增加补充说明','auto_execute':True,
                'candidate':{'id':card['id'],'version':card['version'],
                             'options':draft['composer']['initial_values'],'manual':True}}
        with patch('management.intake.semantic_query.interpret',return_value=different):
            flow = self.post(QUERIES,body)['flow']
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        blocked = self.client.post(QUERIES+'/'+flow['id']+'/execute',headers=PLATFORM,
                                   json={'confirmed':True,'expected_version':flow['version']})
        self.assertEqual(blocked.status_code,409)
        self.assertIn('输入框选定',blocked.text)
        self.assertFalse(self.e.store.list('job'))

    def test_reviewed_definition_pending_grade_allows_only_grouped_product(self):
        from tests.integration.test_resource_permissions import PermissionsTest
        from management.catalog.grading import refresh
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')",[(i,) for i in range(5,12)])
            db.execute("INSERT INTO observations VALUES ('C',1,'2026-01-05')")
        store=self.m.store
        field=next(f for f in refresh(store) if f['meta']['field']=='cohort')
        store.save('data_grade',field['id'],{**field,'level':4,'review':True},field['version'],'system','复核')
        member,user=PermissionsTest.login(self,4)
        intent=self.intent('analysis',[],analysis={'groups':['observations.cohort'],'measures':[]})
        card=self.propose(intent,distribution={'groups':['observations.cohort'],'metrics':['count']})
        current=next(c for c in member.get(BASE).json()['candidates'] if c['id']==card['id'])
        self.assertTrue(current['sandbox_only'])
        r=member.post(BASE+'/'+card['id']+'/run',json={'expected_version':card['version'],'confirmed':True})
        self.assertEqual(r.status_code,200,r.text[:180])
        flow=r.json()['flow']
        job=self.e.run(self.e.store.require('job',flow['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        path=QUERIES+'/'+flow['id']
        member.get(path)
        result=member.post(path+'/result',json={}).json()
        self.assertTrue(result['sandbox_result'])
        self.assertTrue(result['can_process'])
        options=member.post(path+'/analysis/options',json={'delivery_id':result['delivery_id']})
        self.assertEqual(options.status_code,200,options.text[:120])
        self.assertEqual(options.json()['rows'],1)
        self.assertEqual(result['result']['rows'],[['A',10]])
        self.assertFalse(result['can_download'])

    def test_unusable_fields_remove_dependencies_and_block_old_links(self):
        from tests.integration.test_resource_permissions import PermissionsTest
        member,user=PermissionsTest.login(self,4)
        card=self.propose(self.intent('analysis',[],analysis={'groups':['observations.cohort'],'measures':[]}),
                          distribution={'groups':['observations.cohort'],'metrics':['count']})
        catalog='/api/portal/catalog?include_relations=true'
        table=member.get(catalog).json()['tables'][0]
        fields={f['name']:f['id'] for f in table['fields']}
        path=BASE+'/'+card['id']+'/draft?expected_version='+str(card['version'])
        def deny(key):
            self.post('/api/portal/permissions/rule',dict(resource=key,subject='user:'+user['id'],
                mode='deny',actions=['overview'],reason='排除无使用权限的字段'))
        deny(fields['observed_at'])
        draft=member.get(path)
        self.assertEqual(draft.status_code,200,draft.text[:150])
        self.assertNotIn('observations.observed_at',draft.text)
        self.assertIn('observations.cohort',draft.text)
        deny(fields['cohort'])
        self.assertNotIn(card['id'],member.get(BASE).text)
        self.assertEqual(member.get(path).status_code,403)
        self.assertEqual([f['name'] for f in member.get(catalog).json()['tables'][0]['fields']],['value'])
        deny(fields['value'])
        self.assertEqual(member.get(catalog).json()['tables'],[])
        self.assertFalse(member.get('/api/portal/services').json()['capabilities'])


class DependencyChecks(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    propose = CandidateServicesTest.propose
    intent = CandidateServicesTest.intent

    def test_legacy_and_field_scope(self):
        from management.services.discovery import CANDIDATE
        card=self.propose(self.intent('analysis',[],analysis={'groups':['observations.cohort'],'measures':[]}))
        store=self.m.store
        snapshot=DiscoveryCatalog(self.runtime)
        row=store.require(CANDIDATE,card['id'])
        row.pop('dependency_key')
        row['signatures']={i:snapshot.pre_unit[i] for i in row['table_ids']}
        store.save(CANDIDATE,row['id'],row,row['version'])
        snapshot.migrate_candidates()
        migrated=store.require(CANDIDATE,row['id'])
        self.assertTrue(migrated['dependency_key'])
        def change(name,**values):
            field=next(x for x in store.list('field_definition') if x['name']==name)
            store.save('field_definition',field['id'],{**field,**values},field['version'])
        def status():
            return next(c['status'] for c in self.client.get(BASE,headers=PLATFORM).json()['candidates']
                        if c['id']==row['id'])
        self.assertEqual(status(),'ready')
        change('observed_at',unit='s')
        change('cohort',aliases=['组别'])
        self.assertEqual(status(),'ready')
        change('cohort',definition='字段业务含义变化')
        self.assertEqual(status(),'needs_review')
        self.assertEqual(self.client.get(BASE+'/'+row['id']+'/draft?expected_version='+str(migrated['version']),
                                        headers=PLATFORM).status_code,409)
