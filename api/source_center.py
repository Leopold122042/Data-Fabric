"""Source inventory and bounded catalog onboarding for the admin workspace."""

import hashlib
import json
import re
import sqlite3
from collections import Counter
from ipaddress import ip_address
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import medsim
from external_sources import MAX_BYTES, SUPPORTED_FORMATS, SourceError, fetch, github_url
from management.catalog.sources import SQLiteSource
from platform_core.access import can_access_table, level_for, require_action, require_resource
from platform_core.storage import DomainError


def inventory(runtime, principal):
    catalog = runtime.management.catalog
    store = catalog.store
    full_scope = level_for(principal) == 4
    can_manage = full_scope and principal.get('role')=='platform'
    tables = Counter(obj['source_id'] for obj in catalog.objects(kind='table', status='active')
                     if can_access_table(principal, obj))
    records = {item['id']: item for item in store.list('source')}
    known = {item['id']: item['name'] for item in medsim.SOURCE_DEFS}
    doris = {item['id']: item for item in catalog.doris.statuses()} if catalog.doris and full_scope else {}
    openalex = runtime.openalex.status() if runtime.openalex else {}
    source_ids = set(tables)
    if full_scope:
        source_ids.update(known.keys() | records.keys() | doris.keys())
    if openalex:
        source_ids.add('openalex')
    items = []
    for source_id in source_ids:
        record = records.get(source_id, {})
        scan = store.get('scan', source_id) or {}
        name = record.get('name', known.get(source_id, source_id))
        scanned_at = scan.get('updated_at')
        connected = scan.get('status') == 'success'
        status = 'ready' if connected and tables[source_id] else 'pending'
        detail = '已登记，等待结构扫描' if not connected else '字段定义和使用范围在字段库维护'
        if scan.get('status') == 'failed':
            status, detail = 'failed', '扫描未通过，请检查来源文件或连接配置'
        imaging=None
        if record.get('imaging_profile'):
            kind='imaging'
            progress=runtime.imaging.view(source_id,source=record)
            status={'ready':'ready','partial':'partial','failed':'failed','running':'running','queued':'pending'}.get(progress['phase'],'pending')
            if progress['has_index'] and status=='failed':
                detail=progress['message']+' · 上次发布的索引仍可查询'
            else:
                detail=progress['message'] or '等待扫描'
            scanned_at=progress['last_success_at']
            if can_manage:
                imaging=progress
        elif record.get('managed_connector'):
            kind = record['managed_connector']
            state = store.get('connector_scan', source_id) or {}
            status = state.get('status', 'pending')
            scanned_at = state.get('last_success_at')
            detail = ('从原始数据库实时只读查询' if record['read_mode']=='live' else '查询时读取源端，暂不可用时按范围使用上一版')
            if status == 'failed':
                detail = '最近扫描失败，保留上次发布的目录'
                if can_manage and state.get('error'):
                    detail += ' · ' + state['error']
            elif status == 'empty':
                detail = '当前范围内没有已发布的表'
            if can_manage:
                detail += f' · 略过 {state["ignored_objects"]} 个不支持的对象' if state.get('ignored_objects') else ''
        elif source_id in known:
            kind = 'builtin'
        elif source_id == 'openalex':
            kind, name = 'openalex', 'OpenAlex 文献'
            scanned_at = openalex.get('last_success_at')
            status = 'ready' if scanned_at and tables[source_id] else 'pending'
            detail = '使用最近成功同步的快照' if scanned_at else '等待首次同步'
            if openalex.get('last_error'):
                status = 'failed'
                detail = '最近同步未成功，已同步的快照仍可用' if scanned_at else '最近同步未成功'
        elif source_id.startswith('doris-'):
            kind = 'doris'
            current = doris.get(source_id, {})
            name = current.get('name', name)
            if current.get('status') == 'connected' and tables[source_id]:
                status, detail = 'ready', '从 Doris 源端按需读取'
            elif current.get('last_error'):
                status, detail = 'failed', current['last_error']
            else:
                status, detail = 'pending', '等待服务端连接配置或首次扫描'
        elif source_id.startswith('cloud-'):
            kind, name = 'cloud', '云盘资源'
            status, detail = 'metadata', '已登记结构，读取取决于云盘会话和源端授权'
        elif record.get('upload_format'):
            kind = 'github' if str(record.get('origin', '')).startswith('https://') else 'upload'
            if kind=='github' and status=='ready':
                scanned_at=record.get('origin_read_at') or scanned_at
                detail='查询时读取公开文件，暂不可用时按范围使用上一版'
            if status == 'ready':
                detail = '使用导入时生成的文件快照'
        else:
            kind = 'local'
            if record.get('connector') in ('csv', 'json') and status == 'ready':
                status, detail = 'metadata', '旧版登记的文件结构，可用新入口导入文件快照供查询'
        if kind in ('local', 'upload', 'github') and status == 'ready' and record.get('path'):
            try:
                catalog.sources.resolve_path(record['path'])
            except (DomainError, ValueError, OSError):
                status, detail = 'failed', '找不到已登记的来源文件'
        items.append({'id':source_id, 'name':name, 'kind':kind, 'status':status,
                      'table_count':tables[source_id], 'last_scan':scanned_at, 'detail':detail,
                      **({'imaging':imaging} if imaging else {}),
                      **({'managed':True} if record.get('managed_connector') and can_manage else {})})
    return {'items': sorted(items, key=lambda item: (item['name'].casefold(), item['id'])),
            'openalex': {'configured': bool(openalex.get('key_configured')),
                         'last_success_at': openalex.get('last_success_at')},
            'doris': {'configured': bool(doris)},
            'can_create': principal.get('role') == 'platform', 'can_upload': principal.get('role') == 'platform',
            'can_manage_imaging':can_manage}


