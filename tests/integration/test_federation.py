from unittest.mock import patch
import unittest
import os
import statistics
from tests.integration import test_portal


class FederationTest(unittest.TestCase):
    post=test_portal.PortalTest.post
    tearDown=test_portal.PortalTest.tearDown

    def setUp(self):
        test_portal.PortalTest.setUp(self)
        env=patch.dict(os.environ,{'MEDFABRIC_FEDERATION_CONFIG':''})
        env.start()
        self.addCleanup(env.stop)
        self.base='/api/portal/federation/'

    def test_confirm_once(self):
        options=self.post(self.base+'options',{})
        self.assertTrue(options['demo'])
        preview=self.post(self.base+'preview',{'method':'regression'})
        params={'id':preview['id'],'confirmed':True}
        def attempt(body):
            return self.client.post(self.base+'run',json=body,headers={'X-Demo-Role':'platform'})
        self.assertEqual(attempt({'id':preview['id']}).status_code,422)
        metrics=self.post(self.base+'run',params)['metrics']
        self.assertEqual(metrics['有效行数'],100)
        self.assertEqual(metrics['X 均值'],50.5)
        xs=list(range(1,101))
        model=statistics.linear_regression(xs,[3*i+4+i%5-2 for i in xs])
        self.assertAlmostEqual(metrics['斜率'],model.slope)
        self.assertAlmostEqual(metrics['截距'],model.intercept)
        self.assertEqual(attempt(params).status_code,409)
        self.assertNotIn('vector',str(self.e.store.list('federation_job')))

    def test_no_partial_result(self):
        preview=self.post(self.base+'preview',{'method':'summary'})
        with patch('execution.federation.request_site',side_effect=TimeoutError()):
            r=self.client.post(self.base+'run',json={'id':preview['id'],'confirmed':True},
                               headers={'X-Demo-Role':'platform'})
        self.assertEqual(r.status_code,503)
        self.assertNotIn('metrics',r.json())
        self.assertEqual(self.e.store.require('federation_job',preview['id'])['state'],'failed')

    def test_mismatched_secrets(self):
        from execution.federation import combine
        from execution.federated_node import simulate
        import time
        task={'issued':int(time.time()),'nonce':'1'*64,'method':'summary','dataset':'demo-v1'}
        a=simulate(task,'A','ab'*32)
        b=simulate(task,'B','ab'*32)
        self.assertEqual(combine(task,{'A':a,'B':b})['有效行数'],100)
        with self.assertRaises(ValueError):
            combine(task,{'A':a,'B':simulate(task,'B','cd'*32)})
        with self.assertRaises(ValueError):
            combine(task,{'A':a,'B':{**b,'rows':[]}})
