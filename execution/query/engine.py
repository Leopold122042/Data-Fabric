"""Bounded federated queries with catalog-bound fields and separate values."""
import hashlib,json,sqlite3,time
from contextlib import closing
from pathlib import Path
import medsim
from management.catalog.connectors.sql import SQLSource
from platform_core.storage import DomainError,new_id
from management.catalog.sources import SourceUnavailable
from execution.query.expressions import compile_expression,mapping_expression
from execution.query.cleaning import Cleaning
from execution.query import coverage
from execution.security.output_policy import field_type,field_classification
from contracts.execution.constraints import COMPLETE_DATASET_NOTICE, DATASET_MAX_ROWS, QUERY_MAX_ROWS, validate_calculation
from management.intake.calculations import person_identifier, summary_count_kind, SUMMARY_SCOPES, validate_summary_scope
from contracts.execution.filters import bind_filter, filter_values
from management.catalog.logical_tables import SOURCE as LOGICAL_SOURCE, logical_record


LOGICAL_READ_LIMIT = 10000


def quote(value):return '"'+str(value).replace('"','""')+'"'


def analysis_sql(calculation, fields, locations, tables, predicates, min_group, limit, cleaning, bound,
                 filter_values=(), single_table=False):
    """Choose a fact row once per group, even when the join produces several matches."""
    base_field = next(fid for fid,field in fields.items() if field['parent_id']==calculation['table'])
    base_alias = locations[base_field].split('.')[0]
    groups = calculation['groups']
    measures = calculation['measures']
    measure_ids = list(dict.fromkeys(item['field'] for item in measures))
    joined = [] if single_table else [base_alias+'.rowid AS base_row']
    # Only use an already-bound subject key on the fact table, never add it to projection.
    subject=next((locations[k] for k,f in fields.items() if f['parent_id']==calculation['table']
                 and f['name'].lower() in ('patient_id','person_id','subject_id','participant_id','患者编号','人员编号')),None)
    if subject:joined.append(subject+' AS protected_subject')
    joined.extend(f'{cleaning.expression(fid, locations[fid], bound)} AS g{i}' for i,fid in enumerate(groups))
    joined.extend(f'{cleaning.expression(fid, locations[fid], bound)} AS m{i}' for i,fid in enumerate(measure_ids))
    bound.extend(filter_values)
    group_names = [f'g{i}' for i in range(len(groups))]
    selected = [f'{alias} AS {quote(fields[fid]["name"])}' for alias,fid in zip(group_names,groups)]
    selected.append('COUNT(*) AS count')
    for i,item in enumerate(measures,1):
        fid,op = item['field'],item['op']
        column = 'm'+str(measure_ids.index(fid))
        if op=='count_distinct':
            if field_type(fields[fid])=='string':
                column = f"NULLIF(TRIM({column}), '')"
            expression = f'COUNT(DISTINCT {column})'
        else:
            expression = f'{op.upper()}({column})'
        selected.append(f'{expression} AS metric_{i}')
    eligible = ('SELECT ' if single_table else 'SELECT DISTINCT ')+(','.join(joined) or '1 AS base_row')+' FROM '+tables
    if predicates:
        eligible += ' WHERE '+' AND '.join(predicates)
    sql = 'SELECT '+','.join(selected)+' FROM ('+eligible+') AS eligible'
    dimensions = ','.join(group_names)
    if dimensions:
        sql += ' GROUP BY '+dimensions
    condition='COUNT(*) >= '+str(int(min_group))
    if subject:
        condition+=" AND COUNT(DISTINCT NULLIF(TRIM(protected_subject),'')) >= "+str(int(min_group))
    for item in measures:
        column='m'+str(measure_ids.index(item['field']))
        if item['op']=='count_distinct':
            if field_type(fields[item['field']])=='string':
                column=f"NULLIF(TRIM({column}), '')"
            column='DISTINCT '+column
        condition+=' AND COUNT('+column+') >= '+str(int(min_group))
    if dimensions and min_group>=10:
        # Hide one additional group when a single withheld cell could be recovered by subtraction.
        aliases=[quote(fields[fid]['name']) for fid in groups]+['"count"']+[f'"metric_{i}"' for i in range(1,len(measures)+1)]
        marker='__mf_allowed'
        while quote(marker) in aliases:marker+='_'
        ranked=marker+'_rank'
        while quote(ranked) in aliases:ranked+='_'
        hidden=marker+'_hidden'
        while quote(hidden) in aliases:hidden+='_'
        inner='SELECT '+','.join(selected)+',CASE WHEN '+condition+' THEN 1 ELSE 0 END AS '+marker+' FROM ('+eligible+') AS eligible GROUP BY '+dimensions
        order=','.join(aliases[:len(groups)])
        middle=f'SELECT *,SUM(1-{marker}) OVER () AS {hidden},ROW_NUMBER() OVER (PARTITION BY {marker} ORDER BY "count",'+order+') AS '+ranked+' FROM ('+inner+') AS grouped_data'
        return 'SELECT '+','.join(aliases)+' FROM ('+middle+') AS checked_data WHERE '+marker+'=1 AND ('+hidden+'<>1 OR '+ranked+'>1) ORDER BY '+order+' LIMIT '+str(limit)
    sql+=' HAVING '+condition
    if dimensions:
        sql += ' ORDER BY '+dimensions
    return sql+' LIMIT '+str(limit)


def postgres_analysis(source,fields,calculation,filters,window,minimum,limit,cleaning):
    """Aggregate the filtered base relation in PostgreSQL before applying the delivery budget."""
    from sqlalchemy import select
    from datetime import datetime
    from decimal import Decimal
    from management.catalog.connectors.sql import scalar
    byid={f['id']:f for f in fields}
    with source.connection() as conn:
        t=source.table(conn,source.physical,fields)
        predicates=[source.predicate(t.c[byid[f['field']]['name']],f['op'],f['value']) for f in filters]
        if window.get('time_field'):
            col=t.c[byid[window['time_field']]['name']]
            predicates.extend([col>=datetime.fromisoformat(window['time_start']),col<datetime.fromisoformat(window['time_end_exclusive'])])
        projection=[t.c[f['name']].label('f'+str(i)) for i,f in enumerate(fields)]
        locations={f['id']:'src.f'+str(i) for i,f in enumerate(fields)}
        base=select(*projection).where(*predicates).compile(dialect=conn.dialect,compile_kwargs={'render_postcompile':True})
        sql=analysis_sql(calculation,byid,locations,'('+str(base)+') AS src',[],minimum,limit,cleaning,[],single_table=True)
        result=conn.exec_driver_sql(sql,base.params)
        columns=list(result.keys())
        rows=[tuple(float(v) if isinstance(v,Decimal) else scalar(v) for v in row) for row in result]
        return columns,rows


