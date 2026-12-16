"""Read image assets only from the signed rows of an authorized delivery."""
from contextlib import closing
import base64
import csv
import io
from pathlib import Path
import re
import sqlite3
import tempfile
from zipfile import ZipFile, ZIP_STORED

from execution.result_downloads import release
from execution.security.output_policy import policy_for
from management.catalog.sources import sql_identifier
from platform_core.access import can_read_management, level_for, require_action, require_plan_scope
from platform_core.storage import DomainError

PUBLIC_BUNDLES={'Task06_Lung','someopendatas'}
KEY=re.compile(r'[a-z2-7]{52}')


def image_columns(runtime,plan):
    rules=(policy_for(plan) or {}).get('columns',{})
    refs={}
    if detail_output(plan):
        for output,rule in rules.items():
            lineage=rule.get('source_fields',[])
            if len(lineage)!=1:
                continue
            field=runtime.management.store.get('object',lineage[0]['id'])
            if not field or field.get('name') not in {'series_key','slice_key'} or output!=field['name']:
                continue
            source=runtime.management.store.get('source',field['source_id'])
            if source and source.get('imaging_index_revision')==2:
                refs[output]=(source,field['name'])
    return refs


def detail_output(plan):
    return plan.get('output_mode')!='aggregate' and not (plan.get('execution_policy') or {}).get('calculation')


def delivery_assets(runtime,principal,flow_id,delivery_id,column,keys,*,export=False):
    require_action(principal,'delivery.read')
    if level_for(principal)!=5:
        raise DomainError('影像预览和文件交付需要 5 级账户',403)
    if not keys or len(keys)>(5 if export else 1) or any(not KEY.fullmatch(key) for key in keys):
        raise DomainError('请选择结果中的影像记录')
    store=runtime.management.store
    execution=runtime.execution
    with execution.lock,store.lock:
        flow=store.require('intake_flow',flow_id)
        demand=store.require('demand',flow['demand_id'])
        if not can_read_management(runtime,'demand',demand,principal):
            raise DomainError('无权查看这次查询',403)
        if flow['state']!='query_completed' or flow.get('delivery_id')!=delivery_id:
            raise DomainError('影像对应的查询结果已变化，请重新查询',410)
        plan=execution.get(flow['execution_plan_id'],flow['execution_plan_version'])
        execution.current(plan)
        require_plan_scope(principal,runtime,plan)
        if export:
            permission=release(runtime,plan,principal,flow=flow)
            if not permission['can_download']:
                raise DomainError(permission['download_reason'],403)
        source,kind=image_columns(runtime,plan).get(column,(None,None))
        if not source or (export and kind!='series_key'):
            raise DomainError('请在影像明细查询中返回序列标识或切片标识',422)
        from management.catalog.grading import direct
        direct(runtime,plan,principal)
        delivery=execution.delivery.read(delivery_id,principal['id'],plan)
        result=delivery['result']
        index=result['columns'].index(column)
        if not set(keys)<={row[index] for row in result['rows']}:
            raise DomainError('只能读取本次交付中选中的影像',403)
    snapshot=runtime.management.catalog.sources.resolve_path(source['path'])
    return source,snapshot,kind


def tables(source):
    prefix=source['id'].lower().replace('-','_')
    return tuple(sql_identifier(prefix+'_'+name) for name in ('ct_series','ct_slice','segmentation'))


def read_asset(db,key):
    row=db.execute("""SELECT path,member,size,modified,format FROM imaging_asset WHERE asset_key=?""",(key,)).fetchone()
    return dict(zip(('path','member','size','modified','format'),row)) if row else None


