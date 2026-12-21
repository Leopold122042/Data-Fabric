import unittest
from unittest.mock import patch
from api.lung_training import matches,propose
from execution.lung_product import LABELS,USED,CONFIG
from execution.lung_reports import pathology

class LungTrainingTest(unittest.TestCase):
    def test_intent(self):
        self.assertTrue(matches("用影像和病历构建肺结节良恶性多模态训练集"))
        self.assertFalse(matches("按区统计气温"))
        self.assertFalse(matches("肺结节影像有多少个"))
        with patch('api.lung_training.resolve',return_value=[{}]):
            p=propose(None,None,"肺结节分类模型 8:1:1，完整率至少98%")
            self.assertEqual(p['ratios'],[80,10,10])
            self.assertEqual(p['minimum'],98)
            revised=propose(None,None,'肺结节训练集 70:15:15\n修改要求：训练集比例调整为80%',prior=dict(ratios=[70,15,15],size=128,minimum=97))
            self.assertEqual((revised['ratios'],revised['size'],revised['minimum']),([80,10,10],128,97))
    def test_scope(self):
        self.assertEqual(len(LABELS),16)
        self.assertNotIn('followup',USED)
        self.assertEqual(len(CONFIG['relations']),19)
    def test_uncertain(self):
        for text,label in [('取材不足，未能确定性质。',None),('炎性结节，未见恶性证据。',0),('肺腺癌，属恶性病变。',1),('炎性结节，未见恶性证据。肺腺癌，属恶性病变。',None)]:
            with patch('execution.lung_reports.pdf_text',return_value=text):
                self.assertEqual(pathology(b'%PDF',None)[1],label)


class ColdStartTest(unittest.TestCase):
    def test_ocr_runtime_missing(self):
        import sys
        from execution.lung_reports import reader
        from platform_core.storage import DomainError
        reader.cache_clear()
        with patch.dict(sys.modules, {'rapidocr_onnxruntime':None}):
            with self.assertRaisesRegex(DomainError,'requirements.txt'):
                reader()

    def test_archive_retry_and_integrity(self):
        import tempfile,zipfile,httpx
        from pathlib import Path
        from api.lung_training import ensure_archive
        from execution.lung_product import sha
        from platform_core.storage import DomainError
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'raw.zip'
            key='病理/检查.jpg'
            inventory={key:sha(b'input')}
            def partial():
                yield key,b'input'
                raise httpx.ReadTimeout('interrupted')
            with patch('api.lung_training.github',side_effect=[partial(),[(key,b'input')]]) as fetch:
                ensure_archive(path,{},inventory)
                ensure_archive(path,{},inventory)
                self.assertEqual(fetch.call_count,2)
            with zipfile.ZipFile(path,'w') as z:z.writestr(key,b'corrupt')
            with patch('api.lung_training.github',return_value=[(key,b'changed')]):
                with self.assertRaisesRegex(DomainError,'版本'):
                    ensure_archive(path,{},inventory)
            self.assertFalse(path.exists())
            self.assertEqual(len(list(Path(root).glob('*.invalid-*'))),1)


class TrainingAccessTest(unittest.TestCase):
    def test_grant_is_limited_to_recipe_and_directory_version(self):
        from types import SimpleNamespace
        from platform_core.grant_scope import context, matches
        from api.lung_training import training_scope
        binding=dict(recipe='lung-classification-v1',sid='folder_demo',revision='r1')
        grant=dict(id='req',owner='member',training=binding,status='已批准',
                   scope='training',binding=binding,updated_at='2026-01-01')
        self.assertEqual(context(None,grant),{'training':binding})
        self.assertFalse(matches(grant,{}))
        scope=SimpleNamespace(store=SimpleNamespace(list=lambda kind:[grant]),
                              all_grants={'field':[grant]})
        for revision,expected in [('r1',1),('r2',0)]:
            scoped,audit=training_scope(scope,{'id':'member'},'folder_demo',revision)
            self.assertEqual(len(scoped.grants['field']),expected)
            self.assertEqual(len(audit['approvals']),expected)

    def test_missing_authorization_stops_before_file_read(self):
        from api.lung_training import run
        from platform_core.storage import DomainError
        plan=dict(sid='folder_demo',revision='r1',missing=['field'])
        with patch('api.lung_training.resolve',return_value=(plan,{},None,{})),patch('execution.lung_product.read_tables') as read:
            with self.assertRaisesRegex(DomainError,'权限'):
                run(None,dict(role='requester'),dict(plan,confirmed=True,missing=[]),None)
            read.assert_not_called()
