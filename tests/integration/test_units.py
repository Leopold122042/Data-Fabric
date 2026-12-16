from contextlib import closing
import sqlite3
import unittest
from platform_core.units import convert, symbol, DomainError
from tests.integration import test_logical_tables as fixture

class Units(unittest.TestCase):
    setUp=fixture.LogicalTablesTest.setUp
    tearDown=fixture.LogicalTablesTest.tearDown
    query=fixture.LogicalTablesTest.query
    post=fixture.LogicalTablesTest.post

    def test_dimensions(self):
        for val,a,b,expected in [(32,'℃','°F',89.6),(212,'°F','°C',100),(1,'MiB','B',1048576),
                (1,'mg/L','µg/mL',1),(175,'厘米','m',1.75),(10,'%','1',.1)]:
            self.assertAlmostEqual(convert(val,a,b),expected)
        for a,b in [('mg/L','mmol/L'),('kg','m'),('USD','CNY')]:
            with self.assertRaises(DomainError):convert(1,a,b)

    def test_mixed(self):
        ids={x['name']:x['id'] for x in self.m.catalog.objects(kind='field')}
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.execute('DELETE FROM observations')
            db.executemany("INSERT INTO observations VALUES (?,?,'2026-01-01')",
                           [('m',1.8),('cm',175),('mm',1680),('mm',1750),('cm',150),('cm',160),('cm',170)])
        body={'name':'统一长度','columns':[{'source':ids['value'],'label':'长度','unit':'cm',
            'conversion':{'mode':'column','field':ids['cohort']}}],'distinct':True}
        pre=self.post(fixture.PATH+'/preview',body)
        self.assertEqual(sorted(pre['rows']),[[150],[160],[168],[170],[175],[180]])
        published=self.post(fixture.PATH+'/publish',body)
        table=self.m.store.require('object',published['id'])['name']
        _,delivery=self.query(f"SELECT c1 FROM {table} WHERE c1 > '1.7 m' ORDER BY c1 LIMIT 20")
        self.assertEqual(delivery['result']['rows'],[[175],[180]])
        self.assertEqual(delivery['result']['units']['c1']['unit'],'cm')
        from execution.result_workbook import result_workbook
        from openpyxl import load_workbook
        from io import BytesIO
        workbook = load_workbook(BytesIO(result_workbook(delivery['result'])))
        self.assertEqual(workbook.active['A1'].value,'c1（cm）')
        path,d=self.query(f"SELECT COUNT(*) AS count, AVG(c1) AS metric_1 FROM {table} WHERE c1 >= 0")
        self.assertEqual(d['result']['rows'],[[6,(150+160+168+170+175+180)/6]])
        self.assertEqual(d['result']['units']['metric_1']['unit'],'cm')
        self.assertNotIn('count',d['result']['units'])

    def test_fixed_and_quality(self):
        ids={x['name']:x['id'] for x in self.m.catalog.objects(kind='field')}
        body={'name':'长度','columns':[{'source':ids['value'],'label':'长度','unit':'cm',
            'conversion':{'mode':'fixed','source':'m'}}],'filters':[{'field':ids['value'],'op':'>','value':'1.5 m'}]}
        pub=self.post(fixture.PATH+'/publish',body)
        table=self.m.store.require('object',pub['id'])['name']
        path,d=self.query(f"SELECT c1 FROM {table} WHERE c1 < 350 ORDER BY c1 LIMIT 20")
        self.assertEqual(d['result']['rows'],[[200],[300]])
        endpoint=path+'/dataset-quality/'
        arg={'delivery_id':d['delivery_id'],'spec':{'name':'检测','purpose':'analysis','modality':'table','grain':'观测'},
             'repair':{'rules':[{'op':'scale','field':'c1','standard':True,'target_unit':'m'}]}}
        pre=self.post(endpoint+'preview',arg)
        saved=self.post(endpoint+'apply',{**arg,'confirmed':True,'preview_token':pre['preview_token']})
        version=self.post(path+'/version-table',dict(delivery_id=d['delivery_id'],product=saved['id']))
        self.assertEqual(version['units']['c1']['unit'],'m')
        self.assertEqual(version['preview'],[[2],[3]])

    def test_embedded(self):
        ids={x['name']:x['id'] for x in self.m.catalog.objects(kind='field')}
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.execute('DELETE FROM observations')
            db.executemany("INSERT INTO observations VALUES (?,1,'2026-01-01')",
                           [('1.8米',),('175cm',),('1680 mm',)])
        body={'name':'长度','columns':[{'source':ids['cohort'],'label':'长度','unit':'cm','conversion':{'mode':'embedded'}}]}
        self.assertEqual(sorted(self.post(fixture.PATH+'/preview',body)['rows']),[[168],[175],[180]])
        with closing(sqlite3.connect(self.data/'his.db')) as db,db:
            db.execute("INSERT INTO observations VALUES ('3 kg',1,'2026-01-01')")
        self.assertNotEqual(self.client.post(fixture.PATH+'/preview',headers=fixture.ADMIN,json=body).status_code,200)
