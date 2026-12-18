import sqlite3
import unittest
from fastapi.testclient import TestClient
from tests.integration import test_portal
from platform_core.access import level_for
from platform_core.accounts import AccountStore
from platform_core.resource_acl import Scope


class PermissionsTest(unittest.TestCase):
    setUp=test_portal.PortalTest.setUp
    tearDown=test_portal.PortalTest.tearDown
    post=test_portal.PortalTest.post
    root='/api/portal/permissions/'

    def login(self,level):
        name='tester'+str(level)
        a=self.runtime.account_store
        a.register_account(name,'Example-Password-123!',name)
        a.update_account(name,level=level)
        token,user=a.authenticate(name,'Example-Password-123!')
        client=TestClient(self.app,client=('127.0.0.1',2020),cookies={'mf_session':token})
        if level==5:
            admin_token,_=a.authenticate(name,'Example-Password-123!',admin=True)
            client.cookies.set('mf_admin_session',admin_token)
        self.addCleanup(client.close)
        return client,user

    def test_personal_record_removal(self):
        member,_=self.login(1)
        admin,_=self.login(5)
        path='/api/portal/history-filter'
        manage='/api/portal/maintenance/history-filter'
        key='admin_permission:demo'
        self.assertEqual(member.get(manage).status_code,401)
        self.assertEqual(admin.post(manage,json={'key':key}).status_code,200)
        self.assertEqual(admin.get(manage).json()['items'],[key])
        self.assertEqual(member.get(path).json()['items'],[])

    def test_withdraw_my_request(self):
        user,_=self.login(1)
        other,_=self.login(2)
        source=next(k for k,r in Scope(self.runtime).resources.items() if r['kind']=='table')
        res=user.post(self.root+'apply',json=dict(resources=[source],actions=['discover'],reason='测试申请'))
        self.assertEqual(res.status_code,200,res.text)
        oid=res.json()['id']
        self.assertNotEqual(other.post(self.root+'withdraw',json={'id':oid}).status_code,200)
        self.assertEqual(user.post(self.root+'withdraw',json={'id':oid}).json()['status'],'已撤回')
        self.assertNotEqual(user.post(self.root+'withdraw',json={'id':oid}).status_code,200)

    def test_migration(self):
        path=self.runtime.account_store.path
        with sqlite3.connect(path) as con:
            sql=con.execute("SELECT sql FROM sqlite_master WHERE name='accounts'").fetchone()[0]
            con.execute("UPDATE accounts SET level=4 WHERE level=5")
            con.execute(sql.replace('TABLE accounts','TABLE old_accounts').replace('AND 5','AND 4'))
            con.execute('INSERT INTO old_accounts SELECT * FROM accounts')
            con.execute('DROP TABLE accounts')
            con.execute('ALTER TABLE old_accounts RENAME TO accounts')
        con.close()
        store=AccountStore(path)
        self.assertEqual(store.account('demo_l4')['level'],5)
        store.update_account('demo_l3',level=4)
        self.assertEqual(AccountStore(path).account('demo_l3')['role'],'requester')
        self.assertEqual(level_for({'level':99}),1)
        self.assertEqual(level_for({'level':'x'}),1)

    def test_permissions(self):
        member,user=self.login(1)
        admin,manager=self.login(5)
        self.assertEqual(manager['role'],'platform')
        for n in (2,3,4):
            c,u=self.login(n)
            self.assertEqual(u['role'],'requester')
            self.assertEqual(c.post(self.root+'center',json={}).status_code,401)
            self.assertEqual(c.post('/api/portal/data-access/center',json={}).status_code,401)
            self.assertEqual(c.post(self.root+'notice',json={}).json()['level'],n)
        tables=member.get('/api/portal/catalog').json()['tables']
        self.assertTrue(tables)
        self.assertNotIn('view',tables[0]['permissions'])
        def run(client,action,**args):
            res=client.post(self.root+action,json=args)
            self.assertEqual(res.status_code,200,res.text)
            return res.json()
        first=run(admin,'center')
        table=next(r['id'] for r in first['resources'] if r['kind']=='table')
        field=next(r['id'] for r in first['resources'] if r['kind']=='field')
        rule=dict(resource=table,subject='level:1',actions=['discover'],mode='allow',reason='登记')
        run(admin,'rule',**rule)
        self.assertNotIn(table,str(member.get('/api/portal/catalog').json()))
        actions=['discover','overview','view','download']
        req=run(member,'apply',resources=[table],actions=actions,days=3,reason='科研')
        decision=dict(**req,version=1,resources=[table],actions=actions[:-1],approve=True,days=2,reason='同意限时查看')
        self.assertEqual(member.post(self.root+'review',json=decision).status_code,401)
        run(admin,'review',**decision)
        self.assertEqual(Scope(self.runtime).rights(user,field),set(actions[:-1]))
        run(admin,'rule',resource=field,subject='user:tester1',actions=['view'],mode='deny',reason='禁止查看')
        self.assertNotIn('view',Scope(self.runtime).rights(user,field))
        run(admin,'revoke',**req,version=2,reason='项目结束')
        self.assertEqual(Scope(self.runtime).rights(user,field),{'discover'})
        self.assertEqual(run(member,'mine')['requests'][0]['status'],'已撤销')
        self.assertEqual(len(run(admin,'history',kind='resource_request',**req)['items']),3)
        self.assertEqual(run(member,'notice')['recent'],1)

    def test_admin_sensitive(self):
        client,user=self.login(5)
        grade=self.post('/api/portal/data-access/center',{})
        field=next(f for f in grade['fields'] if f['meta']['field']=='value')
        self.post('/api/portal/data-access/change',dict(id=field['id'],version=field['version'],note='受保护',level=5))
        def run(path,**args):
            res=client.post('/api/portal/'+path,json=args)
            self.assertEqual(res.status_code,200,res.text)
            return res.json()
        f=run('professional',sql="SELECT value FROM observations WHERE cohort='A' LIMIT 2",confirmed=True)['flow']
        path='queries/'+f['id']
        f=run(path+'/execute',confirmed=True,expected_version=f['version'])['flow']
        job=self.e.run(self.e.store.require('job',f['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        client.get('/api/portal/'+path)
        data=run(path+'/result')
        self.assertEqual(data['grading']['level'],5)
        self.assertEqual(data['result']['rows'],[])
        self.assertEqual(data['grading']['decision']['code'],'special')

    def test_locked_shape(self):
        member,user=self.login(1)
        resource='source:his'
        rule=dict(resource=resource,subject='level:1',actions=['discover'],mode='allow',reason='测试')
        self.post(self.root+'rule',rule)
        r=member.post('/api/portal/professional/preview',json={'sql':"SELECT value FROM observations WHERE cohort='A' LIMIT 2"})
        self.assertEqual(r.status_code,403,r.text)
        self.assertEqual(set(r.json()['operations']),{'discover'})
        self.assertFalse(r.json()['resources'])
        field=next(v['id'] for v in Scope(self.runtime).resources.values() if v['name'].endswith('/ value'))
        self.post(self.root+'rule',{**rule,'resource':field,'mode':'deny'})
        data=member.get('/api/portal/catalog').json()['tables']
        self.assertNotIn(field,str(data))
        r=member.post('/api/portal/professional/preview',json={'sql':"SELECT value FROM observations WHERE cohort='A' LIMIT 2"})
        self.assertEqual(r.status_code,403)
        self.assertNotIn(field,r.text)

    def test_exact_fields_extra_grants_and_partial_revocation(self):
        from platform_core.resource_acl import ACTIONS
        member,user=self.login(2)
        admin,_=self.login(5)
        def call(client,action,**body):
            response=client.post(self.root+action,json=body)
            self.assertEqual(response.status_code,200,response.text)
            return response.json()
        fields=[r['id'] for r in call(admin,'center')['resources'] if r['kind']=='field'][:2]
        first,second=fields
        base=['discover','overview']
        for key in fields:
            call(admin,'rule',resource=key,subject='level:2',actions=base,mode='allow',reason='测试范围')
        wanted={first:base+['download'],second:base+['download','view']}
        req=call(member,'apply',resources=fields,actions=wanted[second],requested_fields=wanted,reason='分列申请')
        preview=call(admin,'preview',**req,version=1)
        self.assertEqual(preview['grants'],wanted)
        self.assertNotIn('view',preview['matrix'][0]['after'] if preview['matrix'][0]['id']==first else preview['matrix'][1]['after'])
        ops=wanted[second]+['qr']
        call(admin,'review',**req,version=1,resources=fields,actions=ops,approve=True,reason='允许扫码')
        scope=Scope(self.runtime)
        self.assertNotIn('view',scope.rights(user,first))
        self.assertIn('view',scope.rights(user,second))
        self.assertIn('qr',scope.rights(user,second))
        self.assertEqual(call(member,'mine')['requests'][0]['extra_actions'][first],['qr'])
        call(admin,'revoke',**req,version=2,remove=['qr'],reason='只撤销扫码')
        self.assertNotIn('qr',Scope(self.runtime).rights(user,first))
        self.assertIn('download',Scope(self.runtime).rights(user,first))
        req=call(member,'apply',resources=fields,actions=base+['summary'],reason='查看统计')
        call(admin,'rule',resource=second,subject='user:'+user['id'],actions=['download'],mode='deny',reason='禁止下载')
        all_ops=list(ACTIONS)
        p=call(admin,'preview',**req,version=1,actions=all_ops,uniform=True)
        call(admin,'review',**req,version=1,resources=fields,actions=all_ops,uniform=True,approve=True,reason='额外授权')
        for row in p['matrix']:
            self.assertEqual(set(row['after']),Scope(self.runtime).rights(user,row['id']))
        self.assertEqual(Scope(self.runtime).rights(user,first),set(ACTIONS))
        self.assertNotIn('download',Scope(self.runtime).rights(user,second))
        self.assertNotIn('product',Scope(self.runtime).rights(user,second))

    def test_partial_columns_stay_online_only(self):
        from contextlib import closing
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')",[(5,)]*15)
        member,user=self.login(3)
        field=next(f for f in self.post('/api/portal/data-access/center',{})['fields'] if f['meta']['field']=='value')
        self.post('/api/portal/data-access/change',dict(id=field['id'],level=4,version=field['version'],note='test'))
        def run(path,**args):
            r=member.post('/api/portal/'+path,json=args)
            self.assertEqual(r.status_code,200,r.text[:200])
            return r.json()
        for where in (" WHERE cohort = 'A'"," WHERE value >= 1"):
            flow=run('professional',sql="SELECT cohort, value FROM observations"+where+" LIMIT 100",confirmed=True,allow_missing=True)['flow']
            path='queries/'+flow['id']
            f=run(path+'/execute',confirmed=True,expected_version=flow['version'])['flow']
            job=self.e.run(self.e.store.require('job',f['job_id']))
            self.assertEqual(job['state'],'success',job.get('error'))
            member.get('/api/portal/'+path)
            d=run(path+'/result')
            self.assertFalse(d['can_download'] or d['can_qr_download'] or d['result']['rows'])
            needs=run(path+'/permission-needs',delivery_id=d['delivery_id'])
            if 'value' in where:
                self.assertFalse(needs['exportable'])
                self.assertNotIn('partial',d['overview'])
            else:
                self.assertEqual(d['overview']['partial']['columns'],['cohort'])
                self.assertEqual(needs['exportable'],['cohort'],needs)
                self.assertEqual(run(path+'/permission-needs',delivery_id=d['delivery_id'],columns=['cohort'])['columns'],['cohort'])
                denied=member.post('/api/portal/'+path+'/permission-needs',json=dict(delivery_id=d['delivery_id'],columns=['value']))
                self.assertEqual(denied.status_code,403)
                self.assertEqual(d['overview']['partial']['withheld'],['value'])
                self.assertTrue(all(len(row)==1 for row in d['overview']['partial']['rows']))

    def test_query_revoke(self):
        member,user=self.login(1)
        body=dict(resource='source:his',subject='user:tester1',actions=['discover','overview','view'],
                  mode='allow',reason='研究')
        self.post(self.root+'rule',body)
        def run(path,**args):
            r=member.post('/api/portal/'+path,json=args)
            self.assertEqual(r.status_code,200,r.text)
            return r.json()
        flow=run('professional',sql="SELECT value FROM observations WHERE cohort='A' LIMIT 2",confirmed=True)['flow']
        path='queries/'+flow['id']
        f=run(path+'/execute',confirmed=True,expected_version=flow['version'])['flow']
        job=self.e.run(self.e.store.require('job',f['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        member.get('/api/portal/'+path)
        result=run(path+'/result')
        self.assertEqual(result['result']['columns'],['value'])
        self.assertFalse(result['can_download'])
        self.post(self.root+'rule',{**body,'mode':'inherit','version':1})
        restricted=run(path+'/result')
        self.assertFalse(restricted['result']['rows'])
        self.assertIsNone(restricted['overview']['rows'])
        self.post(self.root+'rule',{**body,'mode':'deny','actions':['discover'],'version':2})
        self.assertEqual(member.post('/api/portal/'+path+'/result',json={}).status_code,403)
