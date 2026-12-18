"""Fixed query templates and reviewed scalar result contracts for source-only work."""
from datetime import date
from pathlib import Path
import json
import math
import os
import subprocess
import sys

from platform_core.storage import DomainError
from platform_core.resource_acl import Scope,lineage
from platform_core.residency import POLICY
from execution.security.output_policy import field_classification

OPS={'count':'记录数','quality':'完整性报告','mean':'数值均值','dataset':'去空数据集引用','forecast':'呼吸系统就诊量预测'}
REQUIRED={'row_id','business_id','observed_at','diagnosis'}

def catalog(runtime,user,admin=False):
    scope=Scope(runtime)
    store=scope.store
    sources={s['id']:s for s in store.list('source') if s.get('connector') in ('managed_sql','doris')}
    if admin:
        sources.update({s['id']:s for s in store.list('source') if s.get('connector')=='sqlite'})
        sources.update({sid:dict(name=sid) for sid in ('his','lis','pacs','iot','emr')})
    rules={r['id']:r for r in store.list(POLICY)}
    objects={r['id']:r for r in store.list('object') if r.get('status')=='active'}
    labels={r['id']:r['label'] for r in store.list('field_definition') if r['status']=='confirmed'}
    result={}
    for key,r in scope.resources.items():
        if not scope.visible(user,key):continue
        chain=list(lineage(scope,key))
        sid=chain[-1][7:]
        if sid not in sources:continue
        modes=[rules.get(x,{}).get('mode','open') for x in chain]
        if not admin and 'deny' in modes:continue
        obj=objects.get(key,{})
        if r['kind']=='source':
            name=sources[sid]['name']
        else:
            t=objects[key if r['kind']=='table' else r['parent']]
            name=sid+' / '+(t['structure'].get('physical_name') or t['name'])
            if r['kind']=='field':name+=' / '+labels.get(key,obj['name'])+' ('+obj['name']+')'
        result[key]=dict(name=name,kind=r['kind'],source=sid,parent=r['parent'],mode=rules.get(key,{}).get('mode','open'),
                         version=rules.get(key,{}).get('version',0),modes=modes)
        if admin:
            result[key].update(column=obj.get('name'),**{k:rules.get(key,{}).get(k) for k in ('dimensions','subject','minimum','review')})
    return result

def resolve(runtime,user,op,key):
    if not isinstance(op,str) or op not in OPS or not isinstance(key,str):raise DomainError('请选择登记的源端算法及资源')
    scope=Scope(runtime)
    store=scope.store
    item=scope.resources.get(key)
    if not item or item['kind']!=('table' if op in ('forecast','count') else 'field'):
        raise DomainError('请选择正确的表或字段')
    tid=key if item['kind']=='table' else item['parent']
    table=store.require('object',tid)
    sid=table['source_id']
    reg=store.require('source',sid)
    physical=table['structure'].get('physical_name') or table['name']
    if reg.get('connector') not in ('managed_sql','doris'):
        raise DomainError('仅支持已连接的实时 SQL 来源，无明细回退')
    fields=[store.require('object',i) for i in sorted(scope.children[tid])]
    if op=='forecast':
        if sid!='city_health' or physical!='visits' or reg.get('managed_connector')!='postgresql':
            raise DomainError('该预测算法仅在 city_health / visits 节点登记')
        fields=[f for f in fields if f['name'] in REQUIRED]
        if {f['name'] for f in fields}!=REQUIRED:raise DomainError('预测输入结构已变化')
    elif op!='count':
        fields=[store.require('object',key)]
    keys=[f['id'] for f in fields]
    if not keys:raise DomainError('没有可用字段')
    for action in ['compute']+(['model'] if op=='forecast' else [])+(['sandbox'] if op=='dataset' else []):
        scope.require(user,keys,action)
    rules={r['id']:r for r in store.list(POLICY)}
    chain=sorted(set(x for f in keys for x in lineage(scope,f)))
    modes={rules[x]['mode'] for x in chain if x in rules}
    if 'protected' in modes:raise DomainError('请通过查询与加工方案使用沙箱数据',403)
    if 'deny' in modes:raise DomainError('来源禁止使用',403)
    if 'database' in modes and op=='forecast':raise DomainError('严格库内模式不允许在计算节点训练',403)
    if 'sandbox' in modes:scope.require(user,keys,'sandbox')
    if op=='mean':
        f=fields[0]
        if field_classification(f) in ('identifier','pseudonymized') or f['name'].lower().endswith('id'):
            raise DomainError('标识字段不允许求均值')
        if not any(x in f['structure']['type'].upper() for x in ('INT','FLOAT','NUMBER','NUMERIC','DECIMAL','DOUBLE','REAL')):
            raise DomainError('请选择数值字段')
    plan=dict(op=op,key=key,source=sid,table=physical,fields=[f['name'] for f in fields],
              versions={f['id']:f['version'] for f in fields},table_version=table['version'],
              rules={x:rules[x]['version'] for x in chain if x in rules},modes=sorted(modes),
              source_type=reg.get('managed_connector') or 'doris',
              location='源端计算节点' if op=='forecast' else '数据库内部',
              algorithm=OPS[op],revision=1,
              recipe='仅保留所选字段非 NULL 的记录，保存实时逻辑引用，不复制明细' if op=='dataset' else
                     '按业务编号去重，规范日期，统计 J 类诊断逐日记录，使用最近 180 个完整日，留出 14 天比较星期均值与总体均值，预测后续 7 天' if op=='forecast' else
                     '全表记录总数' if op=='count' else '全表非空率，缺失仅指 NULL'+('，计算非空值均值，未剔除异常值' if op=='mean' else ''))
    return plan,reg,table,fields

