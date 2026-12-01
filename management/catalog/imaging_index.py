"""Platform-managed imaging manifest and published catalog tables."""
from collections import Counter
import base64
from contextlib import closing
import hashlib
import hmac
import itertools
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from management.catalog.imaging_reader import READER_REVISION, tokenize
from management.catalog.sources import SQLiteSource, sql_identifier

# column -> (label, definition, unit). Technical names remain stable on rescans.
FIELDS = {
    'dataset_key': ('影像数据集编码','可用编码包括 hospital（肺科医院临床影像）、cdgw（成都公卫）、non_lung（非肺 CT）、Task06_Lung（肺肿瘤）、unitochest（肺结节）、someopendatas（新冠肺炎分割）',''),
    'dataset_name': ('影像数据集名称','平台目录登记的影像集合名称，用于限定查询来源',''),
    'data_class': ('数据类别','开放数据、临床影像或待核对',''),
    'case_label': ('公开影像样本编号','开放数据集登记的样本编号，例如 Task06_Lung 的 lung_001',''),
    'slice_key': ('影像切片标识','同一来源内可用于查询及预览的去重切片实例标识',''),
    'frame_count': ('图像帧数','当前文件包含的图像帧数量，常规切片为 1','张'),
    'annotation_type': ('标注类型','来源登记的标注主题。例如肿瘤分割、感染区域分割、结节分割或 NRRD 分割',''),
    'match_basis': ('配对依据','使用源数据清单、序列标识或空间坐标核验。多个候选时保留待核对状态',''),
    'candidate_count': ('几何候选序列数','与该标注尺寸和空间坐标相容的序列数量','套'),
    'review_only': ('重复交付标记','1 表示来源说明中标注的重复交付批次，默认统计时可按需要排除',''),
    'study_key': ('影像检查标识','临床检查 UID 或开放数据集的样本生成的受控索引标识',''),
    'series_key': ('影像序列标识','按同一来源的序列 UID 生成的受控索引标识',''),
    'annotation_key': ('分割标注标识','一份源影像的分割标注在本来源内的索引标识',''),
    'study_year': ('检查年份','DICOM 检查日期的年份，缺失时留空','年'),
    'batch_name': ('来源批次','登记扫描目录下的来源分组。多个批次同时包含同一序列时会分别记录归属',''),
    'batch_names': ('所有来源批次','同一序列出现过的各来源批次',''),
    'series_count': ('影像序列数','一个检查包含的不重复序列数量','套'),
    'annotated_series_count': ('已配对标注序列数','同一批次中已用确定的序列标识配对到至少一份分割标注的不同 CT 序列数量','套'),
    'ct_series_count': ('CT 序列数','同一批次中 CT 模态的不重复序列数量','套'),
    'file_count': ('影像文件数','当前索引范围内有关联的实际文件数量，包含重复交付实例的副本','个'),
    'instance_count': ('独立影像实例数','按 DICOM 实例 UID 去重的实际实例数量','个'),
    'slice_count': ('CT 序列切片数','对独立实例累计记录的图像帧数。常规单帧文件按一帧计算','张'),
    'modality': ('影像模态','DICOM 文件头登记的成像模态，例如 CT',''),
    'rows': ('影像矩阵行数','DICOM 文件头登记的图像矩阵行数','像素'),
    'columns': ('影像矩阵列数','DICOM 文件头登记的图像矩阵列数','像素'),
    'has_annotation': ('是否有已配对标注','1 表示至少有一份经源数据清单、源标识或空间坐标核验的配对标注，0 表示无已配对标注',''),
    'segment_count': ('分割标签数','NRRD 文件头登记的分割名称条目数量，含可能为空的标签','个'),
    'dimensions': ('矩阵维度','影像或标注文件头登记的各轴大小',''),
    'match_state': ('标注配对状态','标注与已登记序列的配对结果，分为已配对与待匹配',''),
    'format_name': ('文件格式','优先按内容识别的格式，仅登记清单时保留扩展名提示',''),
    'file_key': ('文件索引标识','文件在本来源内的不可逆索引标识',''),
    'auxiliary_count': ('系统附属文件数','文件头识别为操作系统附属文件的数量','个'),
    'voxel_spacing': ('体素间距','按 X、Y、Z 轴顺序登记的 NIfTI 空间间距',''),
    'spacing_unit': ('体素间距单位','NIfTI 文件头给出的空间间距单位',''),
    'column_count': ('列数','CSV、TSV 的表头列数或 JSON 对象的顶层键数','列'),
    'line_count': ('文本行数','可解码纯文本的行数','行'),
    'paragraph_count': ('文档段落数','DOCX 或 RTF 文件中登记的段落数','段'),
    'table_count': ('文档表格数','DOCX 正文结构中登记的表格数','个'),
    'stream_count': ('文档内部数据流数','旧版 DOC 容器登记的内部数据流数','个'),
    'table_row_count': ('文档表格行数','RTF 内登记的表格行标记数','行'),
    'archive_entry_count': ('压缩包文件数','ZIP 内常规文件的总数','个'),
    'archive_read_count': ('包内已读取数','ZIP 内已解析元数据的文件数量','个'),
    'archive_pending_count': ('包内仅清单数','ZIP 内暂时只登记清单的文件数量','个'),
    'archive_error_count': ('包内解析失败数','ZIP 内读取或格式解析失败的文件数量','个'),
    'archive_auxiliary_count': ('包内辅助文件数','ZIP 内识别为系统附属文件的数量','个'),
    'processed_count': ('已识别文件数','本轮已读取并识别该格式信息的文件数量','个'),
    'error_count': ('解析失败数','本轮已发现但读取或解析失败的文件数量','个'),
    'inventory_only_count': ('仅登记清单文件数','已登记位置和格式、内容暂未完整解析的文件数量','个'),
    'total_bytes': ('文件总大小','所登记文件的字节数之和','字节'),
    'row_count': ('记录数','CSV、TSV 非空记录数或 JSON 根数组元素数（单个 JSON 对象按一条）','条'),
    'source_table_key': ('表格标识','扫描范围内一个表格的受控索引标识',''),
    'record_number': ('表格记录序号','当前索引表格内的记录顺序，从 1 开始',''),
    'partition_name': ('数据集划分','影像切片清单所属训练、验证或测试目录',''),
    'patient_key': ('患者唯一标识','将源文件的患者标识转换成的来源内不可逆索引标识',''),
    'exam_key': ('检查索引标识','将患者和检查字段合并生成的来源内索引标识',''),
    'slice_number': ('切片序号','切片清单记录的序号',''),
    'image_ref': ('影像引用标识','切片清单影像引用在本来源内的索引标识',''),
    'mask_ref': ('标注引用标识','切片清单蒙版引用在本来源内的索引标识。缺失表示该行没有填写引用',''),
}

