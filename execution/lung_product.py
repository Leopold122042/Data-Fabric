"""Training product for the registered synthetic lung directory."""
import html, hashlib, io, json, re, sqlite3, zipfile
from collections import Counter, defaultdict
from pathlib import Path
from contextlib import closing
import pandas as pd
import numpy as np
from PIL import Image,ImageOps
from docx import Document
from .lung_reports import pathology,pdf_text
from platform_core.storage import DomainError

ROOT=Path(__file__).resolve().parents[1]
CONFIG=json.loads((ROOT/'medical-demo-sources/lung_multimodal/catalog.json').read_text('utf8'))
LABELS={('index' if label=='目录文件索引' else label.split(' · ')[-1].split('/')[-1].split('.')[0]):label for label in CONFIG['tables']}
USED=[k for k in LABELS if k not in ('facilities','followup')]
STEPS=['核验目录版本与原始文件哈希','按机构和本地编号映射患者','按检查与结节定位病理标本，解析 PDF 与扫描件','按就诊和机构统一检验单位，计算年龄与 BMI','解析病历及对应结节描述，排除病理和随访文本','解码双幅影像并统一尺寸','按患者划分，只用训练集拟合填补和标准化参数','核对样本、标签、跨集合重复和文件可读性，打包交付']
def sha(b):return hashlib.sha256(b).hexdigest()
def ident(x):return sha(('lung-v1:'+str(x)).encode())[:24]

def read_tables(db,tables):
    out={}
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True)) as con:
        for k in USED:
            name=tables[k]
            if not re.fullmatch(r'dir_[a-zA-Z0-9_]+',name):raise DomainError('目录表名已变化')
            out[k]=pd.read_sql_query('SELECT * FROM "'+name+'"',con)
    idx=out['index']
    h=hashlib.sha256()
    for item in sorted(zip(idx.file,idx.sha256)):
        h.update(json.dumps(item).encode()+b'\n')
    if h.hexdigest()!=CONFIG['manifest_sha256']:raise DomainError('目录版本变化，请重新核对病理与影像归属。')
    return out

def features(t,progress=lambda *args:None):
    patient=t['patient'].merge(t['identity_map'],on=['site','local_id'],how='outer',validate='1:1')
    progress('link',0,len(t['specimen']))
    cohort=t['specimen'].merge(t['tracking'][['exam_id','target']].drop_duplicates(),how='left',indicator=True,on=['exam_id','target'],validate='m:1')
    for table,keys in [(t['exam'],['exam_id']),(t['encounter'],['enc_id']),(patient,['site','local_id']),(t['checkup'],['enc_id'])]:
        cohort=cohort.merge(table,how='left',on=keys,validate='m:1')
    cohort['tracked']=cohort.pop('_merge').eq('both')
    progress('clinical',0,len(cohort))
    cohort=cohort.merge(t['sex_dictionary'].rename(columns={'code':'sex_code','meaning':'sex'}),on=['site','sex_code'],how='left',validate='m:1')
    def date(col):return pd.to_datetime(cohort[col],errors='coerce')
    cohort['age']=((date('exam_date')-date('birth_date')).dt.days/365.2425).floordiv(1)
    cohort['sex_male']=cohort.sex.map({'男':1.,'女':0.})
    height=pd.to_numeric(cohort.height,errors='coerce')*cohort.height_unit.map({'cm':.01,'m':1})
    weight=pd.to_numeric(cohort.weight,errors='coerce').where(cohort.weight_unit.eq('kg'))
    cohort['bmi']=(weight/height.pow(2)).where((date('measured')<=date('exam_date')) & height.between(.5,2.6))
    cohort['bmi']=cohort.bmi.where(cohort.bmi.between(8,90))
    cohort['age']=cohort.age.where(cohort.age.between(0,120))
    progress('labs',0,len(cohort))
    lab=pd.concat([t['lab'],t['markers']]).drop_duplicates()
    lab=lab.merge(cohort[['enc_id','site','exam_date']].drop_duplicates(),on='enc_id')
    lab=lab.merge(t['lab_dictionary'],on=['site','code'],validate='m:1')
    days=(pd.to_datetime(lab.exam_date,errors='coerce')-pd.to_datetime(lab.collected,errors='coerce')).dt.days
    lab=lab.loc[days.between(0,90)].copy()
    conv=(lab.unit=='g/dL') & (lab.canonical_unit=='g/L')
    equiv=(lab.unit=='ug/L') & (lab.canonical_unit=='ng/mL')
    lab['value']=pd.to_numeric(lab.value,errors='coerce')*np.where(conv,10.,1.)
    valid=(conv|equiv|lab.unit.eq(lab.canonical_unit)) & np.isfinite(lab.value) & lab.value.ge(0)
    valid&=lab.canonical_unit.ne('%')|lab.value.le(100)
    good=lab[valid].sort_values(['collected','test_id']).drop_duplicates(['enc_id','meaning'],keep='last')
    wide=good.pivot(index='enc_id',columns='meaning',values='value')
    units={'age':'years','bmi':'kg/m²','sex_male':'男=1，女=0',**dict(zip(good.meaning,good.canonical_unit))}
    return cohort.join(wide,on='enc_id'),units,dict(converted=int((conv|equiv).sum()),invalid=int((~valid).sum()))

