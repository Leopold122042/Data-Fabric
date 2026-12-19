"""Materialize selected file tables as queryable, catalog-backed SQLite snapshots."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from time import time
from urllib.parse import quote, unquote, urlencode, urlsplit

from external_sources import MAX_BYTES, SourceError, file_extension, parse_file
from management.catalog.sources import SQLiteSource, SourceUnavailable, sql_identifier
from management.catalog.source_changes import (REVIEW, config_minutes,
    content_key, diff_tables, row_fingerprints)
from management.catalog.tabular_bundle import read_bundle, reconcile_bundle
from management.store import DomainError
from platform_core.storage import now


SOURCE_ID = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,47}\Z')
_RESERVED_IDS = {'his', 'lis', 'pacs', 'iot', 'emr', 'openalex', 'connected-cloud', 'logical-workbench'}
_IDENTIFIER = re.compile(
    r'(?:^|[_\W])(?:id|code|no|identifier|number|phone|mobile|zip|postcode)(?:$|[_\W])'
    r'|(?:ID|Id|Code|No|Phone|Number)$|编号|编码|代码|电话|手机|邮编|证件|账号',
    re.ASCII,
)
_INTEGER = re.compile(r'(?:0|-?[1-9][0-9]{0,18})\Z')
_DECIMAL = re.compile(r'-?(?:0|[1-9][0-9]*)\.[0-9]+\Z')


def _column_type(name, rows, index):
    if _IDENTIFIER.search(name) or _IDENTIFIER.search(name.casefold()):
        return 'TEXT'
    column_type = None
    integer_digits = 0
    for row in rows:
        value = row[index]
        if value in ('', None):
            continue
        if _INTEGER.fullmatch(value):
            if not -(2 ** 63) <= int(value) < 2 ** 63:
                return 'TEXT'
            integer_digits = max(integer_digits, len(value.lstrip('-')))
            if column_type is None:
                column_type = 'INTEGER'
        elif _DECIMAL.fullmatch(value) and len(value.lstrip('-').replace('.', '')) <= 15:
            column_type = 'REAL'
        else:
            return 'TEXT'
    if column_type == 'REAL' and integer_digits > 15:
        return 'TEXT'
    return column_type or 'TEXT'


FILE_GROUPS = {
    '文档': 'pdf docx txt md log'.split(),
    '影像': 'jpg jpeg png bmp tif tiff dcm nii'.split(),
    '音视频': 'wav flac mp3 mp4 mov avi'.split(),
    '半结构化': 'json jsonl ndjson xml yaml yml geojson'.split(),
    '结构化': 'csv tsv xlsx xls parquet h5 hdf5 nc'.split(),
}


def asset_group(fmt):
    return next((group for group, formats in FILE_GROUPS.items() if fmt in formats), '结构化')


def _parsed_tables(filename, payload):
    return _parse_tables(filename, payload)[0]


def _parse_tables(filename, payload, *, prepare_bundle=None):
    if (not isinstance(filename, str) or not 1 <= len(filename) <= 255
            or '/' in filename or '\\' in filename or any(ord(c) < 32 for c in filename)):
        raise DomainError('请提供有效的上传文件名')
    if not payload:
        raise DomainError('上传文件为空')
    if len(payload) > MAX_BYTES:
        raise DomainError('文件超过 20 MB', 413)
    fmt=file_extension(filename)
    if fmt in ('pdf','docx','md','log','jpg','jpeg','png','bmp','tif','tiff','dcm','nii',
               'wav','flac','mp3','mp4','mov','avi','xml','yaml','yml','geojson','h5','hdf5','nc'):
        try:
            from execution.materials import parse
            frame=parse(filename,payload)
            columns=list(frame.columns)
            if any(not c.strip() or len(c)>200 or any(ord(x)<32 for x in c) for c in columns) or len(set(c.casefold() for c in columns))!=len(columns):
                raise DomainError('解析后的列名重复或无效，请核对文件内容')
            rows=[[None if v is None else str(v) for v in row] for row in
                  frame.astype(object).where(frame.notna(),None).itertuples(index=False,name=None)]
            types=[_column_type(c,rows,i) for i,c in enumerate(columns)]
            return {'records':(filename,columns,types,rows)},{}
        except DomainError:raise
        except Exception as exc:raise DomainError('文件解析失败，请检查格式、加密状态和解析依赖') from exc
    bundle = read_bundle(payload, filename, prepare=prepare_bundle)
    if bundle is not None:
        return bundle
    try:
        parsed = parse_file(payload, filename, 'box')
    except SourceError as exc:
        raise DomainError(str(exc)) from None

    tables = {}
    file_format = file_extension(filename)
    for key, label, columns, _, rows in parsed:
        if any(len(column) > 200 or any(ord(c) < 32 for c in column) for column in columns):
            raise DomainError('列名最多 200 个字符且不能包含控制字符，请调整文件表头')
        types = [_column_type(column, rows, index) for index, column in enumerate(columns)]
        tables[key] = (label if file_format in {'xls', 'xlsx'} else filename, columns, types, rows)
    return tables, {}


def inspect_upload(filename, payload):
    tables, metadata = _parse_tables(filename, payload)
    return {'mode': 'query', 'tables': [
        {'name': key, 'label': label, 'rows': len(rows),
         'columns': metadata.get(key, {}).get('column_details') or
                    [{'name': column, 'type': column_type} for column, column_type in zip(columns, types)]}
        for key, (label, columns, types, rows) in tables.items()
    ]}


def _converted(value, column_type):
    if value is None or column_type == 'TEXT':
        return value
    if not value:
        return None
    return int(value) if column_type == 'INTEGER' else float(value)


def _make_snapshot(path, physical_tables):
    with closing(sqlite3.connect(path)) as connection, connection:
        for table, (_, columns, types, rows) in physical_tables.items():
            definition = ', '.join(f'{sql_identifier(column)} {kind}' for column, kind in zip(columns, types))
            connection.execute(f'CREATE TABLE {sql_identifier(table)} ({definition})')
            parameters = ', '.join('?' for _ in columns)
            values = (tuple(_converted(value, kind) for value, kind in zip(row, types)) for row in rows)
            connection.executemany(f'INSERT INTO {sql_identifier(table)} VALUES ({parameters})', values)
    return SQLiteSource(path).snapshot()


def table_snapshot(physical, metadata):
    items = {}
    for table, (label, columns, types, rows) in physical.items():
        info = metadata.get(table, {})
        items[table] = {'logical_label': label, 'columns': columns, 'rows': len(rows),
                        'column_details': info.get('column_details') or [
                            {'name': column, 'type': dtype} for column, dtype in zip(columns, types)],
                        'foreign_keys': info.get('foreign_keys', [])}
    return items


def mapped_metadata(metadata, names):
    return {alias: {**metadata[key], 'foreign_keys': [
        {**fk, 'table': names[fk['table']]} for fk in metadata[key].get('foreign_keys', [])
         if fk['table'] in names]} for key, alias in names.items() if key in metadata}


def observed_rows(catalog, snapshot, physical):
    key = content_key(catalog.store)
    return {table: {**info, 'content': row_fingerprints(
        key, physical[table][3],
        [i for i, field in enumerate(info['column_details']) if field.get('primary_key')])}
        for table, info in snapshot.items()}


def with_bundle_schema(snapshot, metadata):
    for table, info in snapshot['tables'].items():
        spec = metadata.get(table)
        if spec:
            info.update(logical_label=spec['logical_label'], foreign_keys=spec['foreign_keys'])
            for actual, declaration in zip(info['column_details'], spec['column_details']):
                actual.update(declaration)
    return snapshot


def define_bundle_fields(catalog, source_id, actor, *, public=False):
    from execution.security.output_policy import name_classification
    for field in catalog.objects(source_id=source_id, kind='field', status='active'):
        if field.get('classification') == '待确认':
            classification = name_classification(field['name']) or ('public' if public else 'sensitive')
            catalog.annotate(field['id'], {'classification': classification,
                'classification_basis': '公开数据包' if public else '本地数据包来源',
                'expected_version': field['version']}, actor)
        # Keep source comments as model context; do not approve raw names.


def publish_upload(catalog, filename, payload, *, source_id, name, tables, actor, origin=None,
                   refresh_minutes=None,keep_snapshot=False,server_path=None):
    if not isinstance(source_id, str) or not SOURCE_ID.fullmatch(source_id):
        raise DomainError('数据源编号使用 1 至 48 位字母、数字、下划线或连字符，首位为英文字母')
    normalized_id = source_id.casefold()
    if normalized_id in _RESERVED_IDS or normalized_id.startswith(('doris-', 'cloud-')):
        raise DomainError('该数据源 ID 已保留')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise DomainError('请填写 1 至 100 个字符的数据源名称')
    if (not isinstance(tables, list) or not 1 <= len(tables) <= 20
            or any(not isinstance(key, str) for key in tables) or len(set(tables)) != len(tables)):
        raise DomainError('请选择需要发布的表或工作表')

    available, metadata = _parse_tables(filename, payload)
    interval = config_minutes(15 if refresh_minutes is None else refresh_minutes) if origin else 0
    if not set(tables) <= available.keys():
        raise DomainError('文件中的表已变化，请重新预览后再发布', 409)
    digest = hashlib.sha256(normalized_id.encode('ascii')).hexdigest()[:16]
    prefix = normalized_id.replace('-', '_')[:24]
    names = {key: f'upload_{prefix}_{digest}_{index}' for index, key in enumerate(tables, 1)}
    physical_tables = {alias: available[key] for key, alias in names.items()}
    published_metadata = mapped_metadata(metadata, names)
    revision = hashlib.sha256(payload).hexdigest()

    root = catalog.sources.root
    directory = root / 'source-uploads'
    path = None
    committed = False
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or not directory.resolve().is_relative_to(root):
            raise DomainError('上传数据目录不可用', 503)
        descriptor, location = tempfile.mkstemp(prefix='source-', suffix='.sqlite', dir=directory)
        path = Path(location)
        os.close(descriptor)
        snapshot = with_bundle_schema(_make_snapshot(path, physical_tables), published_metadata)
        observed = observed_rows(catalog, table_snapshot(physical_tables, published_metadata), physical_tables)
        if (origin or server_path) and not keep_snapshot:
            from management.catalog.live_read import metadata_only
            metadata_only(path)
        snapshot['domain'] = '公开数据' if origin else '上传文件'

        store = catalog.store
        with store.atomic():
            if any(source['id'].casefold() == normalized_id for source in store.list('source')):
                raise DomainError('该数据源 ID 已登记，请使用新的 ID', 409)
            registered_tables = {table['table'].casefold() for table in catalog.objects(kind='table', status='active')}
            if physical_tables.keys() & registered_tables:
                raise DomainError('生成的数据表名已被占用，请使用新的数据源 ID', 409)

            source = {'source_id': source_id, 'connector': 'sqlite', 'name': name.strip(),
                      'path': path.relative_to(root).as_posix(), 'upload_format': file_extension(filename),
                      'bundle_schema': published_metadata,
                      **({'server_path':server_path,'server_tables':{alias:key for key,alias in names.items()},
                          'keep_snapshot':keep_snapshot} if server_path else {}),
                      **({'origin':origin,'keep_snapshot':keep_snapshot,'origin_digest':revision,'origin_read_at':now(),
                          'origin_tables':{alias:key for key,alias in names.items()},
                          'refresh_minutes':interval} if origin else {})}
            store.save('source', source_id, source, 0, actor, '发布导入的数据文件')
            catalog.ingest(source_id, snapshot)
            for table in catalog.objects(source_id=source_id, kind='table', status='active'):
                catalog.annotate(table['id'], {'meaning': physical_tables[table['table']][0],
                                              'expected_version': table['version']}, actor)
            if published_metadata:
                define_bundle_fields(catalog, source_id, actor, public=bool(origin))
            catalog.record_scan(source_id, {'status': 'success', 'tables': snapshot['tables']},
                                observed=observed, revision=revision, origin=origin)
        committed = True
    except (OSError, sqlite3.Error) as exc:
        raise DomainError('文件无法写入平台数据目录，请检查数据目录状态', 503) from exc
    except UnicodeError as exc:
        raise DomainError('文件包含无法保存的字段或文本，请检查文件编码') from exc
    finally:
        if path is not None and not committed:
            path.unlink(missing_ok=True)
    return {'id': source_id, 'status': 'ready', 'table_count': len(physical_tables)}

def _map_selected(catalog, current, available, metadata, bindings):
    bound = dict(bindings)
    if not bound:
        for table in catalog.objects(source_id=current['id'], kind='table', status='active'):
            matches = [key for key, entry in available.items() if entry[0] == table['meaning']]
            if len(matches) != 1:
                raise DomainError('当前源表名称无法与旧版登记对应，请检查文件选表范围', 409)
            bound[table['table']] = matches[0]
    visible = catalog.visible_source_tables(current['id'], bound)
    selected = {alias: available[key] for alias, key in visible.items() if key in available}
    mapped = mapped_metadata(metadata, {key: alias for alias, key in visible.items()})
    return selected, mapped, bound


def _unit_plan(changes, previous_targets, normalize):
    from copy import deepcopy

    targets = deepcopy(previous_targets)
    if not normalize:
        for item in changes:
            for field in item['fields']:
                if 'unit' in field['kinds']:
                    targets.get(item['table'], {}).pop(field['name'], None)
        return targets
    if not any(field['kinds'] == ['unit'] for item in changes for field in item['fields']):
        raise DomainError('当前变更没有可确认的单位换算')
    if any(item['kind'] == 'removed_table' or any(
            set(field['kinds']) - {'added', 'unit'} for field in item['fields']) for item in changes):
        raise DomainError('当前变更还包含字段删除、改型或定义调整，请核对并发布新结构')
    for item in changes:
        for field in item['fields']:
            if field['kinds'] == ['unit']:
                original = field['before']['unit']
                actual = field['after']['unit']
                from platform_core.units import factors
                factors(actual,original)
                if field['after']['type'].upper() != 'REAL':
                    raise DomainError(f'「{field["name"]}」暂无已登记的单位换算')
                targets.setdefault(item['table'], {})[field['name']] = original
    return targets


def _normalize_units(physical, metadata, targets):
    from copy import deepcopy

    tables = dict(physical)
    definitions = deepcopy(metadata)
    applied = []
    for table, rules in targets.items():
        if table not in tables or table not in definitions:
            continue
        label, columns, types, rows = tables[table]
        transformed = False
        for index, field in enumerate(definitions[table]['column_details']):
            target = rules.get(field['name'])
            actual = field.get('unit', '')
            if not target or target == actual:
                continue
            from platform_core.units import factors as conversion
            factors = conversion(actual, target)
            if types[index] != 'REAL':
                raise DomainError('单位换算要求实数列，请核对来源结构')
            if not transformed:
                rows = [list(row) for row in rows]
                transformed = True
            scale, offset = factors
            for row in rows:
                if row[index] not in ('', None):
                    row[index] = str(round(float(row[index]) * scale + offset, 12))
            field['unit'] = target
            applied.append({'table': table, 'field': field['name'], 'from': actual, 'to': target})
        if transformed:
            tables[table] = label, columns, types, rows
    return tables, definitions, applied


def _github_file_version(origin):
    """Resolve the last commit touching the selected file, when GitHub makes it available."""
    import httpx

    owner, repo, ref, file_path = unquote(urlsplit(origin).path).strip('/').split('/', 3)
    if re.fullmatch(r'[a-f0-9]{40}', ref):
        return origin, f'https://github.com/{owner}/{repo}/commit/{ref}'
    cache_key = int(time() // 5)
    endpoint = ('https://api.github.com/repos/'+quote(owner,safe='')+'/'+quote(repo,safe='')+'/commits?'
                +urlencode({'sha':ref, 'path':file_path, 'per_page':1, '_':cache_key}))
    records = []
    try:
        with httpx.Client(timeout=4, follow_redirects=False) as client:
            response = client.get(endpoint,
                                  headers={'Accept':'application/vnd.github+json','Cache-Control':'no-cache'})
            response.raise_for_status()
            records = response.json()
    except (httpx.HTTPError, ValueError):
        # The system client can use a different platform trust store or network path.
        curl = shutil.which('curl')
        if curl:
            try:
                process = subprocess.run([curl,'--fail','--silent','--max-time','6',endpoint],
                                         capture_output=True, check=True, timeout=7)
                records = json.loads(process.stdout)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
    sha = records[0].get('sha') if isinstance(records,list) and records and isinstance(records[0],dict) else ''
    if isinstance(sha, str) and re.fullmatch(r'[a-f0-9]{40}', sha):
        location = quote('/'.join((owner,repo,sha,file_path)),safe='/')
        return 'https://raw.githubusercontent.com/'+location, f'https://github.com/{owner}/{repo}/commit/{sha}'
    # A cache-key change keeps branch reads useful when the public commits API is rate-limited.
    return f'{origin}?t={cache_key}', None


def _sync_published_labels(catalog, source, scan, actor, *, commit=None):
    tables = scan.get('tables', {})
    changes = []
    for table in catalog.objects(source_id=source['id'], kind='table', status='active'):
        name = table['table']
        incoming = tables.get(name, {}).get('logical_label')
        if incoming and incoming != table.get('meaning'):
            catalog.annotate(table['id'], {'meaning':incoming, 'expected_version':table['version']}, actor)
            changes.append({'table':name, 'label':incoming, 'kind':'changed_table', 'fields':[],
                            'table_renamed':{'before':table.get('meaning') or name, 'after':incoming}})
    if not changes:
        return
    renames = {change['table']:change['table_renamed'] for change in changes}
    event = catalog.record_scan(source['id'], {'status':'success', 'tables':tables}, revision=source['origin_digest'],
                                origin=source['origin'], commit=commit, table_renames=renames)
    if not event:
        catalog.source_changes.add(source['id'], 'published', changes, source['origin_digest'],
                                   source['origin'], actor=actor, commit=commit)


def refresh_public_query(catalog, source, *, actor='system', for_scan=False, review=None, live_path=None):
    """Scan and publish a selected version of a registered public file."""
    from external_sources import SourceReadUnavailable, fetch, github_url

    source_id = source['id']
    if catalog.source_removed(source_id):
        raise DomainError('数据源已移除', 404)
    try:
        origin = github_url(source['origin'])
        location, commit = _github_file_version(origin) if for_scan or source.get('bundle_schema') else (origin, None)
        payload = fetch(location)
    except SourceReadUnavailable as exc:
        raise SourceUnavailable(str(exc), source_id) from None
    except SourceError as exc:
        raise DomainError(str(exc), 409) from None
    digest = hashlib.sha256(payload).hexdigest()
    store = catalog.store
    path = None
    try:
        with store.atomic():
            if catalog.source_removed(source_id):
                raise DomainError('数据源已移除', 404)
            current = store.require('source', source_id)
            if current['origin'] != origin:
                raise DomainError('公开文件地址已变化，请重新确认数据来源', 409)
            if current.get('origin_digest') not in (source.get('origin_digest'), digest):
                raise SourceUnavailable('另一轮扫描已发布更新的来源版本，请重新扫描', source_id)
            prior_review = store.get(REVIEW, source_id)
            published_scan = store.get('scan', source_id) or {}
            if review:
                if (not prior_review or prior_review['status'] != 'pending' or prior_review['digest'] != digest
                        or review.get('digest') != digest):
                    raise DomainError('待处理的来源版本已变化，请重新扫描后复核', 409)
            same_published = (current.get('origin_digest') == digest
                              and (catalog.sources.root/current['path']).is_file())
            awaiting_review = prior_review and prior_review['status'] == 'pending'
            if not review and same_published:
                if awaiting_review:
                    store.save(REVIEW, source_id, {**prior_review, 'status': 'reverted'},
                               prior_review['version'], actor, '来源恢复已发布版本')
                if for_scan:
                    _sync_published_labels(catalog, current, published_scan, actor, commit=commit)
                if live_path is None:return current

            bindings = dict(current.get('origin_tables') or {})
            aliases = dict(current.get('origin_table_aliases') or {})
            field_aliases = dict(current.get('origin_field_aliases') or {})
            renames, table_renames = {}, {}

            def prepare(definitions):
                nonlocal renames, table_renames
                renames, table_renames = reconcile_bundle(definitions, bindings, current.get('bundle_schema', {}),
                                                         aliases, field_aliases)

            filename = PurePosixPath(unquote(urlsplit(origin).path)).name
            available, metadata = _parse_tables(filename, payload, prepare_bundle=prepare)
            physical, mapped, bound = _map_selected(catalog, current, available, metadata, bindings)
            if live_path is not None:
                live_data=physical
                if same_published and current.get('unit_targets'):
                    live_data,_,_=_normalize_units(physical,mapped,current['unit_targets'])
                _make_snapshot(live_path,live_data)
                if same_published:return current
            renames = {alias: fields for alias, fields in renames.items() if alias in physical}
            table_renames = {alias: pair for alias, pair in table_renames.items() if alias in physical}
            raw = table_snapshot(physical, mapped)
            observed = observed_rows(catalog, raw, physical)
            changes = diff_tables(published_scan.get('tables', {}), raw)

            # Explicit normalization is supported for legacy reviews. Regular scans
            # use the source's latest types, units and values directly.
            targets, rules = {}, []
            if review and review.get('decision') == 'normalize':
                targets = _unit_plan(changes, current.get('unit_targets', {}), True)
                physical, mapped, rules = _normalize_units(physical, mapped, targets)

            directory = catalog.sources.root/'connector-snapshots'
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink():
                raise DomainError('快照目录不可用', 503)
            fd, location = tempfile.mkstemp(prefix='source-', suffix='.sqlite', dir=directory)
            os.close(fd)
            path = Path(location)
            snapshot = with_bundle_schema(_make_snapshot(path, physical), mapped)
            if not current.get('keep_snapshot'):
                from management.catalog.live_read import metadata_only
                metadata_only(path)
            snapshot['domain'] = '公开数据'
            snapshot['source_table_renames'] = table_renames
            published = store.save('source', source_id, {**current, 'origin_digest': digest,
                'origin_read_at': now(), 'path': path.relative_to(catalog.sources.root).as_posix(),
                'origin_tables': bound, 'origin_table_aliases': aliases, 'origin_field_aliases': field_aliases,
                'bundle_schema': mapped, 'unit_targets': targets},
                current['version'], actor, '发布来源的最新数据版本')
            catalog.ingest(source_id, snapshot, field_renames=renames, update_labels=True)
            if mapped:
                define_bundle_fields(catalog, source_id, actor, public=True)
            event = catalog.record_scan(source_id, {'status':'success', 'tables':snapshot['tables']},
                                        observed=observed, revision=digest, origin=origin, commit=commit,
                                        field_renames=renames, table_renames=table_renames)
            if awaiting_review:
                matching = prior_review['digest'] == digest
                state = 'resolved' if matching else 'superseded'
                store.save(REVIEW, source_id, {**prior_review, 'status': state},
                           prior_review['version'], actor, '发布来源后关闭旧版审核流程')
                if matching and not event and changes and not review:
                    catalog.source_changes.add(source_id, 'published', changes, digest, origin, actor=actor, commit=commit)
            if review:
                catalog.source_changes.add(source_id, 'reviewed', changes, digest, origin,
                                           actor=actor, rules=rules, commit=commit)
        return published
    except BaseException:
        if path is not None:
            path.unlink(missing_ok=True)
        raise
