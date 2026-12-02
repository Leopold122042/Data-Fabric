"""Check candidate confirmation, editable drafts and delivered group columns."""

from io import BytesIO
from datetime import datetime
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from execution.service_tools import tool_descriptor
from management.catalog.openalex import STATS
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

    def propose(self, intent, *, distribution=None, gap='', name='观测分布'):
        proposal = {'name': name, 'description': name, 'reason': '使用已登记的观测记录。',
                    'tables': ['observations'], 'fields': ['observations.cohort', 'observations.value'],
                    'operation': 'query', 'intent': intent, 'steps': [], 'gap': gap, 'distribution': distribution}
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

    def test_click_executes_single_group_and_empty_result_with_stable_headers(self):
        for value, rows in (('A', [['A', 3]]), ('missing', [])):
            with self.subTest(value=value):
                intent = self.intent('analysis', [{'field': 'observations.cohort', 'op': '=', 'value': value}],
                                     analysis={'groups': ['observations.cohort'], 'measures': []})
                card = self.propose(intent, distribution={'groups': ['observations.cohort'], 'metrics': ['count']})
                self.assertEqual(card['status'], 'ready', card['gap'])
                self.assertEqual(card['plan']['outputs'], ['cohort', '基础记录数'])
                endpoint = f"{BASE}/{card['id']}/run"
                stale = self.client.post(endpoint, json={'expected_version': card['version']-1}, headers=PLATFORM)
                self.assertEqual(stale.status_code, 409, stale.text)
                denied = self.client.post(endpoint, json={'expected_version': card['version']},
                                          headers={'X-Demo-Role': 'requester'})
                self.assertEqual(denied.status_code, 403, denied.text)
                with patch('management.intake.semantic_query.interpret') as model:
                    flow = self.post(endpoint, {'expected_version': card['version']})['flow']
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
        self.assertIn('分组字段', scalar['gap'])
        intent = self.intent('analysis', [], analysis={'groups': ['observations.cohort'], 'measures': []})
        mismatched = self.propose(intent, distribution={'groups': ['observations.value'], 'metrics': ['count']})
        self.assertEqual(mismatched['status'], 'needs_context')
        self.assertIn('与执行方案不一致', mismatched['gap'])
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

    def test_draft_keeps_real_conditions_and_allows_changes_before_submission(self):
        conditions = [{'field': 'observations.cohort', 'op': '=', 'value': 'A'},
                      {'field': 'observations.value', 'op': '>=', 'value': '【输入数值】'}]
        intent = self.intent('records', conditions, outputs=['observations.cohort'])
        card = self.propose(intent, name='观测记录明细')
        self.assertEqual(card['status'], 'needs_context')
        draft = self.client.get(f"{BASE}/{card['id']}/draft", params={'expected_version': card['version']},
                                headers=PLATFORM).json()
        self.assertEqual(draft['outputs'], ['observations.cohort'])
        self.assertIn('已知筛选条件：observations.cohort = A', draft['text'])
        self.assertNotIn('【输入数值】', draft['text'])
        text = draft['text'].replace('输出字段：observations.cohort', '输出字段：observations.value')
        text += '\nobservations.value >= 2'
        intent = self.intent('records', [conditions[0], {**conditions[1], 'value': 2}],
                             outputs=['observations.value'])
        with patch('management.intake.semantic_query.interpret', return_value=intent):
            flow = self.post(QUERIES, {'text': text, 'candidate': {'id': card['id'], 'version': card['version']}})['flow']
        self.assertEqual(flow['candidate_query']['id'], card['id'])
        self.assertEqual(flow['state'], 'waiting_manual_spec_confirmation')
        flow = self.post(QUERIES+'/'+flow['id']+'/execute', {'confirmed': True, 'expected_version': flow['version']})['flow']
        result = self.result(flow)['result']
        self.assertEqual(result['columns'], ['value'])
        self.assertCountEqual(result['rows'], [[2], [3]])

    def test_inline_candidate_keeps_scope_with_visualization_skill(self):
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
        body = {'text': '观测分布', 'skill': 'scientific-visualization',
                'candidate': {'id': card['id'], 'version': card['version'],
                              'options': config['initial_values'], 'manual': False}}
        with patch('management.intake.semantic_query.interpret') as model:
            flow = self.post(QUERIES, body)['flow']
        model.assert_not_called()
        self.assertEqual(flow['state'], 'query_queued')
        self.assertTrue(flow['candidate_query']['fixed'])
        result = self.result(flow)
        self.assertEqual(result['result']['rows'], [['A',3]])
        self.assertEqual(result['skill_report']['charts'][0]['bins'], [{'label':'A','count':3}])

    def test_inline_options_complete_missing_filter_and_use_new_outputs(self):
        intent = self.intent('records', [{'field':'observations.value','op':'>=','value':'【值】'}],
                             outputs=['observations.cohort'])
        card = self.propose(intent, name='观测记录明细')
        draft = self.client.get(f"{BASE}/{card['id']}/draft",
                                params={'expected_version': card['version']},headers=PLATFORM).json()
        options = draft['composer']['initial_values']
        self.assertIsNone(options['filters'][0]['value'])
        body = {'text':'观测记录明细','candidate':{'id':card['id'],'version':card['version'],'options':options}}
        error = self.client.post(QUERIES,json=body,headers=PLATFORM)
        self.assertEqual(error.status_code,422)
        self.assertFalse(self.e.store.list('job'))
        options['filters'][0]['value'] = 3
        options['outputs'] = ['observations.value']
        flow = self.post(QUERIES,body)['flow']
        self.assertEqual(flow['state'],'query_queued')
        result = self.result(flow)['result']
        self.assertEqual(result['columns'],['value'])
        self.assertCountEqual(result['rows'],[[3],[4]])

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