TABLES = {
    'imaging_dataset': '影像数据集',
    'imaging_batch': '影像批次',
    'study': '影像检查',
    'ct_slice': '影像切片',
    'ct_series': 'CT 序列及其他已识别影像序列',
    'segmentation': '分割标注',
    'series_batch': '序列批次归属',
    'batch_summary': '批次 CT 和配对标注统计',
    'file_inventory': '文件扫描概况',
    'source_table': '结构化文件概况',
    'file_detail': '影像、文档和压缩包元数据',
    'slice_index': '影像切片索引',
}

BATCH_PATTERN=r'(?:internal_data|not_CT|Task06_Lung|unitochest|someopendatas|cdgw\d*|data[_-]?batch[\d-]+|(?:【[\d-]+】)?第[一二三四五六七八九十\d]+批|【?\d{4}-\d{1,2}-\d{1,2}】?(?:[-_+\d]+)?)'


def batch_name(path, salt):
    first, separator, _ = path.partition('/')
    if not separator:
        return '根目录'
    if re.fullmatch(BATCH_PATTERN,first,re.I):
        return first
    return '批次 '+opaque(path=first,salt=salt)[:12]


DATASETS={
    'hospital':('肺科医院临床影像','临床影像'),
    'cdgw':('成都公卫临床影像','临床影像'),
    'non_lung':('非肺 CT 待核对','待核对'),
    'Task06_Lung':('Task06_Lung 肺肿瘤分割','开放数据'),
    'unitochest':('UniToChest 肺结节','开放数据'),
    'someopendatas':('COVID-19 CT 分割','开放数据'),
}
PARTITIONS={'train','val','test'}


