import unittest
import tempfile
from unittest.mock import patch
import pandas as pd
from fastapi.testclient import TestClient
from platform_core.bootstrap import create_app
from execution.composer import normalize,DomainError


class ComposerTest(unittest.TestCase):
    def test_no_legacy_fallback(self):
        from types import SimpleNamespace
        from api.composer import propose
        d=SimpleNamespace(tables={'t':dict(source='test',name='weather',fields={'temperature':{'access':'明细'}})})
        with patch('management.intake.ollama.IntakeLLM') as client:
            complete=client.return_value.complete_json
            complete.return_value={'ordinary':True}
            with self.assertRaises(DomainError):propose(d,'查询',[],'qwen')
            complete.return_value={'steps':[dict(id='1',op='read',table=0,fields=['temperature'])]}
            self.assertEqual(propose(d,'查询',[],'qwen')[0]['table'],'t')

    def test_branch_read_projection(self):
        from api.composer import align_reads
        from execution.composer import apply_step
        tables={'w':dict(source='demo',name='observations',fields=dict.fromkeys(['area','temp','humidity','other']))}
        steps=[dict(id='1',op='read',table='w',fields=['area','other','temp','unit','aqi_sim']),
               dict(id='2',op='aggregate',input='1',fields=['area'],metrics=[dict(op='rows',name='记录数')],deliver=True),
               dict(id='3',op='quality',input='1',fields=['temp','humidity'],deliver=True)]
        self.assertIsNone(align_reads(steps,tables))
        self.assertEqual(steps[0]['fields'],['area','temp','humidity'])
        normalized=normalize(steps)
        frame=pd.DataFrame(dict(area=['A','A','B'],temp=[20,None,18],humidity=[55,60,70]))
        for step in normalized[1:]:
            result=apply_step(step,[frame])
            self.assertEqual(len(result),2)
        steps[2]['fields'].append('missing')
        self.assertIn('missing',align_reads(steps,tables))

    def test_model_field_retry(self):
        from types import SimpleNamespace
        from api.composer import propose
        d=SimpleNamespace(tables={'t':dict(source='demo',name='orders',fields={'amount':{'access':'明细'}})})
        def draft(col):
            return {'steps':[dict(id='1',op='read',table=0,fields=[col],deliver=True)]}
        with patch('management.intake.ollama.IntakeLLM') as client:
            complete=client.return_value.complete_json
            complete.side_effect=[draft('bad'),draft('amount')]
            self.assertEqual(propose(d,'金额',[],'qwen')[0]['fields'],['amount'])
            complete.side_effect=[draft('bad'),draft('bad')]
            with self.assertRaisesRegex(DomainError,'orders.*bad'):propose(d,'金额',[],'qwen')
            self.assertEqual(complete.call_count,4)

    def test_bridge(self):
        from execution.composer import input_issues,bridge_inputs
        steps=[dict(id='1',op='read',table='image',fields=['patient_id']),
               dict(id='2',op='read',table='results',fields=['test_no']),
               dict(id='3',op='join',input='1',right='2',fields=['patient_id','patient_id'])]
        tables={'orders':dict(fields=['test_no','patient_id']),'results':dict(fields=['test_no'])}
        links=[(('results','test_no'),('orders','test_no'))]
        fixed=bridge_inputs(steps,links,tables)
        self.assertEqual(len(fixed),5)
        self.assertEqual(input_issues(normalize(fixed)),{})
        self.assertEqual(bridge_inputs(steps,[],tables),steps)

    def test_join_inputs(self):
        from execution.composer import input_issues
        issues=input_issues(normalize([
            dict(id='1',op='read',table='a',fields=['patient_id']),
            dict(id='2',op='read',table='b',fields=['test_no']),
            dict(id='3',op='join',input='1',right='2',fields=['patient_id','patient_id']),
            dict(id='4',op='select',input='3',fields=['age'])]))
        self.assertIn('步骤 2 没有提供关联字段 patient_id',issues['3'])
        self.assertIn('age',issues['4'])

    def test_dependencies(self):
        with self.assertRaises(DomainError):
            normalize([dict(id='2',op='report',input='1')])

    def test_parameters(self):
        from execution.composer import apply_step
        src=pd.DataFrame(dict(day=['2026-01-01','2026-01-02','2026-01-03'],x=[1,2,3]))
        other=pd.DataFrame(dict(y=[1,3],z=['a','b']))
        joined=apply_step(dict(op='join',method='left',fields=['x','y'],value=''),[src,other])
        self.assertEqual(len(joined),3)
        self.assertEqual(joined.z.isna().sum(),1)
        step=dict(op='future',method='linear',fields=['day','x'],value='14')
        result=apply_step(step,[src])
        self.assertEqual(len(result),14)
        self.assertAlmostEqual(result.iloc[-1,1],17)

    def test_plan_review(self):
        tmp=self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        app=create_app(tmp,start_runtime=False)
        rt=app.state.runtime
        s=rt.management.store
        s.save('source','demo_source',dict(connector='sqlite',name='测试'),0)
        rt.management.catalog.ingest('demo_source',{'tables':{'t':{'columns':['x','y']}}})
        a=app.state.accounts
        credentials=dict(username='flow_test',password='Example-test-12345')
        a.register_account(*credentials.values(),'tester')
        a.update_account('flow_test',level=5)
        c=self.enterContext(TestClient(app,client=('127.0.0.1',4050)))
        c.post('/api/auth/login',json=credentials)
        def post(action,**b):
            return c.post('/api/portal/resident/flow-'+action,json=b)
        tid=next(iter(post('catalog').json()['tables']))
        from api import protected_access as access
        steps=[dict(id='1',op='read',fields=['x','y'],table=tid,deliver=True)]
        with patch('management.catalog.products.assess',return_value=dict(code='special',allowed=False,message='专项审批')), patch('execution.composer.fetch_frame',return_value=pd.DataFrame({'x':[1],'y':[2]})):
            j=post('save',steps=steps,goal='科研').json()
            self.assertIn('blocked',j['bindings']['1'])
            body=dict(id=j['id'],version=j['version'],purpose='研究',channel='plan',key='*')
            r=post('request',**body).json()
            self.assertEqual(r['status'],'待审批')
            self.assertEqual(post('request',**body).json()['id'],r['id'])
            decision=dict(request=r['id'],version=r['version'],decision='已批准')
            with self.assertRaises(DomainError):access.decide(rt,dict(id='flow_test'),decision)
            admin=self.enterContext(TestClient(app,client=('127.0.0.1',4050)))
            a.register_account('reviewer',credentials['password'],'tester')
            a.update_account('reviewer',level=5)
            admin.post('/api/admin/auth/login',json=dict(credentials,username='reviewer'))
            base='/api/admin/data-access/'
            listed=admin.post(base+'center',json={}).json()['requests']
            self.assertEqual((listed[0]['status'],listed[0]['id']),('待复核',r['id']))
            self.assertEqual(c.post('/api/portal/data-access/list',json={}).json()['requests'][0]['id'],r['id'])
            approved=admin.post(base+'review',json=dict(id=r['id'],version=r['version'],approve=True,message='同意')).json()
            self.assertEqual(approved['status'],'已批准')
            updated=post('save',refresh_of=j['id'],version=j['version'],steps=steps,goal='科研').json()
            self.assertNotIn('blocked',updated['bindings']['1'])
            self.assertFalse(updated['bindings']['1']['download'])
            self.assertIn('blocked',post('save',steps=steps,goal='其他').json()['bindings']['1'])
            result=post('execute',id=j['id'],version=updated['version'],confirmed=True).json()
            self.assertEqual(result['status'],'done')
            self.assertEqual(admin.post(base+'withdraw',json=dict(id=r['id'],version=approved['version'])).status_code,200)
            self.assertEqual(post('preview',id=j['id'],key='1').status_code,403)

    def test_flow(self):
        tmp=self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        app=create_app(tmp,start_runtime=False)
        rt=app.state.runtime
        s=rt.management.store
        s.save('source','demo_source',dict(connector='sqlite',name='测试'),0)
        rt.management.catalog.ingest('demo_source',{'tables':{'t':{'columns':['x','y']}}})
        a=app.state.accounts
        credentials=dict(username='flow_test',password='Example-test-12345')
        a.register_account(*credentials.values(),'tester')
        a.update_account('flow_test',level=5)
        c=self.enterContext(TestClient(app,client=('127.0.0.1',4050)))
        c.post('/api/auth/login',json=credentials)
        def post(action,**b):
            return c.post('/api/portal/resident/flow-'+action,json=b)
        tid=next(iter(post('catalog').json()['tables']))
        steps=[dict(id='1',op='read',fields=['x','y'],table=tid),
               dict(id='2',op='filter',input='1',fields=['x'],method='>',value='1'),
               dict(id='3',op='math',input='2',fields=['x','y'],method='+',name='z',deliver=True),
               dict(id='4',op='quality',input='2',deliver=True),
               dict(id='5',op='select',input='1',fields=['missing'],deliver=True)]
        with patch('execution.composer.fetch_frame',return_value=pd.DataFrame({'x':[1,2],'y':[3,4]})) as read:
            j=post('save',steps=steps,goal='测试').json()
            refresh=dict(refresh_of=j['id'],version=j['version'],goal=j['goal'],steps=j['steps'])
            same=post('save',**refresh).json()
            self.assertEqual((same['id'],same['version']),(j['id'],j['version']))
            self.assertEqual(post('save',**{**refresh,'version':0}).status_code,409)
            ref=dict(id=j['id'],version=j['version'])
            self.assertEqual(post('execute',**ref).status_code,409)
            read.assert_not_called()
            r=post('execute',confirmed=True,**ref).json()
            self.assertEqual(r['status'],'partial')
            self.assertEqual(r['records']['3']['lineage']['z'],['2.x','2.y'])
            self.assertEqual(post('preview',id=j['id'],key='3').json()['data'],[[2,4,6]])
            self.assertEqual(post('download',id=j['id'],key='4').status_code,200)
            self.assertEqual(post('execute',confirmed=True,**ref).status_code,409)
            steps[-1]['fields']=['x']
            retry=post('save',steps=steps,goal='修正',resume=j['id']).json()
            run=post('execute',id=retry['id'],version=retry['version'],confirmed=True).json()
            self.assertEqual(run['status'],'done')
            self.assertEqual(run['records']['1']['reused'],j['id'])
            read.assert_called_once()
            from execution.composer import CACHE
            self.assertEqual(post('persist',id=j['id']).status_code,422)
            saved=post('persist',id=retry['id'])
            self.assertEqual(saved.status_code,200,saved.text)
            self.assertEqual(post('saved').json()['items'][0]['outputs'],3)
            CACHE.pop(retry['id'])
            self.assertEqual(post('preview',id=retry['id'],key='3').json()['data'],[[2,4,6]])
            self.assertEqual(post('download',id=retry['id'],key='4').status_code,200)
            path='/api/portal/history-filter'
            key='recent:'+retry['id']
            before=c.get('/api/portal/overview').json()['recent']
            self.assertIn(retry['id'],[r['id'] for r in before])
            self.assertEqual(c.post(path,json={'key':key}).status_code,200)
            self.assertNotIn(retry['id'],[r['id'] for r in c.get('/api/portal/overview').json()['recent']])
            self.assertIn(key,c.get(path).json()['items'])
            self.assertEqual(post('saved').json()['items'][0]['id'],retry['id'])
            self.assertEqual(post('delete-saved',id=retry['id'],confirmed=True).status_code,200)
            self.assertFalse(post('saved').json()['items'])
            self.assertEqual(post('preview',id=retry['id'],key='3').status_code,422)
            field=post('catalog').json()['tables'][tid]['fields']['y']['id']
            s.save('residency_rule',field,dict(mode='controlled',source='demo_source'),0)
            pair=[dict(id=str(i),op='read',fields=[name],table=tid,deliver=True) for i,name in enumerate(['x','y'])]
            j=post('save',steps=pair,goal='分开交付').json()
            post('execute',id=j['id'],version=j['version'],confirmed=True)
            self.assertEqual(post('download',id=j['id'],key='0').status_code,200)
            self.assertEqual(post('download',id=j['id'],key='1').status_code,403)
            self.assertEqual(post('preview',id=j['id'],key='1').status_code,200)
            s.save('residency_rule','source:demo_source',dict(mode='deny',source='demo_source'),0)
            self.assertEqual(post('preview',id=j['id'],key='0').status_code,403)


