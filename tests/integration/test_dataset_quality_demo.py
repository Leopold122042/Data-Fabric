from unittest import TestCase

from platform_core.dataset_quality_demo import SERVICE_ID, retire_dataset_quality_demo
from tests.integration import test_portal


class DatasetQualityDemoTest(TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown

    def test_retirement_preserves_the_registered_version_without_reseeding(self):
        store=self.m.store
        retire_dataset_quality_demo(self.runtime)
        self.assertIsNone(store.get('service',SERVICE_ID))
        old=store.save('service',SERVICE_ID,{'name':'高质量数据集构建演示','lifecycle':'published',
                       'provider':'demo-platform','dataset_definition':{'fixture':True}})
        retire_dataset_quality_demo(self.runtime)
        retired=store.require('service',SERVICE_ID)
        self.assertEqual(retired['lifecycle'],'retired')
        retire_dataset_quality_demo(self.runtime)
        self.assertEqual(store.require('service',SERVICE_ID),retired)
        self.assertEqual(store.require('service',SERVICE_ID,old['version']),old)
        response=self.client.get('/api/portal/services',headers={'X-Demo-Role':'platform'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn(SERVICE_ID,{item['id'] for item in response.json()['services']})