def collection(relative, salt, default='hospital'):
    parts=relative.split('/')
    top=parts[0] if len(parts)>1 else ''
    group=batch_name(relative,salt)
    partition=None
    dataset=top if top in {'Task06_Lung','unitochest','someopendatas'} else default
    if top=='unitochest' and parts[1] in PARTITIONS:
        partition=parts[1]
    if top=='internal_data' and len(parts)>2 and re.fullmatch(r'(?i)(?:batch[\d_+-]+|cdgw\d*|20\d\d-\d{1,2}-\d{1,2}[\w+_-]*)',parts[1]):
        group+= '/' + parts[1]
    if top=='not_CT':
        dataset='non_lung'
    if re.match(r'(?i)^cdgw',top) or (top=='internal_data' and len(parts)>2 and re.match(r'(?i)^cdgw',parts[1])):
        dataset='cdgw'
    return dataset,group,partition,int(top=='【2026-6-4】')


def scoped_dicom_ids(meta,dataset,salt):
    # Keep existing clinical tokens, while giving public and alternate cohorts
    # their own namespaces so an equal UID cannot bridge them in the catalog.
    ids=tuple(meta.get(key) for key in ('instance','series','study'))
    if dataset=='hospital':
        return ids
    return tuple(opaque(dataset+'\x00'+value,salt) if value else None for value in ids)


def opaque(path,salt):
    return base64.b32encode(hmac.new(salt,path.encode(),hashlib.sha256).digest()).decode().rstrip('=').lower()


FORMAT_NAMES = {
    label.casefold():label for label in
    ('CSV','TSV','PNG','ZIP','GZ','DOC','DOCX','TXT','RTF','JSON','PDF','JPG','JPEG','MD')
} | {'dcm':'DICOM', 'nrrd':'NRRD', 'nhdr':'NRRD', 'nii':'NIfTI'}
RECOGNIZED_FORMATS = set(FORMAT_NAMES.values()) | {'NIfTI gzip','AppleDouble','DS_Store','Office 锁定文件'}
DETAIL_COLUMNS = {
    'dimensions': ('TEXT','dimensions'),
    'voxel_spacing': ('TEXT','voxel_spacing'),
    'spacing_unit': ('TEXT','spacing_unit'),
    'row_count': ('INTEGER','rows'),
    'column_count': ('INTEGER','columns'),
    **{name:('INTEGER',name) for name in (
        'line_count','paragraph_count','table_count','stream_count','table_row_count','archive_entry_count',
        'archive_read_count','archive_pending_count','archive_error_count','archive_auxiliary_count',
    )},
}


def format_name(path):
    if path.casefold().endswith('.nii.gz'):
        return 'NIfTI gzip'
    return FORMAT_NAMES.get(Path(path).suffix.casefold().lstrip('.'),'其他')


def parser_revision(path):
    name=path.rsplit('/',1)[-1].casefold()
    if not name.startswith('._') and name.endswith(('.dcm','.nrrd','.nhdr')):
        return 0
    return READER_REVISION


def manifest_connection(path):
    db=sqlite3.connect(path,timeout=10)
    db.execute('PRAGMA journal_mode=WAL')
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER NOT NULL,'
                   ' modified INTEGER NOT NULL, scan TEXT NOT NULL, kind TEXT, metadata TEXT, error TEXT,'
                   " file_format TEXT NOT NULL DEFAULT '其他', parser INTEGER NOT NULL DEFAULT 0)")
        columns={row[1] for row in db.execute('PRAGMA table_info(files)')}
        if 'file_format' not in columns:
            db.execute("ALTER TABLE files ADD COLUMN file_format TEXT NOT NULL DEFAULT '其他'")
        if 'parser' not in columns:
            db.execute('ALTER TABLE files ADD COLUMN parser INTEGER NOT NULL DEFAULT 0')
        db.execute('CREATE INDEX IF NOT EXISTS files_pending ON files(scan,kind,path)')
        db.execute('CREATE TABLE IF NOT EXISTS directory_issues(scan TEXT NOT NULL,path TEXT NOT NULL,'
                   ' issue TEXT NOT NULL, PRIMARY KEY(scan,path))')
    return db


