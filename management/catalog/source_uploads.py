"""Materialize selected file tables as queryable, catalog-backed SQLite snapshots."""

import hashlib
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from external_sources import MAX_BYTES, SourceError, file_extension, parse_file
from management.catalog.sources import SQLiteSource, SourceUnavailable, sql_identifier
from management.store import DomainError
from platform_core.storage import now


SOURCE_ID = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,47}\Z')
_RESERVED_IDS = {'his', 'lis', 'pacs', 'iot', 'emr', 'openalex', 'connected-cloud'}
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


def _parsed_tables(filename, payload):
    if (not isinstance(filename, str) or not 1 <= len(filename) <= 255
            or '/' in filename or '\\' in filename or any(ord(c) < 32 for c in filename)):
        raise DomainError('请提供有效的上传文件名')
    if not payload:
        raise DomainError('上传文件为空')
    if len(payload) > MAX_BYTES:
        raise DomainError('文件超过 20 MB', 413)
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
    return tables


def inspect_upload(filename, payload):
    tables = _parsed_tables(filename, payload)
    return {'mode': 'query', 'tables': [
        {'name': key, 'label': label, 'rows': len(rows),
         'columns': [{'name': column, 'type': column_type} for column, column_type in zip(columns, types)]}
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


def publish_upload(catalog, filename, payload, *, source_id, name, tables, actor, origin=None):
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

    available = _parsed_tables(filename, payload)
    if not set(tables) <= available.keys():
        raise DomainError('文件中的表已变化，请重新预览后再发布', 409)
    digest = hashlib.sha256(normalized_id.encode('ascii')).hexdigest()[:16]
    prefix = normalized_id.replace('-', '_')[:24]
    physical_tables = {f'upload_{prefix}_{digest}_{index}': available[key]
                       for index, key in enumerate(tables, 1)}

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
        snapshot = _make_snapshot(path, physical_tables)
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
                      **({'origin':origin,'origin_digest':hashlib.sha256(payload).hexdigest(),
                          'origin_tables':dict(zip(physical_tables,tables))} if origin else {})}
            store.save('source', source_id, source, 0, actor, '发布导入的数据文件')
            catalog.ingest(source_id, snapshot)
            for table in catalog.objects(source_id=source_id, kind='table', status='active'):
                catalog.annotate(table['id'], {'meaning': physical_tables[table['table']][0],
                                              'expected_version': table['version']}, actor)
            catalog.record_scan(source_id, {'status': 'success', 'tables': snapshot['tables']})
        committed = True
    except (OSError, sqlite3.Error) as exc:
        raise DomainError('文件无法写入平台数据目录，请检查数据目录状态', 503) from exc
    except UnicodeError as exc:
        raise DomainError('文件包含无法保存的字段或文本，请检查文件编码') from exc
    finally:
        if path is not None and not committed:
            path.unlink(missing_ok=True)
    return {'id': source_id, 'status': 'ready', 'table_count': len(physical_tables)}

def refresh_public_query(catalog, source):
    """Read a published public file at its registered URL and keep its bound table schema."""
    from external_sources import SourceReadUnavailable, fetch, github_url

    source_id=source['id']
    try:
        origin=github_url(source['origin'])
        payload=fetch(origin)
    except SourceReadUnavailable as exc:
        raise SourceUnavailable(str(exc),source_id) from None
    except SourceError as exc:
        raise DomainError(str(exc),409) from None
    content_hash=hashlib.sha256(payload).hexdigest()
    store=catalog.store
    with store.atomic():
        current=store.require('source',source_id)
        if current['origin']!=origin:
            raise DomainError('公开文件地址已变化，请重新确认数据来源',409)
        if current.get('origin_digest')==content_hash and (catalog.sources.root/current['path']).is_file():
            return current
        filename=PurePosixPath(unquote(urlsplit(origin).path)).name
        tables=_parsed_tables(filename,payload)
        objects=catalog.objects(source_id=source_id,status='active')
        bound=current.get('origin_tables') or {}
        selected={}
        for table in (item for item in objects if item['kind']=='table'):
            alias=table['table']
            key=bound.get(alias)
            if not key:
                matching=[key for key,entry in tables.items() if entry[0]==table['meaning']]
                if len(matching)==1:
                    key=matching[0]
            if key not in tables:
                raise DomainError('公开文件的工作表或标题已变化，请重新接入',409)
            label,columns,types,rows=tables[key]
            declared={item['name']:item['structure']['type'] for item in objects if item.get('parent_id')==table['id']}
            if set(columns)!=set(declared) or any(rows and declared[column]!=kind for column,kind in zip(columns,types)):
                raise DomainError('公开文件的字段结构已变化，请重新接入',409)
            selected[alias]=(label,columns,[declared[column] for column in columns],rows)
        if not selected:
            raise DomainError('公开文件没有已发布的表',409)
        directory=catalog.sources.root/'connector-snapshots'
        directory.mkdir(mode=0o700,exist_ok=True)
        if directory.is_symlink():
            raise DomainError('快照目录不可用',503)
        fd,location=tempfile.mkstemp(prefix='source-',suffix='.sqlite',dir=directory)
        os.close(fd)
        path=Path(location)
        try:
            _make_snapshot(path,selected)
            return store.save('source',source_id,{**current,'origin_digest':content_hash,
                'origin_read_at':now(),'path':path.relative_to(catalog.sources.root).as_posix()},
                current['version'],'system','更新公开文件的最近成功副本')
        except BaseException:
            path.unlink(missing_ok=True)
            raise