def tuple_count_sql(keys, fields, locations, tables, predicates, minimum):
    # Keep native column boundaries; concatenating values can cause collisions.
    columns=[]
    conditions=list(predicates)
    for key in keys:
        expr=locations[key]
        if field_type(fields[key])=='string':
            expr=f"NULLIF(TRIM({expr}), '')"
        columns.append(expr)
        conditions.append(expr+' IS NOT NULL')
    rows='SELECT DISTINCT '+','.join(columns)+' FROM '+tables+' WHERE '+' AND '.join(conditions)
    return 'SELECT COUNT(*) AS count FROM ('+rows+') AS unique_keys HAVING COUNT(*) >= '+str(int(minimum))


def execute_sqlite_snapshot(view, sources, constraints, mode, min_group, row_budget, complete_dataset, fields_by_id,
                            calculation, cleaning):
    """Run an already-validated catalogue query inside a single read-only snapshot."""
    locations={}
    relations=[]
    trace=[]
    for index,(sid,table,path,fields) in enumerate(sources):
        alias=f's{index}'
        relations.append(f'{quote(table)} AS {alias}')
        locations.update((field['id'],f'{alias}.{quote(field["name"])}') for field in fields)
        trace.append({'source_id':sid,'table':table,'rows_read':None,'local_alias':alias,
                      'pushed_projection':[field['name'] for field in fields],'connector':'sqlite-snapshot'})
    join_predicates=[locations[left]+'='+locations[right] for left,right in view['joins']]
    predicates=join_predicates[:]
    parameters=[]
    local_filters=[]
    for condition in view['filters']+constraints.get('filters',[]):
        predicate,values=bind_filter(locations[condition['field']],condition['op'],condition['value'],'?')
        predicates.append(predicate)
        parameters.extend(values)
        local_filters.append((condition['field'],predicate,values))
    if constraint_field:=constraints.get('time_field'):
        column=f'julianday({locations[constraint_field]})'
        window=[column+' >= julianday(?)',column+' < julianday(?)']
        values=[constraints['time_start'],constraints['time_end_exclusive']]
        predicates.extend(window)
        parameters.extend(values)
        local_filters.extend((constraint_field,predicate,[value]) for predicate,value in zip(window,values))
    tables=','.join(relations)
    if (calculation or {}).get('kind')=='analysis':
        sql=analysis_sql(calculation,fields_by_id,locations,tables,predicates,min_group,
                         (row_budget+1 if view.get('row_limit')==QUERY_MAX_ROWS else view.get('row_limit') or QUERY_MAX_ROWS+1),cleaning,parameters)
    else:
        selected=view['group_by'] if mode=='aggregate' else view.get('output_fields',view['fields'])
        names=[fields_by_id[fid]['name'] for fid in selected]
        names=[name if names.count(name)==1 else name+'_'+str(i) for i,name in enumerate(names)]
        if mode=='aggregate':
            names=['count_group' if name=='count' else name for name in names]
        outputs=[locations[fid] for fid in selected]
        projection=[expression+' AS '+quote(name) for expression,name in zip(outputs,names)]
        metric='COUNT(*)'
        if calculation and calculation['kind'] in ('person_count','distinct_count'):
            fid=calculation['field']
            column=locations[fid]
            if field_type(fields_by_id[fid])=='string':
                column=f"NULLIF(TRIM({column}), '')"
            metric=f'COUNT(DISTINCT {column})'
        where=' WHERE '+' AND '.join(predicates) if predicates else ''
        ordering=view.get('order_by',[])
        terms=lambda cols: ','.join(column+' '+item['direction'].upper()+
                          (' NULLS FIRST' if item['nulls_first'] else ' NULLS LAST')
                          for column,item in zip(cols,ordering))
        order=terms([locations[item['field']] for item in ordering])
        if mode=='aggregate':
            projection.append(metric+' AS count')
            groups=' GROUP BY '+','.join(outputs) if outputs else ''
            sql='SELECT '+','.join(projection)+' FROM '+tables+where+groups+' HAVING '+metric+' >= '+str(int(min_group))
            if calculation and calculation['kind']=='tuple_count':
                sql=tuple_count_sql(calculation['keys'],fields_by_id,locations,tables,predicates,min_group)
        elif view.get('distinct') and order and any(item['field'] not in selected for item in ordering):
            hidden=[f'__native_order_{i}' for i in range(len(ordering))]
            selected_sort=[f'{locations[item["field"]]} AS {column}' for item,column in zip(ordering,hidden)]
            rank='ROW_NUMBER() OVER (PARTITION BY '+','.join(outputs)+' ORDER BY '+order+') AS __native_rank'
            inner='SELECT '+','.join(projection+selected_sort+[rank])+' FROM '+tables+where
            sql='SELECT '+','.join(map(quote,names))+' FROM ('+inner+') WHERE __native_rank=1'
            order=terms(hidden)
        else:
            sql='SELECT '+('DISTINCT ' if view.get('distinct') else '')+','.join(projection)+' FROM '+tables+where
        if order:
            sql+=' ORDER BY '+order
        sql+=' LIMIT '+str(row_budget+1 if complete_dataset or view.get('row_limit')==QUERY_MAX_ROWS else view.get('row_limit') or QUERY_MAX_ROWS+1)
    deadline=time.monotonic()+6
    with closing(sqlite3.connect(sources[0][2].as_uri()+'?mode=ro',uri=True)) as connection:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')
        connection.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
        try:
            plan='\n'.join(row[-1] for row in connection.execute('EXPLAIN QUERY PLAN '+sql,parameters))
            cursor=connection.execute(sql,parameters)
            columns=[item[0] for item in cursor.description]
            rows=cursor.fetchall()
        except sqlite3.Error as problem:
            raise DomainError('同源索引查询未完成，请核对字段或缩小筛选范围',503) from problem
        coverage_result = None
        if mode=='object' and join_predicates:
            first_fields=sources[0][3]
            first_ids={field['id'] for field in first_fields}
            base_filters=[(predicate,values) for oid,predicate,values in local_filters if oid in first_ids]
            other_filters=[(predicate,values) for oid,predicate,values in local_filters if oid not in first_ids]
            alias='__mf_join_coverage_id'
            while alias.casefold() in {field['name'].casefold() for field in first_fields}:
                alias+='_'
            row_id=quote(alias)
            cte='WITH __mf_coverage AS (SELECT ROW_NUMBER() OVER () AS '+row_id+','
            cte+=','.join(locations[field['id']] for field in first_fields)+' FROM '+relations[0]
            if base_filters:
                cte+=' WHERE '+' AND '.join(predicate for predicate,_ in base_filters)
            cte+=') '
            statement=coverage.sql(['__mf_coverage AS s0',*relations[1:]],
                join_predicates+[predicate for predicate,_ in other_filters],row_id,
                '(SELECT COUNT(*) FROM __mf_coverage)',cte)
            diagnostic_deadline=min(deadline,time.monotonic()+.6)
            connection.set_progress_handler(lambda: int(time.monotonic()>diagnostic_deadline),1000)
            try:
                counts=connection.execute(statement,[v for _,values in [*base_filters,*other_filters] for v in values]).fetchone()
                coverage_result=coverage.report(trace[0],counts)
            except sqlite3.Error:
                coverage_result=coverage.report(trace[0])
    return columns, rows, trace, plan, coverage_result


