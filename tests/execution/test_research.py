import unittest
from execution.aggregate_worker import dispatch
from platform_core.storage import DomainError


class ResearchMethodsTest(unittest.TestCase):
    def compute(self,method,pairs):
        return dispatch(['research',[],{'method':method,'pairs':pairs},0,None])

    def test_regression_and_correlation(self):
        pairs=[[i,2*i+1] for i in range(10)]
        result=self.compute('regression',pairs)
        self.assertEqual([result[k] for k in ('训练行数','测试行数','斜率','截距','测试集 MAE','测试集 RMSE')],[8,2,2,1,0,0])
        self.assertAlmostEqual(self.compute('correlation',pairs)['相关系数 r'],1)

    def test_arithmetic_and_missing(self):
        for method,expected in [('add',6),('subtract',2),('multiply',8),('divide',2)]:
            result=self.compute(method,[[4,2],[None,3]]+([[2,0]] if method=='divide' else []))
            self.assertEqual(result['有效行数'],1)
            self.assertEqual(result['平均值'],expected)

    def test_invalid_input(self):
        for method in ('unknown','regression','correlation'):
            with self.assertRaises(DomainError):
                self.compute(method,[[1,2],[1,3]])

class TypedResearchTest(unittest.TestCase):
    def test_identifiers(self):
        from execution.research import METHODS,capabilities
        rules={k:{'classification':'public'} for k in ('patient_id','dept','gender')}
        rows=[['101','内科','女'],['101','外科','女'],['102','内科','男']]
        types,opts=capabilities({'columns':list(rules),'rows':rows},rules,METHODS)
        self.assertEqual(types['patient_id'],'标识')
        self.assertNotIn('summary',opts)
        self.assertNotIn('patient_id',opts['frequency']['x'])
        self.assertEqual(opts['association']['x'],['patient_id'])
        pairs=[r[:2] for r in rows]
        for method,key,value in [('association','关联多个值的标识数',1),('distinct','去重数量',2)]:
            result=dispatch(['research',[],{'method':method,'pairs':pairs},0,None])
            self.assertEqual(result['metrics'][key],value)
            self.assertNotIn('101',str(result))
        cross=dispatch(['research',[],{'method':'cross','pairs':[r[1:] for r in rows]},0,None])
        self.assertEqual(len(cross['table']['rows']),3)

    def test_text_rules_and_keywords(self):
        from execution.research import categories
        pairs=[['咳嗽、咳嗽',None],['咳嗽，发热',None],['其他',None],[None,None]]
        result=dispatch(['research',[],{'method':'keywords','pairs':pairs},0,None])
        self.assertIn(['咳嗽',2,66.67],result['table']['rows'])
        rules=categories('呼吸道：咳嗽、咳痰\n发热：发热')
        result=dispatch(['research',[],{'method':'classify','pairs':pairs,'rules':rules},0,None])
        self.assertEqual(result['table']['rows'][0],['呼吸道',2,66.67])
        self.assertEqual(result['metrics']['排除行数'],1)
        with self.assertRaises(DomainError):
            categories('不合法')
