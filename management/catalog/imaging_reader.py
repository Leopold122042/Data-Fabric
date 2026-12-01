"""Stdlib-only metadata reader executed on the registered imaging host.

The input is a stream of inventory and inspection requests from the platform.
Inventory excludes pixel data, clinical text and original identifiers. An
authorized preview can request a bounded rendered frame from the platform.
"""
from array import array
from contextlib import contextmanager, nullcontext
import csv
import base64
import gzip
import hashlib
import hmac
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import sys
import zipfile
from xml.etree import ElementTree
import zlib

READER_REVISION = 1
HEADER_LIMIT = 2 * 1024 * 1024
LONG_VR = {b'OB', b'OD', b'OF', b'OL', b'OV', b'OW', b'SQ', b'SV', b'UC', b'UN', b'UR', b'UT', b'UV'}
KNOWN_VR = LONG_VR | {b'AE',b'AS',b'AT',b'CS',b'DA',b'DS',b'DT',b'FL',b'FD',b'IS',b'LO',b'LT',b'PN',b'SH',b'SL',b'SS',b'ST',b'TM',b'UI',b'UL',b'US'}


def tokenize(secret, kind, value):
    if not value:
        return None
    digest=hmac.new(secret,(kind+'\0'+value).encode(),hashlib.sha256).digest()
    return base64.b32encode(digest).decode().rstrip('=').lower()


def uid(value):
    # Older exports may exceed the DICOM UI length. Keep the complete value
    # for local hashing and matching; the source UID is never delivered.
    return value if isinstance(value,str) and len(value)<=128 and re.fullmatch(r'[0-9]+(?:\.[0-9]+)+',value) else None


def text(raw):
    return raw.decode('ascii','ignore').strip(' \0')


def header(stream, order, explicit):
    raw=stream.read(8)
    if len(raw)!=8:
        return None
    group,item=struct.unpack_from(order+'HH',raw)
    kind=raw[4:6]
    if group==0xfffe or not explicit:
        length=struct.unpack_from(order+'I',raw,4)[0]
    elif kind not in KNOWN_VR:
        raise ValueError('DICOM 字段格式无法解析')
    elif kind in LONG_VR:
        length=struct.unpack(order+'I',stream.read(4))[0]
    else:
        length=struct.unpack_from(order+'H',raw,6)[0]
    return (group,item),length


def read_dicom(path, secret):
    targets={(8,24):'instance',(8,32):'date',(8,96):'modality',(32,13):'study',(32,14):'series',
             (40,8):'frames',(40,16):'rows',(40,17):'columns'}
    values={}
    with path.open('rb') as stream:
        if stream.read(132)[128:132]!=b'DICM':
            stream.seek(0)
        syntax=''
        while True:
            position=stream.tell()
            probe=stream.read(2)
            stream.seek(position)
            if probe!=b'\x02\x00':
                break
            tag,length=header(stream,'<',True)
            if length>HEADER_LIMIT or stream.tell()+length>HEADER_LIMIT:
                raise ValueError('DICOM 文件元信息过长')
            if tag==(2,16):
                syntax=text(stream.read(length))
            else:
                stream.seek(length,os.SEEK_CUR)
        order='>' if syntax=='1.2.840.10008.1.2.2' else '<'
        if syntax=='1.2.840.10008.1.2.1.99':
            raise ValueError('当前尚不支持 Deflated DICOM 文件头解析')
        if syntax:
            explicit=syntax!='1.2.840.10008.1.2'
        else:
            position=stream.tell()
            explicit=stream.read(6)[4:6] in KNOWN_VR
            stream.seek(position)
        depth=0
        while stream.tell()<HEADER_LIMIT:
            item=header(stream,order,explicit)
            if not item:
                break
            tag,length=item
            if tag[0]==0x7fe0 and not depth:
                break
            if length==0xffffffff:
                depth+=1
                continue
            if tag in {(0xfffe,0xe00d),(0xfffe,0xe0dd)}:
                depth=max(0,depth-1)
            if not depth and tag in targets and length<256:
                raw=stream.read(length)
                name=targets[tag]
                values[name]=struct.unpack(order+'H',raw)[0] if name in {'rows','columns'} and length==2 else text(raw)
            else:
                stream.seek(length,os.SEEK_CUR)
    identifiers={kind:tokenize(secret,kind,uid(values.get(kind))) for kind in ('study','series','instance')}
    if not all(identifiers.values()):
        raise ValueError('缺少可验证的检查、序列或实例 UID')
    modality=values.get('modality','')
    frames=values.get('frames','1')
    return {**identifiers,'modality':modality if re.fullmatch(r'[A-Z0-9]{1,16}',modality) else 'UNKNOWN',
            'year':int(values['date'][:4]) if re.fullmatch(r'(?:19|20)\d{6}',values.get('date','')) else None,
            'frames':min(int(frames),100000) if isinstance(frames,str) and frames.isdecimal() and len(frames)<7 else 1,
            'rows':values.get('rows') if isinstance(values.get('rows'),int) else None,
            'columns':values.get('columns') if isinstance(values.get('columns'),int) else None}


