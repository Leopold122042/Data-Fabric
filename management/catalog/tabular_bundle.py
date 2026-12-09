"""Portable JSON table bundles for file-based sources."""
import json
import math
import re

from platform_core.storage import DomainError


FORMAT = 'data-fabric-tabular/v1'
NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,79}\Z')
TYPES = {'TEXT', 'INTEGER', 'REAL'}


def label(value, limit, default=''):
    if value is None:
        return default
    if not isinstance(value, str) or len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise DomainError('数据包的名称、单位或说明格式不正确')
    return value


def value_for(value, dtype):
    if value is None:
        return None
    if dtype == 'TEXT' and isinstance(value, str):
        return value
    if dtype == 'INTEGER' and type(value) is int and -(2**63) <= value < 2**63:
        return str(value)
    if dtype == 'REAL' and type(value) in (int, float) and abs(value) <= 1e100 and math.isfinite(value):
        return str(value)
    raise DomainError('数据包的字段值与其声明类型不一致')


def read_bundle(payload, filename):
    if not filename.lower().endswith('.json'):
        return None
    try:
        doc = json.loads(payload)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(doc, dict) or doc.get('format') != FORMAT:
        return None
    definitions = doc.get('tables')
    if not isinstance(definitions, dict) or not 1 <= len(definitions) <= 20:
        raise DomainError('数据包需声明 1 至 20 张表')
    tables, metadata = {}, {}
    for name, entry in definitions.items():
        if not NAME.fullmatch(name) or not isinstance(entry, dict):
            raise DomainError('请检查数据包的表编号')
        fields, rows = entry.get('columns'), entry.get('rows')
        if not isinstance(fields, list) or not 1 <= len(fields) <= 128 or not isinstance(rows, list):
            raise DomainError('每张表需声明字段和记录')
        columns, details = [], []
        for field in fields:
            if not isinstance(field, dict):
                raise DomainError('字段定义格式不正确')
            column, dtype = field.get('name'), field.get('type')
            if not isinstance(column, str) or not NAME.fullmatch(column) or column.casefold() in {col.casefold() for col in columns}:
                raise DomainError('数据包出现无效或重复字段名')
            if not isinstance(dtype, str) or dtype not in TYPES or type(field.get('key', False)) is not bool:
                raise DomainError('请声明支持的字段类型和主键标记')
            columns.append(column)
            details.append({'name': column, 'type': dtype, 'comment': label(field.get('definition'), 400),
                            'unit': label(field.get('unit'), 40), 'primary_key': field.get('key', False)})
        parsed = []
        types = [field['type'] for field in details]
        for row in rows:
            if not isinstance(row, dict) or not row.keys() <= set(columns):
                raise DomainError('数据记录出现未登记字段')
            parsed.append([value_for(row.get(col), dtype) for col, dtype in zip(columns, types)])
        title = label(entry.get('label'), 120, name) or name
        foreign_keys = entry.get('foreign_keys', [])
        if not isinstance(foreign_keys, list) or len(foreign_keys) > len(columns):
            raise DomainError('数据包的表关联格式不正确')
        for fk in foreign_keys:
            if (not isinstance(fk, dict) or set(fk) != {'from', 'table', 'to'}
                    or not all(isinstance(value, str) for value in fk.values()) or fk['from'] not in columns
                    or fk['table'] not in definitions):
                raise DomainError('数据包的表关联引用无效')
        tables[name] = (title, columns, types, parsed)
        metadata[name] = {'logical_label': title, 'column_details': details, 'foreign_keys': foreign_keys}
    for entry in metadata.values():
        for fk in entry['foreign_keys']:
            if fk['to'] not in tables[fk['table']][1]:
                raise DomainError('数据包的表关联引用目标字段不存在')
    return tables, metadata