def aggregate(runtime,plan,reg,table,fields):
    catalog=runtime.management.catalog
    sid=plan['source']
    name=table['name']
    op=plan['op']
    field=fields[0]['name']
    if reg['connector']=='doris':
        from management.catalog.doris import identifier
        db=catalog.doris.for_table(sid,name,fields)
        cols=['COUNT(*)']
        if op!='count':cols.append('COUNT('+identifier(field)+')')
        if op=='mean':cols.append('AVG('+identifier(field)+')')
        source=db.table_sql(name)
        if op=='dataset':
            col=identifier(field)
            source=f'(SELECT {col} FROM {source} WHERE {col} IS NOT NULL) filtered'
        with db.cursor() as cur:
            cur.execute('SELECT /*+ SET_VAR(query_timeout=8) */ '+','.join(cols)+' FROM '+source)
            row=cur.fetchone()
    else:
        from sqlalchemy import func,select
        db=catalog.connected.sql(reg,name,fields)
        with db.connection() as conn:
            t=db.table(conn,plan['table'],fields)
            if op=='dataset':
                t=select(t.c[field]).where(t.c[field].is_not(None)).subquery('filtered')
            cols=[func.count()]
            if op!='count':cols.append(func.count(t.c[field]))
            if op=='mean':cols.append(func.avg(t.c[field]))
            row=conn.execute(select(*cols).select_from(t)).one()
    total=int(row[0])
    result={'rows':total}
    if op!='count':
        valid=int(row[1])
        result.update(valid=valid,missing=total-valid,coverage=round(valid*100/total,2) if total else None)
    if op=='mean':result['mean']=round(float(row[2]),5) if row[2] is not None else None
    return result

def agent(runtime,reg):
    endpoint,config=runtime.management.catalog.connected.credentials(reg['source_id'])
    if config['database']!='city_health' or config['scope']!='public':
        raise DomainError('节点与数据源配置不一致',409)
    registry=Path(runtime.management.store.path).parent/'source-node.json'
    if not registry.is_file():raise DomainError('尚未部署此来源的计算节点',409)
    cfg=json.loads(registry.read_text('utf8'))
    if endpoint['host'] not in cfg['hosts'] or int(endpoint['port'])!=cfg['port']:
        raise DomainError('已连接地址与节点不一致',409)
    result=subprocess.run(cfg['command'],input=b'{"algorithm":"respiratory_week_v1"}',stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,timeout=40,check=True,shell=False)
    return json.loads(result.stdout)

def review(op,data):
    expected={'rows'}
    if op!='count':expected.update(['valid','missing','coverage'])
    if op=='mean':expected.add('mean')
    if op=='forecast':
        expected={'mae','baseline_mae','days','as_of',*('day'+str(i) for i in range(1,8))}
    if not isinstance(data,dict) or set(data)!=expected:raise DomainError('输出不符合交付清单',403)
    for k,v in data.items():
        if k=='as_of':
            if not isinstance(v,str) or date.fromisoformat(v).isoformat()!=v:raise DomainError('日期类型无效')
        elif v is None and k in ('mean','coverage'):continue
        elif type(v) not in (int,float) or not math.isfinite(v) or abs(v)>1e15 or (k!='mean' and v<0):
            raise DomainError('输出包含非授权数据',403)
    return data
