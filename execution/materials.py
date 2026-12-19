"""File adapters. Each extracted row keeps its original locator."""
import io,json,re,zipfile,hashlib
from pathlib import PurePath
import pandas as pd
from platform_core.storage import DomainError

def require(test,message):
    if not test:raise DomainError(message)

def digest(data):return hashlib.sha256(data).hexdigest()

def pairs(text):
    return {k:v.strip() for k,v in re.findall(r'([\w.-]+)\s*[:：=]\s*([^;；\n|]+)',text)}

def recognize(img):
    from rapidocr_onnxruntime import RapidOCR
    import numpy as np
    engine=RapidOCR(intra_op_num_threads=2,inter_op_num_threads=1)
    lines,_=engine(np.asarray(img.convert('RGB'))[:,:,::-1].copy())
    lines=lines or []
    return '\n'.join(t for _,t,_ in lines),round(sum(float(s) for _,_,s in lines)/max(len(lines),1),4)

def parse(name,data):
    import pymupdf
    from PIL import Image
    ext=PurePath(name).suffix.lower()
    rows=[]
    buf=io.BytesIO(data)
    def add(row,loc):
        rows.append({**row,'_source':name,'_position':str(loc)})
    def document(text,loc,**kw):
        add({**pairs(text),'text':text.strip(),**kw},loc)
    def table(df,tab=''):
        for i,r in enumerate(df.to_dict('records'),2):add(r,tab+str(i))
    if ext in ('.csv','.tsv'):
        table(pd.read_csv(buf,sep='\t' if ext=='.tsv' else ',',dtype=str))
    elif ext in ('.xlsx','.xls'):
        for sheet,df in pd.read_excel(buf,sheet_name=None,dtype=str).items():table(df,sheet+'!')
    elif ext=='.parquet':table(pd.read_parquet(buf))
    elif ext in ('.json','.jsonl','.geojson','.yaml','.yml','.xml'):
        if ext=='.xml':
            from defusedxml.ElementTree import fromstring
            x=[{**r.attrib,**{c.tag:c.text for c in r}} for r in fromstring(data)]
        elif ext=='.jsonl':x=[json.loads(l) for l in data.splitlines() if l.strip()]
        elif ext in ('.yaml','.yml'):
            import yaml
            x=yaml.safe_load(data)
        else:x=json.loads(data)
        if isinstance(x,dict):x=next((x[k] for k in ('features','rows','records','data') if isinstance(x.get(k),list)),[x])
        table(pd.json_normalize(x))
    elif ext=='.pdf':
        with pymupdf.open(stream=data,filetype='pdf') as pdf:
            for i,page in enumerate(pdf,1):
                text=page.get_text(sort=True)
                if text.strip():
                    lines=[l for l in text.splitlines() if l.strip()]
                    if len(lines)>1 and all(len(pairs(l))>=2 for l in lines):
                        for no,l in enumerate(lines,1):document(l,f'{i}:{no}')
                    else:document(text,i)
                else:
                    pix=page.get_pixmap(dpi=160)
                    text,score=recognize(Image.open(io.BytesIO(pix.tobytes('png'))))
                    document(text,i,ocr_confidence=score)
                for t in page.find_tables().tables:
                    if t.row_count>1:table(t.to_pandas(),f'{i}/')
    elif ext=='.docx':
        import docx
        doc=docx.Document(buf)
        for i,p in enumerate(doc.paragraphs,1):
            if p.text.strip():document(p.text,i)
        for i,t in enumerate(doc.tables):
            cells=[[c.text for c in r.cells] for r in t.rows]
            if cells:table(pd.DataFrame(cells[1:],columns=cells[0]),f'T{i+1}/')
    elif ext in ('.jpg','.jpeg','.png','.tiff','.tif','.bmp'):
        with Image.open(buf) as img:
            text,score=recognize(img)
            document(text,1,width=img.width,height=img.height,ocr_confidence=score,image_id=digest(data))
    elif ext in ('.txt','.md','.log'):
        for i,l in enumerate(data.decode('utf-8-sig').splitlines(),1):
            if l.strip():document(l,i)
    elif ext in ('.wav','.flac','.mp3'):
        import soundfile
        import numpy as np
        with soundfile.SoundFile(buf) as f:
            for i,chunk in enumerate(f.blocks(blocksize=f.samplerate)):
                add(dict(second=i,sample_rate=f.samplerate,channels=f.channels,rms=float(np.sqrt(np.mean(chunk**2)))),i)
    elif ext in ('.mp4','.mov','.avi'):
        import tempfile,cv2
        with tempfile.NamedTemporaryFile(suffix=ext,delete_on_close=False) as f:
            f.write(data);f.close()
            video=cv2.VideoCapture(f.name)
            try:
                fps=video.get(cv2.CAP_PROP_FPS) or 1
                for i in range(int(video.get(cv2.CAP_PROP_FRAME_COUNT))):
                    ok,img=video.read()
                    if not ok:break
                    if i%max(1,round(fps))==0:add(dict(second=i/fps,width=img.shape[1],height=img.shape[0],brightness=float(img.mean())),i)
            finally:video.release()
    elif ext=='.dcm':
        import pydicom
        ds=pydicom.dcmread(buf,stop_before_pixels=True)
        add({k:str(ds.get(k,'')) for k in ('Modality','Rows','Columns','SliceThickness','BodyPartExamined')},1)
    elif ext=='.nii':
        import nibabel
        img=nibabel.Nifti1Image.from_bytes(data)
        add(dict(shape=str(img.shape),voxel_size=str(img.header.get_zooms())),1)
    elif ext in ('.nc','.h5','.hdf5'):
        if ext=='.nc':
            import netCDF4
            with netCDF4.Dataset('data',memory=data) as ds:
                for k,v in ds.variables.items():add(dict(variable=k,shape=str(v.shape),dtype=str(v.dtype)),k)
        else:
            import h5py
            with h5py.File(buf,'r') as ds:
                ds.visititems(lambda k,v:add(dict(variable=k,shape=str(v.shape),dtype=str(v.dtype)),k) if isinstance(v,h5py.Dataset) else None)
    elif ext=='.zip':
        with zipfile.ZipFile(buf) as z:
            require(sum(i.file_size for i in z.infolist())<=100*1024**2,'请拆分超过 100 MB 的解压内容')
            for i in z.infolist():
                if not i.is_dir():
                    require(not i.filename.lower().endswith('.zip'),'请先展开内层压缩包')
                    rows.extend(parse(name+'/'+i.filename,z.read(i)).to_dict('records'))
    else:raise DomainError('无法解析 '+ext+'，请使用支持的格式')
    require(rows,'未发现可解析的内容')
    df=pd.DataFrame(rows)
    df.columns=df.columns.map(str)
    return df