def read_nrrd(path, secret):
    with path.open('rb') as stream:
        raw=stream.read(HEADER_LIMIT)
    head=re.split(rb'\r?\n\r?\n',raw,maxsplit=1)
    if len(head)!=2 or not re.match(rb'^NRRD\d{4}\r?\n',head[0]):
        raise ValueError('NRRD 文件头不完整')
    fields={}
    for line in head[0].decode('utf-8','replace').splitlines()[1:]:
        match=re.fullmatch(r'([^:]+):=?\s*(.*)',line)
        if match and not match[1].startswith('#'):
            fields[match[1].casefold()]=match[2].strip()
    labels=sum(1 for key in fields if re.fullmatch(r'segment\d+_name',key))
    series_tags={'dicom.seriesinstanceuid','referencedseriesinstanceuid','segmentation_referencedseriesinstanceuid'}
    references={value for key,value in fields.items() if key in series_tags and uid(value)}
    series=tokenize(secret,'series',next(iter(references))) if len(references)==1 else None
    sizes=fields.get('sizes','')
    return {'series':series,'labels':labels,'is_mask':bool(labels or any(k.startswith('segmentation_') for k in fields)),
            'dimensions':sizes if re.fullmatch(r'\d+(?: \d+){1,8}',sizes) else None}


def read_table(path, secret, separator):
    known=False
    records=[]
    for encoding in ('utf-8-sig','gb18030'):
        try:
            with path.open(encoding=encoding,newline='') as stream:
                reader=csv.reader(stream,delimiter=separator)
                columns=next(reader,[])
                normalized={name.strip().casefold():index for index,name in enumerate(columns)}
                names=('patientid','exam','slice','image','mask')
                known=all(name in normalized for name in names)
                count=0
                records=[]
                for row in reader:
                    if not row:
                        continue
                    count+=1
                    if known:
                        values=[row[normalized[name]].strip() if normalized[name]<len(row) else '' for name in names]
                        patient,exam,number,image,mask=values
                        records.append([tokenize(secret,'patient',patient),tokenize(secret,'exam',patient+'\0'+exam) if exam else None,
                                        int(number) if re.fullmatch(r'\d{1,9}',number) else None,
                                        tokenize(secret,'image',image),tokenize(secret,'mask',mask)])
                return {'rows':count,'columns':len(columns),'imaging_slice_index':known,'records':records}
        except UnicodeDecodeError:
            continue
    raise ValueError('无法识别表格文本编码')


def file_signature(path):
    with path.open('rb') as stream:
        return stream.read(512)


def auxiliary(path, head):
    if head[:4] == b'\x00\x05\x16\x07' and len(head)>=26:
        _, version, entries = struct.unpack_from('>II16xH',head)
        if version in {0x10000,0x20000} and (entries==0 or len(head)>=38):
            return 'AppleDouble'
    if path.name.casefold()=='.ds_store' and head[4:8]==b'Bud1':
        return 'DS_Store'
    if (path.name.startswith('~$') and path.suffix.casefold() in {'.doc','.docx','.rtf'}
            and len(head)==162 and head[0]<=52 and head.count(b'\x00')>=81):
        return 'Office 锁定文件'
    return None


def read_nifti(path, signature):
    compressed = signature.startswith(b'\x1f\x8b')
    with path.open('rb') as stream:
        if compressed:
            with gzip.GzipFile(fileobj=stream) as payload:
                head=payload.read(544)
        else:
            head=stream.read(544)
    if len(head)<348:
        raise ValueError('NIfTI 文件头不完整')
    for order in ('<','>'):
        length=struct.unpack_from(order+'I',head)[0]
        if length==348 and head[344:348] in {b'n+1\x00',b'ni1\x00'}:
            dims=struct.unpack_from(order+'8h',head,40)
            spacing=struct.unpack_from(order+'8f',head,76)
            units=head[123]
        elif length==540 and len(head)>=540 and head[4:12] in {b'n+2\x00\r\n\x1a\n', b'ni2\x00\r\n\x1a\n'}:
            dims=struct.unpack_from(order+'8q',head,16)
            spacing=struct.unpack_from(order+'8d',head,104)
            units=struct.unpack_from(order+'i',head,500)[0]
        else:
            continue
        if not 1<=dims[0]<=7 or any(value<=0 for value in dims[1:dims[0]+1]):
            raise ValueError('NIfTI 影像维度无效')
        result={'content_format':'NIfTI gzip' if compressed else 'NIfTI',
                'dimensions':' '.join(str(value) for value in dims[1:dims[0]+1])}
        spatial=spacing[1:min(dims[0],3)+1]
        if all(math.isfinite(value) and value>0 for value in spatial):
            result['voxel_spacing']=' '.join(f'{value:.8g}' for value in spatial)
            result['spacing_unit']={1:'m',2:'mm',3:'μm'}.get(units&7)
        return result
    raise ValueError('无法识别 NIfTI 文件头')


def read_png(head):
    if len(head)<24 or head[:8]!=b'\x89PNG\r\n\x1a\n' or head[12:16]!=b'IHDR':
        raise ValueError('无法识别 PNG 文件头')
    width,height=struct.unpack_from('>II',head,16)
    if not width or not height:
        raise ValueError('PNG 影像尺寸无效')
    return {'content_format':'PNG','dimensions':f'{width} {height}'}


def read_docx(path):
    counters={'paragraph_count':0,'table_count':0}
    word_tags={'}p':'paragraph_count','}tbl':'table_count'}
    with path.open('rb') as stream, zipfile.ZipFile(stream) as archive:
        try:
            document=archive.open('word/document.xml')
        except KeyError:
            raise ValueError('DOCX 缺少 Word 正文结构') from None
        with document:
            for _, node in ElementTree.iterparse(document,events=('end',)):
                tag='}'+node.tag.rsplit('}',1)[-1]
                if tag in word_tags:
                    counters[word_tags[tag]]+=1
                node.clear()
    return {'content_format':'DOCX',**counters}


