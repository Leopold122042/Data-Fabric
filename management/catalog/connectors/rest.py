"""Same-endpoint REST collection snapshots with complete cursor pagination."""

import json
from time import monotonic

import httpx

from external_sources import MAX_CELLS, MAX_ROWS, records_table
from management.catalog.source_uploads import _column_type
from management.store import DomainError
from management.catalog.sources import SourceUnavailable


def json_path(document, path, default=None):
    for key in path.split('.') if path else ():
        if not isinstance(document, dict) or key not in document:
            return default
        document = document[key]
    return document


def discover_rest(endpoint, config, previous_columns=()):
    headers = {'Accept':'application/json'}
    auth = None
    if config.get('auth') == 'bearer':
        headers['Authorization'] = 'Bearer ' + config['secret']
    elif config.get('auth') == 'api_key':
        headers[config['username']] = config['secret']
    elif config.get('auth') == 'basic':
        auth = (config['username'], config['secret'])
    url = endpoint['url'].rstrip('/') + '/' + config['scope'].lstrip('/')
    records = []
    cursor = None
    seen = set()
    deadline = monotonic() + 45
    total_bytes = 0
    with httpx.Client(timeout=httpx.Timeout(8, connect=4), verify=endpoint.get('ca_file', True),
                      follow_redirects=False, trust_env=False, auth=auth, headers=headers) as client:
        for _ in range(100):
            params = {config['cursor_param']:cursor} if cursor is not None else {}
            with client.stream('GET', url, params=params) as response:
                if response.status_code in (401, 403):
                    raise DomainError('REST 来源拒绝读取，请核对凭据和接口授权', 403)
                if response.status_code == 429:
                    raise SourceUnavailable('REST 来源已限流，请稍后重试')
                if response.status_code >= 500:
                    raise SourceUnavailable(f'REST 来源暂不可用（HTTP {response.status_code}）')
                if not response.is_success:
                    raise DomainError(f'REST 来源返回 HTTP {response.status_code}，请核对接口配置', 503)
                payload = bytearray()
                for chunk in response.iter_bytes():
                    total_bytes += len(chunk)
                    if total_bytes > 20 * 1024 * 1024 or monotonic() > deadline:
                        raise DomainError('REST 响应超过本次扫描的大小或时间预算', 422)
                    payload.extend(chunk)
            try:
                document = json.loads(payload)
            except (UnicodeError, ValueError):
                raise DomainError('REST 接口未返回有效 JSON', 422) from None
            page = json_path(document, config.get('records_path', ''))
            if not isinstance(page, list) or any(not isinstance(record, dict) for record in page):
                raise DomainError('配置的记录路径未指向 JSON 对象数组', 422)
            records.extend(page)
            if len(records) > MAX_ROWS:
                raise DomainError('REST 记录超过 50000 行，请在源端限定集合范围', 422)
            cursor = json_path(document, config['cursor_path']) if config.get('cursor_path') else None
            if cursor is None or cursor == '':
                break
            if type(cursor) not in (int, str) or len(str(cursor)) > 4096 or cursor in seen:
                raise DomainError('REST 接口返回了无效或重复的分页游标', 422)
            seen.add(cursor)
        else:
            raise DomainError('REST 接口超过 100 页，请缩小集合范围', 422)
    if not records:
        if not previous_columns:
            raise DomainError('该接口当前没有记录可用来发现字段，请选择含结构样例的数据范围', 422)
        columns = [item['name'] for item in previous_columns]
        types = [item['type'] for item in previous_columns]
        return {'records': ('API 记录', columns, types, [])}, {}
    columns, rows = records_table(records)
    if len(columns) * len(rows) > MAX_CELLS:
        raise DomainError('REST 集合超过单次处理预算', 422)
    kinds = [_column_type(name, rows, i) for i, name in enumerate(columns)]
    return {'records': ('API 记录', columns, kinds, rows)}, {}