DOMAINS={'医疗健康':('glucose','readmission'),'城市环境':('pm25','pollution'),'工业制造':('vibration','failure'),
 '交通运输':('speed','congestion'),'金融业务':('amount','anomaly'),'电商零售':('price','purchase'),
 '科研文献':('citations','high_impact'),'教育教学':('study_hours','pass_exam'),'农业生产':('moisture','low_yield'),
 '能源电力':('load_kw','peak'),'客户服务':('wait_seconds','complaint'),'政务管理':('processing_days','overdue')}

def example(domain,day):
    import pymupdf,random,docx
    metric,target=DOMAINS[domain]
    rng=random.Random(domain+day)
    records=[]
    word=docx.Document()
    pdf=pymupdf.open()
    for i in range(120):
        if i%30==0:page=pdf.new_page()
        x=rng.randint(1,100)
        k=f'E{i:04}'
        records.append(dict(entity_id=k,date=day,**{metric:None if i%23==0 else x},region=' R'+str(i%5)+' '))
        word.add_paragraph(f'entity_id: {k}; {target}: {int(x+rng.gauss(0,18)>53)}')
        page.insert_text((24,30+i%30*24),f'entity_id: {k}; history_score: {rng.randrange(100)}')
    return [(domain+'.csv',pd.DataFrame(records+records[:4]).to_csv(index=False).encode()),
            ('observations.pdf',pdf.tobytes()),('labels.docx',save_doc(word))]

