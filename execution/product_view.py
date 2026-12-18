"""Authorized result metadata. Never include row values, filter values or credentials."""
from platform_core.resource_acl import current
from platform_core.safeguards import dependencies
from platform_core.storage import DomainError


def lineage(runtime,user,plan,delivery):
    scope=current(runtime)
    store=runtime.management.store
    objects=delivery['receipt'].get('catalog_versions')
    if not objects:
        _,objects=dependencies(runtime,plan)
    tables={}
    names={}
    for key,version in objects.items():
        if key.startswith(('design:', 'definition:')) or not scope.discoverable(user,key):
            continue
        obj=store.get('object',key,version)
        if not obj or obj['kind']!='field':
            continue
        names[key]=obj['table']+'.'+obj['name']
        sid=obj['source_id']
        source=store.get('source',sid) or {}
        table=store.get('object',obj['parent_id'],objects.get(obj['parent_id'])) or {}
        item=tables.setdefault(obj['parent_id'],dict(source=source.get('name') or sid,
            table=table.get('meaning') or table.get('name') or obj.get('table'),fields=[]))
        definition=store.get('field_definition',key,objects.get('definition:'+key)) or {}
        item['fields'].append(dict(name=obj['name'],label=definition.get('label'),version=version,
                                    unit=definition.get('unit')))
    receipt=delivery['receipt']
    links=[]
    grains=[]
    for node in plan.get('nodes',[]):
        if node.get('operation')!='view':
            continue
        view=runtime.execution.get_view(plan,node)
        metric=view.get('calculation') or {}
        kind=metric.get('kind')
        if kind in ('person_count','distinct_count','tuple_count'):
            keys=metric.get('keys') or [metric['field']]
            if all(k in names for k in keys):
                grains.append('按 '+'、'.join(names[k] for k in keys)+' 去重，空值不计')
        elif kind=='row_count':
            grains.append('统计全部关联匹配行，包含重复匹配' if view.get('joins') else '按记录行计数')
        for a,b in view.get('joins',[]):
            if all(scope.discoverable(user,k) for k in (a,b)):
                links.append(' ↔ '.join(store.require('object',k)['name'] for k in (a,b)))
    return dict(grains=grains,links=links,tables=list(tables.values()),task=receipt['run_id'],plan=plan['id'],
                version=plan['version'],mode=(receipt.get('data_read') or {}).get('mode'),
                steps=[n['operation'] for n in plan['nodes']])


def parquet(table):
    import duckdb
    import tempfile
    import base64
    from pathlib import Path
    from contextlib import closing
    columns=table['columns']
    if not columns or len(set(c.casefold() for c in columns))!=len(columns):
        raise DomainError('Parquet 需要唯一列名，请调整列名后再导出')
    names=['"'+c.replace('"','""')+'"' for c in columns]
    with tempfile.TemporaryDirectory() as directory, closing(duckdb.connect()) as con:
        dest=Path(directory)/'product.parquet'
        args=list(map(list,zip(*table['rows']))) if table['rows'] else [[] for _ in names]
        try:
            con.execute('CREATE TABLE product AS SELECT '+','.join('unnest(?) AS '+name for name in names),args)
            con.execute("COPY product TO ? (FORMAT PARQUET, COMPRESSION ZSTD)",[str(dest)])
        except duckdb.Error as exc:
            raise DomainError('当前列类型无法转换为 Parquet，请使用 JSON 下载') from exc
        return dict(parquet=base64.b64encode(dest.read_bytes()).decode('ascii'))


class FileQueue:
    """Short-lived download artifacts. Caller must reauthorize the exact projection on pickup."""
    def __init__(self):
        import threading
        self.lock=threading.RLock()
        self.items={}

    def convert(self, key, table, fmt, pending):
        import base64
        try:
            if fmt=='parquet':
                content=parquet(table)['parquet']
            else:
                from execution.result_workbook import result_workbook
                content=base64.b64encode(result_workbook(table,labels={})).decode('ascii')
            result=dict(status='ready',file=content)
        except Exception:
            result=dict(status='failed')
        with self.lock:
            if self.items.get(key) is pending:
                self.items[key].update(result)

    def request(self, runtime, user, flow, body, tasks):
        import threading
        from execution.delivery import digest
        from execution.result_downloads import read_download,quality_download
        from platform_core.storage import new_id
        run=body.get('run_id','')
        product=body.get('product','')
        did=body.get('delivery_id')
        fmt=body.get('format','parquet')
        if fmt not in ('parquet','xlsx') or not all(isinstance(s,str) and len(s)<150 for s in (run,product,did)):
            raise DomainError('请检查版本与格式')
        key=(user['id'],flow,did,product,run,fmt)
        op=body.get('action')
        if op not in ('prepare','status','pickup'):
            raise DomainError('未知导出操作')
        with self.lock:
            entry=self.items.get(key,{})
            if op=='status':
                return dict(status=entry.get('status','new'))
            if op=='pickup' and entry.get('status')!='ready':
                raise DomainError('文件尚未生成或已过期',409)
        with runtime.execution.lock,runtime.management.store.lock:
            delivery,table,_=read_download(runtime,flow,did,user)
            if product and not run:
                _,table,_=quality_download(runtime,flow,delivery,{},user,product)
        if run:
            from execution.analysis_flow import handle
            table=handle(runtime,user,flow,'export',dict(body,format='table',confirmed=True))
        signature=digest(table)
        with self.lock:
            if op=='pickup':
                if self.items.get(key) is not entry or entry['digest']!=signature:
                    raise DomainError('授权范围或版本变化，请重新生成',409)
                runtime.execution.store.save('table_export',new_id('EXPORT'),dict(delivery=did,product=product,run=run,format=fmt),0,user['id'],'领取完整文件')
                return dict(file=entry['file'])
            if self.items.get(key,{}).get('status')=='running':
                return dict(status='running')
            if len(self.items)>=12 and key not in self.items:
                raise DomainError('导出队列已满，请稍后重试',429)
            pending=dict(status='running',digest=signature)
            self.items[key]=pending
            def expire():
                with self.lock:
                    if self.items.get(key) is pending:
                        self.items.pop(key,None)
            timer=threading.Timer(900,expire)
            timer.daemon=True
            timer.start()
            tasks.add_task(self.convert,key,table,fmt,pending)
            return dict(status='running')