def _sqlite_snapshot(path):
    if path.suffix.casefold() not in {'.sqlite', '.sqlite3', '.db'}:
        raise DomainError('请选择 .sqlite、.sqlite3 或 .db 文件')
    try:
        snapshot = SQLiteSource(path).snapshot()
    except (OSError, sqlite3.Error):
        raise DomainError('无法读取 SQLite 文件，请核对文件格式及服务账号权限') from None
    tables = snapshot['tables']
    if not tables:
        raise DomainError('该文件没有可接入的表')
    columns = [{'name': name, 'columns': [{'name': col['name'], 'type': col['type']}
                                            for col in details['column_details']], 'rows': details['rows']}
               for name, details in tables.items()]
    revision = hashlib.sha256(json.dumps(
        [(table['name'], table['columns']) for table in columns], sort_keys=True).encode()).hexdigest()
    return {'tables': columns, 'mode': 'query', 'revision': revision}, snapshot


def _prepare(catalog, connector, path):
    if not isinstance(path, str) or not path.strip() or len(path) > 2048 or '\x00' in path:
        raise DomainError('请填写有效的文件路径或公开地址')
    from management.catalog.source_uploads import inspect_upload

    path = path.strip()
    origin = None
    if connector == 'github':
        try:
            origin = github_url(path)
            filename = PurePosixPath(unquote(urlsplit(origin).path)).name
            if filename.rsplit('.', 1)[-1].lower() not in SUPPORTED_FORMATS:
                raise DomainError('请提供具体的数据文件地址')
            payload = fetch(origin)
        except (SourceError, ValueError) as exc:
            raise DomainError(str(exc)) from None
    elif connector in ('sqlite', 'csv', 'json'):
        try:
            local = catalog.sources.resolve_path(path)
        except (ValueError, OSError):
            raise DomainError('无法访问该文件') from None
        if connector == 'sqlite':
            preview, snapshot = _sqlite_snapshot(local)
            return preview, {'snapshot':snapshot, 'path':local}
        if local.suffix.casefold() != '.' + connector:
            raise DomainError('文件扩展名与所选格式不一致')
        try:
            with local.open('rb') as handle:
                payload = handle.read(MAX_BYTES + 1)
        except OSError:
            raise DomainError('平台无法读取文件，请检查权限') from None
        filename = local.name
    else:
        raise DomainError('所选来源暂不支持此接入方式')
    preview = inspect_upload(filename, payload)
    preview['revision'] = hashlib.sha256(payload).hexdigest()
    return preview, {'filename':filename, 'payload':payload, 'origin':origin}