def read_word_binary(path, head):
    if len(head)<512 or head[:8]!=b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
        raise ValueError('无法识别旧版 DOC 容器')
    shift=struct.unpack_from('<H',head,30)[0]
    count=struct.unpack_from('<I',head,44)[0]
    first=struct.unpack_from('<I',head,48)[0]
    if shift not in {9,12} or not count:
        raise ValueError('DOC 容器扇区结构无效')
    if count>109:
        raise FormatPending('旧版 DOC 扩展目录尚未解析')
    size=1<<shift
    sectors=struct.unpack_from('<109I',head,76)[:count]
    names=set()
    finished=0xfffffffe
    with path.open('rb') as stream:
        def sector(index):
            if index>=0xfffffffa:
                raise ValueError('DOC 扇区引用无效')
            stream.seek((index+1)*size)
            data=stream.read(size)
            if len(data)!=size:
                raise ValueError('DOC 扇区数据不完整')
            return data
        seen=set()
        directory=first
        while directory != finished:
            if directory in seen or len(seen)>=16384:
                raise ValueError('DOC 容器目录链无效')
            seen.add(directory)
            block=sector(directory)
            for chunk in range(0,size,128):
                n=struct.unpack_from('<H',block,chunk+64)[0]
                if block[chunk+66]==2 and 2<n<=64 and n%2==0:
                    names.add(block[chunk:chunk+n-2].decode('utf-16-le','ignore'))
            offset=directory//(size//4)
            if offset>=len(sectors):
                raise ValueError('DOC 容器目录超出分配表')
            directory=struct.unpack_from('<I',sector(sectors[offset]),4*(directory%(size//4)))[0]
    if 'WordDocument' not in names:
        raise ValueError('复合文件缺少 WordDocument 内容流')
    return {'content_format':'DOC','stream_count':len(names)}


def read_rtf(path, head):
    if not head.lstrip(b'\xef\xbb\xbf \t\r\n').startswith(b'{\\rtf'):
        raise ValueError('无法识别 RTF 文件头')
    paragraph_count=table_rows=0
    with path.open('rb') as stream:
        for line in stream:
            paragraph_count+=len(re.findall(rb'\\par(?![a-zA-Z])',line))
            table_rows+=len(re.findall(rb'\\trowd(?![a-zA-Z])',line))
    return {'content_format':'RTF','paragraph_count':paragraph_count,'table_row_count':table_rows}


def read_text(path, head):
    byte_order=(b'\xff\xfe',b'\xfe\xff')
    codecs=('utf-16',) if head.startswith(byte_order) else ('utf-8-sig','gb18030')
    if b'\x00' in head and codecs!=('utf-16',):
        raise ValueError('文本包含未支持的二进制数据')
    for encoding in codecs:
        try:
            with path.open(encoding=encoding) as stream:
                lines=sum(1 for _ in stream)
            return {'content_format':'TXT','line_count':lines}
        except UnicodeDecodeError:
            continue
    raise ValueError('无法识别文本字符编码')


class FormatPending(ValueError):
    """The file is in the inventory and needs a more specific reader."""


class ArchiveMember:
    def __init__(self,archive,entry):
        self.archive = archive
        self.entry = entry
        self.name = PurePosixPath(entry.filename).name
        self.suffix = PurePosixPath(self.name).suffix

    def open(self,mode='rt',**kwargs):
        stream=self.archive.open(self.entry)
        return stream if mode=='rb' else io.TextIOWrapper(stream,**kwargs)


def read_archive(path,secret):
    detail={'content_format':'ZIP','archive_entry_count':0,'archive_read_count':0,
            'archive_pending_count':0,'archive_error_count':0,'archive_auxiliary_count':0,
            'archive_formats':{},'issues':{}}
    with path.open('rb') as stream, zipfile.ZipFile(stream) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            detail['archive_entry_count']+=1
            member=ArchiveMember(archive,entry)
            issue=None
            try:
                kind,meta=inspect_file(member,secret,nested=True)
            except (OSError,ValueError,TypeError,RuntimeError,struct.error,zipfile.BadZipFile,ElementTree.ParseError,EOFError,zlib.error) as error:
                kind='error'
                meta={}
                issue=reason(error)
            suffix=member.suffix.casefold().lstrip('.')
            fmt=meta.get('content_format') or {
                'dcm':'DICOM','nrrd':'NRRD','nhdr':'NRRD','nii':'NIfTI',
            }.get(suffix)
            if fmt is None:
                fmt=suffix.upper() if suffix in {'png','txt','doc','rtf','docx','json','csv','tsv','zip','pdf','jpg','jpeg'} else '其他'
            formats=detail['archive_formats']
            formats[fmt]=formats.get(fmt,0)+1
            counter={'auxiliary':'archive_auxiliary_count','inventory':'archive_pending_count','error':'archive_error_count'}.get(kind,'archive_read_count')
            detail[counter]+=1
            if kind in {'inventory','error'}:
                label=issue or meta.get('note','成员格式待处理')
                detail['issues'][label]=detail['issues'].get(label,0)+1
    return detail


def reason(problem):
    if isinstance(problem,(json.JSONDecodeError,ElementTree.ParseError)):
        return '文件结构不符合对应的 JSON 或 XML 格式'
    if isinstance(problem,PermissionError):
        return '源账号没有读取该文件的权限'
    if isinstance(problem,FileNotFoundError):
        return '扫描期间文件已移动或移除'
    if isinstance(problem,(zipfile.BadZipFile,EOFError,zlib.error)):
        return '压缩内容不完整或格式不符'
    return str(problem) if type(problem) is ValueError else '文件无法读取或格式损坏'


def inspect_file(path,secret,*,nested=False):
    name=path.name.casefold()
    suffix='.nii.gz' if name.endswith('.nii.gz') else path.suffix.casefold()
    # DICOM parsing only seeks through attributes. There is no additional
    # header probe for the dominant format unless it has an auxiliary name.
    if suffix=='.dcm' and not name.startswith('._'):
        return 'dicom',read_dicom(path,secret)
    if suffix in ('.nrrd','.nhdr') and not name.startswith('._'):
        return 'nrrd',read_nrrd(path,secret)
    head=file_signature(path)
    if not head:
        raise ValueError('文件大小为 0 字节')
    if sidecar:=auxiliary(path,head):
        return 'auxiliary',{'content_format':sidecar}
    if suffix=='.dcm':
        return 'dicom',read_dicom(path,secret)
    if suffix in ('.nrrd','.nhdr'):
        return 'nrrd',read_nrrd(path,secret)
    if suffix in ('.csv','.tsv'):
        return 'table',{'content_format':suffix[1:].upper(),**read_table(path,secret,'\t' if suffix=='.tsv' else ',')}
    if suffix=='.json':
        with path.open(encoding='utf-8-sig') as stream:
            value=json.load(stream)
        return 'json',{'content_format':'JSON','rows':len(value) if isinstance(value,list) else 1,
                       'columns':len(value) if isinstance(value,dict) else None}
    if suffix in ('.nii','.nii.gz'):
        return 'nifti',read_nifti(path,head)
    if suffix=='.png':
        return 'png',read_png(head)
    if suffix=='.docx':
        return 'document',read_docx(path)
    if suffix in ('.doc','.rtf'):
        try:
            if suffix=='.rtf' or head.lstrip(b'\xef\xbb\xbf \t\r\n').startswith(b'{\\rtf'):
                return 'document',read_rtf(path,head)
            return 'document',read_word_binary(path,head)
        except FormatPending as pending:
            return 'inventory',{'content_format':'DOC','note':str(pending)}
    if suffix in ('.txt','.md') or name in {'readme','license','licence'}:
        return 'document',read_text(path,head)
    if suffix=='.zip':
        if nested:
            return 'inventory',{'content_format':'ZIP','note':'嵌套压缩包需另行展开扫描'}
        meta=read_archive(path,secret)
        if meta['issues']:
            meta['note']='；'.join(f'{message}（{number}）' for message,number in meta['issues'].items())
            return 'inventory',meta
        return 'archive',meta
    return 'inventory',{'note':'已登记文件，当前没有对应内容解析器'}


def under(root, path):
    relative=PurePosixPath(path)
    if not path or relative.is_absolute() or '..' in relative.parts:
        raise ValueError('目录范围无效')
    target=root.joinpath(*relative.parts).resolve(strict=True)
    if not target.is_relative_to(root):
        raise ValueError('文件不在指定目录内')
    return target


def send(message):
    print(json.dumps(message,ensure_ascii=False,separators=(',',':')),flush=True)


def files(root):
    batch=[]
    failed=[]
    def error(problem):
        failed.append(os.path.relpath(problem.filename,root) if problem.filename else '.')
    for path, dirs, names in os.walk(root,followlinks=False,onerror=error):
        for name in names:
            location=Path(path)/name
            try:
                info=location.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                batch.append([location.relative_to(root).as_posix(),info.st_size,info.st_mtime_ns])
            except OSError as problem:
                error(problem)
            if len(batch)>=1500:
                send({'files':batch})
                batch=[]
        if failed:
            send({'errors':failed})
            failed=[]
    if batch:
        send({'files':batch})
    if failed:
        send({'errors':failed})
    send({'done':True})


def nifti_volume(path):
    signature=file_signature(path)
    with path.open('rb') as stream:
        opener=gzip.GzipFile(fileobj=stream) if signature[:2]==b'\x1f\x8b' else nullcontext(stream)
        with opener as payload:
            head=payload.read(544)
    order='<' if struct.unpack_from('<I',head)[0] in (348,540) else '>'
    count=struct.unpack_from(order+'I',head)[0]
    if count==348 and head[344:348]==b'n+1\x00':
        shape=struct.unpack_from(order+'8h',head,40)
        dtype=struct.unpack_from(order+'h',head,70)[0]
        offset,slope,intercept=struct.unpack_from(order+'3f',head,108)
        qform,sform=struct.unpack_from(order+'2h',head,252)
        affine=struct.unpack_from(order+'12f',head,280) if sform else ()
        qparameters=struct.unpack_from(order+'6f',head,256)
        spacing=struct.unpack_from(order+'8f',head,76)
    elif count==540 and head[4:8]==b'n+2\x00':
        shape=struct.unpack_from(order+'8q',head,16)
        dtype=struct.unpack_from(order+'h',head,12)[0]
        offset,slope,intercept=struct.unpack_from(order+'q2d',head,168)
        qform,sform=struct.unpack_from(order+'2i',head,344)
        affine=struct.unpack_from(order+'12d',head,400) if sform else ()
        qparameters=struct.unpack_from(order+'6d',head,352)
        spacing=struct.unpack_from(order+'8d',head,104)
    else:
        raise ValueError('当前文件不是可预览的单文件 NIfTI')
    if shape[0]<3 or any(v!=1 for v in shape[4:shape[0]+1]) or any(v<=0 for v in shape[1:4]):
        raise ValueError('当前影像是多通道或维度无效，暂不能预览')
    if not affine and qform:
        # Quaternion plus pixdim uniquely specifies this coordinate system.
        affine=(*qparameters,*spacing[:4])
    if not math.isfinite(offset) or not count<=offset<=16*1024*1024:
        raise ValueError('影像体素偏移无效')
    return {
        'dimensions':shape[1:4], 'dtype':dtype, 'offset':int(offset), 'order':order,
        'slope':slope if math.isfinite(slope) and slope else 1.0,
        'intercept':intercept if math.isfinite(intercept) and slope else 0.0,
        'geometry':affine if all(map(math.isfinite,affine)) else (), 'compressed':signature[:2]==b'\x1f\x8b',
    }


def compatible_volumes(image, mask):
    return (image['dimensions']==mask['dimensions'] and bool(image['geometry'])
            and len(image['geometry'])==len(mask['geometry'])
            and all(abs(x-y)<=0.001 for x,y in zip(image['geometry'],mask['geometry'])))


@contextmanager
def asset_file(root, asset):
    path=under(root,asset['path'])
    before=path.stat()
    if (not stat.S_ISREG(before.st_mode)
            or (before.st_size,before.st_mtime_ns)!=(asset['size'],asset['modified'])):
        raise ValueError('影像文件已变化，请等下次扫描后重新查询')
    if asset.get('member'):
        with zipfile.ZipFile(path) as archive:
            entry=archive.getinfo(asset['member'])
            if entry.is_dir() or entry.file_size>2*1024**3:
                raise ValueError('压缩包成员大小或类型超出可读取范围')
            yield ArchiveMember(archive,entry)
    else:
        yield path


def file_locator(root, path, member=None):
    info=path.stat()
    return {'path':path.relative_to(root).as_posix(),'member':member,'size':info.st_size,'modified':info.st_mtime_ns}


def volume_cases(root):
    def description(image, label=None):
        with asset_file(root,image) as file:
            volume=nifti_volume(file)
        flags={}
        if label:
            for name, asset in label.items():
                with asset_file(root,asset) as file:
                    flags[name]=compatible_volumes(volume,nifti_volume(file))
        return {'image':image,'masks':label or {},'aligned':flags,
                'dimensions':volume['dimensions'],'compressed':volume['compressed']}

    task=root/'Task06_Lung'
    if task.is_dir() and (task/'dataset.json').is_file():
        located={}
        for part in ('imagesTr','imagesTs','labelsTr'):
            for p in (task/part).iterdir():
                if p.is_file() and re.fullmatch(r'lung_\d{3,6}\.nii(?:\.gz)?',p.name):
                    located.setdefault((part,p.name.split('.')[0]),[]).append(p)

        def from_manifest(value, folder):
            match=re.fullmatch(r'(?:\./)?'+folder+r'/(lung_\d{3,6})\.nii(?:\.gz)?',str(value))
            paths=located.get((folder,match[1]),[]) if match else []
            return (match[1],file_locator(root,paths[0])) if len(paths)==1 else (None,None)

        with (task/'dataset.json').open(encoding='utf-8-sig') as stream:
            manifest=json.load(stream)
        for part,items in (('train',manifest.get('training',[])),('test',manifest.get('test',[]))):
            for item in items:
                name,image=from_manifest(item.get('image') if isinstance(item,dict) else item,
                                         'imagesTr' if part=='train' else 'imagesTs')
                if not image:
                    continue
                label_name,mask=from_manifest(item.get('label'), 'labelsTr') if isinstance(item,dict) else (None,None)
                try:
                    yield {'dataset':'Task06_Lung','case':name,'partition':part,
                           **description(image,{'肿瘤分割':mask} if mask and label_name==name else None)}
                except (OSError,ValueError,EOFError,struct.error):
                    continue

    covid=root/'someopendatas'
    archives={'CT':'COVID-19-CT-Seg_20cases.zip','肺分割':'Lung_Mask.zip',
              '感染区域分割':'Infection_Mask.zip','肺及感染区域分割':'Lung_and_Infection_Mask.zip'}
    mapped={}
    for role,filename in archives.items():
        path=covid/filename
        if not path.is_file():
            continue
        with zipfile.ZipFile(path) as archive:
            for entry in archive.infolist():
                stem=PurePosixPath(entry.filename).name
                match=re.fullmatch(r'(coronacases_\d{3,6}|radiopaedia_\d{1,3}_\d{3,8}_\d{1,3})\.nii\.gz',stem)
                if match and not entry.is_dir():
                    roles=mapped.setdefault(match[1],{})
                    roles[role]=file_locator(root,path,entry.filename) if role not in roles else None
    for name,roles in sorted(mapped.items()):
        image=roles.pop('CT',None)
        if not image:
            continue
        try:
            yield {'dataset':'someopendatas','case':name,'partition':None,
                   **description(image,{k:v for k,v in roles.items() if v})}
        except (OSError,ValueError,EOFError,struct.error):
            continue


def dicom_pixels(path):
    tags={(40,16):'height',(40,17):'width',(40,2):'samples',(40,4):'photometric',
          (40,256):'bits',(40,257):'stored',(40,259):'signed',
          (40,4176):'intercept',(40,4177):'slope',(32,19):'instance_number',
          (32,50):'position',(32,55):'orientation',(40,48):'spacing'}
    values={}
    with path.open('rb') as stream:
        if stream.read(132)[128:132]!=b'DICM':
            stream.seek(0)
        syntax=''
        while True:
            position=stream.tell()
            probe=stream.read(2)
            stream.seek(position)
            if probe!=b'\x02\x00':
                break
            tag,length=header(stream,'<',True)
            if length>HEADER_LIMIT or stream.tell()+length>HEADER_LIMIT:
                raise ValueError('DICOM 文件元信息过长')
            if tag==(2,16):
                syntax=text(stream.read(length))
            else:
                stream.seek(length,os.SEEK_CUR)
        order='>' if syntax=='1.2.840.10008.1.2.2' else '<'
        if syntax=='1.2.840.10008.1.2.1.99':
            raise ValueError('当前 DICOM 文件头采用尚未支持的 Deflated 传输语法')
        values['compressed']=syntax not in {'','1.2.840.10008.1.2','1.2.840.10008.1.2.1','1.2.840.10008.1.2.2'}
        explicit=syntax!='1.2.840.10008.1.2'
        if not syntax:
            position=stream.tell()
            explicit=stream.read(6)[4:6] in KNOWN_VR
            stream.seek(position)
        depth=0
        while stream.tell()<HEADER_LIMIT:
            item=header(stream,order,explicit)
            if not item:
                break
            tag,length=item
            if tag==(0x7fe0,0x0010) and not depth:
                return values, order, stream.tell(), length
            if length==0xffffffff:
                depth+=1
                continue
            if tag in {(0xfffe,0xe00d),(0xfffe,0xe0dd)}:
                depth=max(0,depth-1)
            if not depth and tag in tags and length<256:
                raw=stream.read(length)
                name=tags[tag]
                values[name]=struct.unpack(order+'H',raw)[0] if tag in {
                    (40,16),(40,17),(40,2),(40,256),(40,257),(40,259)} else text(raw)
            else:
                stream.seek(length,os.SEEK_CUR)
    raise ValueError('文件缺少可预览的 DICOM 像素数据')


def order_dicom_assets(root,assets):
    geometry=[]
    for asset in assets:
        with asset_file(root,asset) as path:
            info=dicom_pixels(path)[0]
        try:
            orientation=tuple(map(float,info.get('orientation','').split('\\')))
            position=tuple(map(float,info.get('position','').split('\\')))
            if len(orientation)!=6 or len(position)!=3 or not all(map(math.isfinite,orientation+position)):
                orientation=position=None
        except ValueError:
            orientation=position=None
        token=str(info.get('instance_number',''))
        sequence=int(token) if re.fullmatch(r'-?\d{1,10}',token) else None
        geometry.append((orientation,position,sequence))
    base=geometry[0][0] if geometry else None
    if base and all(orientation is not None and all(abs(a-b)<0.002 for a,b in zip(orientation,base))
                    for orientation,_,_ in geometry):
        a,b,c,d,e,f=base
        normal=(b*f-c*e,c*d-a*f,a*e-b*d)
        def position_key(index):
            _,position,sequence=geometry[index]
            return round(sum(x*y for x,y in zip(normal,position)),5),sequence if sequence is not None else index
        return sorted(range(len(assets)),key=position_key)
    if geometry and all(sequence is not None for _,_,sequence in geometry):
        return sorted(range(len(assets)),key=lambda index:geometry[index][2])
    return list(range(len(assets)))


def nrrd_volume(stream):
    if not re.fullmatch(rb'NRRD\d{4}\r?\n',stream.readline(32)):
        raise ValueError('NRRD 文件头不完整')
    values={}
    for _ in range(2500):
        line=stream.readline(65536)
        if line in (b'\n',b'\r\n'):
            break
        if not line or stream.tell()>HEADER_LIMIT:
            raise ValueError('NRRD 文件头超过读取范围')
        if b':' in line and not line.startswith(b'#'):
            key,value=line.decode('utf-8','replace').split(':',1)
            values[key.casefold()]=value.strip().lstrip('=').strip()
    else:
        raise ValueError('NRRD 文件头超过读取范围')
    if values.get('space') not in {'left-posterior-superior','right-anterior-superior'} or values.get('data file'):
        raise ValueError('NRRD 坐标系或文件布局无法核对')
    signs=(-1,-1,1) if values['space']=='right-anterior-superior' else (1,1,1)

    def lps(value):
        return tuple(float(x)*sign for x,sign in zip(value.split(','),signs,strict=True))

    sizes=tuple(map(int,values['sizes'].split()))
    directions=re.findall(r'none|\(([^)]+)\)',values['space directions'])
    if len(sizes)==4 and len(directions)==4 and not directions[0]:
        layers,*sizes=sizes
        directions=directions[1:]
    else:
        layers=1
    if len(sizes)!=3 or len(directions)!=3 or not all(directions) or not 1<=layers<=64:
        raise ValueError('NRRD 层结构无法核对')
    return {'shape':sizes,'axes':tuple(lps(d) for d in directions),'origin':lps(values['space origin'].strip('()')),
            'layers':layers,'type':values.get('type'),'encoding':values.get('encoding'),
            'endian':values.get('endian','little')}


def nrrd_z_index(grid,dicom):
    def vector(field,count):
        values=tuple(map(float,str(dicom[field]).split('\\')))
        if len(values)!=count or not all(math.isfinite(x) for x in values):
            raise ValueError('DICOM 缺少有效的空间坐标')
        return values

    x,y,z=grid['axes']
    width,height,depth=grid['shape']
    if (width,height)!=(dicom.get('width'),dicom.get('height')):
        raise ValueError('影像与标注的平面尺寸不同')
    orient=vector('orientation',6)
    dy,dx=vector('spacing',2)
    expected=tuple(dx*value for value in orient[:3])+tuple(dy*value for value in orient[3:])
    if any(not math.isclose(a,b,abs_tol=0.003) for a,b in zip((*x,*y),expected)):
        raise ValueError('影像与标注的像素间距或方向不同')
    position=vector('position',3)
    offset=tuple(value-start for value,start in zip(position,grid['origin']))
    denominator=sum(axis*axis for axis in z)
    if not math.isfinite(denominator) or denominator<=0:
        raise ValueError('标注切片方向无效')
    index=round(sum(delta*axis for delta,axis in zip(offset,z))/denominator)
    if not 0<=index<depth or any(not math.isclose(delta,index*axis,abs_tol=0.18)
                                  for delta,axis in zip(offset,z)):
        raise ValueError('影像切片处于标注网格之外')
    return index


def clinical_alignment(root, item):
    relative=PurePosixPath(item['path'])
    with under(root,item['path']).open('rb') as stream:
        grid=nrrd_volume(stream)
    results=[]
    for series in item['candidates']:
        try:
            paths=series['files']
            if len(paths)!=2 or any(relative.parent not in PurePosixPath(p).parents for p in paths):
                continue
            planes={nrrd_z_index(grid,dicom_pixels(under(root,path))[0]) for path in paths}
            if len(planes)==2:
                results.append(series['series'])
        except (OSError,ValueError,KeyError,struct.error,OverflowError):
            continue
    return results


def nrrd_overlay(path,dicom):
    with path.open('rb') as stream:
        grid=nrrd_volume(stream)
        index=nrrd_z_index(grid,dicom)
        width,height,_=grid['shape']
        layers=grid['layers']
        types={'unsigned char':'B','uchar':'B','uint8':'B','uint8_t':'B',
               'short':'h','short int':'h','int16':'h','int16_t':'h',
               'unsigned short':'H','ushort':'H','uint16':'H','uint16_t':'H'}
        if grid['type'] not in types or grid['encoding'] not in ('raw','gzip','gz'):
            raise ValueError('当前 NRRD 标注的数据类型或压缩方式暂不能叠加')
        values=array(types[grid['type']])
        width_bytes=width*height*layers*values.itemsize
        if width_bytes>32*1024**2:
            raise ValueError('当前 NRRD 标注切片过大')
        relative=index*width_bytes
        payload=gzip.GzipFile(fileobj=stream) if grid['encoding'] in ('gzip','gz') else None
        with payload if payload else nullcontext(stream) as data:
            if payload:
                data.seek(relative)
            else:
                data.seek(relative,os.SEEK_CUR)
            raw=data.read(width_bytes)
        if len(raw)!=width_bytes:
            raise ValueError('标注像素不完整')
        values.frombytes(raw)
        if grid['endian']!=sys.byteorder:
            values.byteswap()
        if layers==1:
            return values
        return bytes(any(values[i:i+layers]) for i in range(0,len(values),layers))


def nifti_frame(path, volume, index):
    w,h,d=volume['dimensions']
    if not 0<=index<d or w*h>4_194_304:
        raise ValueError('切片超出可预览范围')
    types={2:'B',4:'h',8:'i',16:'f',64:'d',256:'b',512:'H',768:'I'}
    if volume['dtype'] not in types:
        raise ValueError('该影像使用的体素格式暂不能预览')
    values=array(types[volume['dtype']])
    with path.open('rb') as stream:
        opener=gzip.GzipFile(fileobj=stream) if volume['compressed'] else nullcontext(stream)
        with opener as payload:
            payload.seek(volume['offset']+index*w*h*values.itemsize)
            raw=payload.read(w*h*values.itemsize)
    if len(raw)!=w*h*values.itemsize:
        raise ValueError('切片体素不完整')
    values.frombytes(raw)
    if (volume['order']=='<')!=(sys.byteorder=='little'):
        values.byteswap()
    return w,h,values,volume['slope'],volume['intercept'],False


def dicom_frame(path, index):
    info,order,offset,length=dicom_pixels(path)
    w,h=info.get('width'),info.get('height')
    bits=info.get('bits')
    if not w or not h or w*h>4_194_304 or info.get('samples',1)!=1 or bits not in (8,16):
        raise ValueError('当前 DICOM 图像不是可预览的单通道切片')
    signed=info.get('signed',0)
    code={(8,0):'B',(8,1):'b',(16,0):'H',(16,1):'h'}[(bits,signed)]
    values=array(code)
    block=w*h*values.itemsize
    if index<0 or (index+1)*block>length and not info['compressed']:
        raise ValueError('切片超出可预览范围')
    if info['compressed']:
        dependencies=Path.home()/'.medfabric'/'imaging-libs'
        if str(dependencies) not in sys.path and dependencies.is_dir():
            sys.path.insert(0,str(dependencies))
        try:
            from pydicom.pixels import pixel_array
            pixels=pixel_array(str(path),index=index,raw=True)
        except (ImportError,RuntimeError,ValueError) as error:
            raise ValueError('源端无法解码该 DICOM 压缩像素') from error
        if pixels.shape!=(h,w):
            raise ValueError('解码后的 DICOM 切片尺寸不一致')
        values.fromlist(pixels.ravel().tolist())
    else:
        with path.open('rb') as stream:
            stream.seek(offset+index*block)
            raw=stream.read(block)
        if len(raw)!=block:
            raise ValueError('切片像素不完整')
        values.frombytes(raw)
        if (order=='<')!=(sys.byteorder=='little'):
            values.byteswap()
    stored=info.get('stored',bits)
    if signed and 1<=stored<bits:
        sign=1<<(stored-1)
        residue=(1<<stored)-1
        values=array(code,(((value&residue)^sign)-sign for value in values))
    slope=float(info.get('slope') or 1)
    intercept=float(info.get('intercept') or 0)
    return w,h,values,slope,intercept,info.get('photometric')=='MONOCHROME1'


def preview_png(root, image, index, mask=None):
    with asset_file(root,image) as path:
        volume=nifti_volume(path) if image['format']=='nifti' else None
        frame=nifti_frame(path,volume,index) if volume else dicom_frame(path,index)
        dicom=dicom_pixels(path)[0] if mask and mask.get('format')=='nrrd' else None
    width,height,values,slope,intercept,inverted=frame
    overlay=None
    if mask:
        with asset_file(root,mask) as path:
            if volume:
                label=nifti_volume(path)
                if not compatible_volumes(volume,label):
                    raise ValueError('该标注的坐标与影像尚未验证一致')
                overlay=nifti_frame(path,label,index)[2]
            elif dicom is not None:
                overlay=nrrd_overlay(path,dicom)
            else:
                from PIL import Image
                with path.open('rb') as stream, Image.open(stream) as labels:
                    if labels.size!=(width,height):
                        raise ValueError('标注和切片尺寸不一致')
                    overlay=labels.convert('L').tobytes()
    sample=sorted(value*slope+intercept for value in values[::max(1,len(values)//8192)]
                  if math.isfinite(value*slope+intercept))
    if not sample:
        raise ValueError('影像切片没有有效像素值')
    low,high=sample[len(sample)//20],sample[len(sample)*98//100]
    scale=min(1,512/max(width,height))
    w,h=max(1,round(width*scale)),max(1,round(height*scale))
    rows=bytearray()
    for y in range(h):
        rows.append(0)
        line=min(height-1,y*height//h)*width
        for x in range(w):
            position=line+x*width//w
            value=values[position]*slope+intercept
            gray=int(max(0,min(255,(value-low)*255/max(high-low,1e-6)))) if math.isfinite(value) else 0
            if inverted:
                gray=255-gray
            rows.extend((250,gray//3+15,gray//3+15) if overlay and overlay[position] else (gray,)*3)
    def chunk(kind,data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))
            +chunk(b'IDAT',zlib.compress(rows,4))+chunk(b'IEND',b''))


def stream_public_asset(root, asset):
    parts=PurePosixPath(asset['path']).parts
    if not parts or parts[0] not in {'Task06_Lung','someopendatas'}:
        raise ValueError('当前来源未授权打包原始影像')
    with asset_file(root,asset) as path, path.open('rb') as stream:
        for data in iter(lambda:stream.read(384*1024),b''):
            send({'chunk':base64.b64encode(data).decode('ascii')})

def run():
    settings=json.loads(sys.stdin.readline())
    approved=Path(settings['base']).resolve(strict=True)
    root=under(approved,settings['directory'])
    if not root.is_dir():
        raise NotADirectoryError()
    secret=bytes.fromhex(settings['salt'])
    for line in sys.stdin:
        command=json.loads(line)
        if command['action']=='test':
            with os.scandir(root) as listing:
                next(listing,None)
            send({'done':True,'reader_revision':READER_REVISION,'features':['image_access','dataset_layout','alignment','frame_order']})
        elif command['action']=='inventory':
            files(root)
        elif command['action']=='alignment':
            for item in command['items']:
                try:
                    matches=clinical_alignment(root,item)
                except (OSError,ValueError,TypeError,KeyError,struct.error,OverflowError):
                    matches=[]
                send({'matches':matches})
            send({'done':True})
        elif command['action'] in {'layout','preview','download','frame_order'}:
            try:
                if command['action']=='layout':
                    for item in volume_cases(root):
                        send({'case':item})
                elif command['action']=='frame_order':
                    assets=command['assets']
                    if len(assets)>2000:
                        raise ValueError('当前序列超出空间排序范围')
                    send({'order':order_dicom_assets(root,assets)})
                elif command['action']=='preview':
                    pixels=preview_png(root,command['image'],command['index'],command.get('mask'))
                    send({'png':base64.b64encode(pixels).decode('ascii')})
                else:
                    stream_public_asset(root,command['asset'])
            except (OSError,ValueError,TypeError,RuntimeError,KeyError,ImportError,struct.error,
                    zipfile.BadZipFile,EOFError,zlib.error) as problem:
                send({'asset_error':reason(problem)})
            send({'done':True})
        elif command['action']=='inspect':
            for path,size,modified in command['items']:
                try:
                    target=under(root,path)
                    before=target.stat()
                    if (before.st_size,before.st_mtime_ns)!=(size,modified):
                        raise ValueError('文件在扫描期间发生变化')
                    kind, metadata=inspect_file(target,secret)
                    after=target.stat()
                    if (after.st_size,after.st_mtime_ns)!=(size,modified):
                        raise ValueError('文件在读取期间发生变化')
                    send({'path':path,'kind':kind,'metadata':metadata})
                except (OSError,ValueError,TypeError,RuntimeError,struct.error,zipfile.BadZipFile,ElementTree.ParseError,EOFError,zlib.error) as problem:
                    send({'path':path,'error':reason(problem)})
            send({'done':True})


if __name__=='__main__':
    run()
