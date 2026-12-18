import unittest
from unittest.mock import patch
from tests.integration import test_portal, test_cleaning_product
from management.catalog import grading

class GradeTest(unittest.TestCase):
    setUp=test_portal.PortalTest.setUp
    tearDown=test_portal.PortalTest.tearDown
    post=test_portal.PortalTest.post
    base='/api/portal/data-access/'
    query=test_cleaning_product.CleaningProductTest.query

    def sample(self):
        path,d=self.query("SELECT cohort, value FROM observations WHERE cohort >= 'A' ORDER BY cohort LIMIT 100")
        return path,d,{'flow':path.split('/')[-1],'delivery':d['delivery_id']}

    def more_rows(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')",[(5,),(6,)])

    def test_restricted_extremes_recovery(self):
        self.more_rows()
        row=next(f for f in self.post(self.base+'center',{})['fields'] if f['meta']['field']=='value')
        self.post(self.base+'change',{'id':row['id'],'level':4,'version':row['version'],'note':'review'})
        for _ in range(6):self.more_rows()
        path,d=self.query("SELECT cohort, COUNT(*) AS count, MAX(value) AS metric_1, MIN(value) AS metric_2 FROM observations WHERE cohort = 'A' GROUP BY cohort LIMIT 100")

        self.assertEqual(d['result']['rows'],[])
        self.assertEqual(d['grading']['decision']['code'],'unsupported')
        self.assertIn('极值',d['grading']['decision']['message'])
        self.assertEqual(d['overview']['partial']['columns'],['cohort','count'])
        self.assertEqual(d['overview']['partial']['rows'],[['A',17]])
        drafts=d['overview']['recovery']
        self.assertIn('WHERE',drafts['count'])
        self.assertNotIn('MAX',drafts['count'])
        self.assertNotIn('detail',drafts)
        _,counted=self.query(drafts['count'])
        self.assertEqual(counted['result']['columns'],['cohort','count'])
        self.assertNotIn('view',[v['action'] for v in d['overview']['access']['choices']])

    def test_restricted(self):
        self.more_rows()
        path,d,b=self.sample()
        self.assertEqual(d['grading']['level'],2)
        center=self.post(self.base+'center',{})
        row=next(f for f in center['fields'] if f['meta']['field']=='value')
        def set_grade(level):
            self.post(self.base+'change',{'id':row['id'],'level':level,'version':row['version'],'note':'review'})
            row['version']+=1
        set_grade(3)
        admin={'id':d['flow']['created_by'],'role':'platform','level':5}
        with patch.object(self.runtime.account_store,'account',return_value=admin), patch.object(self.app.state.identity,'principal',return_value=admin):
            protected=self.post(path+'/result',{})
            self.assertTrue(protected['can_research'])
            self.assertEqual(len(protected['result']['rows']),6)
            self.assertTrue(protected['can_download'])
            url='/api/portal/queries/'+b['flow']+'/version-table'
            self.assertEqual(self.client.post(url,json={'delivery_id':b['delivery'],'product':'','export':True}).status_code,200)
        data=self.post(path+'/result',{})
        self.assertFalse(data['result']['rows'])
        self.assertTrue(data['can_research'])
        self.assertEqual(data['overview']['preview'][0],['•••','•••'])
        analysis_url='/api/portal/research/analysis-'
        opts=self.post(analysis_url+'options',b)
        self.assertNotIn('frequency',opts['methods'])
        spec={**b,'revision':opts['revision'],'method':'summary','x':'value','confirmed':True}
        self.assertEqual(self.post(analysis_url+'run',spec)['metrics']['有效行数'],6)
        for change in ({'confirmed':False},{'method':'frequency'},{'revision':'old'}):
            self.assertGreaterEqual(self.client.post(analysis_url+'run',json={**spec,**change},headers={'X-Demo-Role':'platform'}).status_code,400)
        project=self.post('/api/portal/research/save',{**b,'name':'研究'})
        self.assertFalse(project['can_export'])
        self.assertNotIn('frequency',project['methods'])
        self.assertEqual(self.post('/api/portal/research/run',{'id':project['id'],'method':'summary','x':'value'})['metrics']['有效行数'],6)
        for url,body in [(self.base+'issue',{**b,'mode':'read'}),(path+'/dataset-quality/auto',{'delivery_id':b['delivery']})]:
            self.assertEqual(self.client.post(url,json=body,headers={'X-Demo-Role':'platform'}).status_code,403)
        set_grade(4)
        self.assertIsNone(self.post(path+'/result',{})['overview']['rows'])
        set_grade(5)
        self.assertEqual(self.client.post(analysis_url+'run',json=spec,headers={'X-Demo-Role':'platform'}).status_code,403)
        with patch.object(self.runtime.account_store,'account',return_value=admin), patch.object(self.app.state.identity,'principal',return_value=admin):
            restricted=self.post(path+'/result',{})
            self.assertTrue(restricted['result']['suppressed'])
            self.assertFalse(restricted['can_research'])
            self.assertEqual(self.client.post(analysis_url+'options',json=b).status_code,403)
        self.assertIsNone(self.post(path+'/result',{})['overview']['rows'])
        self.assertEqual(self.client.post('/api/portal/research/open',json={'id':project['id']},headers={'X-Demo-Role':'platform'}).status_code,403)
        req=self.post(self.base+'request',{**b,'reason':'测试用途'})
        self.post(self.base+'review',{**req,'message':'请使用统计服务'})
        self.assertEqual(self.post(self.base+'list',{})['requests'][0]['status'],'已回复')

    def test_restricted_special(self):
        self.more_rows()
        _,d,b=self.sample()
        row=next(r for r in self.post(self.base+'center',{})['fields'] if r['meta']['field']=='value')
        def grade(n):
            self.post(self.base+'change',{'id':row['id'],'level':n,'version':row['version'],'note':'测试'})
            row['version']+=1
        grade(3)
        opts=self.post(self.base+'options',b)
        self.assertNotIn('dataset',opts['choices'])
        self.assertIn('compute',opts['choices'])
        payload={**b,'reason':'研究','selected':['value']}
        for forged in (dict(kind='dataset'),dict(kind='view',mask='plain'),dict(kind='token',method='read')):
            self.assertEqual(self.client.post(self.base+'request',json={**payload,**forged},
                headers={'X-Demo-Role':'platform'}).status_code,403)
        req=self.post(self.base+'request',{**payload,'kind':'view','mask':'hidden','calls':2})
        owner={'id':d['flow']['created_by'],'role':'platform','level':5}
        admin={**owner,'id':'second'}
        with patch.object(self.runtime.account_store,'account',side_effect=lambda k:admin if k=='second' else owner):
            with patch.object(self.app.state.identity,'principal',return_value=admin):
                self.post(self.base+'review',{**req,'approve':True,'message':'限掩码'})
            self.assertEqual(self.post(self.base+'exercise',req)['rows'][0],['•••'])
            grade(4)
            self.assertNotIn('view',self.post(self.base+'options',b)['choices'])
            self.assertEqual(self.client.post(self.base+'exercise',json=req,headers={'X-Demo-Role':'platform'}).status_code,403)

    def test_special(self):
        self.more_rows()
        _,d,b=self.sample()
        owner={'id':d['flow']['created_by'],'role':'platform','level':5}
        admin={**owner,'id':'second'}
        self.assertIn('dataset',self.post(self.base+'options',b)['choices'])
        def deny(action,body):
            r=self.client.post(self.base+action,json=body,headers={'X-Demo-Role':'platform'})
            self.assertIn(r.status_code,[400,403,409,422],r.text)
        def grant(kind,**opts):
            q=self.post(self.base+'request',{**b,'kind':kind,'selected':['value'],'reason':'科研',**opts})
            review={**q,'approve':True,'message':'仅限研究'}
            deny('review',review)
            with patch.object(self.app.state.identity,'principal',return_value=admin):
                self.post(self.base+'review',review)
            return q
        with patch.object(self.runtime.account_store,'account',side_effect=lambda k:admin if k=='second' else owner):
            for kind in ('view','dataset'):
                q=grant(kind,mask='hidden')
                out=self.post(self.base+'exercise',{**q,'selected':['cohort']})
                self.assertEqual(out['columns'],['value'])
                if kind=='view':
                    self.assertEqual(out['rows'][0],['•••'])
                deny('exercise',q)
            q=grant('sandbox')
            self.assertIn('summary',self.post(self.base+'exercise',q)['methods'])
            deny('exercise',{**q,'method':'summary','selected':['cohort']})
            self.assertIn('metrics',self.post(self.base+'exercise',{**q,'method':'summary','selected':['value']}))
            q=grant('compute',method='summary')
            self.assertIn('metrics',self.post(self.base+'exercise',q))
            q=grant('token',method='summary',calls=2)
            token=self.post(self.base+'exercise',q)['token']
            deny('exercise',q)
            def use():
                return self.client.post('/data-access/v1/use',json={},headers={'Authorization':'Bearer '+token})
            self.assertIn('metrics',use().json())
            self.post(self.base+'withdraw',q)
            self.assertEqual(use().status_code,403)
            q=grant('dataset')
            req=self.e.store.require('restricted_access_request',q['id'])
            self.e.store.save('restricted_access_request',q['id'],{**req,'expires':'2020-01-01T00:00:00+00:00'},req['version'],'test','过期')
            deny('exercise',q)

    def test_tokens(self):
        self.more_rows()
        path,d,b=self.sample()
        principal={'id':d['flow']['created_by'],'role':'platform','level':5}
        project=self.post('/api/portal/research/save',{**b,'name':'analysis'})
        def use(t,method='summary'):
            return self.client.post('/data-access/v1/use',json={'method':method,'x':'value'},
                headers={'Authorization':'Bearer '+t['token']})
        with patch.object(self.runtime.account_store,'account',return_value=principal):
            qr=self.post(self.base+'issue',{**b,'mode':'qr'})
            self.assertEqual(self.post(self.base+'scan',{'id':qr['id']}),b)
            token=self.post(self.base+'issue',{'project':project['id'],'mode':'compute'})
            self.assertEqual(use(token,'regression').status_code,403)
            reply=use(token)
            self.assertEqual(reply.status_code,200,reply.text)
            self.assertNotIn('rows',reply.json())
            self.assertEqual(use(token).status_code,403)
            token=self.post(self.base+'issue',{'project':project['id'],'mode':'compute'})
            self.post(self.base+'revoke',{'id':token['id']})
            self.assertEqual(use(token).status_code,403)
            self.assertNotIn(token['token'],str(self.post(self.base+'list',{})))

    def test_switches_revoke_existing_capability(self):
        self.more_rows()
        path,d,b=self.sample()
        who={'id':d['flow']['created_by'],'level':5,'role':'platform'}
        project=self.post('/api/portal/research/save',{**b,'name':'stats'})
        token=self.post(self.base+'issue',{'project':project['id'],'mode':'compute'})
        flags=self.post(self.base+'center',{})['policies']['2']['flags']
        flags['token']=False
        self.post(self.base+'policy',{'level':2,'flags':flags,'version':0})
        with patch.object(self.runtime.account_store,'account',return_value=who):
            r=self.client.post('/data-access/v1/use',json={'method':'summary','x':'value'},
                               headers={'Authorization':'Bearer '+token['token']})
        self.assertEqual(r.status_code,403)
        self.assertEqual(self.client.post(self.base+'policy',json={'level':5,'flags':flags,'version':0},
                        headers={'X-Demo-Role':'platform'}).status_code,422)

    def test_special_online_preview(self):
        row=next(r for r in self.post(self.base+'center',{})['fields'] if r['meta']['field']=='value')
        self.post(self.base+'change',{'id':row['id'],'level':5,'version':row['version'],'note':'privacy'})
        _,d,b=self.sample()
        req=self.post(self.base+'request',{**b,'kind':'preview','selected':['value'],'reason':'核对原记录'})
        review={**req,'approve':True,'message':'仅核对一列'}
        owner={'id':d['flow']['created_by'],'role':'platform','level':5}
        admin={**owner,'id':'second'}
        for action,body in [('review',review),('exercise',req)]:
            self.assertEqual(self.client.post(self.base+action,json=body,headers={'X-Demo-Role':'platform'}).status_code,403)
        with patch.object(self.runtime.account_store,'account',side_effect=lambda k:admin if k=='second' else owner):
            with patch.object(self.app.state.identity,'principal',return_value=admin):
                self.post(self.base+'review',review)
            result=self.post(self.base+'exercise',req)
            self.assertEqual(result['columns'],['value'])
            self.assertTrue(result['rows'])
            self.assertEqual(self.client.post(self.base+'exercise',json=req,headers={'X-Demo-Role':'platform'}).status_code,403)

    def test_l5_download_requires_separate_approval_and_respects_scope(self):
        row = next(r for r in self.post(self.base+'center', {})['fields'] if r['meta']['field']=='value')
        self.post(self.base+'change', {'id': row['id'], 'level': 5, 'version': row['version'], 'note': 'privacy'})
        path, d, reference = self.sample()
        owner_headers = {'X-Demo-Role': 'platform'}

        def download(request):
            return self.client.post(self.base+'special-download', headers=owner_headers, json=request)

        self.assertFalse(d['can_download'])
        self.assertIn('special_download', self.post(self.base+'options', reference)['choices'])
        request = self.post(self.base+'request', {
            **reference, 'kind': 'special_download', 'selected': ['value'], 'reason': '核对样例', 'calls': 1,
        })
        preview = self.post(self.base+'request', {
            **reference, 'kind': 'preview', 'selected': ['value'], 'reason': '在线核对',
        })
        approval = {**request, 'approve': True, 'message': '仅允许一次下载选定列'}
        owner = {'id': d['flow']['created_by'], 'role': 'platform', 'level': 5}
        reviewer = {**owner, 'id': 'second'}
        self.assertEqual(download(request).status_code, 403)
        self.assertEqual(self.client.post(self.base+'review', headers=owner_headers, json=approval).status_code, 403)
        with patch.object(self.runtime.account_store, 'account', side_effect=lambda key: reviewer if key=='second' else owner):
            with patch.object(self.app.state.identity, 'principal', return_value=reviewer):
                self.post(self.base+'review', approval)
                self.post(self.base+'review', {**approval, **preview})
                self.assertEqual(download(request).status_code, 403)
            self.assertEqual(download(preview).status_code, 403)
            self.assertEqual(self.client.post(self.base+'exercise', headers=owner_headers, json=request).status_code, 403)
            from platform_core.residency import POLICY

            data = dict(source='his', mode='controlled')
            rule = self.m.store.save(POLICY, 'source:his', data, 0, 'test', '限制下载')
            self.assertNotIn('special_download', self.post(self.base+'options', reference)['choices'])
            self.assertEqual(download(request).status_code, 403)
            self.m.store.save(POLICY, rule['id'], {**data, 'mode':'open'}, rule['version'], 'test', '允许下载')
            response = download({**request, 'selected': ['cohort', 'value']})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn('attachment;', response.headers['content-disposition'])
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertEqual(response.json()['columns'], ['value'])
            self.assertTrue(response.json()['rows'])
            self.assertEqual(download(request).status_code, 403)

    def test_l5_special_download_preserves_group_protection(self):
        import sqlite3
        from contextlib import closing
        for _ in range(12):
            self.more_rows()
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.execute("INSERT INTO observations VALUES ('C', 1, '2026-01-05')")
        field = next(r for r in self.post(self.base+'center', {})['fields'] if r['meta']['field']=='value')
        self.post(self.base+'change', {'id': field['id'], 'level': 5, 'version': field['version'], 'note': 'privacy'})
        path, delivery = self.query("SELECT cohort, COUNT(*) AS count FROM observations WHERE value >= 0 GROUP BY cohort")
        request = self.post(self.base+'request', {
            'flow': path.split('/')[-1], 'delivery': delivery['delivery_id'],
            'kind': 'special_download', 'selected': ['cohort', 'count'], 'reason': '下载合规统计',
        })
        owner = {'id': delivery['flow']['created_by'], 'role': 'platform', 'level': 5}
        reviewer = {**owner, 'id': 'second'}
        with patch.object(self.runtime.account_store, 'account', side_effect=lambda key: reviewer if key=='second' else owner):
            with patch.object(self.app.state.identity, 'principal', return_value=reviewer):
                self.post(self.base+'review', {**request, 'approve': True, 'message': '批准统计下载'})
            result = self.post(self.base+'special-download', request)
        self.assertEqual(result['columns'], ['cohort', 'count'])
        self.assertEqual([r[0] for r in result['rows']], ['A'])
        self.assertGreaterEqual(result['rows'][0][1], 20)

    def test_metadata_only_skips_source(self):
        center=self.post(self.base+'center',{})
        row=next(f for f in center['fields'] if f['meta']['field']=='value')
        self.post(self.base+'change',{'id':row['id'],'level':5,'version':row['version'],'note':'privacy'})
        with patch.object(self.e.queries,'execute',side_effect=AssertionError('no rows')) as read:
            path,data,b=self.sample()
        read.assert_not_called()
        self.assertEqual(data['grading']['level'],5)
        self.assertFalse(data['can_research'])
        self.assertIn('未读取记录',data['overview']['notice'])
        self.assertNotIn('不足',data['overview']['notice'])
        d=self.e.store.require('delivery',b['delivery'])
        self.assertEqual(d['result']['rows'],[])
        self.assertEqual(d['receipt']['data_read']['mode'],'metadata_only')
        self.assertTrue(data['grading']['source_count'])
        item=self.post(self.base+'request',{**b,'count':True,'reason':'统计符合条件行数'})
        review={**item,'approve_count':True,'message':'仅允许一次计数'}
        self.assertEqual(self.client.post(self.base+'review',json=review,headers={'X-Demo-Role':'platform'}).status_code,403)
        second={'id':'second','role':'platform','level':5}
        with patch.object(self.app.state.identity,'principal',return_value=second):
            self.post(self.base+'review',review)
        with patch.object(self.runtime.account_store,'account',return_value=second):
            self.assertEqual(self.post(self.base+'source-count',item),{'count':None,'suppressed':True})
            self.assertEqual(self.client.post(self.base+'source-count',json=item,headers={'X-Demo-Role':'platform'}).status_code,403)

    def test_reclassification_blocks_previous_tokens_and_qr(self):
        for _ in range(3):self.more_rows()
        path,d,b=self.sample()
        principal={'id':d['flow']['created_by'],'role':'platform','level':5}
        project=self.post('/api/portal/research/save',{**b,'name':'test'})
        self.assertIn('frequency',project['methods'])
        token=self.post(self.base+'issue',{'mode':'compute','project':project['id']})
        qr=self.post(self.base+'issue',{**b,'mode':'qr'})
        row=next(f for f in self.post(self.base+'center',{})['fields'] if f['meta']['field']=='cohort')
        self.post(self.base+'change',{'id':row['id'],'level':4,'version':row['version'],'note':'sensitive'})
        with patch.object(self.runtime.account_store,'account',return_value=principal):
            self.assertEqual(self.client.post(self.base+'scan',json={'id':qr['id']},
                headers={'X-Demo-Role':'platform'}).status_code,403)
            self.assertEqual(self.client.post('/data-access/v1/use',json={'method':'summary','x':'value'},
                headers={'Authorization':'Bearer '+token['token']}).status_code,403)
        reopened=self.post('/api/portal/research/open',{'id':project['id']})
        self.assertNotIn('frequency',reopened['methods'])
        self.assertFalse(reopened['can_export'])

    def test_model_token_scoped_to_regression(self):
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')",[(i,) for i in range(5,26)])
            db.execute('UPDATE observations SET cohort=CAST(value*2 AS TEXT)')
        path,d=self.query('SELECT cohort, value FROM observations WHERE value >= 1 LIMIT 100')
        p=self.post('/api/portal/research/save',{'flow':path.split('/')[-1],'delivery':d['delivery_id'],'name':'model'})
        token=self.post(self.base+'issue',{'project':p['id'],'mode':'model'})
        auth={'Authorization':'Bearer '+token['token']}
        principal={'id':d['flow']['created_by'],'role':'platform','level':5}
        with patch.object(self.runtime.account_store,'account',return_value=principal):
            self.assertEqual(self.client.post('/data-access/v1/use',json={'method':'summary','x':'value'},headers=auth).status_code,403)
            r=self.client.post('/data-access/v1/use',json={'method':'regression','x':'value','y':'cohort'},headers=auth)
            self.assertEqual(r.status_code,200,r.text)
            self.assertAlmostEqual(r.json()['metrics']['斜率'],2)

    def test_rules(self):
        def level(name,table='environment',source='github'):
            return grading.rate({'name':name,'table':table,'classification':'public','source_id':source})['base']
        self.assertEqual(level('temp'),1)
        self.assertEqual(level('temp','vitals','iot'),4)
        self.assertEqual(level('sfzh'),5)
        self.assertEqual(level('xm'),4)
        rows=grading.refresh(self.m.store)
        with patch('management.intake.ollama.IntakeLLM.complete_json',return_value={'items':[{'level':1,'evidence':''}]*len(rows)}):
            grading.classify_batch(self.m.store,rows)
        self.assertTrue(all(r['level']>=r['base'] for r in grading.refresh(self.m.store)))
        self.assertEqual(self.client.post(self.base+'center',json={},headers={'X-Demo-Role':'requester'}).status_code,403)

    def test_summary_export_is_independent_and_revocable(self):
        self.more_rows()
        path,d=self.query("SELECT cohort, COUNT(*) AS count FROM observations GROUP BY cohort LIMIT 100")
        config=self.post(self.base+'center',{})
        row=next(f for f in config['fields'] if f['meta']['field']=='cohort')
        self.post(self.base+'change',{'id':row['id'],'level':3,'version':row['version'],'note':'test'})
        policy=config['policies']['3']
        def update(version,enabled):
            self.post(self.base+'policy',dict(level=3,version=version,
                flags={**policy['flags'],'download':False,'product':enabled}))
        update(policy['version'],True)
        current=self.post(path+'/result',{})
        self.assertTrue(current['can_download'],current.get('download_reason',current.get('grading')))
        self.assertFalse(current['can_share'])
        self.assertEqual(current['result']['rows'],[['A',5]])
        from execution.result_downloads import read_download
        from platform_core.storage import DomainError
        args=self.runtime,path.split('/')[-1],d['delivery_id'],dict(id=d['flow']['created_by'],role='platform',level=5)
        self.assertEqual(read_download(*args,account_qr=True)[1]['rows'],[['A',5]])
        from execution.result_downloads import new_download_link,redeem_download_link
        with patch.object(self.runtime.account_store,'account',return_value=args[-1]):
            url,_,private=new_download_link(*args,requires_login=True)
            self.assertTrue(private)
            token=url.split('/')[-1]
            with self.assertRaises(DomainError):
                redeem_download_link(self.runtime,token,{'id':'other'})
            redeem_download_link(self.runtime,token,args[-1])
            update(policy['version']+1,False)
            with self.assertRaises(DomainError):
                redeem_download_link(self.runtime,token,args[-1])
        self.assertFalse(self.post(path+'/result',{})['can_download'])
        with self.assertRaises(DomainError):
            read_download(*args,account_qr=True)

    def test_level_five_explicit_download_deny(self):
        path,d,b=self.sample()
        self.assertTrue(d['can_download'])
        self.post('/api/portal/permissions/rule',dict(resource='source:his',subject='level:5',
            mode='deny',actions=['download'],reason='来源禁止导出'))
        current=self.post(path+'/result',{})
        self.assertTrue(current['result']['rows'])
        self.assertFalse(current['can_download'])
        self.assertFalse(current['can_qr_download'])
        self.assertFalse(current['can_apply_download'])
        self.assertIn('禁止',current['download_reason'])
