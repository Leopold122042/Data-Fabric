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
        d=SimpleNamespace(tables={'t':dict(source='test',name='weather',fields={})})
        with patch('management.intake.ollama.IntakeLLM') as client:
            complete=client.return_value.complete_json
            complete.return_value={'ordinary':True}
            with self.assertRaises(DomainError):propose(d,'查询',[],'qwen')
            complete.return_value={'steps':[dict(id='1',op='read',table=0,fields=['temperature'])]}
            self.assertEqual(propose(d,'查询',[],'qwen')[0]['table'],'t')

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

