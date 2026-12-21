"""Editable analysis DAG. Each output carries its own complete input dependencies."""
import json
import time
import threading
import os
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import httpx
from platform_core.storage import DomainError,new_id
from platform_core.resource_acl import Scope,lineage
from platform_core.access import require_action
from platform_core.residency import POLICY,RESTRICTED
from platform_core.safeguards import resident
from management.catalog.service import source_removed,hidden_tables
from execution import protected, flexible_stats
from execution import analysis_ops as ops,weave
from execution import resident as source

BUILTINS={'his','lis','pacs','iot','emr'}
KIND='editable_workflow'
CACHE={}
LOCK=threading.RLock()
CUSTOM={'aggregate':'统计聚合','partition':'质量分流','impute':'缺失值填补','distinct_count':'去重计数','read':'选择数据','join':'关联两表','filter':'筛选','select':'选择输出列','sort':'排序','math':'四则运算','first':'取前 N 行','future':'多步趋势预测'}
METHODS={**CUSTOM,**{k:v[0] for k,v in ops.OPS.items() if k not in ('compare','image')},
         **{'product_'+k:v[0] for k,v in weave.RECIPES.items()},
         **{'local_'+k:v for k,v in source.OPS.items()}}
MODELS={'future','classify','predict','trend','cluster','pca','text_group','importance','split','optimize'}
ROOTS={'read'}|{k for k in METHODS if k.startswith(('product_','local_'))}

