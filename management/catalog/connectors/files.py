"""Discover remote objects and prepare bounded, read-only tabular snapshots."""

import base64
import hashlib
import stat
from contextlib import contextmanager
from pathlib import PurePosixPath
from time import monotonic
from urllib.parse import unquote

from external_sources import MAX_BYTES, MAX_CELLS, MAX_ROWS, SUPPORTED_FORMATS, file_extension
from management.catalog.source_uploads import _column_type, _parsed_tables
from management.store import DomainError


MAX_OBJECTS = 1000
MAX_SCAN_BYTES = 80 * 1024 * 1024


@contextmanager
def s3_objects(endpoint, config):
    import boto3
    from botocore.config import Config

    client = boto3.client('s3', endpoint_url=endpoint['url'], region_name=endpoint.get('region', 'us-east-1'),
        aws_access_key_id=config['username'], aws_secret_access_key=config['secret'],
        verify=endpoint.get('ca_file', True),
        config=Config(connect_timeout=4, read_timeout=8, retries={'total_max_attempts': 1},
                      s3={'addressing_style': 'path'}))
    bucket = config['database']
    prefix = config['scope'].strip('/')
    prefix = prefix + '/' if prefix else ''

    def objects():
        for page in client.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get('Contents', []):
                key = obj['Key']
                if key.startswith(prefix) and not key.endswith('/'):
                    yield key[len(prefix):], obj['Size'], obj['ETag']

    def read(path, version):
        stream = client.get_object(Bucket=bucket, Key=prefix + path, IfMatch=version)['Body']
        try:
            return stream.read(MAX_BYTES + 1)
        finally:
            stream.close()
    try:
        yield objects(), read
    finally:
        client.close()


@contextmanager
def sftp_objects(endpoint, config):
    import paramiko

    class PinnedHost(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            actual = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
            if 'SHA256:' + actual != endpoint.get('fingerprint'):
                raise DomainError('SFTP 主机指纹与服务器配置不一致', 503)

    with paramiko.SSHClient() as client:
        client.set_missing_host_key_policy(PinnedHost())
        client.connect(endpoint['host'], port=endpoint.get('port', 22), username=config['username'],
                       password=config['secret'], allow_agent=False, look_for_keys=False,
                       timeout=5, banner_timeout=5, auth_timeout=5, channel_timeout=8)
        with client.open_sftp() as sftp:
            sftp.get_channel().settimeout(8)
            root = endpoint['root'].rstrip('/') + '/' + config['scope'].strip('/')
            root = sftp.normalize(root)
            base = sftp.normalize(endpoint['root'])
            if not PurePosixPath(root).is_relative_to(base):
                raise DomainError('目录不在配置的 SFTP 范围内', 403)

            def objects():
                pending = ['']
                directories = 0
                while pending:
                    parent = pending.pop()
                    directories += 1
                    if directories > MAX_OBJECTS:
                        raise DomainError('SFTP 子目录过多，请缩小范围')
                    for item in sftp.listdir_iter(root.rstrip('/') + '/' + parent, read_aheads=2):
                        if item.filename in ('.', '..') or '/' in item.filename:
                            continue
                        path = parent + item.filename
                        if stat.S_ISDIR(item.st_mode):
                            pending.append(path + '/')
                        if stat.S_ISREG(item.st_mode):
                            yield path, item.st_size, (item.st_size, item.st_mtime)

            def read(path, version):
                target = root.rstrip('/') + '/' + path
                actual = sftp.normalize(target)
                if actual != target or not PurePosixPath(actual).is_relative_to(root):
                    raise DomainError('SFTP 文件路径已变化，请重试', 409)
                with sftp.open(actual, 'rb') as handle:
                    info = handle.stat()
                    if (info.st_size, info.st_mtime) != version:
                        raise DomainError('SFTP 文件在扫描过程中已变化，请重试', 409)
                    result = handle.read(MAX_BYTES + 1)
                    info = handle.stat()
                    if (info.st_size, info.st_mtime) != version or len(result) != version[0]:
                        raise DomainError('SFTP 文件在扫描过程中已变化，请重试', 409)
                    return result
            yield objects(), read


def partition(path):
    pieces = PurePosixPath(path).parts[:-1]
    values = {}
    base = None
    for i, part in enumerate(pieces):
        if '=' in part:
            key, value = map(unquote, part.split('=', 1))
            if not key or not value or len(key) > 200 or any(ord(char) < 32 for char in key) or key in values:
                raise DomainError('Parquet 分区目录名称无效或重复')
            values[key] = value
            if base is None:
                base = '/'.join(pieces[:i]) or 'parquet'
        elif values:
            return None, {}
    return base, values


def discover_files(endpoint, config, selected=None):
    provider = s3_objects if endpoint['kind'] == 's3' else sftp_objects
    datasets = {}
    ignored = 0
    byte_count = row_count = cell_count = 0
    deadline = monotonic() + 45
    with provider(endpoint, config) as (objects, read):
        entries = []
        for entry in objects:
            entries.append(entry)
            if len(entries) > MAX_OBJECTS or monotonic() > deadline:
                raise DomainError('扫描超出对象数量或时间预算，请缩小目录或前缀', 422)
        for path, size, version in sorted(entries, key=lambda item: item[0]):
            if monotonic() > deadline:
                raise DomainError('扫描超出时间预算，请缩小目录或前缀', 422)
            filename = PurePosixPath(path).name
            if filename.startswith('._') or file_extension(path) not in SUPPORTED_FORMATS:
                ignored += 1
                continue
            base, values = partition(path) if file_extension(path) == 'parquet' else (None, {})
            if selected is not None and not any(
                    asset==f'{base} [Parquet 分区]' if base is not None else asset.startswith(path+' :: ')
                    for asset in selected):
                continue
            if size > MAX_BYTES or byte_count + size > MAX_SCAN_BYTES:
                raise DomainError('支持的文件超过单文件 20 MiB 或整次 80 MiB 的快照预算', 422)
            payload = read(path, version)
            byte_count += len(payload)
            for label, columns, _, rows in _parsed_tables(filename, payload).values():
                identifier = f'{base} [Parquet 分区]' if base is not None else f'{path} :: {label}'
                if selected is not None and identifier not in selected:
                    continue
                if len(identifier) > 256:
                    raise DomainError('文件及工作表路径过长，请缩短登记的前缀')
                if values:
                    if {c.casefold() for c in columns} & {key.casefold() for key in values}:
                        raise DomainError('Parquet 分区字段与文件字段重名，请调整登记范围')
                    columns = [*columns, *values]
                    rows = [row + list(values.values()) for row in rows]
                row_count += len(rows)
                cell_count += len(rows) * len(columns)
                if row_count > MAX_ROWS or cell_count > MAX_CELLS:
                    raise DomainError('扫描超过快照行数或单元格预算，请缩小文件范围', 422)
                if identifier in datasets:
                    old_columns, old_rows = datasets[identifier]
                    if base is None or old_columns != columns:
                        raise DomainError(f'{identifier} 的分区结构不一致，请核对字段及分区顺序', 409)
                    old_rows.extend(rows)
                else:
                    datasets[identifier] = (columns, rows)
    tables = {name: (name, columns, [_column_type(column, rows, index) for index, column in enumerate(columns)], rows)
              for name, (columns, rows) in datasets.items()}
    return tables, {'ignored_objects': ignored}