def note(data,path,expected):
    if path.endswith('.pdf'):txt=pdf_text(data)
    else:txt='\n'.join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    if expected not in txt:return ''
    return '\n'.join(x.strip() for x in txt.splitlines() if x.strip() and not re.search(r'机构|模拟|合成|医院|就诊号|报告号|病理|良性|恶性|腺癌|随访|\d{4}-\d{2}-\d{2}',x))

def training_tables(db,tables,archive):
    t=read_tables(db,tables)
    if any(not v.empty for k,v in t.items() if k!='index'):
        return t
    # A metadata-only publication retains the verified index but no business rows.
    import tempfile
    from management.catalog.directory_index import build as index_files
    hashes=dict(zip(t['index'].file,t['index'].sha256))
    files={LABELS[k].split(' · ')[0] for k in USED if k!='index'}
    with tempfile.TemporaryDirectory() as tmp,zipfile.ZipFile(archive) as src:
        def entries():
            for key in sorted(files):
                data=src.read(key)
                if sha(data)!=hashes.get(key):
                    raise DomainError('结构化文件与登记版本不一致，请重新扫描。',409)
                yield key,data
        path=Path(tmp)/'tables.sqlite'
        snapshot,summary=index_files(path,'training',entries())
        names={v['logical_label']:name for name,v in snapshot['tables'].items()}
        with closing(sqlite3.connect(path)) as con:
            for key in USED:
                if key=='index':continue
                name=names.get(LABELS[key])
                if not name or not re.fullmatch(r'dir_[a-zA-Z0-9_]+',name):
                    raise DomainError('原始归档未能恢复所需逻辑表，请核对来源版本。',409)
                frame=pd.read_sql_query('SELECT * FROM "'+name+'"',con)
                if list(frame.columns)!=list(t[key].columns):
                    raise DomainError('原始归档与登记字段不一致，请重新扫描。',409)
                t[key]=frame
    return t