class Directory:
    def __init__(self,rt,user):
        self.rt,self.user=rt,user
        self.scope=Scope(rt)
        store=self.scope.store
        self.rules={r['id']:r for r in store.list(POLICY)}
        self.sources={r['id']:r for r in store.list('source') if r.get('connector') in ('managed_sql','sqlite','doris') and not source_removed(store,r['id'])}
        self.sources.update({sid:dict(connector='builtin',version=0) for sid in BUILTINS if not source_removed(store,sid)})
        self.objects={o['id']:o for o in store.list('object') if o.get('status')=='active'}
        labels={d['id']:d.get('label') for d in store.list('field_definition') if d.get('status')=='confirmed'}
        self.tables={}
        for tid,children in self.scope.children.items():
            t=self.objects.get(tid)
            if not t or t['source_id'] not in self.sources:continue
            sid=t['source_id']
            fields={}
            for key in children:
                if 'discover' not in self.scope.rights(user,key):continue
                if 'deny' in self.modes([key]):continue
                obj=self.objects[key]
                fields[obj['name']]=dict(id=key,dtype=(obj.get('structure') or {}).get('type',''),label=labels.get(key) or obj['name'],access='沙箱' if 'protected' in self.modes([key]) else '明细' if 'view' in self.scope.rights(user,key) and not self.modes([key])&RESTRICTED else '源端' if 'compute' in self.scope.rights(user,key) else '需授权')
            if fields:
                self.tables[tid]=dict(source=sid,label=t.get('meaning') or t['name'],name=t['structure'].get('physical_name') or t['name'],fields=fields)
                rule=self.rules.get(tid,{})
                if rule.get('subject') in fields and set(rule.get('dimensions',[]))<=fields.keys():
                    self.tables[tid]['summary']=dict(subject=rule['subject'],dimensions=rule['dimensions'])

    @property
    def links(self):
        from management.catalog.query_links import executable_links
        exposed={f['id']:(tid,n) for tid,t in self.tables.items() for n,f in t['fields'].items()}
        return [(exposed[a],exposed[b]) for a,b in executable_links(self.scope.store,self.tables)[2]
                if a in exposed and b in exposed]

    def modes(self,keys):
        return {self.rules[x]['mode'] for k in keys for x in lineage(self.scope,k) if x in self.rules}

    def bind(self,step,parents):
        op=step['op']
        fs=step['fields']
        if op in ROOTS:
            tid=step['table']
            table=self.tables.get(tid)
            if not table:raise DomainError('请选择当前可用的数据表')
            sid=table['source']
            if op.startswith('product_'):
                code=op[8:]
                plan,reg,inputs,keys=weave.resolve_product(self.rt,self.user,code,sid,{})
                if table['name'] not in inputs:raise DomainError('请选择该产品使用的输入表')
                location=plan['location']
            else:
                if op in ('local_count','local_forecast'):fs=list(table['fields'])
                if not fs:raise DomainError(f"步骤 {step['id']} 请至少选择一个字段")
                invalid=[k for k in fs if k not in table['fields']]
                if invalid:raise DomainError(f"步骤 {step['id']} 的 {table['name']} 没有可用字段 {'、'.join(invalid)}，请重新选择。")
                keys=[table['fields'][f]['id'] for f in fs]
                if op=='read':
                    guarded='protected' in self.modes(keys)
                    masked=[] if guarded else [k for k in keys if 'view' not in self.scope.rights(self.user,k)]
                    if masked:self.scope.require(self.user,masked,'mask')
                    if self.modes(keys)&(RESTRICTED-{'protected'}):raise DomainError('该来源仅支持源端操作，请选择库内统计',403)
                    if not guarded and self.sources[sid]['connector']=='doris':raise DomainError('此入口的 Doris 数据请使用源端操作')
                    plan=dict(source=sid,table=table['name'],fields=fs,op='dataset',masked=masked)
                    location='脱敏预览' if masked else '来源读取 → 工作台'
                else:
                    code=op[6:]
                    if code not in ('count','forecast') and len(keys)!=1:raise DomainError('请选择一个计算字段')
                    plan=source.resolve(self.rt,self.user,code,tid if code in ('count','forecast') else keys[0])[0]
                    keys=list(plan['versions'])
                    location=plan['location']
            plans=[plan]
        else:
            keys=sorted(set(k for p in parents for k in p['keys']))
            plans=[plan for p in parents for plan in p['plans']]
            plans=list({json.dumps(p,sort_keys=True):p for p in plans}.values())
            location='工作台'
            if self.modes(keys)&{'database','sandbox','compute'}:raise DomainError('该来源仅允许源端处理，请选择源端步骤',403)
            self.scope.require(self.user,keys,'compute')
            if op=='join':self.scope.require(self.user,keys,'join')
            if op in MODELS:self.scope.require(self.user,keys,'model')
        guarded='protected' in self.modes(keys)
        def terms_for(plan):
            if not guarded or plan.get('op')!='dataset' or 'location' in plan:
                return resident(self.rt,plan,self.user)
            from platform_core.safeguards import RULE,check_terms
            rule=self.rt.execution.store.get(RULE,plan['source'])
            return check_terms([rule] if rule else [],self.user['id'],'数据产品加工',{'compute','sandbox'})
        terms=[terms_for(p) for p in plans]
        if op=='join' or op in MODELS:
            action='join' if op=='join' else 'model'
            if any(t and action not in t['actions'] for t in terms):raise DomainError('来源约定不允许本操作',403)
        rights=set.intersection(*(self.scope.rights(self.user,k) for k in keys))
        detail=any(p['op']=='dataset' and 'location' not in p for p in plans)
        visible='view' in rights or (not detail and 'summary' in rights)
        download=visible and ('download' in rights or (not detail and 'product' in rights)) and not self.modes(keys)-{'open'} and all(not t or 'download' in t['actions'] for t in terms)
        try:require_action(self.user,'delivery.download')
        except DomainError:download=False
        masked=any(p.get('masked') for p in plans)
        if masked:
            if op!='read':raise DomainError('脱敏预览不直接参与运算，请使用源端统计或沙箱',403)
            visible=True
            download=False
        special=False
        if detail and not guarded:
            from management.catalog.grading import decide,switches
            from management.catalog.products import assess
            policy={'origin':'catalog','columns':{k:{'classification':'public','source_fields':[{'id':k}]} for k in keys}}
            spec={'output_policy':policy,'output_mode':'detail'}
            grade=decide(self.rt,spec)
            verdict=assess(self.rt,spec,grade,rights,self.user)
            special=verdict['code']=='special'
            if not special and not verdict['allowed'] and (not masked or grade['level']>=5):raise DomainError(verdict['message'],403)
            download=download and switches(self.scope.store,grade['level'])['download']
        dependencies={x for k in keys for x in lineage(self.scope,k)}
        extra={}
        if guarded:
            self.scope.require(self.user,keys,'compute')
            self.scope.require(self.user,[k for k in keys if 'protected' in self.modes([k])],'sandbox')
            extra=protected.bind(self,step,parents,keys,plans,dependencies,terms,rights)
            location=extra.pop('location')
            visible=extra.pop('visible')
            download=visible and extra['download_policy'] and 'product' in rights and all(p['download'] for p in parents if not p.get('protected')) and not self.modes(keys)-{'open','protected'} and all(not t or 'download' in t['actions'] for t in terms)
            try:require_action(self.user,'delivery.download')
            except DomainError:download=False
        result=dict(**extra,keys=keys,plans=plans,location=location,visible=visible,download=download,
                    fields=[self.objects[k]['name'] for k in keys],
                    versions={x:self.objects[x]['version'] for x in dependencies if x in self.objects},
                    sources={p['source']:self.sources[p['source']]['version'] for p in plans},
                    policies={x:self.rules[x]['version'] for x in dependencies if x in self.rules},terms=terms)

        if special:
            result['special_plan']=True
            result['download']=False
            review=getattr(self,'special_review',None)
            if not review or not review(step,result):
                raise DomainError(verdict['message'],403)
        return result