def save_doc(word):
    f=io.BytesIO();word.save(f);return f.getvalue()



def build(frames,plan):
    import numpy as np
    import pymupdf
    from sklearn.model_selection import GroupShuffleSplit
    mode=plan['mode']
    key=plan.get('key','')
    label=plan.get('label','')
    chosen=list(dict.fromkeys(plan['fields']))
    require(chosen and mode in ['training','table','rag','forecast'],'请指定输出字段和产品类型')
    report={'inputs':[],'join':key,'mode':mode}
    clean=[]
    for i,(name,df) in enumerate(frames):
        df=df.copy().replace(r'^\s*$',pd.NA,regex=True)
        for col in df:
            if not pd.api.types.is_numeric_dtype(df[col]):df[col]=df[col].map(lambda v:str(v).strip() if not pd.isna(v) else None)
        n=len(df)
        df=df.drop_duplicates(subset=[k for k in df if not k.startswith('_')])
        report['inputs'].append(dict(name=name,rows=n,duplicates=n-len(df),missing=df.isna().sum().to_dict()))
        if key and len(frames)>1:
            require(key in df,'缺少关联字段 '+key+' · '+name)
            df=df.dropna(subset=[key]).copy()
            df[key]=df[key].astype(str)
            df=df.rename(columns={k:f'{k}_{i}' for k in ('_source','_position') if k in df})
        clean.append(df)
    if len(clean)>1 and key:
        full=clean[0]
        for df in clean[1:]:
            require(not df[key].duplicated().any(),'右表关联键存在多个值，请调整关联粒度或先聚合')
            full=full.merge(df,how='left',on=key,validate='many_to_one',suffixes=('',f'_{len(full.columns)}'))
    else:full=pd.concat(clean,ignore_index=True)
    require(set(chosen)<=set(full),'字段不存在，请核对所选文件')
    if mode in ('training','forecast'):
        require(label in full and key in full and label!=key,'训练需要有效的分组键与标签')
        chosen=[c for c in chosen if c not in (label,key)]
        require(chosen,'请至少选择一个特征')
    cols=list(dict.fromkeys(chosen+([label,key] if mode in ('training','forecast') else [])))
    for kind in ('numeric','dates'):
        for k in filter(None,(v.strip() for v in re.split('[,，]',plan.get(kind,'')))):
            require(k in cols and k!=key,'请核对类型转换字段 '+k)
            if kind=='numeric':full[k]=pd.to_numeric(full[k],errors='coerce').replace([np.inf,-np.inf],np.nan)
            else:full[k]=pd.to_datetime(full[k],errors='coerce',utc=True,format='mixed').dt.strftime('%Y-%m-%dT%H:%M:%SZ')
    if plan.get('mask'):
        for k in cols:
            if k!=key:
                full[k]=full[k].map(lambda x:re.sub(r'(?<![0-9])(?:[0-9]{17}[0-9Xx]|1[3-9][0-9]{9})(?![0-9])|[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+','[已遮盖]',x) if isinstance(x,str) else x)
    report['fields']={k:dict(missing=int(full[k].isna().sum()),unique=int(full[k].nunique()),dtype=str(full[k].dtype)) for k in cols}
    rejected=full[full[cols].isna().any(axis=1)]
    valid=full.dropna(subset=cols).copy()
    report.update(total=len(full),rejected=len(rejected),accepted=len(valid),coverage=round(len(valid)*100/max(1,len(full)),2))
    require(len(valid)>0,'没有完整样本，请检查字段和关联方式')
    threshold=float(plan.get('coverage',0))
    report['passed']=report['coverage']>=threshold
    report['required_coverage']=threshold
    output=valid[cols].copy()
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as z:
        def write(path,x):z.writestr(path,json.dumps(x,ensure_ascii=False,indent=2,default=str))
        def export(name,df):
            z.writestr(name+'.parquet',df.to_parquet(index=False))
            z.writestr(name+'.jsonl',df.to_json(orient='records',lines=True,force_ascii=False,date_format='iso'))
        if mode in ('training','forecast'):
            ratio=plan.get('ratio',[70,20,10])
            require(isinstance(ratio,list) and len(ratio)==3 and all(type(v) in (int,float) and v>0 for v in ratio),'请填写三个正数作为训练、验证、测试权重')
            require(output[key].nunique()>=3,'至少需要三个独立实体来划分训练、验证和测试集')
            report['split_weights']=ratio
            def split(df,ratio):
                a,b=next(GroupShuffleSplit(test_size=ratio,n_splits=1,random_state=42).split(df,groups=df[key]))
                return df.iloc[a],df.iloc[b]
            try:
                rest,test=split(output,ratio[2]/sum(ratio))
                train,val=split(rest,ratio[1]/sum(ratio[:2]))
            except ValueError:raise DomainError('当前实体数无法满足划分比例，请调整权重或增加样本')
            partitions=[]
            for n,d in [('train',train),('validation',val),('test',test)]:
                partitions.extend(dict(row=int(idx),split=n,position=i) for i,idx in enumerate(d.index))
                export('dataset/'+n,d.drop(columns=key))
                report[n]=dict(rows=len(d),groups=d[key].nunique(),labels=d[label].value_counts().head(20).to_dict())
            write('metadata/splits.json',partitions)
            if mode=='forecast':
                from sklearn.ensemble import RandomForestClassifier
                from sklearn.metrics import accuracy_score
                model=RandomForestClassifier(n_estimators=60,random_state=42)
                model.fit(train[chosen].astype(float),train[label].astype(str))
                pred=model.predict(test[chosen].astype(float))
                report['test_accuracy']=accuracy_score(test[label].astype(str),pred)
                export('predictions',pd.DataFrame(dict(expected=test[label].astype(str),prediction=pred)))
            output=output.drop(columns=key)
        if mode=='rag':
            from sklearn.feature_extraction.text import TfidfVectorizer
            from scipy.sparse import save_npz
            chunks=[]
            for idx,r in output.iterrows():
                text=' '.join(map(str,r))
                for i in range(0,len(text),450):
                    chunks.append(dict(row=int(idx),offset=i,text=text[i:i+500]))
            output=pd.DataFrame(chunks)
            vec=TfidfVectorizer(analyzer='char',ngram_range=(1,3),max_features=20000)
            matrix=vec.fit_transform(output.text)
            mem=io.BytesIO();save_npz(mem,matrix)
            z.writestr('index/tfidf.npz',mem.getvalue())
            write('index/terms.json',vec.get_feature_names_out().tolist())
            write('index/idf.json',vec.idf_.tolist())
        export('dataset/full',output)
        export('quality/rejected',rejected[cols].assign(_missing=[','.join(k for k in cols if pd.isna(r[k])) for _,r in rejected.iterrows()]))
        loc=[k for k in valid if k.startswith(('_source','_position'))]
        if loc:export('metadata/locations',valid[loc].assign(row=valid.index,full_position=range(len(valid))))
        write('metadata/schema.json',{k:str(t) for k,t in output.dtypes.items()})
        write('metadata/lineage.json',plan)
        write('quality/report.json',report)
        pdf=pymupdf.open();page=pdf.new_page()
        page.insert_text((48,60),'Data quality report',fontsize=20)
        for i,k in enumerate(['total','accepted','rejected','coverage','required_coverage','passed','test_accuracy']):
            if k in report:page.insert_text((48,115+i*26),f'{k}: {report[k]}')
        z.writestr('quality/report.pdf',pdf.tobytes())
        z.writestr('README.txt','完整样本见 dataset/full。训练文件不含分组键。缺失行单独存放。预测为随机森林分类测试，不代表生产性能。模拟数据仅用于流程验证。')
    return out.getvalue(),report,json.loads(output.head(10).to_json(orient='records',date_format='iso'))