def build(db,tables,archive,cache,ratios=(70,15,15),minimum=95,size=224,progress=lambda *args:None):
    t=training_tables(db,tables,archive)
    progress('features',len(t['specimen']),len(t['specimen']))
    df,units,labs=features(t,progress)
    progress('fusion',0,len(df))
    idx=dict(zip(t['index'].file,t['index'].sha256))
    docs=defaultdict(list)
    for r in t['documents'].itertuples():docs[r.owner_type,r.owner_key,r.doc_type].append(r.file)
    images=defaultdict(list)
    for r in t['images'].itertuples():images[r.exam_id].append((r.slice_no,r.file))
    rows=[];rejected=[];seen=set()
    audit=Counter(mapped=int(df.master_id.fillna('').ne('').sum()),tracked=int(df.tracked.sum()))
    buf=io.BytesIO()
    with zipfile.ZipFile(archive) as src,zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED,compresslevel=2) as z:
        def read(path):
            raw=src.read(path)
            if sha(raw)!=idx[path]:raise DomainError('源文件哈希变化，请重新扫描')
            return raw
        for ridx,r in enumerate(df.itertuples(index=False)):
            if ridx and ridx%100==0:progress('fusion',ridx,len(df),len(rejected))
            sid=ident(r.exam_id+'|'+r.target)
            def reject(reason):rejected.append(dict(sample_id=sid,reason=reason))
            if not r.tracked:reject('缺少结节追踪对应记录');continue
            if pd.isna(r.master_id) or not r.master_id:reject('未找到跨院身份映射');continue
            if not r.exam_date or not r.collect_date or r.collect_date<r.exam_date:reject('标本时间异常');continue
            paths=docs['specimen',r.sample_id,'病理']
            if len(paths)!=1:reject('病理归属不唯一');continue
            try:
                text,label,confidence=pathology(read(paths[0]),cache)
                if r.sample_id not in text or label is None:reject('病理不确定或标本号无法核验');continue
                audit['labels']+=1
                reports=docs['exam',r.exam_id,'影像报告']
                if len(reports)!=1:reject('缺少唯一影像报告');continue
                report=pdf_text(read(reports[0]))
                finding=re.search(r'(?m)^'+re.escape(r.target)+r'\s*\n([^\n]+)',report)
                if r.exam_id not in report or not finding:reject('报告中无法定位目标结节');continue
                notes=[]
                for kind in ['门诊','入院']:
                    for p in docs['visit',r.enc_id,kind]:
                        v=note(read(p),p,r.enc_id)
                        if v:notes.append(v)
                if not notes:reject('缺少可核验病历');continue
                audit['texts']+=1
                clinical='\n'.join(notes+[finding[1]])
                if re.search('病理结论|恶性|良性|肺腺癌|炎性结节',clinical):reject('文本存在标签提示');continue
                pics=sorted(images[r.exam_id])
                if len(pics)!=2 or len(set(x[0] for x in pics))!=2:reject('影像不完整');continue
                processed=[]
                for _,p in pics:
                    with Image.open(io.BytesIO(read(p))) as im:
                        im.load()
                        a=ImageOps.pad(im.convert('L'),(size,size),method=Image.Resampling.BILINEAR)
                        tmp=io.BytesIO();a.save(tmp,'PNG',compress_level=1)
                        processed.append(tmp.getvalue())
                audit['pairs']+=1
                hashes={sha(x) for x in processed}
                if len(hashes)!=2 or hashes&seen:reject('影像重复');continue
            except (ValueError,KeyError,IndexError,OSError,zipfile.BadZipFile,RuntimeError) as exc:
                if isinstance(exc,DomainError):raise
                reject('文件解析失败 '+type(exc).__name__);continue
            values={k:df.at[ridx,k] for k in units}
            if sum(pd.notna(v) for v in values.values())<len(values)*.8:reject('填补前特征完整率不足');continue
            seen.update(hashes)
            info=dict(sample_id=sid,patient_group=ident(r.master_id),label=label,text='documents/'+sid+'.txt')
            z.writestr(info['text'],clinical)
            for i,content in enumerate(processed):
                info['image'+str(i)]='images/'+sid+'_'+str(i)+'.png'
                z.writestr(info['image'+str(i)],content)
            rows.append({**info,**values})
        progress('split',len(rows),len(df),len(rejected))
        report=finish(z,rows,rejected,units,labs,t,ratios,minimum,size,audit)
    progress('pack',len(rows),len(df),len(rejected))
    return buf.getvalue(),report

