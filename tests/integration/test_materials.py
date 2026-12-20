import unittest,tempfile,io,zipfile
from fastapi.testclient import TestClient
from platform_core.bootstrap import create_app
from execution.materials import DOMAINS,example,parse,build

class MaterialTest(unittest.TestCase):
    def setUp(self):
        tmp=self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.app=create_app(tmp,start_runtime=False)
        self.c=self.login('material_admin')
    def login(self,name):
        a=self.app.state.accounts
        a.register_account(name,'Example-test-12345','tester')
        a.update_account(name,level=5)
        client=self.enterContext(TestClient(self.app,client=('127.0.0.1',4050)))
        client.post('/api/auth/login',json=dict(username=name,password='Example-test-12345'))
        return client
    def post(self,action,**body):
        r=self.c.post('/api/portal/resident/material-'+action,json=body)
        self.assertEqual(r.status_code,200,r.text[:200] if not r.is_success else '')
        return r.json()
    def test_training_progress_and_versions(self):
        from unittest.mock import patch
        def run(rt,user,b,save,progress):
            progress('fusion',20,100,2)
            state=self.post('training-status',task=b['task'])
            self.assertEqual((state['phase'],state['count'],state['excluded']),('fusion',20,2))
            self.assertIn(b['task'],[r['id'] for r in self.post('list')['running']])
            return save('product',dict(lung={'sid':'sample'},report=dict(total=100,accepted=90)),b'demo')
        with patch('api.lung_training.run',run):
            first=self.post('lung',task='TRAIN-001',confirmed=True,goal='训练多模态模型')
            second=self.post('lung',task='TRAIN-002',confirmed=True,parent=first['id'])
        self.assertEqual(second['edition'],2)
        self.assertEqual(self.post('training-status',task='TRAIN-002')['product'],second['id'])
        self.assertEqual(self.post('list')['running'],[])
        recent=self.c.get('/api/portal/overview').json()['recent']
        item=next(r for r in recent if r['id']=='TRAIN-001')
        self.assertEqual((item['query_mode'],item['request_text'],item['state']),('training','训练多模态模型','query_completed'))
        other=self.login('other_analyst')
        self.assertFalse(any(r['id']=='TRAIN-001' for r in other.get('/api/portal/overview').json()['recent']))
        self.assertEqual(other.post('/api/portal/resident/material-training-status',json={'task':'TRAIN-001'}).status_code,403)

    def test_all(self):
        for domain,(metric,target) in DOMAINS.items():
            frames=[(n,parse(n,data)) for n,data in example(domain,'2026-01-01')]
            blob,report,_=build(frames,dict(mode='training',key='entity_id',fields=[metric,'history_score'],label=target,coverage=95))
            self.assertEqual(report['accepted'],114)
            self.assertEqual(report['inputs'][0]['duplicates'],4)
            self.assertTrue(report['passed'])
    def test_document_index_and_labels(self):
        import base64
        raw='第一份记录 设备检测正常\n第二份记录 温度异常'.encode()
        row=self.post('upload',files=[dict(name='notes.txt',data=base64.b64encode(raw).decode())])[0]
        annotated=self.post('annotate',id=row['id'],column='status',labels=['正常','故障'],confirmed=True)
        self.assertEqual(self.post('preview',id=annotated['id'])[1]['status'],'故障')
        result=self.post('run',ids=[row['id']],goal='index',key='',label='',fields=['text'],coverage=100,mode='rag',confirmed=True)
        self.assertEqual(len(self.post('preview',id=result['id'])),2)

    def test_schedule(self):
        from unittest.mock import patch
        from api.materials import refresh
        self.post('schedule',domain='工业制造',active=True)
        with patch('api.materials.today',return_value='2030-01-02'):
            refresh(self.app.state.runtime)
            refresh(self.app.state.runtime)
        self.assertEqual(len(self.post('list')['items']),3)
        self.post('schedule',domain='工业制造',active=False)
        self.assertEqual(self.post('list')['daily'],[])

    def test_flow(self):
        items=self.post('demo',domain='工业制造')
        plan=dict(ids=[a['id'] for a in items],mode='forecast',goal='demo',fields=['vibration','history_score'],key='entity_id',label='failure',coverage=96)
        base='/api/portal/resident/material-'
        self.assertFalse(self.c.post(base+'run',json=plan).is_success)
        p=self.post('run',confirmed=True,**plan)
        self.assertFalse(p['report']['passed'])
        self.assertEqual(len(self.post('preview',id=p['id'])),10)
        data=self.c.post(base+'download',json=dict(id=p['id']))
        self.assertIn('dataset/test.parquet',zipfile.ZipFile(io.BytesIO(data.content)).namelist())
        other=self.login('other_user')
        self.assertEqual(other.post(base+'preview',json=dict(id=p['id'])).status_code,404)
        self.assertEqual(self.post('list')['items'][0]['id'],p['id'])
        self.post('remove',id=p['id'])
        self.assertEqual(len(self.post('list')['items']),3)

    def test_training_failure_records_stage_without_document_text(self):
        from unittest.mock import patch
        def fail(rt,user,b,save,progress):
            progress('fusion',100,500)
            raise RuntimeError('private-document-content')
        with patch('api.lung_training.run',fail),self.assertLogs('api.materials') as logs:
            r=self.c.post('/api/portal/resident/material-lung',json={'task':'TRAIN-validation'})
        self.assertEqual(r.status_code,500)
        state=self.post('training-status',task='TRAIN-validation')
        self.assertEqual(state['failed_phase'],'fusion')
        self.assertEqual(state['count'],100)
        self.assertIn('融合',state['error'])
        self.assertIn('RuntimeError',str(logs.output))
        self.assertNotIn('private-document-content',str(logs.output)+str(state)+r.text)
