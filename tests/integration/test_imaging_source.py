from contextlib import closing, contextmanager
import gzip
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app import create_app
from management.catalog.field_library import FieldLibrary
from management.catalog.imaging import Session
from management.catalog.imaging_index import manifest_connection, record_inventory, record_metadata


STUDY_UID='1.'+'8'*61+'.1'  # 65 characters, as found in some legacy exports.


def dicom(path,number):
    def item(tag,vr,value):
        if isinstance(value,str):
            value=value.encode()
        if len(value)%2:
            value+=b'\0' if vr==b'UI' else b' '
        return struct.pack('<HH2sH',*tag,vr,len(value))+value
    path.write_bytes(b'\0'*128+b'DICM'+b''.join([
        item((2,16),b'UI','1.2.840.10008.1.2.1'),
        item((8,24),b'UI',f'1.2.3.4.{number}'),
        item((8,32),b'DA','20260512'),
        item((8,96),b'CS','CT'),
        item((16,16),b'PN','PHI^TEST'),
        item((32,13),b'UI',STUDY_UID),
        item((32,14),b'UI','1.2.3.6'),
        item((40,16),b'US',struct.pack('<H',512)),
        item((40,17),b'US',struct.pack('<H',512)),
    ]))


def nifti_header():
    data=bytearray(352)
    struct.pack_into('<I',data,0,348)
    struct.pack_into('<8h',data,40,3,512,512,300,1,1,1,1)
    struct.pack_into('<8f',data,76,1.0,0.75,0.75,1.0,0.0,0.0,0.0,0.0)
    data[123]=2
    data[344:348]=b'n+1\x00'
    return bytes(data)


def apple_double():
    return struct.pack('>II16xHIII',0x00051607,0x00020000,1,9,38,0)


class ImagingSourceTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.data=self.root/'data'
        self.data.mkdir()
        self.source=self.root/'source'
        self.source.mkdir()
        self.app=create_app(self.root/'runtime',start_runtime=False)
        self.runtime=self.app.state.runtime
        self.runtime.management.catalog.sources.root=self.data.resolve()
        self.client=TestClient(self.app)
        self.addCleanup(self.client.close)
        self.addCleanup(self.runtime.execution.close)
        self.addCleanup(self.runtime.external_governance.close)
        self.addCleanup(self.runtime.shutdown)
        self.manager=self.runtime.imaging
        self.store=self.runtime.management.store

    @contextmanager
    def local_reader(self,profile,relative,salt,*,tracked=False):
        from management.catalog import imaging_reader
        proc=subprocess.Popen([sys.executable,'-u',imaging_reader.__file__],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        try:
            session=Session(proc)
            session.send({'base':str(self.source),'directory':relative,'salt':salt.hex()})
            yield session
        finally:
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)

    def post(self,path,data,role='platform'):
        return self.client.post('/api/management/data-sources'+path,json=data,headers={'X-Demo-Role':role})

    def setup_files(self):
        batch=self.source/'databatch1'
        batch.mkdir()
        nested=batch/'nested'
        nested.mkdir()
        dicom(nested/'1.dcm',1)
        dicom(batch/'copy.dcm',1)
        dicom(batch/'2.dcm',2)
        (batch/'a.seg.nrrd').write_text('NRRD0004\nsizes: 512 512 4\n'
            'ReferencedSeriesInstanceUID:=1.2.3.6\nSegment0_Name:=Lesion\n\n')
        (batch/'unmatched.nrrd').write_text('NRRD0004\nsizes: 1 1 1\nSegment0_Name:=Mask\n\n')
        (batch/'index.csv').write_text('patientID,exam,slice,image,mask\n'+
            '\n'.join(f'PRIVATE{num},A,{num},img{num},mask{num}' for num in range(720)))
        (batch/'report.unknown').write_text('not extracted')
        (batch/'broken.dcm').write_text('bad input')
        return batch

    def test_mixed_file_contents_and_statuses(self):
        self.manager.connect=self.local_reader
        (self.source/'._dataset.json').write_bytes(apple_double())
        (self.source/'dataset.json').write_text('{"training": [], "labels": {}}')
        (self.source/'misnamed.nii.gz').write_bytes(nifti_header())
        with ZipFile(self.source/'study.zip','w') as archive:
            archive.writestr('files/scan.nii.gz',gzip.compress(nifti_header()))
            archive.writestr('README.txt','first\nsecond')
            archive.writestr('._scan.nii.gz',apple_double())
        with ZipFile(self.source/'note.docx','w') as archive:
            archive.writestr('word/document.xml','<w:document xmlns:w="urn:test"><w:p>'
                              'PRIVATE-TEXT</w:p><w:tbl /></w:document>')
        (self.source/'note.rtf').write_bytes(rb'{\rtf1 first\par second\par}')
        (self.source/'~$note.docx').write_bytes(b'\x03abc'+bytes(158))
        (self.source/'empty.docx').touch()
        (self.source/'file.unknown').write_text('unrecognised')
        data={'profile_id':'pulmonary-hospital','directory':'.','source_id':'test_imaging',
              'name':'测试影像目录','daily_time':'02:00'}
        with patch('management.catalog.imaging.generate_definitions',return_value={}):
            response=self.post('/imaging/register',data)
            self.assertEqual(response.status_code,200,response.text)
            self.manager.run_due()
        state=self.manager.view('test_imaging')
        self.assertEqual((state['phase'],state['processed'],state['auxiliary'],state['failed'],state['inventory_only']),
                         ('partial',9,2,1,1))
        formats_url='/api/management/data-sources/imaging/test_imaging/formats'
        self.assertEqual(self.client.get(formats_url,headers={'X-Demo-Role':'requester'}).status_code,403)
        result=self.client.get(formats_url,headers={'X-Demo-Role':'platform'}).json()
        formats={row['format']:row for row in result['items']}
        self.assertEqual(formats['AppleDouble']['auxiliary'],1)
        self.assertEqual(formats['Office 锁定文件']['auxiliary'],1)
        self.assertEqual(formats['NIfTI']['read'],1)
        self.assertNotIn('NIfTI gzip',formats)
        self.assertEqual(formats['DOCX']['failed'],1)
        self.assertEqual(formats['其他']['inventory_only'],1)
        self.assertEqual({item['format']:item['total'] for item in result['archives']},
                         {'NIfTI gzip':1,'TXT':1,'AppleDouble':1})
        self.assertEqual({issue['path']:issue['reason'] for issue in self.manager.issues('test_imaging',0)}['empty.docx'],
                         '文件大小为 0 字节')
        published=self.data/self.store.require('source','test_imaging')['path']
        with closing(sqlite3.connect(published)) as db:
            self.assertEqual(db.execute("SELECT dimensions,voxel_spacing,spacing_unit FROM test_imaging_file_detail "
                                        "WHERE format_name='NIfTI'").fetchall(),[('512 512 300','0.75 0.75 1','mm')])
            self.assertEqual(db.execute("SELECT archive_entry_count,archive_read_count,archive_auxiliary_count "
                                        "FROM test_imaging_file_detail WHERE format_name='ZIP'").fetchall(),[(3,2,1)])
        self.assertNotIn(b'PRIVATE-TEXT',published.read_bytes())

    def test_new_parser_reuses_unchanged_dicom_and_rechecks_old_entries(self):
        manifest=self.root/'manifest.sqlite'
        records=[('scan.dcm',6,7),('file.nii.gz',3,4)]
        with closing(sqlite3.connect(manifest)) as old, old:
            old.execute('CREATE TABLE files(path TEXT PRIMARY KEY,size INTEGER NOT NULL, modified INTEGER NOT NULL,'
                        ' scan TEXT NOT NULL,kind TEXT,metadata TEXT,error TEXT)')
            old.executemany("INSERT INTO files VALUES(?,?,?,'previous',?,'{}',NULL)",
                            [(*records[0],'dicom'),(*records[1],'inventory')])
        with closing(manifest_connection(manifest)) as db:
            record_inventory(db,'first',records)
            self.assertEqual(dict(db.execute('SELECT path,kind FROM files')),
                             {'scan.dcm':'dicom','file.nii.gz':None})
            record_metadata(db,'first',[{'path':'file.nii.gz','kind':'nifti','metadata':{'content_format':'NIfTI'}}])
            record_inventory(db,'second',records)
            self.assertEqual(db.execute("SELECT kind,file_format FROM files WHERE path='file.nii.gz'").fetchone(),
                             ('nifti','NIfTI'))

    def test_clinical_ct_service_preserves_preview_field_and_account_scope(self):
        self.setup_files()
        self.manager.connect=self.local_reader
        headers={'X-Demo-Role':'platform'}
        with patch('medsim.DATA_DIR',self.data), patch('management.catalog.imaging.generate_definitions',return_value={}):
            registered=self.post('/imaging/register',{'profile_id':'pulmonary-hospital','directory':'.',
                'source_id':'lung_hospital','name':'肺科医院影像','daily_time':'02:00'})
            self.assertEqual(registered.status_code,200,registered.text)
            self.manager.run_due()
            base='/api/portal/service-discovery'
            cards=self.client.get(base,headers=headers).json()['candidates']
            card,=[item for item in cards if item['name']=='肺科医院临床 CT 影像预览']
            self.assertEqual(card['status'],'ready')
            self.assertIn('series_key',card['plan']['output_columns'])
            visible=self.client.get(base,headers={'X-Demo-Role':'auditor'}).json()['candidates']
            self.assertFalse(any(item['id']==card['id'] for item in visible))
            draft=self.client.get(f"{base}/{card['id']}/draft",headers=headers,
                                 params={'expected_version':card['version']}).json()
            options=draft['composer']['initial_values']
            body={'text':card['name'],'candidate':{'id':card['id'],'version':card['version'],'options':options}}
            key=options['outputs'].pop(0)
            denied=self.client.post('/api/portal/queries',headers=headers,json=body)
            self.assertEqual(denied.status_code,422,denied.text)
            self.assertIn('影像序列标识',denied.json()['error'])
            options['outputs'].insert(0,key)
            prepared=self.client.post('/api/portal/queries',headers=headers,json=body)
            self.assertEqual(prepared.status_code,200,prepared.text)
            flow=prepared.json()['flow']
            self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
            self.assertNotIn('job_id',flow)
            query=f"/api/portal/queries/{flow['id']}"
            execute=self.client.post(query+'/execute',headers=headers,json={'confirmed':True,'expected_version':flow['version']})
            self.assertEqual(execute.status_code,200,execute.text)
            execution=self.runtime.execution
            outcome=execution.run(execution.store.require('job',execute.json()['job']['id']))
            self.assertEqual(outcome['state'],'success',outcome.get('error'))
            self.client.get(query,headers=headers)
            delivery=self.client.post(query+'/result',headers=headers,json={}).json()
            self.assertEqual(delivery['image_columns'],['series_key'])
            series_key=delivery['result']['rows'][0][0]
            preview=self.client.get(query+'/image',headers=headers,params={
                'column':'series_key','key':series_key,'delivery_id':delivery['delivery_id']})
            self.assertEqual(preview.status_code,200,preview.text)
            self.assertEqual(preview.json()['dataset'],'hospital')
            self.assertEqual(preview.json()['slice_count'],2)

    def test_published_graph_query_preview_and_protected_bundle(self):
        data_root=patch('medsim.DATA_DIR',self.data)
        data_root.start()
        self.addCleanup(data_root.stop)
        root=self.source/'Task06_Lung'
        for part in ('imagesTr','imagesTs','labelsTr'):
            (root/part).mkdir(parents=True)
        header=bytearray(nifti_header())
        struct.pack_into('<8h',header,40,3,4,4,2,1,1,1,1)
        struct.pack_into('<h',header,70,2)
        struct.pack_into('<f',header,108,352.0)
        struct.pack_into('<h',header,254,1)
        struct.pack_into('<12f',header,280,1,0,0,0,0,1,0,0,0,0,1,0)
        (root/'imagesTr/lung_001.nii.gz').write_bytes(header+bytearray(range(32)))
        (root/'labelsTr/lung_001.nii').write_bytes(header+bytearray([1]*32))
        (root/'dataset.json').write_text(json.dumps({
            'training':[{'image':'./imagesTr/lung_001.nii.gz','label':'./labelsTr/lung_001.nii.gz'}],'test':[]}))
        self.manager.connect=self.local_reader
        data={'profile_id':'pulmonary-hospital','directory':'.','source_id':'test_imaging',
              'name':'测试影像目录','daily_time':'02:00'}
        with patch('management.catalog.imaging.generate_definitions',return_value={}):
            self.assertEqual(self.post('/imaging/register',data).status_code,200)
            self.manager.run_due()
        headers={'X-Demo-Role':'platform'}
        self.assertEqual(self.manager.view('test_imaging')['phase'],'ready')
        catalog=self.client.get('/api/portal/catalog?include_relations=true',headers=headers).json()
        tables={item['name']:item for item in catalog['tables']}
        self.assertIn('test_imaging_ct_slice',tables)
        self.assertTrue(any(relation['kind']=='reference'
                            and {tables['test_imaging_ct_series']['id'],tables['test_imaging_imaging_dataset']['id']}==
                            {member['table_id'] for member in relation['members']} for relation in catalog['relations']))
        with patch('medsim.DATA_DIR',self.data):
            prepared=self.client.post('/api/portal/professional',headers=headers,json={'confirmed':True,
                'sql':"SELECT s.series_key,s.dataset_key,s.case_label FROM test_imaging_ct_series s "
                       "JOIN test_imaging_imaging_dataset d ON d.dataset_key=s.dataset_key "
                       "WHERE d.dataset_key='Task06_Lung'"})
            self.assertEqual(prepared.status_code,200,prepared.text)
            flow=prepared.json()['flow']
            query='/api/portal/queries/'+flow['id']
            execute=self.client.post(query+'/execute',headers=headers,json={'confirmed':True,'expected_version':flow['version']})
            self.assertEqual(execute.status_code,200,execute.text)
            job=self.runtime.execution.store.require('job',execute.json()['job']['id'])
            outcome=self.runtime.execution.run(job)
            self.assertEqual(outcome['state'],'success',outcome.get('error'))
            self.client.get(query,headers=headers)
            delivery=self.client.post(query+'/result',headers=headers,json={})
            self.assertEqual(delivery.status_code,200,delivery.text)
            result=delivery.json()
        self.assertEqual(result['image_columns'],['series_key'])
        key, dataset, label=result['result']['rows'][0]
        self.assertEqual((dataset,label),('Task06_Lung','lung_001'))
        parameters={'column':'series_key','key':key,'delivery_id':result['delivery_id']}
        description=self.client.get(query+'/image',headers=headers,params=parameters)
        self.assertEqual(description.status_code,200,description.text)
        self.assertEqual((description.json()['slice_count'],description.json()['overlays']),(2,['肿瘤分割']))
        frame=self.client.get(query+'/image',headers=headers,params={**parameters,'frame':2,'overlay':'肿瘤分割'})
        self.assertEqual(frame.status_code,200,frame.text[:100] if frame.status_code!=200 else '')
        self.assertTrue(frame.content.startswith(b'\x89PNG'))
        self.assertEqual(frame.headers['X-MedFabric-Overlay'],'1')
        fake=self.client.get(query+'/image',headers=headers,params={**parameters,'key':'a'*52})
        self.assertEqual(fake.status_code,403)
        low=self.client.get(query+'/image',headers={'X-Demo-Role':'requester'},params=parameters)
        self.assertEqual(low.status_code,403)
        exported=self.client.get(query+'/image-bundle',headers=headers,params=parameters)
        self.assertEqual(exported.status_code,200,exported.text if exported.status_code!=200 else '')
        with ZipFile(BytesIO(exported.content)) as archive:
            self.assertIn('Task06_Lung/lung_001/image.nii',archive.namelist())
            self.assertIn('Task06_Lung/lung_001/mask-1.nii',archive.namelist())
            self.assertIn('manifest.csv',archive.namelist())

    def test_full_directory_scan_publishes_and_preserves_admin_definition(self):
        batch=self.setup_files()
        response_body={'profile_id':'pulmonary-hospital','directory':'.','source_id':'test_imaging',
                       'name':'测试影像目录','daily_time':'02:00'}
        self.assertEqual(self.post('/imaging/register',response_body,'requester').status_code,403)
        self.assertEqual(self.post('/imaging/test',{**response_body,'directory':'../'}).status_code,422)
        self.manager.connect=self.local_reader
        model={'rows':{'label':'矩阵高','definition':'图像的像素行数','aliases':['矩阵高度']}}
        with patch('management.catalog.imaging.generate_definitions',return_value=model):
            response=self.post('/imaging/register',response_body)
            self.assertEqual(response.status_code,200,response.text)
            self.manager.run_due()
        state=self.manager.view('test_imaging')
        self.assertEqual((state['phase'],state['discovered'],state['processed'],state['failed'],state['inventory_only']),
                         ('partial',8,8,1,1))
        issues=self.manager.issues('test_imaging',0)
        self.assertEqual(len(issues),2)
        source=self.store.require('source','test_imaging')
        snapshot=self.data/source['path']
        with sqlite3.connect(snapshot) as db:
            self.assertEqual(db.execute('SELECT file_count,instance_count,slice_count,has_annotation FROM test_imaging_ct_series').fetchall(),[(3,2,2,1)])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM test_imaging_slice_index').fetchone(),(720,))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM test_imaging_segmentation WHERE match_state=?',('待匹配',)).fetchone(),(1,))
        current=FieldLibrary(self.store)
        row=next(row for row in current.confirmed().values() if row['table']=='test_imaging_ct_series' and row['name']=='rows')
        self.assertEqual(row['definition_origin'],'model')
        updated=current.save(row['id'],{'expected_version':row['version'],'label':'影像高度'},'demo-platform')
        self.assertEqual(updated['status'],'confirmed')
        (batch/'2.dcm').unlink()
        self.manager.request_scan('test_imaging','demo-platform',rescan=True)
        with patch('management.catalog.imaging.generate_definitions',return_value=model):
            self.manager.run_due()
        self.assertEqual(current.confirmed()[row['id']]['label'],'影像高度')
        next_snapshot=self.store.require('source','test_imaging')['path']
        with sqlite3.connect(self.data/next_snapshot) as db:
            self.assertEqual(db.execute('SELECT file_count,instance_count FROM test_imaging_ct_series').fetchall(),[(2,1)])
        self.manager.request_scan('test_imaging','demo-platform',rescan=True)
        source_dir=self.source
        self.source=self.root/'unreachable'
        try:
            self.manager.run_due()
        finally:
            self.source=source_dir
        self.assertEqual(self.manager.view('test_imaging')['phase'],'failed')
        self.assertEqual(self.store.require('source','test_imaging')['path'],next_snapshot)
        with patch('medsim.DATA_DIR',self.data):
            response=self.client.post('/api/portal/professional/preview',headers={'X-Demo-Role':'platform'},json={
                'sql':"SELECT ct_series_count FROM test_imaging_batch_summary WHERE batch_name = 'databatch1'"})
            self.assertEqual(response.status_code,200,response.text)
            headers={'X-Demo-Role':'platform'}
            prepared=self.client.post('/api/portal/professional',headers=headers,json={
                'sql':"SELECT ct_series_count FROM test_imaging_batch_summary WHERE batch_name = 'databatch1'",
                'confirmed':True})
            self.assertEqual(prepared.status_code,200,prepared.text)
            flow=prepared.json()['flow']
            query='/api/portal/queries/'+flow['id']
            execution=self.client.post(query+'/execute',headers=headers,json={
                'confirmed':True,'expected_version':flow['version']})
            self.assertEqual(execution.status_code,200,execution.text)
            job=self.runtime.execution.store.require('job',execution.json()['job']['id'])
            outcome=self.runtime.execution.run(job)
            self.assertEqual(outcome['state'],'success',outcome.get('error'))
            self.client.get(query,headers=headers)
            result=self.client.post(query+'/result',headers=headers,json={})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()['result']['rows'],[[1]])