def _validated_publication(source_id, name, tables):
    if not isinstance(source_id, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,47}', source_id):
        raise DomainError('数据源编号使用 1 至 48 位字母、数字、下划线或连字符，首位为英文字母')
    if source_id.casefold() in {'his','lis','pacs','iot','emr','openalex','connected-cloud'} or (
            source_id.casefold().startswith(('doris-', 'cloud-'))):
        raise DomainError('该编号由内置数据源使用，请换一个编号')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise DomainError('请填写 1 至 100 字的数据源名称')
    if (not isinstance(tables, list) or not 1 <= len(tables) <= 100
            or any(not isinstance(table,str) or not 1 <= len(table) <= 256 for table in tables)
            or len(set(tables)) != len(tables)):
        raise DomainError('请选择要发布的 1 至 100 张表')
    return source_id, name.strip(), tables


def _publish(catalog, body, actor):
    source_id, name, selected = _validated_publication(body.get('source_id'), body.get('name'), body.get('tables'))
    connector = body.get('connector')
    preview, prepared = _prepare(catalog, connector, body.get('path'))
    if body.get('revision') != preview['revision']:
        raise DomainError('来源自预览后已变化，请重新检查并选表',409)
    if connector != 'sqlite':
        from management.catalog.source_uploads import publish_upload

        return publish_upload(catalog, **prepared, source_id=source_id, name=name, tables=selected, actor=actor)
    snapshot = prepared['snapshot']
    if not set(selected) <= snapshot['tables'].keys():
        raise DomainError('所选表已变化，请重新预览',409)
    store = catalog.store
    with store.atomic():
        if any(item['id'].casefold() == source_id.casefold() for item in store.list('source')):
            raise DomainError('该数据源编号已经存在',409)
        existing = {obj['table'].casefold() for obj in catalog.objects(kind='table', status='active')}
        conflicts = [name for name in selected if name.casefold() in existing]
        if conflicts:
            raise DomainError('目录已有同名表，请先在源数据库区分表名：'+'、'.join(conflicts),409)
        store.save('source',source_id, {'source_id':source_id,'name':name,'connector':'sqlite',
                   'path':str(prepared['path'].relative_to(catalog.sources.root)), 'selected_tables':selected},
                   0,actor,'登记只读 SQLite 数据源')
        scoped = {table: snapshot['tables'][table] for table in selected}
        catalog.ingest(source_id, {'tables':scoped})
        catalog.record_scan(source_id, {'status':'success','tables':scoped})
    return {'id':source_id,'status':'ready','table_count':len(selected)}


async def _payload(request):
    if request.headers.get('content-type','').split(';',1)[0].strip().lower() != 'application/octet-stream':
        raise DomainError('请使用文件上传控件提交数据')
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise DomainError('文件超过 20 MiB',413)
        data.extend(chunk)
    if not data:
        raise DomainError('上传文件为空')
    return bytes(data)


async def _json(request):
    try:
        value = await request.json()
    except ValueError:
        raise DomainError('请提交有效的连接配置') from None
    if not isinstance(value,dict):
        raise DomainError('请提交有效的连接配置')
    return value