def record_inventory(db, token, records):
    cached="""files.size=excluded.size AND files.modified=excluded.modified
        AND files.error IS NULL AND files.parser=excluded.parser"""
    with db:
        db.executemany(f"""INSERT INTO files(path,size,modified,scan,file_format,parser) VALUES(?,?,?,?,?,?)
            ON CONFLICT(path) DO UPDATE SET
              kind=CASE WHEN {cached} THEN files.kind END,
              metadata=CASE WHEN {cached} THEN files.metadata END,
              file_format=CASE WHEN {cached} AND files.file_format<>'其他'
                               THEN files.file_format ELSE excluded.file_format END,
              error=NULL,size=excluded.size,modified=excluded.modified,scan=excluded.scan,parser=excluded.parser""",
            ((path,size,modified,token,format_name(path),parser_revision(path)) for path,size,modified in records))


def record_metadata(db,token,results):
    updates=[]
    for item in results:
        meta=item.get('metadata',{})
        detected=meta.get('content_format')
        updates.append((item.get('kind') or 'error',json.dumps(meta,ensure_ascii=False,separators=(',',':')),
                        item.get('error'),detected if detected in RECOGNIZED_FORMATS else None,token,item['path']))
    with db:
        db.executemany('UPDATE files SET kind=?, metadata=?, error=?, file_format=COALESCE(?,file_format)'
                       ' WHERE scan=? AND path=?',updates)


def format_statistics(db,token):
    if not any(row[1]=='file_format' for row in db.execute('PRAGMA table_info(files)')):
        return [], []
    result={}
    for fmt,kind,count in db.execute(
            'SELECT file_format,kind,COUNT(*) FROM files WHERE scan=? GROUP BY file_format,kind',(token,)):
        stats=result.setdefault(fmt,{'format':fmt,'total':0,'read':0,'auxiliary':0,'failed':0,
                                    'inventory_only':0,'pending':0})
        status={None:'pending','error':'failed','inventory':'inventory_only','auxiliary':'auxiliary'}
        stats['total']+=count
        stats[status.get(kind,'read')]+=count
    archives=Counter()
    for (payload,) in db.execute("SELECT metadata FROM files WHERE scan=? AND kind IN ('archive','inventory')"
                                 " AND file_format='ZIP'",(token,)):
        archives.update(json.loads(payload).get('archive_formats',{}))
    return sorted(result.values(),key=lambda row:(-row['total'],row['format'])), [
        {'format':fmt,'total':count} for fmt,count in archives.most_common()
    ]


def clinical_alignment_requests(db,cancelled):
    for annotation,path,dimensions,folder in db.execute(
            'SELECT annotation,location,dimensions,folder FROM masks WHERE series IS NULL AND dimensions IS NOT NULL'):
        if cancelled():
            raise InterruptedError()
        depth=int(dimensions.split()[-1])
        if depth<2 or not folder:
            continue
        candidates=[{'series':series,'files':[start,end]} for series,start,end in db.execute(
            'SELECT series,least,most FROM case_series WHERE folder=? AND frames=? AND least<>most LIMIT 13',
            (folder,depth))]
        if 0<len(candidates)<=12:
            yield {'annotation':annotation,'path':path,'candidates':candidates}


def add_volumes(db,t,volumes,salt,asset_sql):
    def locator(asset):
        return asset['path'],asset.get('member'),asset['size'],asset['modified']

    for volume in volumes:
        dataset,name=volume['dataset'],volume['case']
        image=volume['image']
        series=opaque(f'volume/{dataset}/{name}',salt)
        study=opaque(f'volume-study/{dataset}/{name}',salt)
        width,height,depth=volume['dimensions']
        db.execute(f"INSERT INTO {t['study']} VALUES(?,NULL,1)",(study,))
        db.execute(f"INSERT INTO {t['ct_series']} VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (series,study,'CT',dataset,1,1,depth,height,width,0,dataset,
                    volume['partition'],'NIfTI gzip' if volume['compressed'] else 'NIfTI',name))
        db.execute(f"INSERT INTO {t['series_batch']} VALUES(?,?,1)",(series,dataset))
        db.execute(asset_sql,(series,series,*locator(image),'nifti',1))
        db.executemany(f"INSERT INTO {t['ct_slice']} VALUES(?,?,?,1)",
                       ((opaque(f'{series}/{i}',salt),series,i) for i in range(1,depth+1)))
        for label,asset in volume['masks'].items():
            key=opaque(f'volume-mask/{dataset}/{name}/{label}',salt)
            aligned=bool(volume['aligned'].get(label))
            db.execute(f"INSERT INTO {t['segmentation']} VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                       (key,series,dataset,1,None,'已配对' if aligned else '坐标待核对',
                        label,'数据集清单及空间坐标' if aligned else '数据集清单',1))
            db.execute(asset_sql,(key,series,*locator(asset),'nifti-mask',int(aligned)))