def load_emr(db,path,table,fields,deadline,candidate_ids=()):
    types={'integer':' BIGINT','number':' DOUBLE','boolean':' BOOLEAN','string':' VARCHAR'}
    declared=','.join(quote(field['name'])+types[field_type(field)] for field in fields)
    db.execute('CREATE TABLE '+quote(table)+' ('+declared+')')
    if candidate_ids:
        documents=(path/(patient_id+'.json') for patient_id in candidate_ids)
    else:
        documents=path.glob('*.json')
    def records():
        for document in documents:
            if time.monotonic()>deadline:
                raise DomainError('本地查询超过时间预算，请增加筛选条件',503)
            if not document.is_file() or not document.resolve().is_relative_to(path):
                continue
            try:
                with document.open(encoding='utf-8') as stream:
                    record=json.load(stream)
            except (OSError,ValueError) as exc:
                raise DomainError('EMR 文书文件无法解析，查询已停止') from exc
            if not isinstance(record,dict) or (candidate_ids and str(record.get('patient_id')) not in candidate_ids):
                continue
            values=[record.get(field['name']) for field in fields]
            yield tuple(json.dumps(value,ensure_ascii=False,separators=(',',':'))
                        if isinstance(value,(dict,list)) else value for value in values)
    db.executemany('INSERT INTO '+quote(table)+' VALUES ('+','.join('?' for _ in fields)+')',records())


