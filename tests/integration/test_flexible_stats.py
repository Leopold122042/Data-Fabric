import unittest
import pandas as pd
from execution.composer import normalize,apply_step,lineage_for
from platform_core.storage import DomainError


class FlexibleStatsTest(unittest.TestCase):
    def setUp(self):
        self.df=pd.DataFrame(dict(patient_id=[1,1,2,None],dept=['a','a','b','b'],age=[20,31,40,None]))

    def run_step(self,op,fields,**options):
        step=normalize([dict(id='1',op='read',table='t',fields=list(self.df)),
                        dict(id='2',op=op,input='1',fields=fields,**options)])[1]
        out=apply_step(step,[self.df])
        return out,lineage_for(step,out,[dict(id='1',columns=list(self.df))],{})

    def test_global_and_grouped(self):
        self.assertEqual(self.run_step('distinct_count',['patient_id'])[0].iloc[0,0],2)
        self.assertEqual(self.run_step('distinct_count',['dept','patient_id'])[0]['去重数'].tolist(),[1,1])
        self.assertEqual(self.run_step('count',[])[0].iloc[0,0],4)
        self.df=self.df.iloc[:0]
        self.assertEqual(self.run_step('distinct_count',['patient_id'])[0].iloc[0,0],0)

    def test_metrics(self):
        metrics=[dict(op='rows'),dict(op='distinct',fields=['patient_id','dept'],name='人数'),
                 dict(op='mean',fields=['age'],name='平均年龄',digits=1)]
        out,refs=self.run_step('aggregate',['dept'],metrics=metrics)
        self.assertEqual(out.values.tolist(),[['a',2,1,25.5],['b',2,1,40]])
        self.assertEqual(refs['平均年龄'],['1.dept','1.age'])
        with self.assertRaises(DomainError):self.run_step('aggregate',[],metrics=metrics+metrics)

    def test_quality_and_names(self):
        result,_=self.run_step('impute',['age','dept'],method='auto')
        self.assertEqual(result.age.iloc[-1],31)
        self.assertEqual(result.attrs['imputation'],{'age':{'method':'median','rows':1}})
        self.assertEqual(len(self.run_step('partition',['age'],method='missing')[0]),1)
        out,refs=self.run_step('select',['age'],aliases={'age':'年龄'})
        self.assertEqual(refs,{'年龄':['1.age']})

    def test_composite_join(self):
        step=normalize([dict(id=k,op='read',table=k,fields=list(self.df)) for k in ('a','b')]+[
            dict(id='c',op='join',input='a',right='b',fields=['dept','dept','age','age'])])[-1]
        self.assertEqual(len(apply_step(step,[self.df,self.df])),3)

