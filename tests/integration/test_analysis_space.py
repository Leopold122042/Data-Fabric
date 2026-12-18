from unittest import TestCase
from tests.integration import test_grading


class PersonalAnalysis(TestCase):
    setUp = test_grading.GradeTest.setUp
    tearDown = test_grading.GradeTest.tearDown
    post = test_grading.GradeTest.post
    query = test_grading.GradeTest.query
    sample = test_grading.GradeTest.sample

    def test_index_and_recipe(self):
        test_grading.GradeTest.more_rows(self)
        path, _, ref = self.sample()
        base = '/api/portal/my-analysis/'
        self.post(base+'save', {**ref,'name':'我的分析'})
        item = self.post(base+'list', {})['items'][0]
        self.assertEqual(item['name'],'我的分析')
        self.assertTrue(item['expires'])
        self.assertNotIn('result',item)
        self.post(base+'remove',ref)
        self.assertNotIn('name',self.post(base+'list',{})['items'][0])
        self.assertTrue(self.post(base+'draft',ref)['sql'])
        body = {'delivery_id':ref['delivery']}
        plan = self.post(path+'/analysis/plan',{**body,'goal':'整行去重','cleaning':True})
        run = self.post(path+'/analysis/run',{**body,**plan,'confirmed':True})
        recipe = self.post(base+'recipe',{**ref,'run':run['id']})
        self.assertEqual(recipe['steps'],plan['steps'])
        quality=self.post(path+'/dataset-quality/auto',body)
        opts=self.post(base+'recipe',{**ref,'run':quality['id'],'kind':'dataset_quality_product'})
        self.assertTrue(opts['automatic'])
        self.assertEqual(self.post(base+'list',{})['items'][0]['versions'][0]['id'],run['id'])