def normalize(steps):
    if not isinstance(steps,list) or not steps:raise DomainError('请添加数据和操作')
    done=set()
    out=[]
    for raw in steps:
        if not isinstance(raw,dict):raise DomainError('请检查步骤')
        op=raw.get('op')
        key=str(raw.get('id',''))
        if not key or key in done or op not in METHODS:raise DomainError('请核对操作名称和步骤编号')
        fields=raw.get('fields',[])
        if not isinstance(fields,list) or not all(isinstance(f,str) for f in fields):raise DomainError('请核对输入列')
        deps=[] if op in ROOTS else [str(raw.get('input',''))]
        if op=='join':deps.append(str(raw.get('right','')))
        if not set(deps)<=done:raise DomainError('步骤 '+key+' 需要先完成输入步骤，请调整顺序')
        if op in ('filter','math','sort','future','first','join'):
            if op=='filter' and (len(fields)!=1 or raw.get('method') not in ('=','!=','>','>=','<','<=','contains')):raise DomainError('请核对筛选字段与比较方式')
            if op=='join' and ((not fields or len(fields)%2) or raw.get('method','inner') not in ('left','inner','')):raise DomainError('请选择左右关联字段与关联方式')
            if op=='future' and len(fields)!=2:raise DomainError('请选择日期、数值两列')
        if not all(f.strip() for f in fields):raise DomainError('步骤 '+key+' 有字段未选择')
        if op in ('select','sort','impute') and not fields:raise DomainError('步骤 '+key+' 请至少选择一列')
        if op=='math' and (len(fields) not in (1,2) or raw.get('method') not in ('+','-','*','/')):raise DomainError('请选择运算符和操作数')
        if op=='distinct_count' and (not fields or len(set(fields))!=len(fields)):
            raise DomainError('请选择去重标识，分组维度可留空')
        if op in ops.OPS and op not in ('quality','report','dedup','count') :
            lo,hi=ops.OPS[op][1:3]
            if len(fields)<lo or (lo==hi or op=='lag') and len(fields)>hi:raise DomainError(METHODS[op]+' · '+ops.OPS[op][3])
        if op in ROOTS and not isinstance(raw.get('table'),str):raise DomainError('请选择数据表')
        extra={}
        if op=='split':
            try:pct=float(raw.get('value') or 20)
            except (TypeError,ValueError):pct=0
            if not 0<pct<100:raise DomainError('验证集比例应大于 0 且小于 100')
        if op=='aggregate':extra['metrics']=flexible_stats.validate(fields,raw.get('metrics'))
        if op=='partition' and raw.get('method') not in ('valid','missing'):raise DomainError('请选择完整行或缺失行')
        if op=='impute' and (not fields or raw.get('method') not in ('mean','median','mode','constant','auto')):raise DomainError('请选择填补字段和方法')
        if op=='select' and raw.get('aliases'):
            aliases=raw['aliases']
            if not isinstance(aliases,dict) or not all(isinstance(v,str) for v in aliases.values()):raise DomainError('请检查输出名称')
            extra['aliases']={k:aliases.get(k,'').strip() or k for k in fields}
            if len(set(extra['aliases'].values()))!=len(fields):raise DomainError('请区分重复的输出列名')
        done.add(key)
        out.append(dict(**extra,id=key,op=op,fields=fields,deps=deps,input=deps[0] if deps else '',right=deps[1] if len(deps)>1 else '',table=raw.get('table',''),value=str(raw.get('value','')),
                        method=str(raw.get('method','')),name=str(raw.get('name','')),deliver=raw.get('deliver') is True))
    if not any(s['deliver'] for s in out):out[-1]['deliver']=True
    return out