class Queries:
    def __init__(self,management,store):self.management,self.store=management,store
    def define(self,body,actor,*,complete_dataset=False):
        selected=list(body.get('fields',[]));mapping_versions={};projections={};joins=list(body.get('joins',[]))
        for cid in body.get('concept_ids',[]):
            resolved=self.management.semantic.resolve(cid)
            mappings=resolved['mappings']
            if len(mappings)!=1:raise DomainError('概念存在多条映射，请先明确当前唯一可执行口径')
            for mapping in mappings:
                selected+=mapping['fields'];mapping_versions[mapping['id']]=mapping['version']
                expression=mapping_expression(mapping)
                compile_expression(expression,{fid:'field' for fid in mapping['fields']},[])
                projections[cid]={'name':resolved['concept']['name'],'expression':expression}
                if mapping['mapping_type']=='join':joins.extend(mapping['expression']['on'])
        selected=list(dict.fromkeys(selected))
        if not selected or len(selected)>30:raise DomainError('视图需选择1至30个字段')
        fields=[self.management.store.require('object',oid) for oid in selected]
        if any(f['kind']!='field' or f['status']!='active' for f in fields):raise DomainError('字段已删除或不是字段')
        if any(f['source_id'].startswith('cloud-') for f in fields):raise DomainError('云盘查询请使用外部数据工作台的会话授权入口；当前本地视图不复制云盘凭据')
        groups={(f['source_id'],f['table']) for f in fields}
        if len(groups)>4:raise DomainError('本地查询最多4张源表')
        for pair in joins:
            if not isinstance(pair,list) or len(pair)!=2 or any(x not in selected for x in pair):raise DomainError('连接需使用已选字段的等值关联')
        reached={next(iter(groups))}
        for _ in groups:
            for a,b in joins:
                x=next(f for f in fields if f['id']==a);y=next(f for f in fields if f['id']==b)
                gx,gy=(x['source_id'],x['table']),(y['source_id'],y['table'])
                if gx in reached:reached.add(gy)
                if gy in reached:reached.add(gx)
        if reached!=groups:raise DomainError('跨表视图必须显式关联，拒绝隐式笛卡尔积')
        for condition in body.get('filters',[]):
            if condition.get('field') not in selected:
                raise DomainError('过滤字段或运算符非法')
            filter_values(condition['op'],condition.get('value'))
        if any(x not in selected and x not in projections for x in body.get('group_by',[])):raise DomainError('分组字段不在视图中')
        oid=body.get('id') or new_id('VIEW');old=self.store.get('view',oid)

        if old and old.get('created_by')!=actor and actor!='demo-platform':raise DomainError('不能修改他人视图',403)
        requested_output_fields=body.get('output_fields',body.get('fields',[]))
        if not isinstance(requested_output_fields,list):raise DomainError('视图输出字段需为字段编号列表')
        output_fields=list(dict.fromkeys(requested_output_fields+list(projections)))
        if any(field_id not in selected and field_id not in projections for field_id in output_fields):raise DomainError('输出字段必须包含在逻辑视图字段或已确认映射中')
        pseudonymize_fields=body.get('pseudonymize_fields',[])
        if (not isinstance(pseudonymize_fields,list) or len(pseudonymize_fields)>1
                or any(field_id not in output_fields for field_id in pseudonymize_fields)):
            raise DomainError('当前只支持将一个已选择的输出字段映射为患者伪名ID')
        data={'created_by':(old or {}).get('created_by',actor),'name':body.get('name') or oid,'fields':selected,'field_versions':{f['id']:f['version'] for f in fields},'mapping_versions':mapping_versions,
              'projections':projections,'output_fields':output_fields,'pseudonymize_fields':list(dict.fromkeys(pseudonymize_fields)),'joins':joins,'filters':body.get('filters',[]),'group_by':body.get('group_by',[]),'output_mode':body.get('output_mode','aggregate')}
        if body.get('join_validation')=='catalog':
            data['join_validation']='catalog'
        if body.get('distinct') is True:
            data['distinct']=True
        if data['output_mode'] not in ('aggregate','object'):raise DomainError('输出粒度非法')
        if 'calculation' in body:
            calculation=validate_calculation(body['calculation'])
            table=self.management.store.require('object',calculation['table'])
            analytic=calculation['kind']=='analysis'
            if (data['output_mode']!='aggregate' or data['group_by']!=calculation.get('groups',[]) or output_fields
                    or table.get('kind')!='table' or table.get('status')!='active'
                    or (calculation['kind'] not in ('person_count','distinct_count','tuple_count','row_count','analysis') and
                        (joins or any(f.get('parent_id')!=table['id'] for f in fields)))
                    or (joins and data.get('join_validation')!='catalog')):
                raise DomainError('计数视图需要已登记的数据输入和关联口径')
            by_id={field['id']:field for field in fields}
            measure=by_id.get(calculation['field'])
            if analytic:
                names=[by_id[fid]['name'].casefold() for fid in data['group_by'] if fid in by_id]
                if (len(names)!=len(data['group_by']) or len(set(names))!=len(names)
                        or any(name=='count' or name.startswith('metric_') for name in names)
                        or any(field_classification(by_id[fid]) not in ('public','internal','health')
                               for fid in data['group_by'])
                        or not any(field['parent_id']==table['id'] for field in fields)):
                    raise DomainError('组合统计需要登记基础表及允许交付的分组维度')
                for item in calculation['measures']:
                    field=by_id.get(item['field'])
                    if (not field or field['parent_id']!=table['id']
                            or field_classification(field) not in ('public','internal','health','identifier')
                            or (item['op']!='count_distinct' and (field_type(field) not in ('integer','number')
                                or field_classification(field)=='identifier'))):
                        raise DomainError('统计量必须使用基础表内适用的已分类字段')
            if calculation['kind']=='row_count' and not any(f['parent_id']==table['id'] for f in fields):
                raise DomainError('记录计数缺少基础表')
            if calculation['kind']=='tuple_count':
                from management.catalog.field_library import FieldLibrary
                confirmed=FieldLibrary(self.management.store).confirmed()
                if any(k not in confirmed or k not in by_id or by_id[k]['parent_id']!=table['id']
                       or field_classification(by_id[k]) not in ('public','internal','health','identifier')
                       for k in calculation['keys']):
                    raise DomainError('联合计数需使用本表已确认、已分类的字段')
            if calculation['kind']=='distinct_count':
                from management.catalog.field_library import FieldLibrary
                if (not measure or measure['parent_id']!=table['id']
                        or measure['id'] not in FieldLibrary(self.management.store).confirmed()
                        or field_classification(measure) not in ('public','internal','health','identifier')):
                    raise DomainError('去重统计需要本表已确认、已分类的字段')
            if calculation['kind']=='person_count':
                from management.catalog.field_library import FieldLibrary

                definition=FieldLibrary(self.management.store).confirmed().get(calculation['field'])
                if not (measure and measure['parent_id']==table['id'] and person_identifier(table,measure,definition)):
                    raise DomainError('去重人数需要已确认的人员标识字段')
            if calculation['kind'] in SUMMARY_SCOPES and not (measure and summary_count_kind(table,measure)==calculation['kind']):
                raise DomainError('人数汇总仅可使用已登记的汇总视图')
            data['calculation']=calculation
        if 'row_limit' in body or 'order_by' in body:
            row_limit=body.get('row_limit',QUERY_MAX_ROWS);ordering=body.get('order_by',[])
            analytic=data.get('calculation',{}).get('kind')=='analysis'
            row_cap=DATASET_MAX_ROWS if complete_dataset else QUERY_MAX_ROWS
            if ((data['output_mode']!='object' and not analytic) or (analytic and ordering)
                    or type(row_limit) is not int or not 1<=row_limit<=row_cap):
                raise DomainError(f'返回条数为1至{row_cap}，组合统计按分组字段排序')
            if not isinstance(ordering,list) or len(ordering)>10:
                raise DomainError('排序字段最多10个')
            for item in ordering:
                if (not isinstance(item,dict) or set(item)!={'field','direction','nulls_first'}
                        or item['field'] not in selected or item['direction'] not in ('asc','desc')
                        or type(item['nulls_first']) is not bool):
                    raise DomainError('排序字段或方向不合法')
            data.update(row_limit=row_limit,order_by=ordering)
        if complete_dataset:
            if (data['output_mode']!='object' or data.get('calculation') or not data.get('row_limit')
                    or not output_fields or projections or pseudonymize_fields):
                raise DomainError('完整数据集需要已选定的原始目录字段和对象级行数预算')
            data['complete_dataset']=True
        if pseudonymize_fields:
            if data['output_mode']!='object':raise DomainError('患者伪名ID只允许对象级受控输出')
            by_id={f['id']:f for f in fields}
            if pseudonymize_fields[0] not in by_id:raise DomainError('伪名字段必须是目录中的直接字段，不能使用未审查映射')
            field=by_id[pseudonymize_fields[0]]
            if field_classification(field)!='identifier' or field_type(field) not in ('integer','string'):
                raise DomainError('只有已识别的患者标识字段可以生成患者伪名ID')
            if str(field.get('name','')).casefold() not in ('patient_id','person_id','medical_record_no','mrn'):
                raise DomainError('患者伪名ID转换仅支持患者ID类目录字段')
        result=self.store.save('view',oid,data,body.get('expected_version',0),actor,'逻辑视图定义')
        self.management.register_design({'object_kind':'view','object_id':oid,'object_version':result['version'],'environment':self.store.environment,'definition':result,'dependencies':selected})
        return result
    def _view_field(self, oid, version):
        field = self.management.store.require('object', oid)
        if field['status']=='active' and field['version']==version:
            return field
        from management.catalog.service import field_rename_compatible

        prior = self.management.store.get('object', oid, version)
        if field['status']!='active' or not field_rename_compatible(prior, field):
            raise DomainError('源结构版本变化，请重建视图并确认方案',409)
        return field

    def _verify_view_links(self, view):
        if view.get('join_validation')=='catalog':
            from management.catalog.query_links import executable_links
            _,_,edges=executable_links(self.management.store)
            if any(tuple(sorted(pair)) not in edges for pair in view['joins']):
                raise DomainError('目录关联已变化，请重新核对查询路径',409)
        for mid,version in view['mapping_versions'].items():
            m=self.management.store.require('mapping',mid)
            if m['version']!=version or m['status']!='confirmed':raise DomainError('概念映射需要重新确认',409)
            self.management.semantic.resolve(m['concept_id'])

    def sources(self,view,*,verify_only=False,fresh=False,previous=False):
        self._verify_view_links(view)
        fields = [self._view_field(oid, version) for oid, version in view['field_versions'].items()]
        groups={}
        for f in fields:groups.setdefault((f['source_id'],f['table']),[]).append(f)
        sources=[]
        refreshed={}
        from platform_core.residency import enforce
        enforce(self.management.store,fields)
        for (sid,table),columns in sorted(groups.items()):
            if sid == LOGICAL_SOURCE:
                design = logical_record(self, columns)
                self.sources(design['view'], verify_only=True)
                sources.append((sid, table, design['id'], columns))
                continue
            if sid.startswith('doris-'):
                doris=self.management.catalog.doris
                if doris is None:
                    raise DomainError('Doris 连接器未启动',503)
                sources.append((sid,table,doris.for_table(sid,table,columns),columns))
                continue
            if sid in ('his','lis','pacs','iot'):path=Path(medsim.DATA_DIR)/(sid+'.db')
            elif sid=='emr':path=Path(medsim.DATA_DIR)/'emr'
            else:
                registration=self.management.store.get('source',sid)
                if registration and registration.get('managed_connector'):
                    connected = self.management.catalog.connected
                    if registration['connector']=='managed_sql':
                        sources.append((sid,table,connected.sql(registration,table,columns),columns))
                        continue
                    if table not in registration['selected_tables']:
                        raise DomainError('该表已移出数据源的发布范围',403)
                    if fresh:
                        if sid not in refreshed:
                            refreshed[sid]=connected.refresh(sid,'system',for_query=True)
                        registration=refreshed[sid]
                    elif not previous and not verify_only:
                        connected.credentials(sid)
                        if (self.management.store.get('connector_scan',sid) or {}).get('status') != 'ready':
                            raise DomainError('来源快照最近一次扫描未完成，请在数据源管理刷新后重试',503)
                if registration and registration.get('directory_job') and fresh:
                    from management.catalog.directory_jobs import fresh as refresh_directory
                    if sid not in refreshed:
                        refreshed[sid]=refresh_directory(self.management.catalog,registration)
                    registration=refreshed[sid]
                if registration and registration.get('origin') and fresh:
                    from management.catalog.source_uploads import refresh_public_query

                    if sid not in refreshed:
                        refreshed[sid]=refresh_public_query(self.management.catalog,registration)
                    registration=refreshed[sid]
                if sid in refreshed:
                    columns = [self._view_field(field['id'], view['field_versions'][field['id']]) for field in columns]
                if not registration or registration.get('connector')!='sqlite':raise DomainError('此逻辑查询当前支持本地SQLite连接器')
                path=(Path(medsim.DATA_DIR)/registration['path']).resolve()
            root=Path(medsim.DATA_DIR).resolve()
            if not path.resolve().is_relative_to(root):raise DomainError('源不在允许的数据目录',403)
            if not verify_only:
                if sid=='emr' and (not path.is_dir() or not any(path.glob('*.json'))):
                    raise SourceUnavailable('EMR 文书目录不可达',sid)
                if sid!='emr' and not path.is_file():
                    raise SourceUnavailable('来源文件不可达',sid)
            sources.append((sid,table,path.resolve(),columns))
        if refreshed:
            self._verify_view_links(view)
        return sources

    def calculate(self,view,sources,constraints,min_group):
        if len(sources)!=1:
            raise DomainError('计数服务需要单一可用数据源')
        source_id,table,source,fields=sources[0]
        calculation=view['calculation']
        summary=calculation['kind'] in SUMMARY_SCOPES
        by_id={f['id']:f for f in fields}
        conditions=view['filters']+constraints.get('filters',[])
        if summary:
            cohort=next((field['id'] for field in fields if field['name']=='cohort'),None)
            validate_summary_scope(calculation['kind'],conditions,cohort)
        remote=source_id.startswith('doris-')
        if isinstance(source,SQLSource):
            count=source.count(source.physical,fields,calculation,conditions)
            if count < 0:
                raise DomainError('源端统计结果格式不正确')
            result={'columns':['count'], 'rows':[] if count<min_group else [[count]]}
            return result,{'cache_hit':False,'calculation':calculation['kind'],'sources':[{
                'source_id':source_id,'table':table,'connector':source.kind,'pushed_filters':len(conditions)}]}
        if remote:
            from management.catalog.doris import identifier
            column=identifier
            relation=source.table_sql(table)
            placeholder='%s'
        else:
            column=quote
            relation=quote(table)
            placeholder='?'
        measure=by_id.get(calculation['field'])
        if calculation['kind']=='row_count':
            metric='COUNT(*)'
        elif summary:
            metric='MAX('+column(measure['name'])+')'
        else:
            field=column(measure['name'])
            if field_type(measure)=='string':
                field="NULLIF(TRIM("+field+"), '')"
            metric='COUNT(DISTINCT '+field+')'
        predicates=[]
        values=[]
        for item in conditions:
            predicate,args=bind_filter(column(by_id[item['field']]['name']),item['op'],item['value'],placeholder)
            predicates.append(predicate)
            values.extend(args)
        sql='SELECT '+('/*+ SET_VAR(query_timeout=6) */ ' if remote else '')+metric+' FROM '+relation
        if predicates:sql+=' WHERE '+' AND '.join(predicates)
        if remote:
            with source.cursor() as cursor:
                cursor.execute(sql,tuple(values))
                count=cursor.fetchone()[0]
        else:
            target=':memory:' if source_id=='emr' else source.as_uri()+'?mode=ro'
            deadline=time.monotonic()+6
            with closing(sqlite3.connect(target,uri=True)) as connection:
                if source_id=='emr':
                    load_emr(connection,source,table,fields,deadline)
                else:
                    from management.catalog.derived_fields import attach_age_view
                    attach_age_view(connection,table,fields,quote)
                connection.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
                try:count=connection.execute(sql,values).fetchone()[0]
                except sqlite3.OperationalError as exc:
                    raise DomainError('源端计数无法完成，请检查数据表或缩小统计范围',503) from exc
        if count is None and summary and min_group==0:
            raise DomainError('Doris 未返回该口径的人数，请联系管理员检查人数汇总视图',503)
        if count is not None and (type(count) is not int or count<0):
            raise DomainError('源端统计结果格式不正确')
        suppressed=count is None or count<min_group
        result={'columns':['count'],'rows':[] if suppressed else [[count]]}
        return result,{'cache_hit':False,'calculation':calculation['kind'],'sources':[{
            'source_id':source_id,'table':table,'connector':'doris' if remote else 'local',
            'pushed_filters':len(conditions)}]}

    def execute(self,view,mode,min_group=0,constraints=None,max_rows=QUERY_MAX_ROWS,authorized_health_fields=(),
                authorized_identifier_fields=(), *, fresh=False, previous=False, logical_input=False):
        import duckdb
        if mode!=view['output_mode']:raise DomainError('视图输出粒度与授权不一致',403)
        sources=self.sources(view,fresh=fresh,previous=previous)
        constraints=constraints or {}
        calculation=view.get('calculation')
        analytic=(calculation or {}).get('kind')=='analysis'
        complete_dataset=view.get('complete_dataset') is True
        cleaning_rules=constraints.get('cleaning',[])
        if cleaning_rules and ((calculation and calculation['kind']!='analysis')
                               or view.get('projections') or view.get('pseudonymize_fields')):
            raise DomainError('清洗需要明确绑定本次输出或组合统计使用的目录字段',403)
        requested_limit=view.get('row_limit')
        if complete_dataset != (constraints.get('complete_dataset') is True):
            raise DomainError('视图的数据集完整交付要求与授权查询条件不一致',403)
        if complete_dataset and (mode!='object' or calculation or not constraints.get('filters')
                or type(requested_limit) is not int or not 1<=requested_limit<=DATASET_MAX_ROWS):
            raise DomainError('完整数据集的筛选或交付预算无效',403)
        if calculation and calculation['kind']!='tuple_count' and not analytic and len(sources)==1 and sources[0][0] != LOGICAL_SOURCE:
            return self.calculate(view,sources,constraints,min_group)
        if not complete_dataset and requested_limit and requested_limit>max_rows:
            raise DomainError('查询条数超过当前授权上限',403)
        row_budget=(LOGICAL_READ_LIMIT if logical_input else
                    min(requested_limit,max_rows) if complete_dataset else min(QUERY_MAX_ROWS,max_rows))
        selective_fields={condition['field'] for condition in view['filters']+constraints.get('filters',[])}
        if constraints.get('time_field'):selective_fields.add(constraints['time_field'])
        sources.sort(key=lambda source:(
            not any(field['id'] in selective_fields for field in source[3]),source[0],source[1]))
        if view.get('join_validation')=='catalog' and len(sources)>2:
            pending=sources[1:]
            sources=sources[:1]
            reached={field['id'] for field in sources[0][3]}
            while pending:
                adjacent={right if left in reached else left for left,right in view['joins']
                          if (left in reached)!=(right in reached)}
                index=next(i for i,source in enumerate(pending) if any(field['id'] in adjacent for field in source[3]))
                chosen=pending.pop(index)
                reached.update(field['id'] for field in chosen[3])
                sources.append(chosen)
        from execution.security.output_policy import view_output_policy,sensitive_output_allowed
        fields_by_id={f['id']:f for _,_,_,fields in sources for f in fields}
        cleaning_fields=(calculation['groups']+[item['field'] for item in calculation['measures']]
                         if analytic else view.get('output_fields',view['fields']))
        cleaning=Cleaning(cleaning_rules,cleaning_fields,fields_by_id)
        input_cleaning=Cleaning(view.get('workbench_cleaning', []), fields_by_id, fields_by_id)
        output_policy=view_output_policy(view,fields_by_id)
        required={c['field'] for c in constraints.get('filters',[])}|({constraints['time_field']} if constraints.get('time_field') else set())
        if not required<=set(view['field_versions']):raise DomainError('查询缺少执行条件字段',403)
        pseudonymizer=None
        if view.get('pseudonymize_fields'):
            from execution.security.pseudonym import PatientPseudonymizer
            pseudonymizer=PatientPseudonymizer(self.store)
        live=any(sid == LOGICAL_SOURCE or sid.startswith('doris-') or isinstance(source,SQLSource)
                 for sid,_,source,_ in sources)
        key=cached=None
        if not live and not fresh and not previous and not logical_input:
            stamp=[]
            for sid,table,path,fields in sources:
                if sid=='emr' and path.is_dir():
                    source_stamp=[(entry.name,entry.stat().st_mtime_ns,entry.stat().st_size)
                            for entry in sorted(path.glob('*.json')) if entry.is_file()]
                    wal_stamp=0
                else:
                    source_stamp=path.stat().st_mtime_ns
                    wal=Path(str(path)+'-wal');wal_stamp=wal.stat().st_mtime_ns if wal.exists() else 0
                stamp.append((sid,table,source_stamp,[(f['id'],f['version']) for f in fields],wal_stamp))
            pseudonym_key_id=hashlib.sha256(pseudonymizer.key).hexdigest() if pseudonymizer else None
            cache_format='sqlite-types-v6-coverage'
            key=hashlib.sha256(json.dumps([cache_format,view['id'],view['version'],stamp,mode,min_group,max_rows,constraints,
                sorted(set(authorized_health_fields)),sorted(set(authorized_identifier_fields)),pseudonym_key_id],sort_keys=True).encode()).hexdigest()
            cached=self.store.get('materialization',key)
        if cached and cached['expires_epoch']>time.time():
            if not sensitive_output_allowed(cached['result'],{'output_policy':output_policy},authorized_health_fields,
                    authorized_identifier_fields=authorized_identifier_fields):
                raise DomainError('缓存查询输出未通过当前字段授权复核，未返回结果',403)
            return cached['result'],{'cache_hit':True,'materialization_id':key,'sources':cached['sources'],
                                      'join_coverage':cached.get('join_coverage')}
        selected=view['group_by'] if mode=='aggregate' else view.get('output_fields',view['fields'])
        pseudonymize_fields=set(view.get('pseudonymize_fields',[]))
        unit_rules=view.get('unit_rules',{})
        def finish(columns,rows,trace,physical_plan,optimizer,chosen_plan,join_coverage=None):
            if len(rows)>row_budget:
                if logical_input:
                    raise DomainError('逻辑表中间结果超过 10000 行，请在工作台设置来源筛选条件')
                if complete_dataset:
                    raise DomainError(f'筛选结果超过完整数据集的授权上限 {row_budget} 条，请缩小日期或业务范围后重新执行',409)
                raise DomainError('结果超过本次授权行数或交付预算，请缩小查询范围')
            output_rows=[list(r) for r in rows]
            if pseudonymize_fields:
                for field_id in pseudonymize_fields:
                    if field_id not in selected:raise DomainError('伪名字段没有进入输出，拒绝执行',403)
                    index=selected.index(field_id)
                    output_rows=[row[:index]+[pseudonymizer.token(row[index])]+row[index+1:] for row in output_rows]
            result={'columns':columns,'rows':output_rows,'notice':('部分分组可能未满足输出条件' if min_group else '按实际记录汇总') if mode=='aggregate' else '源库实时读取' if live else '本地对象级结果'}
            if output_policy.get('units'):result['units']=output_policy['units']
            if complete_dataset:
                result['notice']=COMPLETE_DATASET_NOTICE
            if not logical_input and not sensitive_output_allowed(result,{'output_policy':output_policy},authorized_health_fields,
                    authorized_identifier_fields=authorized_identifier_fields):
                raise DomainError('查询输出未通过字段分类或敏感内容检查，未缓存结果',403)
            if key is not None:
                old=self.store.get('materialization',key)
                self.store.save('materialization',key,{'result':result,'sources':trace,'join_coverage':join_coverage,'expires_epoch':time.time()+60,'view_id':view['id']},old['version'] if old else 0,'execution','按版本与源指纹缓存，命中仍需重新授权')
            return result,{'cache_hit':False,'materialization_id':key,'sources':trace,
                           'optimizer':optimizer,'physical_plan':physical_plan,'chosen_plan':chosen_plan,'join_coverage':join_coverage,
                           'alternatives':[{'name':'全表拉取','selected':False,'reason':'传输与内存成本较高'}]}

        if (analytic and len(sources)==1 and isinstance(sources[0][2],SQLSource)
                and sources[0][2].kind=='postgresql' and not cleaning_rules and not unit_rules
                and not view.get('workbench_cleaning') and not view.get('joins') and not view.get('projections')
                and not pseudonymize_fields and not logical_input):
            sid,table,source,fields=sources[0]
            filters=view['filters']+constraints.get('filters',[])
            limit=row_budget+1 if requested_limit==QUERY_MAX_ROWS else requested_limit or QUERY_MAX_ROWS+1
            columns,rows=postgres_analysis(source,fields,calculation,filters,constraints,min_group,limit,cleaning)
            trace=[dict(source_id=sid,table=table,rows_read=len(rows),connector=source.kind,
                        pushed_projection=[f['name'] for f in fields],pushed_filters=len(filters),pushed_aggregation=True)]
            return finish(columns,rows,trace,'PostgreSQL GROUP BY','源端聚合','按授权条件在源库完成筛选和分组')
        native_tables=(not live and not cleaning_rules and not view.get('projections') and not view.get('pseudonymize_fields')
                       and len({path for _,_,path,_ in sources})==1 and len({sid for sid,_,_,_ in sources})==1
                       and (len(sources)==1 or view.get('join_validation')=='catalog'))
        if native_tables:
            registration=self.management.store.get('source',sources[0][0]) or {}
            allowed=set(registration.get('selected_tables') or ())
            safe_fields=all(field_type(field)!='boolean' and not field.get('structure',{}).get('derived_from_birth_date')
                            for field in fields_by_id.values())
            if registration.get('connector')=='sqlite' and {table for _,table,_,_ in sources}<=allowed and safe_fields:
                columns,rows,trace,physical,metrics=execute_sqlite_snapshot(view,sources,constraints,mode,min_group,row_budget,
                                               complete_dataset,fields_by_id,calculation,cleaning)
                return finish(columns,rows,trace,physical,'SQLite 同源优化','同一只读索引内完成关联、筛选和统计',metrics)
        con=duckdb.connect(':memory:');deadline=time.monotonic()+(25 if live else 5);locations={};trace=[];loaded_values={}
        try:
            con.execute("SET enable_external_access=false");con.execute("SET memory_limit='128MB'");con.execute('SET threads=1')
            for index,(sid,table,path,fields) in enumerate(sources):
                if time.monotonic()>deadline:
                    raise DomainError('查询超过执行时间预算，请缩小查询范围',503)
                params=[];where=[];byid={f['id']:f for f in fields};emr_patient_candidates=[]
                remote_filters=[];remote_candidates=[];time_window=None
                for condition in view['filters']+constraints.get('filters',[]):
                    if condition['field'] in byid and condition['field'] not in unit_rules:
                        name=byid[condition['field']]['name']
                        predicate,args=bind_filter(quote(name),condition['op'],condition['value'],'?')
                        where.append(predicate)
                        params.extend(args)
                        remote_filters.append((name,condition['op'],condition.get('value')))
                if constraints.get('time_field') in byid:
                    time_field=byid[constraints['time_field']]
                    column=quote(time_field['name'])
                    where.extend(['julianday('+column+') >= julianday(?)','julianday('+column+') < julianday(?)'])
                    params.extend([constraints['time_start'],constraints['time_end_exclusive']])
                    time_window=(time_field,constraints['time_start'],constraints['time_end_exclusive'])
                # Push exact filters through registered equality joins before
                # scanning a related source table.
                for left_id,right_id in view.get('joins',[]):
                    current_id=prior_id=None
                    if left_id in byid and right_id in loaded_values:
                        current_id,prior_id=left_id,right_id
                    elif right_id in byid and left_id in loaded_values:
                        current_id,prior_id=right_id,left_id
                    if not current_id or current_id in input_cleaning.rules or prior_id in input_cleaning.rules:continue
                    values=list(dict.fromkeys(value for value in loaded_values[prior_id] if value is not None))
                    if (analytic or logical_input or view.get('workbench_cleaning') or view.get('projections')
                            or any(source[0] == LOGICAL_SOURCE for source in sources)) and len(values)>900:
                        continue  # The bounded local join can apply the same condition.
                    remote_candidates.append((byid[current_id]['name'],values))
                    if not values:
                        where.append('1=0')
                    elif len(values)>900:
                        raise DomainError('关联候选超过本地参数预算，请增加更精确的筛选条件')
                    else:
                        where.append(quote(byid[current_id]['name'])+' IN ('+','.join('?' for _ in values)+')')
                        params.extend(values)
                        # EMR documents are stored as <patient_id>.json. Keep
                        # the propagated join values so the connector can open
                        # only the matching documents instead of scanning the
                        # entire directory before SQLite applies the filter.
                        if (sid=='emr' and
                                str(byid[current_id].get('name','')).casefold()=='patient_id'):
                            emr_patient_candidates.append(values)
                source_budget=(min(10000,max_rows) if mode=='object' and len(sources)==1
                               and not view.get('row_limit') and not view.get('distinct') and not logical_input else 10000)
                sql='SELECT '+','.join(quote(f['name']) for f in fields)+' FROM '+quote(table)+(' WHERE '+' AND '.join(where) if where else '')+' LIMIT '+str(source_budget+1)
                sql_types={'integer':' BIGINT','number':' DOUBLE','boolean':' BOOLEAN','string':' VARCHAR'}
                types=[field_type(f) for f in fields]
                derived_trace = None
                if sid == LOGICAL_SOURCE:
                    design = logical_record(self, fields)
                    result, derived_trace = self.execute(design['view'], 'object', fresh=fresh,
                                                         previous=previous, logical_input=True)
                    # Apply outer predicates later, against the published and cleaned columns.
                    indexes = [result['columns'].index(f['name']) for f in fields]
                    rows = [tuple(row[i] for i in indexes) for row in result['rows']]
                    source_budget = LOGICAL_READ_LIMIT
                elif sid.startswith('doris-'):
                    remote_order=[]
                    remote_limit=source_budget+1
                    if (mode=='object' and len(sources)==1 and requested_limit
                            and not view.get('distinct') and not complete_dataset and not cleaning_rules and not unit_rules):
                        remote_order=[(byid[item['field']]['name'],item['direction'],item['nulls_first'])
                                      for item in view.get('order_by',[])]
                        remote_limit=requested_limit
                    rows=path.read(table,fields,remote_filters,remote_candidates,time_window,remote_limit,remote_order)
                elif isinstance(path,SQLSource):
                    rows=path.read(path.physical,fields,remote_filters,remote_candidates,time_window,source_budget+1)
                elif sid=='emr':
                    db=sqlite3.connect(':memory:')
                    candidates={str(value) for value in emr_patient_candidates[0]} if emr_patient_candidates else set()
                    try:
                        load_emr(db,path,table,fields,deadline,candidates)
                    except Exception:
                        db.close()
                        raise
                else:
                    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
                    from management.catalog.derived_fields import attach_age_view
                    attach_age_view(db,table,fields,quote)
                if sid != LOGICAL_SOURCE and not sid.startswith('doris-') and not isinstance(path,SQLSource):
                    try:
                        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
                        rows=db.execute(sql,params).fetchall()
                    finally:db.close()
                if len(rows)>source_budget:raise DomainError('源返回超过本次授权行数或本地查询预算，请增加筛选条件')
                alias='s'+str(index)
                if unit_rules:
                    from platform_core.units import normalize_rows
                    rows=normalize_rows(rows,fields,unit_rules,types)
                boolean_columns=[i for i,dtype in enumerate(types) if dtype=='boolean']
                if boolean_columns:
                    converted=[]
                    for row in rows:
                        values=list(row)
                        for i in boolean_columns:
                            value=values[i]
                            if value is not None:
                                if type(value) not in (int,bool) or value not in (0,1):
                                    raise DomainError('布尔字段只能包含0、1或NULL，拒绝隐式类型转换')
                                values[i]=bool(value)
                        converted.append(values)
                    rows=converted
                con.execute('CREATE TABLE '+alias+'('+','.join('c'+str(i)+sql_types[dtype] for i,dtype in enumerate(types))+')')
                if rows:con.executemany('INSERT INTO '+alias+' VALUES ('+','.join('?' for _ in fields)+')',rows)
                if input_cleaning.rules:
                    columns = {field['id']: 'c'+str(i) for i,field in enumerate(fields)}
                    rules = [(oid, name) for oid,name in columns.items() if oid in input_cleaning.rules]
                    exclusions = input_cleaning.exclusions(columns)
                    if exclusions:
                        con.execute('DELETE FROM '+alias+' WHERE NOT ('+' AND '.join(exclusions)+')')
                    for oid, name in rules:
                        values = []
                        expression = input_cleaning.expression(oid, name, values)
                        if expression != name:
                            con.execute(f'UPDATE {alias} SET {name} = {expression}', values)
                for i,f in enumerate(fields):locations[f['id']]=alias+'.c'+str(i)
                for i,f in enumerate(fields):loaded_values[f['id']]=[row[i] for row in rows]
                trace.append({'source_id':sid,'table':table,'rows_read':len(rows),'pushed_projection':[f['name'] for f in fields],'pushed_filters':len(where),'local_alias':alias,
                              'connector':path.kind if isinstance(path,SQLSource) else 'doris' if sid.startswith('doris-') else 'local'})
                if derived_trace is not None:
                    trace[-1].update(connector=LOGICAL_SOURCE, pushed_filters=0, sources=derived_trace['sources'])
            predicates=[locations[a]+'='+locations[b] for a,b in view['joins']]
            join_predicates=predicates[:]
            relations=['s'+str(i) for i in range(len(sources))]
            tables=','.join(relations)
            selected=view['group_by'] if mode=='aggregate' else view.get('output_fields',view['fields'])
            projections=view.get('projections',{})
            pseudonymize_fields=set(view.get('pseudonymize_fields',[]))
            names=['patient_token' if oid in pseudonymize_fields else
                   projections[oid]['name'] if oid in projections else self.management.store.require('object',oid)['name'] for oid in selected]
            # Stable deduplication avoids ambiguous response columns.
            names=[name if names.count(name)==1 else name+'_'+str(i) for i,name in enumerate(names)]
            if mode=='aggregate':names=['count_group' if name=='count' else name for name in names]
            bound=[]
            derived_filters = []
            for condition in view['filters'] + constraints.get('filters', []):
                oid = condition['field']
                if fields_by_id[oid]['source_id'] == LOGICAL_SOURCE or oid in unit_rules:
                    predicate, values = bind_filter(locations[oid], condition['op'], condition['value'], '?')
                    predicates.append(predicate)
                    derived_filters.extend(values)
            time_field = constraints.get('time_field')
            if time_field and fields_by_id[time_field]['source_id'] == LOGICAL_SOURCE:
                column = locations[time_field]
                predicates.append(f'TRY_CAST({column} AS TIMESTAMP) >= TRY_CAST(? AS TIMESTAMP)')
                predicates.append(f'TRY_CAST({column} AS TIMESTAMP) < TRY_CAST(? AS TIMESTAMP)')
                derived_filters.extend([constraints['time_start'], constraints['time_end_exclusive']])
            predicates.extend(cleaning.exclusions(locations))
            output_expressions=[cleaning.expression(oid,compile_expression(
                projections.get(oid,{'expression':{'field':oid}})['expression'],locations,bound),bound)
                for oid in selected] if not analytic else []
            projection_values = tuple(bound)
            if not analytic:
                bound.extend(derived_filters)
            projection=[expr+' AS '+quote(name) for expr,name in zip(output_expressions,names)]
            metric='COUNT(*)'
            if calculation and calculation['kind'] in ('person_count','distinct_count'):
                field_id=calculation['field']
                value=locations[field_id]
                if field_type(fields_by_id[field_id])=='string':
                    value="NULLIF(TRIM("+value+"), '')"
                metric='COUNT(DISTINCT '+value+')'
            if mode=='aggregate':projection.append(metric+' AS count')
            order_by=view.get('order_by',[])
            ordering=','.join(locations[item['field']]+' '+item['direction'].upper()+
                (' NULLS FIRST' if item['nulls_first'] else ' NULLS LAST') for item in order_by)
            ordered_distinct=(mode=='object' and view.get('distinct') and order_by
                              and (cleaning_rules or any(item['field'] not in selected for item in order_by)))
            sql='SELECT '+('DISTINCT ' if view.get('distinct') and not ordered_distinct else '')+','.join(projection)+' FROM '+tables+(' WHERE '+' AND '.join(predicates) if predicates else '')
            if mode=='aggregate':sql+=(' GROUP BY '+','.join(str(i+1) for i in range(len(selected))) if selected else '')+' HAVING '+metric+' >= '+str(int(min_group))
            if calculation and calculation['kind']=='tuple_count':
                sql=tuple_count_sql(calculation['keys'],fields_by_id,locations,tables,predicates,min_group)
            if ordered_distinct:
                # Compare only delivered columns. The first row in the requested
                # order determines the rank of each distinct output row.
                sql+=' QUALIFY ROW_NUMBER() OVER (PARTITION BY '+','.join(output_expressions)+' ORDER BY '+ordering+') = 1'
                bound.extend(projection_values)
            if ordering:
                sql+=' ORDER BY '+ordering
            sql+=' LIMIT '+str(row_budget+1 if complete_dataset or logical_input or requested_limit==QUERY_MAX_ROWS else requested_limit or QUERY_MAX_ROWS+1)
            if analytic:
                sql=analysis_sql(calculation,fields_by_id,locations,tables,predicates,min_group,(row_budget+1 if requested_limit==QUERY_MAX_ROWS else requested_limit or QUERY_MAX_ROWS+1),
                                 cleaning,bound,derived_filters)
            physical_plan=con.execute('EXPLAIN '+sql,bound).fetchall()[-1][-1]
            import threading
            timer=threading.Timer(max(.01,deadline-time.monotonic()),con.interrupt);timer.start()
            try:cursor=con.execute(sql,bound);rows=cursor.fetchall();columns=[x[0] for x in cursor.description]
            finally:timer.cancel()
            metrics = None
            if mode=='object' and join_predicates and len(rows)<=row_budget:
                remaining = min(.6, deadline-time.monotonic())
                counts = None
                if remaining>0:
                    statement=coverage.sql(relations,join_predicates,'rowid',str(trace[0]['rows_read']))
                    diagnostic=threading.Timer(remaining,con.interrupt)
                    diagnostic.start()
                    try:
                        counts=con.execute(statement).fetchone()
                    except duckdb.Error:
                        pass
                    finally:
                        diagnostic.cancel()
                        diagnostic.join()
                metrics=coverage.report(trace[0],counts)
            return finish(columns,rows,trace,physical_plan,'DuckDB本地代价优化','字段/过滤下推后本地等值连接',metrics)
        finally:con.close()
