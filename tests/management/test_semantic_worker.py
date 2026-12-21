import unittest
import tempfile
from pathlib import Path
from management.store import Store
from management.catalog.service import Catalog
from management.catalog.field_library import FieldLibrary
from management.catalog.semantic_worker import SemanticWorker

class Semantics(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'test.db')
        self.catalog=Catalog(self.store)
        self.worker=SemanticWorker(self.store)
        self.library=FieldLibrary(self.store)
        self.scan('TEXT')

    def scan(self,kind):
        names=['observed_at','thing']
        self.catalog.ingest('example',{'tables':{'observations':{'columns':names,
            'column_details':[{'name':n,'type':kind} for n in names]}}})

    def generate(self,ctx,model):
        return {k:['记录时间','该记录的采集时间','采集时间,登记时间','','时间','趋势分析','普通',95 if k=='observed_at' else 40]
                for k in ctx['目标字段']}

    def test_review_and_manual(self):
        self.worker.process(self.generate)
        self.assertEqual(len(self.library.confirmed()),1)
        r=self.library.match('按采集时间查询')['items'][0]
        self.library.save(r['id'],dict(expected_version=r['version'],label='管理员指定名称'), 'admin',manual=True)
        self.scan('TIMESTAMP')
        self.worker.process(self.generate)
        self.assertEqual(self.store.require('field_definition',r['id'])['label'],'管理员指定名称')

    def test_failure_and_retry(self):
        self.worker.process(lambda *_:{})
        self.assertTrue(all(r['semantic_state']=='retry' for r in self.library.items()))
        self.assertFalse(self.library.confirmed())
        self.scan('TIMESTAMP')
        self.worker.process(self.generate)
        self.assertEqual(len(self.library.confirmed()),1)

    def test_concurrent_edit(self):
        def edit(ctx,model):
            r=next(r for r in self.library.items() if r['name']=='observed_at')
            self.library.save(r['id'],dict(expected_version=r['version'],label='人工编辑'),'admin',manual=True)
            return self.generate(ctx,model)
        self.worker.process(edit)
        self.assertFalse(self.library.confirmed())

    def test_restore_only_unchanged_confirmation_and_do_not_retry_it(self):
        self.worker.process(self.generate)
        row=next(iter(self.library.confirmed().values()))
        for _ in range(2):
            row=self.store.save('field_definition',row['id'],{**row,'status':'review_required',
                'confirmed_by':None,'semantic_state':'retry'},row['version'],'semantic-worker','自动理解字段语义')
        self.worker.restore_confirmations()
        self.assertIn(row['id'],self.library.confirmed())
        self.worker.process(lambda *_:{})
        self.assertIn(row['id'],self.library.confirmed())
        self.scan('TIMESTAMP')
        self.worker.restore_confirmations()
        self.assertNotIn(row['id'],self.library.confirmed())

    def test_repeat_failure_goes_to_review_once_across_restarts(self):
        from unittest.mock import patch
        self.worker.process(lambda *_:{})
        SemanticWorker(self.store).process(lambda *_:self.fail('cooldown was lost'))
        with patch('management.catalog.semantic_worker.time.time',return_value=1e11):
            SemanticWorker(self.store).process(lambda *_:{})
        previous=self.library.items()
        self.assertTrue(all(r['status']=='review_required' and r['semantic_state']=='review' for r in previous))
        SemanticWorker(self.store).process(lambda *_:self.fail('review should not retry'))
        self.assertEqual(previous,self.library.items())
        self.scan('TIMESTAMP')
        self.worker.process(self.generate)
        self.assertEqual(len(self.library.confirmed()),1)