def create_router(runtime, identity):
    router = APIRouter(prefix='/api/management/data-sources', tags=['数据源管理'])
    catalog = runtime.management.catalog

    def writer(request):
        principal = identity.principal(request)
        require_action(principal,'source.create')
        return principal['id']

    def imaging_writer(request):
        principal=identity.principal(request)
        require_action(principal,'source.create')
        if level_for(principal)!=4 or principal['role']!='platform':
            raise DomainError('请使用 4 级平台管理员账号管理影像目录',403)
        return principal['id']

    def connector_writer(request):
        principal = identity.principal(request)
        require_action(principal,'source.create')
        if level_for(principal) != 4 or principal['role'] != 'platform':
            raise DomainError('请使用 4 级平台管理员账号管理外部连接器',403)
        return principal['id']

    def local_connector_admin(request):
        try:
            return ip_address(request.client.host).is_loopback if request.client else False
        except ValueError:
            return False

    async def connector_body(request):
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise DomainError('请以 JSON 提交接入配置', 415)
        return await _json(request)

    @router.get('/connectors')
    def connector_options(request: Request):
        connector_writer(request)
        try:
            options = catalog.connected.options()
        except DomainError:
            options = []
        return {'items':options, 'local_access':local_connector_admin(request)}

    @router.post('/connectors/inspect')
    async def connector_inspect(request: Request):
        actor = connector_writer(request)
        return await run_in_threadpool(catalog.connected.inspect,await connector_body(request),actor,
                                       allow_local=local_connector_admin(request))

    @router.post('/connectors/publish')
    async def connector_publish(request: Request):
        actor = connector_writer(request)
        body = await connector_body(request)
        source_id, name, tables = _validated_publication(body.get('source_id'),body.get('name'),body.get('tables'))
        return await run_in_threadpool(catalog.connected.publish,body,actor,source_id,name,tables,
                                       allow_local=local_connector_admin(request))

    @router.post('/connectors/{source_id}/refresh')
    async def connector_refresh(source_id:str, request:Request):
        actor = connector_writer(request)
        return await run_in_threadpool(catalog.connected.refresh,source_id,actor)

    @router.post('/imaging/setup')
    def imaging_setup(request:Request):
        imaging_writer(request)
        from management.catalog.imaging import profiles
        return {'profiles':list(profiles().values()),'public_key':runtime.imaging.public_key()}

    @router.post('/imaging/test')
    async def imaging_test(request:Request):
        imaging_writer(request)
        return await run_in_threadpool(runtime.imaging.test,await _json(request))

    @router.post('/imaging/register')
    async def imaging_register(request:Request):
        actor=imaging_writer(request)
        return await run_in_threadpool(runtime.imaging.register,await _json(request),actor)

    @router.post('/imaging/{source_id}/scan')
    def imaging_scan(source_id:str,request:Request):
        actor=imaging_writer(request)
        return runtime.imaging.request_scan(source_id,actor,rescan=True)

    @router.post('/imaging/{source_id}/schedule')
    async def imaging_schedule(source_id:str,request:Request):
        actor=imaging_writer(request)
        from management.catalog.imaging import daily_time
        schedule=daily_time((await _json(request)).get('daily_time'))
        return runtime.imaging.request_scan(source_id,actor,schedule)

    @router.get('/imaging/{source_id}/formats')
    def imaging_formats(source_id:str,request:Request):
        imaging_writer(request)
        return runtime.imaging.formats(source_id)

    @router.get('/imaging/{source_id}/issues')
    def imaging_issues(source_id:str,request:Request,offset:int=Query(default=0,ge=0)):
        imaging_writer(request)
        return {'items':runtime.imaging.issues(source_id,offset)}

    @router.get('')
    def sources(request: Request):
        principal = identity.principal(request)
        require_resource(principal,'source')
        return JSONResponse(inventory(runtime, principal), headers={'Cache-Control':'no-store'})

    @router.post('/inspect')
    async def inspect(request: Request):
        writer(request)
        body = await _json(request)
        result, _ = await run_in_threadpool(_prepare,catalog,body.get('connector'),body.get('path'))
        return result

    @router.post('/publish')
    async def publish(request: Request):
        actor = writer(request)
        body = await _json(request)
        return await run_in_threadpool(_publish,catalog,body,actor)

    @router.post('/inspect-upload')
    async def inspect_upload_route(request:Request, filename:str=Query(max_length=255)):
        writer(request)
        from management.catalog.source_uploads import inspect_upload

        payload = await _payload(request)
        return await run_in_threadpool(inspect_upload,filename,payload)

    @router.post('/publish-upload')
    async def publish_upload_route(request:Request, filename:str=Query(max_length=255), source_id:str=Query(max_length=48),
                                   name:str=Query(max_length=100), table:list[str]=Query()):
        actor = writer(request)
        source_id, name, tables = _validated_publication(source_id,name,table)
        from management.catalog.source_uploads import publish_upload

        payload = await _payload(request)
        return await run_in_threadpool(publish_upload,catalog,filename,payload,source_id=source_id,
                                       name=name,tables=tables,actor=actor)
    return router
