"""Verified synthetic pathology reports. Cache by input hash, never by patient."""
import hashlib, io, json, re
from functools import lru_cache
from PIL import Image
import pymupdf

@lru_cache(maxsize=1)
def reader():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(intra_op_num_threads=3,inter_op_num_threads=1)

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
        if path.exists():
            text,score=json.loads(path.read_bytes())
        else:
            import numpy as np
            im=Image.open(io.BytesIO(data)).convert("RGB")
            lines,_=reader()(np.asarray(im)[:,:,::-1].copy())
            text='\n'.join(line for _,line,_ in lines or [])
            score=min((float(c) for _,line,c in lines or [] if '结节' in line or '癌' in line),default=0)
            path.write_bytes(json.dumps([text,score]).encode())
    clean=re.sub(r'\s+','',text)
    benign='炎性结节' in clean and '未见恶性证据' in clean
    malignant='肺腺癌' in clean and '属恶性病变' in clean
    label=int(malignant) if benign!=malignant and score>=0.90 and '取材不足' not in clean else None
    return clean,label,score

