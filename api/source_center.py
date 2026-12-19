"""Source inventory and bounded catalog onboarding for the admin workspace."""

import asyncio
import hashlib
import json
import logging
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
from management.catalog.service import SOURCE_SCOPE
from management.catalog.sources import SQLiteSource
from management.catalog.source_changes import REVIEW, config_minutes, content_key
from platform_core.access import can_access_table, level_for, require_action, require_resource
from platform_core.storage import DomainError


LOG = logging.getLogger(__name__)


def inventory(runtime, principal):
    catalog = runtime.management.catalog
    store = catalog.store
    full_scope = level_for(principal) == 5
    can_manage = full_scope and principal.get('role')=='platform'
    tables = Counter(obj['source_id'] for obj in catalog.objects(kind='table', status='active')
                     if can_access_table(principal, obj))
    scopes = {item['id']:item for item in store.list(SOURCE_SCOPE)}
    records = {item['id']: item for item in store.list('source')}
    known = {item['id']: item['name'] for item in medsim.SOURCE_DEFS}
    doris = {item['id']: item for item in catalog.doris.statuses()} if catalog.doris and full_scope else {}
    openalex = runtime.openalex.status() if runtime.openalex else {}
    source_ids = set(tables)
    if full_scope:
        source_ids.update(known.keys() | records.keys() | doris.keys() | scopes.keys()
                          | {item['id'] for item in store.list('external_registration')})
    if openalex:
        source_ids.add('openalex')
    items = []
    for source_id in source_ids:
        scope = scopes.get(source_id, {})
        if scope.get('removed'):
            continue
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
        elif record.get('directory_job'):
            kind = 'local'
            detail = '目录来源 · 在目录任务中查看文件清单、异常和版本'
        elif record.get('managed_connector'):
            kind = record['managed_connector']
            state = store.get('connector_scan', source_id) or {}
            status = state.get('status', 'pending')
            scanned_at = state.get('last_success_at')
            detail = ('实时从来源读取数据' if record['read_mode']=='live' else '查询时读取源端，暂不可用时按范围使用上一版')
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
        elif source_id == 'logical-workbench':
            kind = 'logical'
            status = 'ready' if tables[source_id] else 'empty'
            detail = '平台中发布的逻辑表' if tables[source_id] else '当前没有已发布的逻辑表'
        elif record.get('upload_format'):
            kind = 'github' if str(record.get('origin', '')).startswith('https://') else 'upload'
            if kind=='github':
                state = store.get('connector_scan', source_id) or {}
                pending = store.get(REVIEW, source_id) or {}
                scanned_at=state.get('last_success_at') or record.get('origin_read_at') or scanned_at
                detail='实时读取公开文件，按授权检查历史结果'
                if pending.get('status') == 'pending':
                    status, detail = 'partial', '来源有新版本待复核，保留已发布数据版本'
                elif state.get('status') == 'failed':
                    status, detail = 'failed', '最近扫描未完成，保留上次成功版本'
            elif status == 'ready':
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
        if (scope.get('hidden_tables') or record.get('hidden_tables')) and connected and not tables[source_id] and status != 'failed':
            status, detail = 'empty', '当前范围内没有已发布的表'
        from management.catalog.source_uploads import asset_group
        fmt=record.get('upload_format') or record.get('connector') or kind
        group='影像' if kind=='imaging' else asset_group(fmt)
        items.append({'id':source_id, 'name':name, 'kind':kind, 'status':status,
                      'asset_group':group,'file_format':record.get('upload_format'),
                      'table_count':tables[source_id], 'last_scan':scanned_at, 'detail':detail,
                      **({'can_scan':kind!='cloud' and source_id!='logical-workbench',
                          'can_remove_tables':bool(tables[source_id]),
                          'can_remove_source':True, 'version':scope.get('version', 0),
                          'can_configure_scan':bool(record.get('origin') or record.get('managed_connector')),
                          'refresh_minutes': record.get('refresh_minutes', record.get('refresh_hours', 0)*60)}
                         if can_manage else {}),
                      **({'imaging':imaging} if imaging else {}),
                      **({'managed':True} if record.get('managed_connector') and can_manage else {})})
    return {'items': sorted(items, key=lambda item: (item['name'].casefold(), item['id'])),
            'openalex': {'configured': bool(openalex.get('key_configured')) and not scopes.get('openalex', {}).get('removed'),
                         'last_success_at': openalex.get('last_success_at')},
            'doris': {'configured': any(not scopes.get(source_id, {}).get('removed') for source_id in doris)},
            'can_create': principal.get('role') == 'platform', 'can_upload': principal.get('role') == 'platform',
            'can_manage_imaging':can_manage, 'can_check_user_changes':can_manage}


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
    return preview, {'filename':filename, 'payload':payload, 'origin':origin, 'server_path':path if not origin else None}


