import sqlite3
import unittest
from contextlib import closing
from tests.integration import test_cleaning_product as base

class Preview(unittest.TestCase):
    setUp=base.CleaningProductTest.setUp
    tearDown=base.CleaningProductTest.tearDown
    post=base.CleaningProductTest.post
    query=base.CleaningProductTest.query

    def test_preview(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)',[('Z',i,'2026-01-01') for i in range(351)])
        sql="SELECT cohort,value FROM observations WHERE cohort='Z' ORDER BY value DESC"
        path,r=self.query(sql)
        self.assertEqual(r['total_rows'],351)
        self.assertEqual(len(r['result']['rows']),200)
        self.assertEqual(r['result']['rows'][0][1],350)
        self.assertEqual(len(self.e.store.require('delivery',r['delivery_id'])['result']['rows']),351)
        self.assertTrue(r['grading']['lineage']['tables'])
        from datetime import datetime
        self.assertGreater((datetime.fromisoformat(r['expires_at'])-datetime.fromisoformat(r['issued_at'])).total_seconds(),6*86400)
        for fmt in ('xlsx','parquet'):
            spec=dict(delivery_id=r['delivery_id'],format=fmt)
            url=path+'/product-file'
            self.post(url,dict(spec,action='prepare'))
            self.assertEqual(self.post(url,dict(spec,action='status'))['status'],'ready')
            import base64
            raw=base64.b64decode(self.post(url,dict(spec,action='pickup'))['file'])
            if fmt=='xlsx':
                book=base.load_workbook(base.BytesIO(raw),read_only=True)
                self.assertGreaterEqual(len(list(book.active.values)),352)
                book.close()
            else:
                self.assertEqual(raw[:4],b'PAR1')
        self.assertEqual(self.query(sql+' LIMIT 100')[1]['total_rows'],100)
        def analyze(op,**body):
            return self.post(path+'/analysis/'+op,dict(body,delivery_id=r['delivery_id']))
        plan=analyze('plan',parent='',steps=[dict(input=0,op='dedup',fields=[])])
        run=analyze('run',parent='',confirmed=True,**plan)
        page=analyze('page',run_id=run['id'])
        self.assertEqual(page['rows'],351)
        self.assertEqual(len(page['preview']),50)
        self.assertGreaterEqual(self.client.post(path+'/analysis/page',headers=base.ADMIN,json=dict(delivery_id=r['delivery_id'],run_id=run['id'],page=4)).status_code,400)
        results=analyze('export',run_id=run['id'],confirmed=True,revision=plan['revision'],format='table')
        self.assertEqual(len(results['rows']),351)

        history=self.client.get('/api/portal/lineage-history',headers=base.ADMIN).json()['items']
        events={item['id']:item for item in history}
        self.assertEqual(events[run['id']]['parent'],r['delivery_id'])
        self.assertEqual(events[run['id']]['trace'],events[r['delivery_id']]['trace'])
        self.assertTrue(events[run['id']]['trace']['tables'])
        self.assertGreaterEqual(sum(e['kind']=='delivery' for e in history),2)
        other=self.client.get('/api/portal/lineage-history',headers={'X-Demo-Role':'requester'})
        self.assertNotIn(run['id'],other.text)
        self.assertEqual(events[r['delivery_id']]['path'],[])
        self.assertEqual(events[run['id']]['path'],[events[run['id']]['title']])
