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