def bind_all(directory,steps):
    bindings={}
    for step in steps:
        parents=[bindings[k] for k in step['deps']]
        try:
            if any(p.get('blocked') for p in parents):raise DomainError('上游权限不足',403)
            bindings[step['id']]=directory.bind(step,parents)
        except DomainError as exc:
            if exc.status!=403:raise
            bindings[step['id']]=dict(blocked=str(exc),visible=False,download=False,keys=[],fields=[],plans=[],location='需要权限')
    return bindings

def fetch_frame(rt,user,s,b):
    frame=read_source(rt,user,s,b)
    if s['op']=='read' and b['plans'][0].get('masked'):
        from governance import GovernanceState
        def mask(col,v):
            value=GovernanceState.mask_value(col,v)
            return value if value!=v else '***'
        for field,key in zip(s['fields'],b['keys']):
            if key in b['plans'][0]['masked']:
                frame[field]=frame[field].map(lambda v:mask(field,v),na_action='ignore')
    return frame

def read_source(rt,user,s,b):
    import pandas as pd
    plan=b['plans'][0]
    store=rt.management.store
    sid=plan['source']
    if s['op'].startswith('product_'):
        args=weave.resolve_product(rt,user,plan['op'],sid,{})
        result=weave.compute(rt,args)
        if result.get('gaps'):raise DomainError('；'.join(result['gaps']))
        return pd.DataFrame(result.get('forecast') or result['summary']).rename(columns=weave.COLUMNS)
    if s['op'].startswith('local_'):
        p,r,t,fs=source.resolve(rt,user,plan['op'],plan['key'])
        data=source.agent(rt,r) if p['op']=='forecast' else source.aggregate(rt,p,r,t,fs)
        return pd.DataFrame([source.review(p['op'],data)])
    catalog=rt.management.catalog
    t=store.require('object',s['table'])
    reg=store.get('source',sid) or dict(connector='builtin')
    fields=[store.require('object',key) for key in b['keys']]
    if reg['connector']=='doris' and b.get('protected'):
        db=catalog.doris.for_table(sid,t['name'],fields)
        rows=db.read(t['name'],fields,[],[],None,1000001)
        if len(rows)>1000000:raise DomainError('受控读取超过 100 万行，请改用源端汇总')
        return pd.DataFrame(rows,columns=s['fields'])
    if reg['connector']=='managed_sql':
        from sqlalchemy import select
        db=catalog.connected.sql(reg,t['name'],fields)
        with db.connection() as conn:
            table=db.table(conn,plan['table'],fields)
            return pd.read_sql(select(*(table.c[c] for c in s['fields'])),conn)
    from management.catalog.sources import sql_identifier as quote
    if sid in BUILTINS:
        from execution.query.engine import load_emr,medsim
        from management.catalog.derived_fields import attach_age_view
        from pathlib import Path
        import sqlite3
        root=Path(medsim.DATA_DIR)
        path=root/('emr' if sid=='emr' else sid+'.db')
        with closing(sqlite3.connect(':memory:') if sid=='emr' else sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            if sid=='emr':load_emr(conn,path.resolve(),t['name'],fields,time.monotonic()+120)
            else:attach_age_view(conn,t['name'],fields,quote)
            return pd.read_sql_query('SELECT '+','.join(map(quote,s['fields']))+' FROM '+quote(t['name']),conn)
    if t['name'] in hidden_tables(store,sid) or (reg.get('selected_tables') is not None and t['name'] not in reg['selected_tables']):
        raise DomainError('该表已移出数据源的发布范围',403)
    if reg['connector']=='sqlite' and not reg.get('managed_connector') and not reg.get('imaging_profile'):
        from management.catalog.sources import SQLiteSource
        version=b.get('directory_version') or reg
        adapter=SQLiteSource(catalog.sources.resolve_path(version['path']))
    else:
        adapter=catalog.sources.adapters().get(sid)
        if not hasattr(adapter,'connection'):raise DomainError('此来源暂不支持工作台读取，请使用源端操作')
    with closing(adapter.connection()) as conn:
        return pd.read_sql_query('SELECT '+','.join(map(quote,s['fields']))+' FROM '+quote(t['name']),conn)

def bridge_inputs(steps,links,tables):
    # Only expand model suggestions. Manual edits and saved plans remain unchanged.
    output=[]
    if not any(s.get('op')=='join' for s in steps):return steps
    used={str(s['id']) for s in steps}
    reads={str(s['id']):s for s in steps if s['op']=='read'}
    for step in steps:
        if step['op']=='join' and len(step.get('fields',[]))==2:
            for side,dep in enumerate(('input','right')):
                src=reads.get(str(step.get(dep)))
                target=step['fields'][side]
                if not src or target in src.get('fields',[]) or target in tables[src['table']]['fields']:continue
                options={(a,x,b,y) for pair in links for (a,x),(b,y) in (pair,pair[::-1])
                         if a==src['table'] and x in src.get('fields',[]) and target in tables[b]['fields']
                         and x!=target and y!=target}
                if len(options)!=1:continue
                a,x,b,y=options.pop()
                if sum(1 for p,q in links if {p[0],q[0]}=={a,b})!=1:continue
                n=1
                while str(n) in used or str(n+1) in used:n+=1
                read,join=str(n),str(n+1)
                used.update((read,join))
                output.extend([dict(op='read',id=read,table=b,fields=[y,target],deliver=False),
                               dict(op='join',id=join,input=str(src['id']),right=read,fields=[x,y],method='left',deliver=False)])
                step=dict(step,**{dep:join})
        output.append(step)
    return output


def input_issues(steps):
    schemas={}
    errors={}
    for s in steps:
        op=s['op']
        fs=s['fields']
        deps=s['deps']
        cols=None
        if op=='read':cols=set(fs)
        elif deps:
            left=schemas.get(deps[0])
            if op=='join':
                right=schemas.get(deps[1])
                for side,src,keys in [(0,left,fs[::2]),(1,right,fs[1::2])]:
                    if src is None:continue
                    missing=[k for k in keys if k not in src]
                    if missing:
                        errors[s['id']]='步骤 '+deps[side]+' 没有提供关联字段 '+ '、'.join(missing)+'。请补选字段，或先通过中间表关联。'
                        break
                if left is not None and right is not None:
                    common={a for a,b in zip(fs[::2],fs[1::2]) if a==b}
                    cols=left|{k+'_右' if k in left else k for k in right-common}
            elif left is not None and op in ('filter','sort','dedup','impute','math','first','select','split'):
                missing=[k for k in fs if k not in left]
                if missing:errors[s['id']]='步骤 '+deps[0]+' 未输出 '+ '、'.join(missing)+'，请先选择或关联所需数据。'
                cols=left
                if op=='math':cols=left|{s['name'] or '计算值'}
                if op=='select':cols={s.get('aliases',{}).get(k,k) for k in fs}
                if op=='split':cols=None
        schemas[s['id']]=cols
    return errors


def apply_step(s,frames):
    import pandas as pd
    import numpy as np
    df=frames[0]
    op,fs,v,m=s['op'],s['fields'],s['value'],s['method']
    if op=='split':
        ids=df[fs[0]].drop_duplicates()
        if len(ids)<2 or ids.isna().any():raise DomainError('至少需要两个有效对象，标识不能缺失')
        if '子集' in df:raise DomainError('子集字段已存在，请先重命名')
        n=min(len(ids)-1,max(1,round(len(ids)*float(v or 20)/100)))
        subset=ids.sample(n=n,random_state=42)
        return df.assign(子集=np.where(df[fs[0]].isin(subset),'验证','训练'))
    if op=='aggregate':return flexible_stats.aggregate(df,fs,s['metrics'])
    if op=='distinct_count' and fs:
        return flexible_stats.aggregate(df,fs[:-1],[dict(op='distinct',fields=fs[-1:],name='去重数')])
    if op=='count':return flexible_stats.aggregate(df,fs,[dict(op='rows',fields=[],name='记录数')])
    if op=='partition':
        missing=df[fs or list(df.columns)].isna().any(axis=1)
        return df[missing if m=='missing' else ~missing]
    if op=='impute':
        out=df.copy()
        decisions={}
        for k in fs:
            x=out[k]
            if not x.isna().any():continue
            how=('median' if pd.api.types.is_numeric_dtype(x) else 'mode') if m=='auto' else m
            if x.dropna().empty and how!='constant':raise DomainError(k+' 全部缺失，请指定填充值')
            if how in ('mean','median'):x=pd.to_numeric(x).astype(float)
            fill=v if how=='constant' else x.mode().iloc[0] if how=='mode' else getattr(x,how)()
            if how=='constant' and pd.api.types.is_numeric_dtype(x):fill=float(v);x=x.astype(float)
            decisions[k]=dict(method=how,rows=int(x.isna().sum()))
            out[k]=x.fillna(fill)
        out.attrs['imputation']=decisions
        return out
    if op=='dedup':return df.drop_duplicates(subset=fs or None)
    if op in ('quality','report') and fs:return ops.compute(df[fs],dict(s,fields=[]))
    if op=='select':return df[fs].rename(columns=s.get('aliases',{}))
    if op=='first':
        if int(v)<1:raise DomainError('请填写正整数')
        return df.head(int(v))
    if op=='sort':return df.sort_values(fs,ascending=m!='desc')
    if op=='join':
        left,right=fs[::2],fs[1::2]
        how=m or 'inner'
        for side,keys in enumerate((left,right)):
            missing=[k for k in keys if k not in frames[side].columns]
            if missing:raise DomainError(('右表' if side else '左表')+'缺少关联字段 '+ '、'.join(missing))
        other=frames[1].dropna(subset=right)
        return df.merge(other,left_on=left,right_on=right,how=how,suffixes=('','_右'))
    if op=='filter':
        col=df[fs[0]]
        if m=='contains':return df[col.astype('string').str.contains(v,regex=False,na=False)]
        value=float(v) if pd.api.types.is_numeric_dtype(col) else v
        return df[{'=':col.eq,'!=':col.ne,'>':col.gt,'<':col.lt,'>=':col.ge,'<=':col.le}[m](value)]
    if op=='math':
        a=pd.to_numeric(df[fs[0]])
        other=pd.to_numeric(df[fs[1]]) if len(fs)>1 else float(v)
        name=s['name'] or '计算值'
        if name in df:raise DomainError('新列与已有字段重名')
        return df.assign(**{name:{'+':a.add,'-':a.sub,'*':a.mul,'/':a.div}[m](other).replace([np.inf,-np.inf],np.nan)})
    if op=='future':
        x,y=fs
        days=int(v)
        if days<1:raise DomainError('请填写预测天数')
        series=pd.to_numeric(df[y]).groupby(pd.to_datetime(df[x]).dt.normalize()).mean().dropna().sort_index()
        if len(series)<2:raise DomainError('至少需要两个有效日期')
        times=(series.index-series.index[0]).days
        estimates=np.polyval(np.polyfit(times,series,1),times[-1]+np.arange(1,days+1)) if m!='mean' else np.repeat(series.mean(),days)
        return pd.DataFrame({x:pd.date_range(series.index[-1]+pd.Timedelta(days=1),periods=days),'预测值':estimates})
    return ops.compute(df,dict(s,budget=float(v or 0)))

def lineage_for(s,df,inputs,b):
    op=s['op']
    cols=s['fields']
    result={}
    for c in df.columns:
        if op=='read':refs=[b['plans'][0]['source']+'.'+b['plans'][0]['table']+'.'+c]
        elif not inputs:refs=b['plans'][0].get('fields') or b['fields']
        elif op=='aggregate':
            metric=next((m for m in s['metrics'] if m['name']==c),None)
            used=list(dict.fromkeys(cols+metric['fields'])) if metric else [c]
            refs=[inputs[0]['id']+'.'+k for k in used or inputs[0]['columns']]
        elif op=='impute':
            refs=[inputs[0]['id']+'.'+c]
        elif op=='select':
            refs=[inputs[0]['id']+'.'+k for k in cols if s.get('aliases',{}).get(k,k)==c]
        elif op=='join':
            refs=[inputs[1]['id']+'.'+c[:-2]] if c.endswith('_右') else [p['id']+'.'+c for p in inputs if c in p['columns']]
            refs+=[p['id']+'.'+k for i,k in enumerate(cols) for p in [inputs[i%2]]]
        else:
            used=list(cols)
            if c in inputs[0]['columns']:used.append(c)
            refs=[inputs[0]['id']+'.'+k for k in dict.fromkeys(used or inputs[0]['columns'])]
        result[c]=refs
    return result