class ResumePermissionsTest(unittest.TestCase):
    def test_only_newly_authorized_branch_runs(self):
        from execution.composer import Directory
        tmp=self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        app=create_app(tmp,start_runtime=False)
        rt=app.state.runtime
        rt.management.store.save('source','demo_source',dict(connector='sqlite',name='测试'),0)
        rt.management.catalog.ingest('demo_source',{'tables':{'t':{'columns':['x','y']}}})
        accounts=app.state.accounts
        credentials=dict(username='resume_user',password='Example-test-12345')
        accounts.register_account(*credentials.values(),'tester')
        accounts.update_account('resume_user',level=5)
        client=self.enterContext(TestClient(app,client=('127.0.0.1',4050)))
        client.post('/api/auth/login',json=credentials)
        def post(action,**b):
            r=client.post('/api/portal/resident/flow-'+action,json=b)
            self.assertEqual(r.status_code,200,r.text[:240])
            return r.json()
        tid=next(iter(post('catalog')['tables']))
        steps=[dict(id=k,op='read',fields=[k],table=tid,deliver=True) for k in ['x','y']]
        original=Directory.bind
        def limited(directory,step,parents):
            if step['id']=='y':raise DomainError('缺少授权',403)
            return original(directory,step,parents)
        def fetch(rt,user,s,b):
            return pd.DataFrame({s['id']:[1]})
        with patch('execution.composer.fetch_frame',side_effect=fetch) as read:
            with patch.object(Directory,'bind',limited):
                j=post('save',steps=steps,goal='双分支')
                partial=post('execute',id=j['id'],version=j['version'],confirmed=True)
                ref=dict(id=j['id'],version=partial['version'])
                self.assertTrue(post('continue',**ref)['waiting'])
                self.assertEqual(read.call_count,1)
            result=post('continue',**ref)
            self.assertEqual(result['status'],'done')
            self.assertEqual(result['records']['x']['reused'],j['id'])
            self.assertEqual(read.call_count,2)

    def test_requester_can_confirm_own_workflow_only(self):
        from types import SimpleNamespace
        from api.composer import execute
        user=dict(id='member',level=4,role='requester')
        job=dict(id='FLOW-test',owner='member',steps=[],version=1)
        class Started(Exception): pass
        class Store:
            def save(self,*args):
                raise Started()
        rt=SimpleNamespace(management=SimpleNamespace(store=Store()))
        with self.assertRaises(Started):
            execute(rt,user,job)
        with self.assertRaises(DomainError):
            execute(rt,dict(user,id='other'),job)
