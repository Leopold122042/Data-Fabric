"""Pluggable local metadata connectors. Paths are confined to the configured data root."""
import csv
import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from management.catalog.service import hidden_tables, source_removed
from management.store import DomainError


def sql_identifier(name):return '"'+str(name).replace('"','""')+'"'


class SourceUnavailable(DomainError):
    """A transient source failure eligible for an explicitly labelled fallback."""

    def __init__(self, message, source_id=None):
        super().__init__(message, 503)
        self.source_id = source_id



class SQLiteSource:
    def __init__(self,path,hidden_tables=(),*,selected_tables=None):
        self.path=Path(path)
        self.hidden_tables=set(hidden_tables or ())
        self.selected_tables=None if selected_tables is None else set(selected_tables)
    def connection(self):return sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True)
    def snapshot(self, *, content_key=None):
        con=self.connection()
        try:
            con.execute('BEGIN')
            result={}
            for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                if name in self.hidden_tables or (self.selected_tables is not None and name not in self.selected_tables):
                    continue
                columns=[{'name':r[1],'type':r[2],'nullable':not bool(r[3]),'default':r[4],'primary_key':bool(r[5])}
                         for r in con.execute('PRAGMA table_info('+sql_identifier(name)+')')]
                keys=defaultdict(list)
                for index,_,target,local,remote,*_ in con.execute('PRAGMA foreign_key_list('+sql_identifier(name)+')'):
                    keys[index].append((target,local,remote))
                foreign_keys=[]
                for key in keys.values():
                    # Composite references require conjunction. Do not publish partial edges.
                    if len(key)!=1:
                        continue
                    target,local,remote=key[0]
                    if remote is None:
                        primary=[r[1] for r in con.execute('PRAGMA table_info('+sql_identifier(target)+')') if r[5]]
                        if len(primary)!=1:
                            continue
                        remote=primary[0]
                    foreign_keys.append({'from':local,'table':target,'to':remote})
                info={'columns':[c['name'] for c in columns],'column_details':columns,
                      'foreign_keys':foreign_keys}
                if content_key is not None:
                    from management.catalog.source_changes import row_fingerprints
                    key_columns=[i for i,c in enumerate(columns) if c['primary_key']]
                    projection=','.join(sql_identifier(c) for c in info['columns'])
                    info['content']=row_fingerprints(content_key,con.execute(
                        'SELECT '+projection+' FROM '+sql_identifier(name)),key_columns)
                    info['rows']=sum(info['content']['rows'].values())
                else:
                    info['rows']=con.execute('SELECT COUNT(*) FROM '+sql_identifier(name)).fetchone()[0]
                result[name]=info
            return {'tables':result}
        finally:con.close()
    def profile(self,table,column):
        snap=self.snapshot()
        if table not in snap['tables'] or column not in snap['tables'][table]['columns']:raise DomainError('字段不存在')
        con=self.connection()
        try:
            dtype=next(c['type'] for c in snap['tables'][table]['column_details'] if c['name']==column)
            from management.semantic.service import family
            count,nonnull=con.execute(f'SELECT COUNT(*),COUNT({sql_identifier(column)}) FROM {sql_identifier(table)}').fetchone()
            null_rate=(count-nonnull)/count if count else None
            result={'count':count,'non_null':nonnull,'null_rate':null_rate,'type':dtype,
                    'evidence_source':'sqlite-profile','contains_raw_values':False,
                    # Keep aliases readable by existing catalog consumers.
                    'row_count':count,'non_null_count':nonnull,'null_ratio':null_rate}
            if family(dtype)=='number':
                numeric,low,high=con.execute(f'SELECT COUNT(*),MIN({sql_identifier(column)}),MAX({sql_identifier(column)}) FROM {sql_identifier(table)} '
                                             f"WHERE typeof({sql_identifier(column)}) IN ('integer','real')").fetchone()
                result.update(min=low,max=high,numeric_ratio=numeric/nonnull if nonnull else None)
            elif family(dtype)=='text':
                low,high=con.execute(f'SELECT MIN(LENGTH({sql_identifier(column)})),MAX(LENGTH({sql_identifier(column)})) FROM {sql_identifier(table)}').fetchone()
                result.update(min_length=low,max_length=high)
            return result
        finally:con.close()