def _validated_publication(source_id, name, tables):
    if not isinstance(source_id, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,47}', source_id):
        raise DomainError('数据源编号使用 1 至 48 位字母、数字、下划线或连字符，首位为英文字母')
    if source_id.casefold() in {'his','lis','pacs','iot','emr','openalex','connected-cloud','logical-workbench'} or (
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

        return publish_upload(catalog, **prepared, source_id=source_id, name=name, tables=selected, actor=actor,
                              refresh_minutes=body.get('refresh_minutes'),keep_snapshot=body.get('keep_snapshot') is True)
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
        audited = SQLiteSource(prepared['path'], selected_tables=selected).snapshot(content_key=content_key(store))
        scoped = {table: {key:value for key,value in item.items() if key!='content'}
                  for table,item in audited['tables'].items()}
        if set(scoped) != set(selected):
            raise DomainError('选中的源表在发布前发生变化，请重新扫描', 409)
        catalog.ingest(source_id, {'tables':scoped})
        catalog.record_scan(source_id, {'status':'success','tables':scoped}, observed=audited['tables'])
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
        if level_for(principal)!=5 or principal['role']!='platform':
            raise DomainError('请使用 5 级平台管理员账号管理影像目录',403)
        return principal['id']

    def connector_writer(request):
        principal = identity.principal(request)
        require_action(principal,'source.create')
        if level_for(principal) != 5 or principal['role'] != 'platform':
            raise DomainError('请使用 5 级平台管理员账号管理外部连接器',403)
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

    from management.catalog import directory_jobs as directories

    @router.get('/directories')
    def directory_list(request: Request):
        connector_writer(request)
        return {'items': directories.jobs(catalog)}

    @router.get('/directories/{sid}/files')
    def directory_files(sid: str, request: Request, offset: int = Query(0, ge=0), issues: bool = False):
        connector_writer(request)
        return directories.manifest(catalog, sid, offset, issues)

    @router.post('/directories')
    async def directory_create(request: Request):
        actor = connector_writer(request)
        return directories.create(catalog, await connector_body(request), actor)

    @router.post('/directories/{sid}/batch')
    async def directory_batch(sid: str, request: Request):
        connector_writer(request)
        if request.headers.get('content-type') != 'application/octet-stream':
            raise DomainError('请使用二进制文件批次', 415)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 129 * 1024**2:
                raise DomainError('上传批次过大', 413)
        size = int.from_bytes(data[:4], 'big')
        try:
            meta = json.loads(data[4:4+size])
            if not isinstance(meta, list) or any(not isinstance(r, list) or len(r)!=2 or
                   type(r[1])!=int or r[1]<0 for r in meta):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise DomainError('批次文件清单无效') from None
        return await run_in_threadpool(directories.upload, catalog, sid, meta, memoryview(data)[4+size:])

    @router.post('/directories/{sid}/{operation}')
    async def directory_operation(sid: str, operation: str, request: Request):
        actor = connector_writer(request)
        body = await connector_body(request)
        if operation == 'scan' and 'expected' in body:
            directories.complete_upload(catalog, sid, body['expected'])
        return await run_in_threadpool(directories.action, catalog, sid, operation, actor)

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

    def source_exists(source_id):
        if catalog.source_removed(source_id):
            raise DomainError('数据源已移除', 404)
        store = catalog.store
        registered = store.get('source', source_id)
        known = {item['id'] for item in medsim.SOURCE_DEFS}
        if (registered or source_id in known or store.get('external_registration', source_id)
                or (catalog.doris and source_id in catalog.doris.sources)
                or (source_id == 'openalex' and runtime.openalex and runtime.openalex.status())
                or store.get(SOURCE_SCOPE, source_id)
                or catalog.objects(source_id=source_id, kind='table', status='active')):
            return registered or {}
        raise DomainError('未找到该数据源', 404)

    @router.get('/{source_id}/tables')
    def source_tables(source_id: str, request: Request):
        connector_writer(request)
        source_exists(source_id)
        tables = catalog.objects(source_id=source_id, kind='table', status='active')
        items = [{'id':table['id'], 'name':table['name'], 'label':table.get('meaning') or table['name'],
                  'version':table['version']} for table in tables]
        return {'items':sorted(items, key=lambda item: (item['label'].casefold(), item['name']))}

    @router.delete('/{source_id}/tables/{table_id}')
    def remove_source_table(source_id: str, table_id: str, request: Request, body: dict):
        actor = connector_writer(request)
        source_exists(source_id)
        version = body.get('expected_version')
        if type(version) is not int or version < 1:
            raise DomainError('请刷新表清单后重试')
        return catalog.remove_source_table(source_id, table_id, version, actor)

    @router.delete('/{source_id}')
    def remove_source(source_id: str, request: Request, body: dict):
        actor = connector_writer(request)
        source_exists(source_id)
        version = body.get('expected_version')
        if type(version) is not int or version < 0:
            raise DomainError('请刷新数据源列表后重试')
        return catalog.remove_source(source_id, version, actor)

    def scan_source(source_id, actor):
        source = source_exists(source_id)
        if source.get('directory_job'):
            directories.action(catalog, source_id, 'scan', actor)
            return {'state':'queued'}
        if source.get('origin'):
            result = catalog.connected.refresh_public(source_id, actor)
            return {'state': 'review' if result.get('pending') else 'ready'}
        if source.get('managed_connector'):
            catalog.connected.refresh(source_id, actor)
            return {'state':'ready'}
        if source.get('imaging_profile'):
            runtime.imaging.request_scan(source_id, actor, rescan=True)
            return {'state':'queued'}
        if source_id == 'openalex':
            runtime.openalex.refresh()
            return {'state':'ready'}
        if source_id in catalog.doris.sources:
            catalog.doris.scan(catalog, catalog.doris.sources[source_id], audit=True)
            scan = catalog.store.get('scan', source_id) or {}
            if scan.get('status') != 'success':
                raise DomainError(scan.get('error') or '数据库扫描未完成', 503)
            return {'state':'ready'}
        if catalog.store.get('external_registration', source_id):
            raise DomainError('云盘需使用所属账户的有效云盘连接检查，目录中的历史登记仍可查看', 409)
        adapters = {**getattr(runtime.engine, 'adapters', {}), **catalog.sources.adapters()}
        adapter = adapters.get(source_id)
        if source.get('server_path'):
            import tempfile
            from pathlib import Path
            from management.catalog.live_read import materialize
            with tempfile.TemporaryDirectory() as temp:
                tables=catalog.visible_source_tables(source_id,source['server_tables'])
                live=materialize(catalog,source,tables,Path(temp),{})
                scan=SQLiteSource(live).snapshot(content_key=content_key(catalog.store))
                observed=scan['tables']
                tables={k:{a:b for a,b in v.items() if a!='content'} for k,v in observed.items()}
                catalog.record_scan(source_id,{'status':'success','tables':tables},observed=observed)
            return {'state':'ready'}
        if source.get('bundle_schema'):
            adapter = SQLiteSource(catalog.sources.resolve_path(source['path']), catalog.hidden_tables(source_id))
        if source_id in {'his','lis','pacs','iot'}:
            adapter = SQLiteSource(catalog.sources.root/(source_id+'.db'), catalog.hidden_tables(source_id))
        if adapter is None:
            raise DomainError('该来源暂不能通过这个入口扫描', 409)
        try:
            snapshot = (adapter.snapshot(content_key=content_key(catalog.store))
                        if isinstance(adapter, SQLiteSource) else adapter.snapshot())
            if source.get('bundle_schema'):
                from management.catalog.source_uploads import with_bundle_schema
                snapshot = with_bundle_schema(snapshot, source['bundle_schema'])
            observed = snapshot['tables']
            tables = {name: {key:value for key,value in item.items() if key!='content'}
                      for name,item in observed.items()}
            with catalog.store.atomic():
                catalog.ingest(source_id, {**snapshot, 'tables': tables})
                catalog.record_scan(source_id, {'status':'success','tables':tables}, observed=observed)
        except (DomainError, sqlite3.Error, OSError, ValueError):
            catalog.record_scan(source_id, {'status':'failed','error':'来源扫描未完成，保留上一次成功版本'})
            raise DomainError('来源扫描未完成，请检查文件、路径或连接。上次成功版本已保留。', 503) from None
        return {'state':'ready'}

    @router.post('/user-field-changes/check')
    async def check_user_field_changes(request: Request):
        actor = connector_writer(request)
        current = identity.principal(request)
        sources = inventory(runtime, current)['items']
        capacity = asyncio.Semaphore(3)

        async def scan(item):
            result = {'id':item['id'], 'name':item['name']}
            async with capacity:
                try:
                    if item['kind'] == 'cloud':
                        source_exists(item['id'])
                        registration = catalog.store.require('external_registration',item['id'])
                        tables = sorted(set(registration['table_ids']) - catalog.hidden_tables(item['id']))
                        answer = (await run_in_threadpool(runtime.external_governance.scan_registered,
                                                         registration, tables, actor) if tables else None)
                        if answer is None:
                            return {**result, 'state':'skipped',
                                    'error':'云盘需要来源账户的有效监测连接' if tables else '已无接入表'}
                        if answer['failed']:
                            return {**result, 'state':'failed', 'error':'部分云盘表无法读取，已保留上次数据'}
                        return {**result, 'state':'ready'}
                    if not item['can_scan']:
                        return {**result, 'state':'skipped', 'error':'逻辑表由上游来源更新'}
                    state = await run_in_threadpool(scan_source, item['id'], actor)
                    return {**result, **state}
                except DomainError as error:
                    return {**result, 'state':'failed', 'error':str(error)}
                except Exception as error:
                    LOG.warning('Source scan failed for %s (%s)', item['id'], type(error).__name__)
                    return {**result, 'state':'failed', 'error':'未能读取来源新版'}

        before = runtime.field_changes.notification_revision()
        results = await asyncio.gather(*(scan(item) for item in sources))
        comparison = await run_in_threadpool(runtime.field_changes.check_now)
        return {**comparison, 'results':results, 'new_alerts':runtime.field_changes.count_since(before)}

    @router.get('/{source_id}/changes')
    def changes(source_id: str, request: Request):
        connector_writer(request)
        source = source_exists(source_id)
        pending = catalog.store.get(REVIEW, source_id)
        active = pending if pending and pending['status']=='pending' else None
        can_normalize = False
        if active:
            from management.catalog.source_uploads import _unit_plan
            try:
                _unit_plan(active['changes'], source.get('unit_targets', {}), True)
                can_normalize = True
            except DomainError:
                pass
        return {'items': catalog.source_changes.history(source_id),
                'pending':active, 'can_normalize':can_normalize,
                'status': (catalog.store.get('connector_scan', source_id) or {}).get('status'),
                'refresh_minutes': source.get('refresh_minutes', source.get('refresh_hours', 0)*60)}

    @router.post('/{source_id}/scan')
    def source_scan(source_id: str, request: Request):
        actor = connector_writer(request)
        return scan_source(source_id, actor)

    @router.post('/{source_id}/scan-settings')
    def source_scan_settings(source_id: str, request: Request, body: dict):
        actor = connector_writer(request)
        if not (type(body.get('minutes')) is int):
            raise DomainError('请填写自动扫描间隔')
        interval = config_minutes(body['minutes'])
        with catalog.store.atomic():
            source = source_exists(source_id)
            if not (source.get('origin') or source.get('managed_connector')):
                raise DomainError('该来源使用自身登记的刷新调度')
            catalog.store.save('source', source_id, {**source,'refresh_minutes':interval}, source['version'],
                               actor, '修改自动扫描间隔')
        return {'refresh_minutes': interval}

    @router.post('/{source_id}/changes/review')
    def review_source_change(source_id: str, request: Request, body: dict):
        actor = connector_writer(request)
        source = source_exists(source_id)
        if not source.get('origin') or body.get('decision') not in ('normalize','publish'):
            raise DomainError('请选择可发布的来源版本和处理方法')
        result = catalog.connected.refresh_public(source_id, actor, review=body)
        return {'state':'published', 'version':result['version']}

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
        from management.catalog.source_uploads import FILE_GROUPS
        return JSONResponse(dict(inventory(runtime, principal),file_groups=FILE_GROUPS), headers={'Cache-Control':'no-store'})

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