def media_description(db,source,kind,key):
    series_table,slice_table,annotations=tables(source)
    if kind=='slice_key':
        selected=db.execute(f'SELECT series_key,slice_number,frame_count FROM {slice_table} WHERE slice_key=?',(key,)).fetchone()
        if not selected:
            raise DomainError('该切片已不在当前索引中，请重新查询',410)
        series,initial,_=selected
    else:
        series,initial=key,None
    row=db.execute(f'SELECT dataset_key,case_label,slice_count,format_name FROM {series_table} WHERE series_key=?',(series,)).fetchone()
    if not row:
        raise DomainError('该序列已不在当前索引中，请重新查询',410)
    dataset,label,frames,fmt=row
    # NIfTI has one asset per volume. DICOM assets retain a stable indexed file order.
    selected_count=max(1,selected[2]) if kind=='slice_key' else max(1,frames)
    mask_rows=db.execute(f"""SELECT DISTINCT a.annotation_type FROM {annotations} a
        JOIN imaging_asset f ON f.asset_key=a.annotation_key AND f.aligned=1
        WHERE a.series_key=? AND a.match_state='已配对' AND (a.slice_key IS NULL OR ? IS NULL OR a.slice_key=?)
        ORDER BY a.annotation_type""",(series,key if kind=='slice_key' else None,key)).fetchall()
    return {'series':series,'case_label':label,'dataset':dataset,'format':fmt,'slice_count':selected_count,
            'initial':1 if kind=='slice_key' else max(1,(selected_count+1)//2),
            'slice_label':initial,
            'overlays':[item[0] for item in mask_rows],
            'can_bundle':kind=='series_key' and dataset in PUBLIC_BUNDLES}


def frame_selection(runtime,db,source,snapshot,kind,key,number,overlay):
    _,slice_table,annotations=tables(source)
    desc=media_description(db,source,kind,key)
    if not 1<=number<=desc['slice_count']:
        raise DomainError('切片序号超出当前范围',422)
    series=desc['series']
    volume=read_asset(db,series)
    if volume:
        image=volume
        offset=(desc['slice_label'] or number)-1
        target_slice=None
    elif kind=='slice_key':
        image=read_asset(db,key)
        offset=number-1
        target_slice=key
    else:
        frames=ordered_dicom_frames(runtime,db,source,snapshot,slice_table,series)
        offset=number-1
        image=target_slice=None
        for slice_key,frame_count in frames:
            if offset<frame_count:
                image,target_slice=read_asset(db,slice_key),slice_key
                break
            offset-=frame_count
    if not image:
        raise DomainError('该切片文件暂无可用索引',404)
    mask=None
    if overlay:
        mask_row=db.execute(f"""SELECT a.annotation_key FROM {annotations} a
            JOIN imaging_asset f ON f.asset_key=a.annotation_key AND f.aligned=1
            WHERE a.series_key=? AND a.match_state='已配对' AND a.annotation_type=?
                  AND (a.slice_key IS NULL OR a.slice_key=?) ORDER BY a.annotation_key LIMIT 1
        """,(series,overlay,target_slice)).fetchone()
        if mask_row:
            mask=read_asset(db,mask_row[0])
    return image,offset,mask



def ordered_dicom_frames(runtime,db,source,snapshot,slice_table,series):
    manager=runtime.imaging
    key=(str(snapshot),series)
    with manager.lock:
        if key in manager.frame_orders:
            manager.frame_orders.move_to_end(key)
            return manager.frame_orders[key]
    rows=db.execute(f'SELECT slice_key,frame_count FROM {slice_table} WHERE series_key=? ORDER BY slice_number',
                    (series,)).fetchall()
    result=rows
    if 1<len(rows)<=2000:
        try:
            messages=list(source_message(runtime,source,{'action':'frame_order',
                'assets':[read_asset(db,slice_key) for slice_key,_ in rows]}, feature='frame_order'))
            order=messages[0].get('order',[]) if messages else []
            if set(order)==set(range(len(rows))) and len(order)==len(rows):
                result=[rows[index] for index in order]
        except DomainError:
            # Retain the stable sequence from the index for unsupported geometry.
            pass
    with manager.lock:
        manager.frame_orders[key]=result
        while len(manager.frame_orders)>96:
            manager.frame_orders.popitem(last=False)
    return result


def source_message(runtime,source,command,*,feature='image_access'):
    manager=runtime.imaging
    profile=manager.profile(source['imaging_profile'])
    salt=(manager.root/source['id']/'scope.key').read_bytes()
    with manager.connect(profile,source['imaging_directory'],salt) as session:
        list(session.responses({'action':'test'}))
        if feature not in session.features:
            raise DomainError('源端影像预览组件尚未更新',503)
        for item in session.responses(command):
            if error:=item.get('asset_error'):
                raise DomainError(error,422)
            yield item


def preview(runtime,source,snapshot,kind,key,number=None,overlay=None):
    with closing(sqlite3.connect(snapshot.as_uri()+'?mode=ro',uri=True)) as db:
        if number is None:
            return media_description(db,source,kind,key)
        image,offset,mask=frame_selection(runtime,db,source,snapshot,kind,key,number,overlay)
    messages=list(source_message(runtime,source,{'action':'preview','image':image,'index':offset,'mask':mask}))
    if not messages or 'png' not in messages[0]:
        raise DomainError('源端没有返回该切片',503)
    return base64.b64decode(messages[0]['png'],validate=True),mask is not None


def bundle(runtime,source,snapshot,keys):
    keys=list(dict.fromkeys(keys))
    members=[]
    with closing(sqlite3.connect(snapshot.as_uri()+'?mode=ro',uri=True)) as db:
        for key in keys:
            meta=media_description(db,source,'series_key',key)
            if meta['dataset'] not in PUBLIC_BUNDLES:
                raise DomainError('此数据集仅可在平台内预览，原始文件未授权打包',403)
            name=meta['case_label']
            if not name or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',name):
                raise DomainError('公开样本缺少可交付的编号',409)
            folder=f'{meta["dataset"]}/{name}'
            assets=db.execute("""SELECT asset_key,path,member FROM imaging_asset WHERE series_key=?
                     AND (format='nifti' OR (format='nifti-mask' AND aligned=1))
                     ORDER BY CASE format WHEN 'nifti' THEN 0 ELSE 1 END,asset_key""",(key,)).fetchall()
            _,_,annotation_table=tables(source)
            for seq,(asset,path,member) in enumerate(assets):
                label_row=db.execute(f'SELECT annotation_type FROM {annotation_table} WHERE annotation_key=?',(asset,)).fetchone()
                label=label_row[0] if label_row else 'CT'
                # Use the actual format for misnamed, uncompressed Task06 images.
                if seq==0:
                    compressed=meta['format']=='NIfTI gzip'
                else:
                    compressed=(member or path).lower().endswith('.nii.gz')
                name=f'{folder}/'+('image' if seq==0 else f'mask-{seq}')+('.nii.gz' if compressed else '.nii')
                members.append((key,meta['dataset'],label,name,read_asset(db,asset)))
    output=tempfile.TemporaryFile(mode='w+b')
    total=0
    try:
        with ZipFile(output,mode='w',compression=ZIP_STORED) as archive:
            manifest=io.StringIO()
            writer=csv.writer(manifest)
            writer.writerow(['series_key','dataset','type','file'])
            for key,dataset,label,name,asset in members:
                writer.writerow([key,dataset,label,name])
                with archive.open(name,'w',force_zip64=True) as out:
                    for item in source_message(runtime,source,{'action':'download','asset':asset}):
                        data=base64.b64decode(item['chunk'],validate=True)
                        total+=len(data)
                        if total>2*1024**3:
                            raise DomainError('此次影像打包超过 2 GB，请减少选中的序列数量',422)
                        out.write(data)
            archive.writestr('manifest.csv','\ufeff'+manifest.getvalue())
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise
