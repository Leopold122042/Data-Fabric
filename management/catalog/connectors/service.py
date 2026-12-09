"""Inspect, publish and refresh configured source connectors via one lifecycle."""

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import tempfile
from ipaddress import ip_address
from pathlib import Path
from errno import ECONNREFUSED, ECONNRESET, EHOSTUNREACH, ENETUNREACH, ETIMEDOUT

import httpx
from threading import Event, Lock, Thread
from time import time
from urllib.parse import urlsplit

from management.catalog.connectors.files import discover_files
from management.catalog.connectors.rest import discover_rest
from management.catalog.connectors.sql import DRIVERS, SQLSource
from management.catalog.service import SOURCE_SCOPE
from management.catalog.source_uploads import _make_snapshot, observed_rows, refresh_public_query
from management.catalog.source_changes import config_minutes, content_key
from management.catalog.sources import SourceUnavailable
from management.store import DomainError
from platform_core.storage import now


KINDS = {*DRIVERS, 's3', 'sftp', 'rest'}
NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,47}\Z')
PATH_PART = re.compile(r'[^/\\?#%\x00-\x1f]+\Z')
JSON_PATH = re.compile(r'[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\Z')
MANAGED = 'managed_connector'


HOST = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z')
SSH_FINGERPRINT = re.compile(r'SHA256:[A-Za-z0-9+/]{43}=?\Z')
MANAGEMENT_ADDRESSES = {ip_address('100.100.100.200'), ip_address('168.63.129.16')}


def loopback_host(host):
    if host.casefold() == 'localhost':
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    return (getattr(address, 'ipv4_mapped', None) or address).is_loopback


