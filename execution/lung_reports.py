"""Verified synthetic pathology reports. Cache by input hash, never by patient."""
import hashlib, io, json, re
from functools import lru_cache
from PIL import Image
import pymupdf

@lru_cache(maxsize=1)
def reader():
    from platform_core.storage import DomainError
    try:
        from rapidocr_onnxruntime import RapidOCR
        return RapidOCR(intra_op_num_threads=3,inter_op_num_threads=1)
    except ImportError as exc:
        raise DomainError('病理扫描件识别依赖缺失或加载失败，请在平台运行环境执行 python -m pip install -r requirements.txt，再重启服务。',503) from exc
    except Exception as exc:
        raise DomainError('病理识别模型初始化失败，请检查 RapidOCR 模型文件及 ONNX Runtime 与处理器的兼容性。',503) from exc

def pdf_text(data):
    with pymupdf.open(stream=data,filetype="pdf") as doc:
        return doc[0].get_text()

def pathology(data,cache):
    key=hashlib.sha256(data).hexdigest()
    if data.startswith(b'%PDF'):
        text=pdf_text(data)
        score=1.0
    else:
        cache.mkdir(parents=True,exist_ok=True)
        path=cache/(key+'.json')
        try:
            text,score=json.loads(path.read_bytes())
            if not isinstance(text,str) or type(score) not in (float,int) or not 0<=score<=1:
                raise ValueError('invalid OCR cache')
        except (FileNotFoundError,ValueError,TypeError):
            import numpy as np
            im=Image.open(io.BytesIO(data)).convert("RGB")
            engine=reader()
            try:
                lines,_=engine(np.asarray(im)[:,:,::-1].copy())
            except Exception as exc:
                from platform_core.storage import DomainError
                raise DomainError('病理扫描件识别执行失败，请检查 RapidOCR 与 ONNX Runtime 运行环境。',503) from exc
            text='\n'.join(line for _,line,_ in lines or [])
            score=min((float(c) for _,line,c in lines or [] if '结节' in line or '癌' in line),default=0)
            import tempfile
            with tempfile.NamedTemporaryFile(dir=cache,delete=False) as tmp:
                tmp.write(json.dumps([text,score]).encode())
            from pathlib import Path
            Path(tmp.name).replace(path)
    clean=re.sub(r'\s+','',text)
    benign='炎性结节' in clean and '未见恶性证据' in clean
    malignant='肺腺癌' in clean and '属恶性病变' in clean
    label=int(malignant) if benign!=malignant and score>=0.90 and '取材不足' not in clean else None
    return clean,label,score