def index_tables(manifest, scan, source_id, salt, target_dir, *, volumes=(), match_geometry=None, cancelled=lambda: False):
    """Build a new read-only query snapshot before publishing it atomically."""
    prefix=source_id.lower().replace('-','_')
    names={name: prefix+'_'+name for name in TABLES}
    t={name:sql_identifier(value) for name,value in names.items()}
    descriptor, filename=tempfile.mkstemp(prefix=prefix+'-',suffix='.sqlite',dir=target_dir)
    os.close(descriptor)
    path=Path(filename)
    detail_schema=', '.join(f'{name} {kind}' for name,(kind,_) in DETAIL_COLUMNS.items())
    detail_values=', '.join('?' for _ in range(3+len(DETAIL_COLUMNS)))
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(f"""
                CREATE TABLE {t['imaging_dataset']}(dataset_key TEXT PRIMARY KEY,dataset_name TEXT,data_class TEXT);
                CREATE TABLE {t['imaging_batch']}(batch_name TEXT PRIMARY KEY,
                    dataset_key TEXT REFERENCES {t['imaging_dataset']}(dataset_key), review_only INTEGER);
                CREATE TABLE {t['study']}(study_key TEXT PRIMARY KEY, study_year INTEGER, series_count INTEGER);
                CREATE TABLE {t['ct_series']}(series_key TEXT PRIMARY KEY,
                    study_key TEXT REFERENCES {t['study']}(study_key), modality TEXT, batch_names TEXT,
                    file_count INTEGER, instance_count INTEGER, slice_count INTEGER,
                    rows INTEGER, columns INTEGER, has_annotation INTEGER,
                    dataset_key TEXT REFERENCES {t['imaging_dataset']}(dataset_key),
                    partition_name TEXT, format_name TEXT, case_label TEXT);
                CREATE TABLE {t['ct_slice']}(slice_key TEXT PRIMARY KEY,
                    series_key TEXT REFERENCES {t['ct_series']}(series_key),slice_number INTEGER,frame_count INTEGER,
                    UNIQUE(series_key,slice_number));
                CREATE TABLE {t['segmentation']}(annotation_key TEXT PRIMARY KEY,
                    series_key TEXT REFERENCES {t['ct_series']}(series_key),
                    batch_name TEXT REFERENCES {t['imaging_batch']}(batch_name),
                    segment_count INTEGER, dimensions TEXT, match_state TEXT,
                    annotation_type TEXT, match_basis TEXT, candidate_count INTEGER,
                    slice_key TEXT REFERENCES {t['ct_slice']}(slice_key));
                CREATE TABLE {t['series_batch']}(series_key TEXT REFERENCES {t['ct_series']}(series_key),
                    batch_name TEXT REFERENCES {t['imaging_batch']}(batch_name),
                    file_count INTEGER, PRIMARY KEY(series_key,batch_name));
                CREATE TABLE {t['batch_summary']}(batch_name TEXT PRIMARY KEY REFERENCES {t['imaging_batch']}(batch_name),
                    ct_series_count INTEGER, annotated_series_count INTEGER);
                CREATE TABLE {t['file_inventory']}(batch_name TEXT REFERENCES {t['imaging_batch']}(batch_name), format_name TEXT,
                    file_count INTEGER, processed_count INTEGER,error_count INTEGER,inventory_only_count INTEGER,
                    auxiliary_count INTEGER,total_bytes INTEGER,PRIMARY KEY(batch_name,format_name));
                CREATE TABLE {t['file_detail']}(file_key TEXT PRIMARY KEY,
                    batch_name TEXT REFERENCES {t['imaging_batch']}(batch_name),format_name TEXT,{detail_schema});
                CREATE TABLE {t['source_table']}(source_table_key TEXT PRIMARY KEY,
                    batch_name TEXT REFERENCES {t['imaging_batch']}(batch_name),format_name TEXT,row_count INTEGER);
                CREATE TABLE {t['slice_index']}(source_table_key TEXT REFERENCES {t['source_table']}(source_table_key),
                    record_number INTEGER, partition_name TEXT, patient_key TEXT, exam_key TEXT, slice_number INTEGER,
                    image_ref TEXT,mask_ref TEXT,slice_key TEXT REFERENCES {t['ct_slice']}(slice_key),
                    annotation_key TEXT REFERENCES {t['segmentation']}(annotation_key),PRIMARY KEY(source_table_key,record_number));
                -- Private file locators are outside selected_tables and any query projection.
                CREATE TABLE imaging_asset(asset_key TEXT PRIMARY KEY,series_key TEXT,path TEXT NOT NULL,member TEXT,
                    size INTEGER NOT NULL,modified INTEGER NOT NULL,format TEXT NOT NULL,aligned INTEGER NOT NULL);
                CREATE TEMP TABLE instances(instance TEXT PRIMARY KEY,series TEXT,study TEXT,year INTEGER,
                    modality TEXT,frames INTEGER,rows INTEGER,columns INTEGER,dataset TEXT,partition_name TEXT,path TEXT);
                CREATE TEMP TABLE masks(annotation TEXT PRIMARY KEY,series TEXT,batch TEXT,labels INTEGER,dimensions TEXT,
                    folder TEXT,location TEXT);
                CREATE TEMP TABLE case_series(folder TEXT,series TEXT,frames INTEGER,least TEXT,most TEXT,
                    PRIMARY KEY(folder,series));
                CREATE TEMP TABLE unito_image(partition_name TEXT,reference TEXT,slice TEXT,
                    PRIMARY KEY(partition_name,reference));
                CREATE INDEX unito_image_slice ON unito_image(slice);
                CREATE TEMP TABLE unito_mask(partition_name TEXT,reference TEXT,annotation TEXT,
                    PRIMARY KEY(partition_name,reference));
                CREATE TEMP TABLE geometry_links(annotation TEXT PRIMARY KEY,series TEXT,candidates INTEGER);
            """)
            amounts={}
            batch_registry={}
            add_asset="INSERT OR IGNORE INTO imaging_asset VALUES(?,?,?,?,?,?,?,?)"
            mask_folders={
                relative.rpartition('/')[0]
                for (relative,) in manifest.execute(
                    "SELECT path FROM files WHERE scan=? AND kind='nrrd' "
                    "AND json_extract(metadata,'$.is_mask') AND json_extract(metadata,'$.series') IS NULL",(scan,))
            } if match_geometry else set()
            rows=manifest.execute('SELECT path,size,kind,metadata,file_format,modified FROM files WHERE scan=? ORDER BY path',(scan,))
            for group in iter(lambda:list(itertools.islice(rows,512)),[]):
                if cancelled():
                    raise InterruptedError()
                instances=[]
                batches=[]
                masks=[]
                assets=[]
                case_series=[]
                for relative,size,kind,payload,ext,modified in group:
                    dataset,batch,partition,review=collection(relative,salt)
                    batch_registry[batch]=(dataset,review)
                    counts=amounts.setdefault((batch,ext),Counter())
                    counts['size']+=size
                    counts[kind]+=1
                    if kind in {'auxiliary','error',None}:
                        continue
                    meta=json.loads(payload)
                    if kind in {'archive','document','json','nifti','png','table'} or meta.get('archive_entry_count') is not None:
                        values=(meta.get(key) for _,key in DETAIL_COLUMNS.values())
                        db.execute(f"INSERT INTO {t['file_detail']} VALUES({detail_values})",
                                   (opaque(relative,salt),batch,ext,*values))
                    if kind=='dicom':
                        instance,series,study=scoped_dicom_ids(meta,dataset,salt)
                        instances.append((instance,series,study,meta['year'],meta['modality'],meta['frames'],
                                          meta['rows'],meta['columns'],dataset,partition,relative))
                        batches.append((series,batch,1))
                        assets.append((instance,series,relative,None,size,modified,'dicom',1))
                        if dataset=='unitochest' and partition and relative.startswith(f'unitochest/{partition}/images/'):
                            ref=tokenize(salt,'image',relative.split('/',3)[3])
                            db.execute('INSERT OR IGNORE INTO unito_image VALUES(?,?,?)',(partition,ref,instance))
                        if mask_folders and dataset not in {'unitochest','non_lung'} and meta['modality']=='CT':
                            folder=relative.rpartition('/')[0]
                            while folder:
                                if folder in mask_folders:
                                    case_series.append((folder,series,meta['frames'],relative,relative))
                                    break
                                folder=folder.rpartition('/')[0]
                    elif kind=='nrrd' and meta['is_mask']:
                        key=opaque(relative,salt)
                        _,series,_=scoped_dicom_ids(meta,dataset,salt)
                        masks.append((key,series,batch,meta['labels'],meta['dimensions'],relative.rpartition('/')[0],relative))
                        assets.append((key,None,relative,None,size,modified,'nrrd',0))
                    elif kind=='png' and dataset=='unitochest' and partition and relative.startswith(f'unitochest/{partition}/masks/'):
                        ref=tokenize(salt,'mask',relative.split('/',3)[3])
                        key=opaque(relative,salt)
                        db.execute('INSERT OR IGNORE INTO unito_mask VALUES(?,?,?)',(partition,ref,key))
                        assets.append((key,None,relative,None,size,modified,'png',0))
                    elif kind=='table':
                        key=opaque(relative,salt)
                        db.execute(f"INSERT INTO {t['source_table']} VALUES(?,?,?,?)",(key,batch,ext,meta['rows']))
                        db.executemany(f"INSERT INTO {t['slice_index']} VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
                                       ((key,number,partition or '其他',*row) for number,row in enumerate(meta['records'],1)))
                db.executemany('INSERT OR IGNORE INTO instances VALUES(?,?,?,?,?,?,?,?,?,?,?)',instances)
                db.executemany(add_asset,assets)
                db.executemany(f"""INSERT INTO {t['series_batch']} VALUES(?,?,?)
                    ON CONFLICT(series_key,batch_name) DO UPDATE SET file_count=file_count+1""",batches)
                db.executemany('INSERT INTO masks VALUES(?,?,?,?,?,?,?)',masks)
                db.executemany("""INSERT INTO case_series VALUES(?,?,?,?,?)
                    ON CONFLICT(folder,series) DO UPDATE SET frames=frames+excluded.frames,
                    least=min(least,excluded.least),most=max(most,excluded.most)""",case_series)
            volume_batches={volume['dataset'] for volume in volumes}
            for dataset in volume_batches:
                batch_registry.setdefault(dataset,(dataset,0))
            db.executemany(f"INSERT INTO {t['imaging_dataset']} VALUES(?,?,?)",
                           ((key,*DATASETS[key]) for key in {item[0] for item in batch_registry.values()}))
            db.executemany(f"INSERT INTO {t['imaging_batch']} VALUES(?,?,?)",
                           ((batch,*entry) for batch,entry in sorted(batch_registry.items())))
            db.execute("CREATE INDEX instance_series ON instances(series)")
            db.executescript(f"""
                INSERT INTO {t['study']} SELECT study,MIN(year),COUNT(DISTINCT series)
                    FROM instances GROUP BY study;
                INSERT INTO {t['ct_series']}
                    SELECT i.series, MIN(i.study), MIN(i.modality), b.batches, b.files, COUNT(*),
                           SUM(i.frames), MIN(i.rows), MIN(i.columns), 0,
                           MIN(i.dataset),MIN(i.partition_name),'DICOM',NULL
                      FROM instances i
                      JOIN (SELECT series_key,GROUP_CONCAT(batch_name,'、') AS batches,SUM(file_count) AS files
                              FROM {t['series_batch']} GROUP BY series_key) b ON b.series_key=i.series
                      GROUP BY i.series;
                INSERT INTO {t['ct_slice']}
                    SELECT i.instance,i.series,
                      ROW_NUMBER() OVER(PARTITION BY i.series ORDER BY COALESCE(u.slice_number,2147483647),i.path),
                      i.frames
                    FROM instances i
                    LEFT JOIN unito_image im ON im.slice=i.instance
                    LEFT JOIN (SELECT partition_name,image_ref,MIN(slice_number) AS slice_number
                                 FROM {t['slice_index']} GROUP BY partition_name,image_ref) u
                      ON u.partition_name=im.partition_name AND u.image_ref=im.reference;
                UPDATE {t['slice_index']} AS x SET slice_key=(
                      SELECT slice FROM unito_image WHERE partition_name=x.partition_name AND reference=x.image_ref
                    ),annotation_key=(
                      SELECT annotation FROM unito_mask WHERE partition_name=x.partition_name AND reference=x.mask_ref
                    )
                    WHERE x.partition_name IN ('train','val','test');
                INSERT OR IGNORE INTO {t['segmentation']}
                    SELECT x.annotation_key,s.series_key,'unitochest',1,NULL,'已配对','结节分割','逐切片清单',1,s.slice_key
                    FROM {t['slice_index']} x JOIN {t['ct_slice']} s ON s.slice_key=x.slice_key
                    WHERE x.annotation_key IS NOT NULL;
                UPDATE {t['slice_index']} SET annotation_key=NULL WHERE annotation_key IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM {t['segmentation']} a
                                    WHERE a.annotation_key={t['slice_index']}.annotation_key);
            """)
            if match_geometry:
                pairs=clinical_alignment_requests(db,cancelled)
                for pack in iter(lambda:list(itertools.islice(pairs,32)),[]):
                    if cancelled():
                        raise InterruptedError()
                    for item,choices in zip(pack,match_geometry(pack),strict=True):
                        found=[entry['series'] for entry in item['candidates'] if entry['series'] in choices]
                        db.execute('INSERT INTO geometry_links VALUES(?,?,?)',
                                   (item['annotation'],found[0] if len(found)==1 else None,len(found)))
            db.execute(f"""INSERT INTO {t['segmentation']}
                SELECT m.annotation,COALESCE(s.series_key,g.series),m.batch,m.labels,m.dimensions,
                  CASE WHEN s.series_key IS NOT NULL OR g.series IS NOT NULL THEN '已配对'
                       WHEN g.candidates>1 THEN '多个候选' ELSE '待匹配' END,
                  'NRRD 分割',
                  CASE WHEN s.series_key IS NOT NULL THEN '序列标识'
                       WHEN g.candidates>=1 THEN '同目录及空间坐标' END,
                  COALESCE(g.candidates,0),NULL
                FROM masks m LEFT JOIN {t['ct_series']} s ON s.series_key=m.series
                LEFT JOIN geometry_links g ON g.annotation=m.annotation""")
            db.execute(f"""UPDATE imaging_asset AS a SET series_key=(
                   SELECT s.series_key FROM {t['segmentation']} s WHERE s.annotation_key=a.asset_key),
                   aligned=1 WHERE a.format IN ('png','nrrd') AND EXISTS (
                     SELECT 1 FROM {t['segmentation']} s
                     WHERE s.annotation_key=a.asset_key AND s.match_state='已配对'
                       AND s.match_basis IN ('同目录及空间坐标','逐切片清单'))""")
            add_volumes(db,t,volumes,salt,add_asset)
            db.executescript(f"""
                CREATE INDEX imaging_asset_series ON imaging_asset(series_key,format);
                CREATE INDEX {prefix}_annotation_series ON {t['segmentation']}(series_key,slice_key);
                UPDATE {t['ct_series']} SET has_annotation=1 WHERE series_key IN
                    (SELECT series_key FROM {t['segmentation']} WHERE match_state='已配对' AND series_key IS NOT NULL);
                INSERT INTO {t['batch_summary']}
                    SELECT b.batch_name, SUM(s.modality='CT'), SUM(s.modality='CT' AND s.has_annotation=1)
                      FROM {t['series_batch']} b JOIN {t['ct_series']} s ON s.series_key=b.series_key
                      GROUP BY b.batch_name;
            """)
            db.executemany(f"INSERT INTO {t['file_inventory']} VALUES(?,?,?,?,?,?,?,?)",
                           ((batch,ext,sum(value for key,value in values.items() if key!='size'),
                             sum(value for key,value in values.items() if key not in {'size','error','inventory','auxiliary'}),
                             values['error'],values['inventory'],values['auxiliary'],values['size'])
                            for (batch,ext),values in sorted(amounts.items())))
            db.commit()
        selected=list(names.values())
        snapshot=SQLiteSource(path,selected_tables=selected).snapshot()
        snapshot['domain']='医学影像'
        for key,table in names.items():
            details=snapshot['tables'][table]
            details['logical_label']=TABLES[key]
            for field in details['column_details']:
                field['comment']=FIELDS[field['name']][1]
        return path,selected,snapshot
    except BaseException:
        path.unlink(missing_ok=True)
        raise
