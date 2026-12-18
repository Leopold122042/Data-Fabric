import json
import ssl
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from management.intake.ollama import IntakeLLM
from management.intake.semantic_query import interpret
from management.intake.skills import built_in


class OllamaPromptContextTest(unittest.TestCase):
    def test_large_catalog_sends_relevant_fields_and_retries_smaller(self):
        catalog = [{
            'name': f'archive_{i}', 'label': '归档', 'source': 'archive',
            'fields': [{'name': f'field_{j}', 'label': '历史业务备注',
                        'definition': '过往业务活动的详细附加说明。' * 40} for j in range(16)],
        } for i in range(85)]
        catalog.append({'name': 'actual_vitals', 'label': '就诊体征', 'source': 'iot', 'connected': True, 'fields': [
            {'name': 'temp', 'label': '测得温度', 'aliases': ['体温']},
            {'name': 'recorded_on', 'label': '测量日期', 'type': 'date'},
        ]})
        question = '绘制体温分布，按测量日期筛选'
        confirmed = [{'question': '哪个时间范围？', 'answer': '仅查询 2026 年 1 月'}]
        payloads = []

        def response(request, **kwargs):
            payloads.append(json.loads(request.data))
            if len(payloads) == 1:
                raise HTTPError(request.full_url, 400, 'Bad Request', None, BytesIO(
                    b'{"error":"the prompt is longer than the context length currently available to the model"}'))
            message = {'content': json.dumps({'entity': 'actual_vitals'})}
            return BytesIO(json.dumps({'message': message}).encode('utf-8'))

        client = IntakeLLM(provider='ollama', base_url='http://127.0.0.1:11434', model='fixture')
        with patch('management.intake.ollama.urllib.request.urlopen', side_effect=response):
            result = interpret(question, catalog, client=client, clarifications=confirmed,
                               force_route='query', skill=built_in('scientific-visualization'))

        self.assertEqual(result['entity'], 'actual_vitals')
        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0]['format'], payloads[1]['format'])
        self.assertNotIn('delivery_summary', payloads[0]['format']['properties'])
        for payload in payloads:
            user = json.loads(payload['messages'][-1]['content'])
            self.assertEqual(user['request'], question)
            self.assertEqual(user['clarifications'], confirmed)
            self.assertIn('workflow', user)
            fields = {field['ref'] for table in user['catalog'] for field in table['fields']}
            self.assertIn('actual_vitals.temp', fields)
            self.assertIn('actual_vitals.recorded_on', fields)
            limit = (payload['options']['num_ctx'] - payload['options']['num_predict']) * 3
            self.assertLess(sum(len(m['content'].encode('utf-8')) for m in payload['messages']), limit)
        self.assertLess(len(payloads[1]['messages'][-1]['content']), len(payloads[0]['messages'][-1]['content']))


class QwenPromptContextTest(unittest.TestCase):
    def test_qwen_forwards_explicit_non_reasoning_mode(self):
        payloads = []

        def response(request, **kwargs):
            payloads.append(json.loads(request.data))
            return BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')

        with patch.dict('os.environ', {'MEDFABRIC_OPENAI_API_KEY':'fixture'}):
            client = IntakeLLM(provider='qwen', base_url='http://127.0.0.1:8080/v1', model='fixture')
            with patch('management.intake.ollama.urllib.request.urlopen', side_effect=response):
                client.complete_json([], options={'think':False,'num_predict':1500})
                client.complete_json([])
        self.assertEqual(payloads[0]['chat_template_kwargs'], {'enable_thinking':False})
        self.assertEqual(payloads[0]['max_tokens'], 1500)
        self.assertNotIn('chat_template_kwargs', payloads[1])


class DeepSeekTransportTest(unittest.TestCase):
    def test_retry_after_tls_eof(self):
        with patch.dict('os.environ', {'MEDFABRIC_DEEPSEEK_API_KEY': 'fixture',
                                       'MEDFABRIC_DEEPSEEK_DIRECT': '0'}):
            client = IntakeLLM(provider='deepseek', base_url='https://example.test', model='fixture')
            disconnected = URLError(ssl.SSLEOFError(8, 'UNEXPECTED_EOF_WHILE_READING'))
            reply = BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
            with patch('urllib.request.urlopen', side_effect=[disconnected, reply]) as send:
                self.assertEqual(client.complete_json([]), {})
                self.assertEqual(send.call_count, 2)
                self.assertIs(send.call_args_list[0].args[0], send.call_args_list[1].args[0])

    def test_direct_request_keeps_http_errors_and_uses_no_system_proxy(self):
        with patch.dict('os.environ', {'MEDFABRIC_DEEPSEEK_API_KEY': 'fixture',
                                       'MEDFABRIC_DEEPSEEK_DIRECT': '1'}):
            client = IntakeLLM(provider='deepseek', base_url='https://example.test', model='fixture')
            rejected = HTTPError('https://example.test', 401, 'Unauthorized', {}, BytesIO(b'{}'))
            with patch('urllib.request.build_opener') as build:
                opener = build.return_value
                opener.open.side_effect = rejected
                from management.store import DomainError
                with self.assertRaisesRegex(DomainError, 'HTTP 401'):
                    client.complete_json([])
                self.assertEqual(build.call_args.args[0].proxies, {})
                opener.open.assert_called_once()