def validated_host(host, allow_local):
    try:
        ip_address(host)
    except ValueError:
        if not HOST.fullmatch(host) or '..' in host:
            raise DomainError('请填写有效的主机名或 IP 地址') from None
    if '%' in host:
        raise DomainError('主机地址不能包含网络区域标记')
    try:
        addresses = {ip_address(item[4][0]) for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError:
        raise DomainError('无法解析来源主机，请检查地址和网络', 503) from None
    for address in addresses:
        address = getattr(address, 'ipv4_mapped', None) or address
        if (address.is_unspecified or address.is_link_local or address.is_multicast or address.is_reserved
                or address in MANAGEMENT_ADDRESSES or address.is_loopback and not (allow_local and loopback_host(host))):
            raise DomainError('该地址属于受限网络范围。平台本机的服务请通过本机后台接入', 403)
    return host


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def asset_alias(source_id, asset):
    return 'src_' + re.sub('[^a-z0-9]', '_', source_id.casefold()) + '_' + fingerprint(asset)[:20]


def visible_assets(assets, source_id, hidden):
    return [asset for asset in assets if asset_alias(source_id, asset) not in hidden]


def field_text(value, key, label, *, limit=256, required=True, strip=True):
    raw = value.get(key, '')
    if not isinstance(raw, str) or len(raw) > limit or any(ord(char) < 32 for char in raw):
        raise DomainError(f'请填写有效的{label}')
    raw = raw.strip() if strip else raw
    if required and not raw:
        raise DomainError(f'请填写{label}')
    return raw


class ConnectedSources:
    def __init__(self, catalog, control_root):
        self.catalog = catalog
        self.store = catalog.store
        self.private = Path(control_root).resolve() / 'connector-credentials'
        self.signing_key = secrets.token_bytes(32)
        self.stop = Event()
        self.worker = None
        self._refresh_locks = {}
        self._lock = Lock()

    def endpoints(self):
        location = os.environ.get('MEDFABRIC_SOURCE_ENDPOINTS')
        if not location:
            return {}
        try:
            endpoints = json.loads(Path(location).read_text())
        except (ValueError, OSError):
            raise DomainError('服务端的数据源接入端点配置无法读取', 503) from None
        if not isinstance(endpoints, dict):
            raise DomainError('服务端的数据源接入端点配置格式无效', 503)
        return {key: value for key, value in endpoints.items() if NAME.fullmatch(key)
                and isinstance(value, dict) and value.get('kind') in KINDS}

    def options(self):
        return [{'id':key,'name':str(value.get('name', key)), 'kind':value['kind']}
                for key, value in sorted(self.endpoints().items())]

    def direct_endpoint(self, body, allow_local):
        if not isinstance(body, dict):
            raise DomainError('请填写接入端点')
        kind = field_text(body, 'kind', '来源类型', limit=16)
        if kind not in KINDS:
            raise DomainError('请选择支持的数据源类型')
        classification = field_text(body, 'classification', '数据分类', limit=16)
        if classification not in ('internal', 'sensitive', 'health'):
            raise DomainError('请选择数据分类')
        endpoint = {'kind':kind, 'classification':classification}
        if kind in ('rest', 's3'):
            url = field_text(body, 'url', '服务地址', limit=2048)
            try:
                parsed = urlsplit(url)
                host = parsed.hostname
                port = parsed.port
            except ValueError:
                raise DomainError('请填写有效的服务地址') from None
            if (not host or port == 0 or parsed.username is not None or parsed.query or parsed.fragment
                    or any(char.isspace() or char == '\\' for char in url) or '?' in url or '#' in url
                    or parsed.scheme != 'https' and not (parsed.scheme == 'http' and allow_local and loopback_host(host))):
                raise DomainError('请填写 HTTPS 服务地址。本机调试可使用回环地址的 HTTP 服务')
            if any(not PATH_PART.fullmatch(part) or part in ('.', '..') for part in parsed.path.strip('/').split('/') if part):
                raise DomainError('服务地址包含无效的路径段')
            validated_host(host, allow_local)
            endpoint['url'] = url.rstrip('/')
        else:
            host = field_text(body, 'host', '主机地址')
            tls = body.get('tls', True)
            if type(tls) is not bool or not tls and not (allow_local and loopback_host(host)):
                raise DomainError('请启用 TLS。本机调试可连接回环地址上的普通数据库服务')
            port = body.get('port')
            if type(port) is not int or not 1 <= port <= 65535:
                raise DomainError('请填写 1 至 65535 的端口号')
            endpoint.update(host=validated_host(host, allow_local), port=port, tls=tls)
            if kind == 'sftp':
                root = field_text(body, 'root', '远端根目录', limit=512)
                if not root.startswith('/') or any(not PATH_PART.fullmatch(part) or part in ('.','..')
                                                  for part in root.strip('/').split('/') if part):
                    raise DomainError('请填写有效的远端绝对目录')
                key = field_text(body, 'fingerprint', 'SFTP 主机 SHA256 指纹', limit=80)
                if not SSH_FINGERPRINT.fullmatch(key):
                    raise DomainError('请填写以 SHA256: 开头的 SFTP 主机指纹')
                endpoint.update(root=root, fingerprint=key.rstrip('='))
        return endpoint

    def config(self, body, *, allow_local=False):
        direct = body.get('direct')
        if direct is not None:
            if body.get('endpoint'):
                raise DomainError('请选择直接填写地址或使用已有端点')
            endpoint_id = None
            endpoint = self.direct_endpoint(direct, allow_local)
        else:
            endpoint_id = field_text(body, 'endpoint', '接入端点', limit=48)
            endpoint = self.endpoints().get(endpoint_id)
            if endpoint is None:
                raise DomainError('该接入端点尚未配置或已禁用', 403)
        kind = endpoint['kind']

        if kind in ('s3', 'rest'):
            target = urlsplit(endpoint.get('url', ''))
            if (not target.hostname or target.username is not None or target.query or target.fragment
                    or target.scheme != 'https' and (target.scheme != 'http' or not loopback_host(target.hostname))):
                raise DomainError('请在服务端配置有效的 HTTPS 接入端点', 503)
        elif not endpoint.get('host') or (endpoint.get('tls') is False and not loopback_host(endpoint['host'])):
            raise DomainError('该端点缺少主机配置或证书验证设置', 503)
        if kind == 'sftp' and (not str(endpoint.get('root', '')).startswith('/') or not endpoint.get('fingerprint')):
            raise DomainError('SFTP 端点需要配置远端目录和主机指纹', 503)

        config = {'kind':kind}
        if direct is None:
            config['endpoint'] = endpoint_id
        else:
            address = endpoint.get('host') or urlsplit(endpoint['url']).hostname
            config.update(direct=endpoint, local_direct=bool(allow_local and loopback_host(address)))
        config['scope'] = field_text(body, 'scope', 'Schema、目录前缀或接口路径', limit=512,
                                     required=kind in DRIVERS or kind == 'rest')
        if kind not in DRIVERS:
            segments = config['scope'].strip('/').split('/') if config['scope'].strip('/') else []
            if any(not PATH_PART.fullmatch(part) or part in ('.', '..') for part in segments):
                raise DomainError('目录或接口路径包含无效的路径段')
            config['scope'] = '/'.join(segments)
            if kind == 'rest' and (not config['scope'] or ':' in config['scope']):
                raise DomainError('请填写相对接口路径')
        if kind in DRIVERS or kind == 's3':
            config['database'] = field_text(body, 'database', '数据库、服务名或存储桶')
            if 'databases' in endpoint and config['database'] not in endpoint['databases']:
                raise DomainError('数据库或存储桶超出端点授权范围', 403)
        if 'scopes' in endpoint and not any(config['scope'] == scope or (
                kind in ('s3','sftp') and config['scope'].startswith(scope + '/')) for scope in endpoint['scopes']):
            raise DomainError('数据范围超出该端点的配置', 403)

        auth = body.get('auth') if kind == 'rest' else 'standard'
        if kind == 'rest' and auth not in ('none', 'bearer', 'basic', 'api_key'):
            raise DomainError('请选择接口鉴权方式')
        config['auth'] = auth
        config['username'] = field_text(body, 'username', '用户名或鉴权头', required=auth in ('standard', 'basic', 'api_key'))
        config['secret'] = field_text(body, 'secret', '密码或令牌', limit=4096, strip=False,
                                      required=kind in ('s3','sftp') or auth in ('bearer','basic','api_key'))
        allowed_headers = {header.casefold() for header in endpoint.get('api_key_headers', ['X-API-Key','API-Key'])}
        if auth == 'api_key' and (not re.fullmatch(r'[A-Za-z0-9-]+', config['username'])
                                  or config['username'].casefold() not in allowed_headers):
            raise DomainError('该 API Key 请求头未在接入端点中配置')
        if kind == 'rest':
            for key, label in [('records_path','记录所在路径'), ('cursor_path','下一页游标路径'), ('cursor_param','游标参数名')]:
                config[key] = field_text(body, key, label, required=False)
                if config[key] and not JSON_PATH.fullmatch(config[key]):
                    raise DomainError(f'{label}格式无效')
            if bool(config['cursor_path']) != bool(config['cursor_param']):
                raise DomainError('分页需要同时配置游标路径和参数名')
        identity = fingerprint({key:endpoint.get(key) for key in ('kind','host','port','url','root','ca_file','fingerprint','tls')})
        if body.get('endpoint_identity', identity) != identity:
            raise DomainError('接入端点已变化，请核对凭据并重新登记', 409)
        config['endpoint_identity'] = identity
        return endpoint, config

    def secret_file(self, source_id):
        if not NAME.fullmatch(source_id):
            raise DomainError('来源编号无效')
        return self.private / (source_id.casefold() + '.json')

    def credentials(self, source_id):
        try:
            path = self.secret_file(source_id)
            if path.is_symlink():
                raise OSError()
            stored = json.loads(path.read_text())
        except (OSError, ValueError):
            raise DomainError('来源凭据不可用，请检查服务端凭据目录', 503) from None
        return self.config(stored, allow_local=stored.get('local_direct') is True)

    def load(self, endpoint, config, selected=None, previous_columns=()):
        try:
            if config['kind'] in DRIVERS:
                return SQLSource(endpoint, config).discover(selected), None
            if config['kind'] == 'rest':
                physical, report = discover_rest(endpoint, config, previous_columns)
            else:
                physical, report = discover_files(endpoint, config, selected)
            tables = {name:{'columns':data[1], 'rows':len(data[3]), 'logical_label':data[0],
                            'column_details':[{'name':column, 'type':kind, 'nullable':True}
                                              for column, kind in zip(data[1], data[2])]}
                      for name, data in physical.items()}
            return {'tables':tables, **report}, physical
        except DomainError:
            raise
        except (httpx.TimeoutException, TimeoutError, ConnectionError):
            raise SourceUnavailable('来源连接失败或读取超时') from None
        except httpx.ConnectError as exc:
            if 'CERTIFICATE_VERIFY_FAILED' in str(exc):
                raise DomainError('来源证书校验失败，请核对 TLS 配置', 503) from None
            raise SourceUnavailable('来源连接失败，请检查网络与端点') from None
        except ImportError:
            raise DomainError('服务端尚未安装所选连接器的依赖', 503) from None
        except Exception as exc:
            if config['kind']=='s3':
                from botocore.exceptions import ClientError, ConnectionError as S3ConnectionError, HTTPClientError

                if isinstance(exc, ClientError):
                    status=exc.response.get('ResponseMetadata',{}).get('HTTPStatusCode',0)
                    if status in (401,403):
                        raise DomainError('对象存储拒绝读取，请核对凭据及权限',403) from None
                    if status==429 or status>=500:
                        raise SourceUnavailable('对象存储暂不可用') from None
                elif isinstance(exc,(S3ConnectionError,HTTPClientError)) and 'SSL' not in type(exc).__name__:
                    raise SourceUnavailable('对象存储连接失败或读取超时') from None
            if config['kind']=='sftp':
                import paramiko

                if isinstance(exc,paramiko.AuthenticationException) or isinstance(exc,PermissionError):
                    raise DomainError('SFTP 拒绝读取，请核对账号与目录权限',403) from None
                if (isinstance(exc,paramiko.ssh_exception.NoValidConnectionsError)
                        or getattr(exc,'errno',None) in (ECONNREFUSED,ECONNRESET,EHOSTUNREACH,ENETUNREACH,ETIMEDOUT)):
                    raise SourceUnavailable('SFTP 连接失败或读取超时') from None
            raise DomainError('来源连接或读取失败，请检查端点、凭据、读取权限和数据格式', 503) from None

    def revision(self, actor, config, discovered, physical):
        if config['kind'] == 'rest':
            discovered = {key: table['column_details'] for key, table in discovered['tables'].items()}
            physical = None
        message = fingerprint([actor, config, discovered, physical]).encode()
        return hmac.new(self.signing_key, message, hashlib.sha256).hexdigest()

    def inspect(self, body, actor, *, allow_local=False):
        endpoint, config = self.config(body, allow_local=allow_local)
        discovered, physical = self.load(endpoint, config)
        if not discovered['tables']:
            raise DomainError('在指定范围内没有发现可发布的数据表或支持的文件', 422)
        return {'mode':'query', 'revision':self.revision(actor, config, discovered, physical),
                'tables':[{'name':name,'label':table['logical_label'],'columns':table['column_details'],
                           'rows':table.get('rows')} for name, table in sorted(discovered['tables'].items())],
                'ignored_objects':discovered.get('ignored_objects', 0)}

    def publish(self, body, actor, source_id, name, selected, *, allow_local=False):
        endpoint, config = self.config(body, allow_local=allow_local)
        interval = body.get('refresh_hours', 24)
        if type(interval) is not int or not 0 <= interval <= 168:
            raise DomainError('刷新间隔使用 0 至 168 的整数小时，0 表示手动刷新')
        discovered, physical = self.load(endpoint, config)
        if body.get('revision') != self.revision(actor, config, discovered, physical):
            raise DomainError('数据或配置自预览后有变化，请重新预览', 409)
        if not set(selected) <= discovered['tables'].keys():
            raise DomainError('所选数据表已变化，请重新预览', 409)
        publish_all = body.get('publish_all', False)
        if type(publish_all) is not bool or (publish_all and set(selected) != discovered['tables'].keys()):
            raise DomainError('自动发布新增表时须先选择本次发现的全部数据表')
        audited = (SQLSource(endpoint, config).observe({name:discovered['tables'][name] for name in selected},
                                                       content_key(self.store)) if config['kind'] in DRIVERS else None)
        minutes = config_minutes(body['refresh_minutes']) if 'refresh_minutes' in body else interval * 60
        registration = {'source_id':source_id, 'name':name, MANAGED:config['kind'], 'selected_assets':selected,
                        'connector': 'managed_sql' if physical is None else 'sqlite', 'refresh_hours':interval,
                        'refresh_minutes':minutes,
                        'publish_all':publish_all,
                        'read_mode':'live' if physical is None else 'snapshot'}
        secret = self.secret_file(source_id)
        with self.store.atomic():
            if any(record['id'].casefold() == source_id.casefold() for record in self.store.list('source')):
                raise DomainError('该来源编号已经登记', 409)
            self.private.mkdir(parents=True, exist_ok=True, mode=0o700)
            old_fd = None
            try:
                old_fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(old_fd, 'w') as handle:
                    json.dump(config, handle, ensure_ascii=False)
                result = self.commit(registration, discovered, physical, endpoint, actor, audited=audited)
            except FileExistsError:
                raise DomainError('该来源编号已有凭据，请换一个编号', 409) from None
            except BaseException:
                if old_fd is not None:
                    secret.unlink(missing_ok=True)
                raise
        return result

    def commit(self, registration, discovered, physical, endpoint, actor, *, audited=None):
        source_id = registration['source_id']
        scope = self.store.get(SOURCE_SCOPE, source_id) or {}
        if scope.get('removed'):
            raise DomainError('数据源已移除', 404)
        stable = {asset:asset_alias(source_id, asset)
                  for asset in visible_assets(registration['selected_assets'], source_id, self.catalog.hidden_tables(source_id))
                  if asset in discovered['tables']}
        tables = {}
        for asset, alias in stable.items():
            entry = discovered['tables'][asset]
            tables[alias] = {**entry,'physical_name':entry.get('physical_name', asset),
                             'foreign_keys':[{**fk, 'table':stable[fk['table']]} for fk in entry.get('foreign_keys', [])
                                             if fk['table'] in stable]}
        file_path = None
        observed = {alias: {**tables[alias], 'content':audited[asset]['content'], 'rows':audited[asset]['rows']}
                    for asset, alias in stable.items()} if audited is not None else None
        try:
            if physical is not None:
                selected_data = {alias:physical[asset] for asset, alias in stable.items()}
                digest = fingerprint(selected_data)
                observed = observed_rows(self.catalog, tables, selected_data)
                if digest != registration.get('snapshot_digest'):
                    root = self.catalog.sources.root
                    directory = root / 'connector-snapshots'
                    directory.mkdir(exist_ok=True, mode=0o700)
                    if directory.is_symlink():
                        raise DomainError('快照目录不可用', 503)
                    fd, location = tempfile.mkstemp(prefix='source-', suffix='.sqlite', dir=directory)
                    os.close(fd)
                    file_path = Path(location)
                    _make_snapshot(file_path, selected_data)
                    registration = {**registration,'path':file_path.relative_to(root).as_posix(), 'snapshot_digest':digest}
            registration = {**registration, 'selected_tables':list(tables)}
            with self.store.atomic():
                current = self.store.get('source', source_id)
                current_scope = self.store.get(SOURCE_SCOPE, source_id) or {}
                if current_scope.get('removed'):
                    raise DomainError('数据源已移除', 404)
                if ((current or {}).get('version') != registration.get('version')
                        or current_scope.get('version') != scope.get('version')):
                    raise DomainError('来源配置已更新，请重新扫描', 409)
                if not current or any(current.get(key) != value for key, value in registration.items()):
                    self.store.save('source', source_id, registration, (current or {}).get('version', 0), actor, '保存接入来源及版本')
                self.catalog.ingest(source_id, {'tables':tables, 'domain': '外部数据'})
                self.define_fields(source_id, endpoint.get('classification', 'sensitive'), actor)
                self.catalog.record_scan(source_id, {'status':'success', 'tables':tables},
                                         observed=observed, revision=registration.get('snapshot_digest'))
                self.status(source_id, 'ready' if tables else 'empty', observed=now(),
                            extra={'ignored_objects':discovered.get('ignored_objects', 0)})
        except BaseException:
            if file_path is not None:
                file_path.unlink(missing_ok=True)
            raise
        return {'id':source_id, 'status':'ready' if tables else 'empty', 'table_count':len(tables)}

    def define_fields(self, source_id, classification, actor):
        from execution.security.output_policy import name_classification

        default = classification if classification in ('internal','public','sensitive','health') else 'sensitive'
        for field in self.catalog.objects(source_id=source_id, kind='field', status='active'):
            row = self.store.require('field_definition', field['id'])
            if field.get('classification') in (None, '待确认'):
                kind = name_classification(field['name']) or default
                self.catalog.annotate(field['id'], {'classification':kind, 'classification_basis':'数据源接入配置',
                                                     'expected_version':field['version']}, actor)
            if row['status'] == 'confirmed' or row.get('definition_origin') == 'admin':
                continue
            structure = field['structure']
            description = structure.get('comment') or f'来源字段 {field["name"]}，数据类型 {structure["type"]}。'
            self.store.save('field_definition', field['id'], {**row, 'label':field['name'],
                'definition':description, 'basis':'发布时扫描的源结构及字段说明', 'definition_origin':'connector',
                'status':'confirmed','confirmed_by':actor,'confirmed_at':now(),'confirmation_note':'自动登记来源字段定义'},
                row['version'], actor, '自动登记来源字段定义')

    def status(self, source_id, state, *, observed=None, error=None, extra=None):
        with self.store.atomic():
            if self.catalog.source_removed(source_id):
                return
            old = self.store.get('connector_scan', source_id)
            self.store.save('connector_scan', source_id, {'status':state, 'last_attempt':time(),
                'last_success_at':observed or (old or {}).get('last_success_at'), 'error':error,
                'ignored_objects':(extra or {}).get('ignored_objects', (old or {}).get('ignored_objects', 0))},
                (old or {}).get('version', 0), reason='更新连接器扫描状态')

    def refresh(self, source_id, actor, *, for_query=False):
        if self.catalog.source_removed(source_id):
            raise DomainError('数据源已移除', 404)
        registration = self.store.require('source', source_id)
        if not registration.get(MANAGED):
            raise DomainError('此来源未使用统一连接器', 404)
        with self._lock:
            lock = self._refresh_locks.setdefault(source_id, Lock())
        acquired=lock.acquire(timeout=8) if for_query else lock.acquire(blocking=False)
        if not acquired:
            if for_query:
                raise SourceUnavailable('来源正在刷新，本次等待超时',source_id)
            raise DomainError('该来源正在扫描，请稍后重试', 409)
        try:
            registration=self.store.require('source',source_id)
            if self.catalog.source_removed(source_id):
                raise DomainError('数据源已移除', 404)
            hidden = self.catalog.hidden_tables(source_id)
            endpoint, config = self.credentials(source_id)
            previous = (self.store.get('scan', source_id) or {}).get('tables', {})
            columns = next(iter(previous.values()), {}).get('column_details', ())
            selected = (None if registration.get('publish_all') and not for_query
                        else visible_assets(registration['selected_assets'], source_id, hidden))
            discovered, physical = self.load(endpoint, config, selected, columns)
            if for_query and not set(selected)<=discovered['tables'].keys():
                raise DomainError('源端已发布的表或文件发生变化，请重新扫描目录',409)
            if for_query:
                discovered={**discovered,'tables':{asset:discovered['tables'][asset] for asset in selected}}
            if selected is None:
                assets = sorted(visible_assets(discovered['tables'], source_id, hidden))
                if len(assets) > 100:
                    raise DomainError('自动发布的表数量超过 100 张，请缩小登记范围', 422)
                registration = {**registration, 'selected_assets':assets}
                discovered = {**discovered, 'tables':{asset:discovered['tables'][asset] for asset in assets}}
            audited = None
            if config['kind'] in DRIVERS:
                sql = SQLSource(endpoint, config)
                if for_query:
                    sql.verify_readable(discovered['tables'])
                else:
                    audited = sql.observe(discovered['tables'], content_key(self.store))
            published=self.commit(registration, discovered, physical, endpoint, actor, audited=audited)
            if for_query:
                return self.store.require('source',source_id)
            return published
        except DomainError as exc:
            with self.store.atomic():
                current = self.store.get('source', source_id)
                if current and current['version'] == registration['version']:
                    self.status(source_id, 'failed', error=str(exc))
            if isinstance(exc,SourceUnavailable):
                raise SourceUnavailable(str(exc),source_id) from None
            raise
        finally:
            lock.release()

    def sql(self, registration, table, fields):
        if table not in registration['selected_tables']:
            raise DomainError('该表不在已发布的数据源范围内', 403)
        endpoint, config = self.credentials(registration['source_id'])
        by_table = [item for item in self.catalog.objects(source_id=registration['source_id'], kind='table',status='active')
                    if item['table'] == table]
        if len(by_table) != 1 or any(field['parent_id'] != by_table[0]['id'] for field in fields):
            raise DomainError('数据表与所选字段的来源已变化', 409)
        return SQLSource(endpoint, config, by_table[0]['structure']['physical_name'])

    def start(self):
        def worker():
            while not self.stop.wait(60):
                try:
                    self.refresh_due()
                except Exception:
                    # The next cycle retries a transient store or filesystem error.
                    continue
        self.worker = Thread(target=worker, name='source-connectors', daemon=True)
        self.worker.start()

    def refresh_due(self):
        for registration in self.store.list('source'):
            if self.stop.is_set():
                break
            interval = registration.get('refresh_minutes', registration.get('refresh_hours', 0) * 60)
            if not registration.get(MANAGED) and not registration.get('origin'):
                continue
            if not interval or self.catalog.source_removed(registration['id']):
                continue
            source_id = registration['id']
            current = self.store.get('connector_scan', source_id) or {}
            if time() - current.get('last_attempt', 0) >= interval * 60:
                try:
                    if registration.get('origin'):
                        self.refresh_public(source_id, 'system')
                    else:
                        self.refresh(source_id, 'system')
                except DomainError:
                    continue
        active = {item.get('path') for item in self.store.list('source')}
        root = self.catalog.sources.root
        for item in (root / 'connector-snapshots').glob('source-*.sqlite'):
            if item.is_file() and time() - item.stat().st_mtime > 86400 and item.relative_to(root).as_posix() not in active:
                item.unlink(missing_ok=True)

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=2)

    def refresh_public(self, source_id, actor, *, review=None):
        with self._lock:
            lock = self._refresh_locks.setdefault(source_id, Lock())
        if not lock.acquire(blocking=False):
            raise DomainError('该来源正在扫描，请稍后重试', 409)
        try:
            source = self.store.require('source', source_id)
            try:
                result = refresh_public_query(self.catalog, source, actor=actor, for_scan=True, review=review)
            except DomainError as exc:
                self.status(source_id, 'failed', error=str(exc))
                raise
            self.status(source_id, 'review' if result.get('pending') else 'ready', observed=now())
            return result
        finally:
            lock.release()