def finish(z,rows,rejected,units,labs,t,ratios,minimum,size,audit=None):
    from sklearn.model_selection import train_test_split
    frame=pd.DataFrame(rows)
    if len(frame)<10:raise DomainError('可核验样本不足，无法划分三组。')
    def divide(x,fraction):
        groups=x.groupby('patient_group').label.max()
        a,b=train_test_split(groups.index.to_numpy(),test_size=round(len(groups)*fraction),random_state=42,stratify=groups.to_numpy())
        return x.index[x.patient_group.isin(a)],x.index[x.patient_group.isin(b)]
    tr,rest=divide(frame,1-ratios[0]/100)
    va,te=divide(frame.loc[rest],ratios[2]/sum(ratios[1:]))
    stats={}
    for split,ids in [('train',tr),('validation',va),('test',te)]:
        frame.loc[ids,'split']=split
        stats[split]=frame.loc[ids,'label'].value_counts().to_dict()
        if len(stats[split])!=2:raise DomainError('划分后某个集合缺少类别，请调整比例')
    if not frame.sample_id.is_unique or frame.groupby('patient_group').split.nunique().max()!=1:
        raise DomainError('样本重复或患者跨集合')
    features=frame[sorted(units)].astype(float)
    coverage=float(round(100*features.notna().mean().mean(),3))
    if coverage<minimum:raise DomainError(f'填补前完整率 {coverage}% 低于 {minimum}%，请调整要求')
    med=features.loc[tr].median()
    med['sex_male']=features.loc[tr,'sex_male'].mode().iloc[0]
    filled=features.fillna(med)
    mean=filled.loc[tr].mean()
    std=filled.loc[tr].std(ddof=0).replace(0,1)
    norm=(filled-mean)/std
    if not np.isfinite(norm.values).all():raise DomainError('存在无法填补的指标')
    manifest=frame.drop(columns=list(units))
    csv_preview=manifest.head(10).to_json(orient='records',lines=True)
    z.writestr('preview.jsonl',csv_preview)
    def csv(name,data):z.writestr(name,data.to_csv(index=False).encode('utf-8-sig'))
    csv('manifest.csv',manifest)
    csv('labels.csv',manifest[['sample_id','label']])
    csv('excluded_samples.csv',pd.DataFrame(rejected,columns=['sample_id','reason']))
    csv('missing_mask.csv',features.isna().astype(int).assign(sample_id=frame.sample_id))
    for split,group in manifest.groupby('split'):csv(split+'/manifest.csv',group)
    for name,values in [('features',norm),('clinical',filled)]:
        z.writestr(name+'.parquet',values.assign(sample_id=frame.sample_id).to_parquet(index=False))
    dictionary=pd.DataFrame(dict(unit=units,fill=med,mean=mean,std=std,missing=features.isna().sum()))
    book=io.BytesIO();dictionary.to_excel(book,index_label='feature',engine='openpyxl')
    z.writestr('data_dictionary.xlsx',book.getvalue())
    report=dict(processed=dict(audit or {}),after_coverage=float(100*filled.notna().mean().mean()),total=len(t['specimen']),accepted=len(frame),patients=frame.patient_group.nunique(),
                coverage=coverage,passed=True,excluded=dict(Counter(x['reason'] for x in rejected)),
                split=stats,ratios=ratios,filled=int(features.isna().sum().sum()),lab=labs,
                patient_overlap=0,image_size=size,images=len(frame)*2,minimum=minimum)
    report['patients']=int(report['patients'])
    if len(frame)+len(rejected)!=report['total']:raise DomainError('样本数量不一致')
    def dump(o):return json.dumps(o,ensure_ascii=False,indent=2,default=int)
    z.writestr('quality_report.json',dump(report))
    z.writestr('quality_report.html','<meta charset=utf-8><title>样本质量</title><style>body{font:17px/1.65 sans-serif;margin:5% auto;max-width:840px;color:#173c38}td,th{padding:7px 16px;border-bottom:1px solid #ddd}</style><h1>肺结节多模态合成数据</h1>'+
        f"<p>纳入 {len(frame)} / {len(t['specimen'])} 份标本，共 {report['patients']} 位合成患者。填补前完整率 {coverage}%，患者交叉 0。0 为良性，1 为恶性。</p>"+
        pd.DataFrame(stats).T.rename(columns={0:'良性',1:'恶性'}).to_html()+'<h2>排除原因</h2>'+html.escape(str(report['excluded']))+'<h2>特征与训练集参数</h2>'+dictionary.round(4).to_html())
    z.writestr('lineage.json',dump(dict(manifest=CONFIG['manifest_sha256'],tables={LABELS[k]:list(t[k].columns) for k in USED},
        steps=STEPS,keys=['site + local_id → master_id','enc_id → exam_id','exam_id + target → sample_id → pathology','site + code → meaning','exam_id → images','enc_id → notes'],seed=42)))
    z.writestr('README.md',"""# 合成肺结节分类训练集
科研流程演示，不适合临床诊断。每行一个有明确病理结论的结节，双幅 JPG 合成投影转为灰度 PNG，属于检查级图像，无结节分割标注。文本为就诊病历和目标结节的影像描述。病理和随访不作输入。
0 炎性结节，1 肺腺癌。样本和患者列仅供关联，不作模型特征。检验取检查当日及前 90 天最近有效值，g/dL 转 g/L，ug/L 等值转 ng/mL。按患者分组，划分比例为近似目标。
clinical.parquet 为填补后原量纲，features.parquet 为标准化输入。填补、均值和标准差只来自训练集。数据字典列出参数。
安装 pip install torch numpy pandas pyarrow pillow ，运行 python dataset.py。字符哈希与线性层仅用于验证三个模态可联合训练，不代表模型性能。
""")
    z.writestr('dataset.py',(ROOT/'medical-demo-sources/lung_multimodal/dataset.py').read_bytes())
    return report