class FileSource:
    def __init__(self,path,kind):self.path,self.kind=Path(path),kind
    def snapshot(self):
        with self.path.open(encoding='utf-8-sig',newline='') as f:
            rows=list(csv.DictReader(f)) if self.kind=='csv' else json.load(f)
        if isinstance(rows,dict):rows=[rows]
        if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):raise DomainError('JSON源必须是对象或对象数组')
        columns=sorted({k for row in rows for k in row})
        details=[]
        for k in columns:
            vals=[r[k] for r in rows if r.get(k) is not None]
            typ='unknown'
            if vals:
                typ='boolean' if all(type(v)==bool for v in vals) else 'INTEGER' if all(type(v)==int for v in vals) else 'REAL' if all(type(v) in (int,float) for v in vals) else 'TEXT'
            details.append({'name':k,'type':typ,'nullable':len(vals)<len(rows)})
        return {'tables':{self.path.stem:{'columns':columns,'column_details':details,'rows':len(rows)}}}


class SourceRegistry:
    def __init__(self,store,data_root):
        self.store,self.root=store,Path(data_root).resolve()
        self.factories={'sqlite':SQLiteSource,'csv':lambda p:FileSource(p,'csv'),'json':lambda p:FileSource(p,'json')}
    def register_factory(self,kind,factory):self.factories[kind]=factory
    def resolve_path(self,path):
        target=(self.root/path).resolve()
        if not target.is_relative_to(self.root):raise DomainError('源文件必须位于MEDFABRIC_DATA_DIR内')
        if not target.is_file():raise DomainError('源文件不存在')
        return target
    def register(self,body,actor):
        kind=body.get('connector');sid=body.get('source_id','')
        if not sid or not sid.replace('-','').replace('_','').isalnum():raise DomainError('数据源ID只能包含字母、数字、连字符和下划线')
        if sid in ('his','lis','pacs','iot','emr','logical-workbench') or sid.startswith('doris-'):raise DomainError('该数据源 ID 已保留')
        if kind not in self.factories:raise DomainError('连接器未安装')
        path=self.resolve_path(body.get('path',''));self.factories[kind](path).snapshot()
        with self.store.atomic():
            if source_removed(self.store, sid):
                raise DomainError('该数据源编号已移除，请使用新的编号', 409)
            current = self.store.get('source', sid) or {}
            data = {'source_id':sid,'connector':kind,'path':str(path.relative_to(self.root)),
                    'name':body.get('name',sid)}
            if current.get('hidden_tables'):
                data['hidden_tables'] = current['hidden_tables']
            return self.store.save('source',sid,data,body.get('expected_version',0),actor,'登记本地数据源')
    def adapters(self):
        class FailedSource:
            def __init__(self,error):self.error=error
            def snapshot(self):raise DomainError(self.error)
        result={}
        for source in self.store.list('source'):
            if (source_removed(self.store, source['id']) or source['connector'] in ('doris','logical-workbench') or source.get('imaging_profile')
                    or source.get('managed_connector') or source.get('origin') or source.get('bundle_schema')):
                continue
            try:
                path=self.resolve_path(source['path'])
                if source['id']=='openalex' and source['connector']=='sqlite' and source['path']=='openalex.sqlite':
                    from management.catalog.openalex import OpenAlexSource
                    result[source['id']]=OpenAlexSource(path, hidden_tables(self.store, source['id']))
                elif source['connector']=='sqlite':
                    result[source['id']]=SQLiteSource(path,hidden_tables(self.store, source['id']),
                                                      selected_tables=source.get('selected_tables'))
                else:
                    result[source['id']]=self.factories[source['connector']](path)
            except (DomainError,KeyError) as exc:result[source['id']]=FailedSource(str(exc))
        return result
