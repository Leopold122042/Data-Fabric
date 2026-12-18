from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import unittest
from platform_core.safeguards import check_terms, journal, reconcile, RULE, INCIDENT
from platform_core.storage import DomainError
from tests.integration import test_cleaning_product

BASE='/api/portal/safeguards'
ADMIN={'X-Demo-Role':'platform'}
PROVIDER={'X-Demo-Role':'provider'}


class ProtectionTest(unittest.TestCase):
    setUp=test_cleaning_product.CleaningProductTest.setUp
    tearDown=test_cleaning_product.CleaningProductTest.tearDown
    post=test_cleaning_product.CleaningProductTest.post
    query=test_cleaning_product.CleaningProductTest.query

    def register(self):
        b=dict(source='his',version=0,op='propose',provider='demo-provider',edition='v1',
               subjects=['demo-platform'],purposes=['自主数据查询'],actions=['compute','detail'],
               minimum=1,expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
        with patch.object(self.runtime.account_store,'account',return_value={'id':'demo-provider'}):
            self.post(BASE,b)
        approval=dict(source='his',version=1,op='approve')
        self.assertEqual(self.client.post(BASE,headers=ADMIN,json=approval).status_code,403)
        self.post(BASE,approval,'provider')
        self.assertEqual(self.client.post(BASE,headers=PROVIDER,json=approval).status_code,409)

    def test_live_delivery(self):
        self.register()
        path,d=self.query("SELECT cohort,value FROM observations WHERE cohort='A' LIMIT 10")
        self.assertFalse(d['can_download'])
        self.assertEqual(d['grading']['terms']['purpose'],'自主数据查询')
        self.post(BASE,dict(source='his',version=2,op='revoke'),'provider')
        self.assertEqual(self.client.post(path+'/result',headers=ADMIN,json={}).status_code,403)
        dashboard=self.client.get(BASE,headers=ADMIN).json()
        self.assertEqual(dashboard['incidents'][0]['deliveries'],[d['delivery_id']])
        self.assertTrue(dashboard['valid'])
        self.assertNotIn('events',self.client.get(BASE,headers=PROVIDER).json())

    def test_queued_stop(self):
        self.register()
        flow=self.post('/api/portal/professional',dict(sql="SELECT cohort FROM observations WHERE cohort='A' LIMIT 10",confirmed=True,allow_missing=True))['flow']
        job=self.post('/api/portal/queries/'+flow['id']+'/execute',dict(confirmed=True,expected_version=flow['version']))['flow']['job_id']
        self.post(BASE,dict(source='his',version=2,op='revoke'),'provider')
        self.assertEqual(self.e.store.require('job',job)['state'],'cancelled')
        self.assertFalse(self.e.store.list('delivery'))

    def test_exercise(self):
        url=BASE+'/exercise'
        self.assertEqual(self.client.post(url,json={'op':'start'},headers=PROVIDER).status_code,403)
        data=self.post(url,{'op':'start'})
        self.assertEqual(len(data['rows']),2)
        self.assertNotIn('download',data['terms']['actions'])
        args={k:data[k] for k in ('id','token')}
        self.assertEqual(self.post(url,dict(args,op='use'))['rows'],data['rows'])
        decision=self.post(url,dict(args,op='revoke'))
        self.assertTrue(decision['blocked'])
        self.assertTrue(all(decision['receipts'].values()))
        self.assertEqual(data['control'],decision['control'])
        self.assertEqual(self.client.post(url,headers=ADMIN,json=dict(args,op='use')).status_code,403)
        self.assertFalse(self.e.store.list(RULE))
        self.assertNotIn(data['token'],str(journal(self.runtime)))

    def test_purpose_and_expiry(self):
        self.register()
        rule=self.e.store.require(RULE,'his')
        for actor,purpose,action in [('other','自主数据查询','compute'),('demo-platform','教学','compute'),
                                      ('demo-platform','自主数据查询','download')]:
            with self.assertRaises(DomainError):
                check_terms([rule],actor,purpose,{action})
        self.e.store.save(RULE,'his',dict(rule,expires='2020-01-01T00:00:00+00:00'),rule['version'])
        reconcile(self.runtime)
        self.assertEqual(self.e.store.require(RULE,'his')['state'],'expired')

    def test_running_stop_and_receipt(self):
        self.register()
        flow=self.post('/api/portal/professional',dict(sql="SELECT cohort FROM observations WHERE cohort='A' LIMIT 10",confirmed=True,allow_missing=True))['flow']
        jid=self.post('/api/portal/queries/'+flow['id']+'/execute',dict(confirmed=True,expected_version=flow['version']))['flow']['job_id']
        job=self.e.store.require('job',jid)
        job=self.e.update('job',job,dict(state='running'))
        self.post(BASE,dict(source='his',version=2,op='revoke'),'provider')
        self.assertEqual(self.e.store.require(INCIDENT,job['grant_id'])['state'],'pending')
        stopped=self.e.run(job)
        self.assertEqual(stopped['state'],'cancelled')
        reconcile(self.runtime)
        incident=self.e.store.require(INCIDENT,job['grant_id'])
        self.assertEqual(incident['state'],'contained')
        self.assertTrue(incident['jobs'][0]['receipt'])
        self.assertFalse(self.e.store.list('delivery'))

    def test_new_terms_block_existing_delivery(self):
        path,d=self.query("SELECT cohort,value FROM observations WHERE cohort='A' LIMIT 10")
        self.register()
        self.assertEqual(self.client.post(path+'/result',headers=ADMIN,json={}).status_code,403)
        self.assertIn(d['delivery_id'],self.e.store.list(INCIDENT)[0]['deliveries'])

    def test_multi_provider_and_journal(self):
        self.register()
        rule=self.e.store.require(RULE,'his')
        other=dict(rule,id='env',minimum=12,actions=['compute'])
        joint=check_terms([rule,other],'demo-platform','自主数据查询',{'compute'})
        self.assertEqual(joint['minimum'],12)
        self.assertEqual(joint['actions'],['compute'])
        with self.assertRaises(DomainError):
            check_terms([rule,other],'demo-platform','自主数据查询',{'compute','detail'})
        event=self.e.store.require('protection_event','1')
        self.e.store.save('protection_event','1',dict(event,actor='changed'),event['version'])
        self.assertFalse(journal(self.runtime)[1])


class NodeStopTest(unittest.TestCase):
    def test_stop_during_execution_and_replay(self):
        import tempfile,threading,sqlite3
        from concurrent.futures import ThreadPoolExecutor
        from execution.federated_node import dispatch
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            cfg=dict(audit=root+'/audit.db',source=root+'/input.db',site='A')
            Path(cfg['source']).touch()
            task=dict(nonce='f'*64,issued=1,method='summary')
            ready=threading.Event()
            def processing(db,task,site,key,stopped):
                ready.set()
                self.assertTrue(stopped.wait(3))
            with patch('execution.federated_node.calculate',processing), ThreadPoolExecutor() as pool:
                work=pool.submit(dispatch,cfg,None,task)
                self.assertTrue(ready.wait(2))
                self.assertTrue(dispatch(cfg,None,task,True)['stopped'])
                with self.assertRaises(ValueError):work.result()
            with self.assertRaises(sqlite3.IntegrityError):dispatch(cfg,None,task)
            early=dict(task,nonce='e'*64)
            self.assertTrue(dispatch(cfg,None,early,True)['stopped'])
            with self.assertRaises(sqlite3.IntegrityError):dispatch(cfg,None,early)

    def test_retry_only_missing_node(self):
        from execution.federation import stop_sites
        cfg=dict(dataset='d')
        job=dict(nonce='a'*64,method='summary')
        def received(site,cfg,task,secret,cancel):
            return dict(site=site,nonce=task['nonce'] if site=='A' else 'wrong',stopped=True)
        with patch('execution.federation.request_site',received):
            first=stop_sites(cfg,job,{})
        self.assertEqual(set(first),{'A'})
        with patch('execution.federation.request_site',return_value=dict(site='B',nonce=job['nonce'],stopped=True)) as send:
            second=stop_sites(cfg,job,first)
        self.assertEqual(send.call_count,1)
        self.assertEqual(set(second),{'A','B'})
