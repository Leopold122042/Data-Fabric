"""Portable JSON table bundles for file-based sources."""
from collections import Counter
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


def discover_columns(rows, declared):
    """Discover fields present in records and retain declared columns as given."""
    names = {column.casefold() for column in declared}
    extra = set()
    for row in rows:
        if not isinstance(row, dict):
            raise DomainError('数据包的每条记录应为 JSON 对象')
        for column in row.keys() - declared:
            if column in extra:
                continue
            if not NAME.fullmatch(column) or column.casefold() in names:
                raise DomainError('数据记录出现无效或重复字段名')
            if len(names) >= 128:
                raise DomainError('数据包的每张表最多支持 128 个字段')
            extra.add(column)
            names.add(column.casefold())

    details = []
    for column in sorted(extra):
        values = [row[column] for row in rows if row.get(column) is not None]
        if values and all(type(value) is int and -(2**63) <= value < 2**63 for value in values):
            dtype = 'INTEGER'
        elif values and all(type(value) in (int, float) and abs(value) <= 1e100 and math.isfinite(value)
                            and (type(value) is float or abs(value) <= 2**53) for value in values):
            dtype = 'REAL'
        else:
            dtype = 'TEXT'
        details.append({'name': column, 'type': dtype, 'comment': '', 'unit': '',
                        'primary_key': False, 'inferred': True})
    return details


def observed_value(value, field):
    if field.get('inferred') and field['type'] == 'TEXT' and value is not None and not isinstance(value, str):
        try:
            return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        except (ValueError, RecursionError) as exc:
            raise DomainError('数据记录包含无法读取的 JSON 值') from exc
    return value_for(value, field['type'])


def _declared_fields(entry):
    fields = entry.get('columns') if isinstance(entry, dict) else None
    if not isinstance(fields, list) or not all(isinstance(field, dict) and isinstance(field.get('name'), str)
                                               for field in fields):
        return {}
    return {field['name']: (field.get('type'), field.get('unit') or '',
                           field.get('definition') or '', field.get('key', False)) for field in fields}


def _previous_fields(schema):
    return {field['name']: (field.get('type'), field.get('unit') or '',
                           field.get('comment') or '', field.get('primary_key', False))
            for field in schema.get('column_details', []) if not field.get('inferred')}


def _name_key(name):
    return name.casefold().replace('_', '')


def _unique_matches(candidates):
    counts = Counter(value for values in candidates.values() for value in values)
    return {key: values[0] for key, values in candidates.items() if len(values) == 1 and counts[values[0]] == 1}


def _field_renames(before, after):
    return _unique_matches({old: [new for new in after.keys() - before.keys() if before[old] == after[new]
                                  and (_name_key(old) == _name_key(new) or bool(before[old][2]))]
                            for old in before.keys() - after.keys()})


def reconcile_bundle(definitions, bindings, previous_schema, table_aliases, field_aliases):
    """Rebind an existing selection and repair stale references for unambiguous renames."""
    fields = {name: _declared_fields(entry) for name, entry in definitions.items()}
    previous = {alias: _previous_fields(previous_schema.get(alias, {})) for alias in bindings}
    unbound = definitions.keys() - set(bindings.values())
    table_candidates = {}
    for alias, old in bindings.items():
        if old in definitions or not previous[alias]:
            continue
        candidates = []
        for new in unbound:
            entry = definitions[new]
            if (not isinstance(entry, dict)
                    or (new in table_aliases and table_aliases[new] != alias)
                    or (entry.get('label', new) != previous_schema[alias].get('logical_label')
                        and _name_key(new) != _name_key(old) and table_aliases.get(new) != alias)):
                continue
            renames = _field_renames(previous[alias], fields[new])
            if {renames.get(name, name): spec for name, spec in previous[alias].items()} == fields[new]:
                candidates.append(new)
        table_candidates[alias] = candidates

    table_renames = {}
    for alias, new in _unique_matches(table_candidates).items():
        old = bindings[alias]
        table_renames[alias] = {'before': old, 'after': new}
        table_aliases[old] = alias
        bindings[alias] = new

    renamed_fields = {}
    aliases_by_key = {}
    for alias, name in bindings.items():
        if name not in definitions:
            continue
        renames = _field_renames(previous[alias], fields[name])
        if renames:
            renamed_fields[alias] = renames
        remembered = field_aliases.get(alias, {})
        # Earlier aliases follow the most recent rename, for sources that keep
        # updating rows written with the old keys.
        aliases = {old: renames.get(new, new) for old, new in remembered.items()} | renames
        aliases = {old: new for old, new in aliases.items() if old != new}
        if aliases:
            field_aliases[alias] = aliases
        aliases_by_key[name] = {old: new for old, new in aliases.items() if old not in fields[name] and new in fields[name]}

    for name, entry in definitions.items():
        if not isinstance(entry, dict):
            continue
        aliases = aliases_by_key.get(name, {})
        rows = entry.get('rows')
        if aliases and isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                for old in row.keys() & aliases.keys():
                    new = aliases[old]
                    if new in row:
                        if type(row[old]) is not type(row[new]) or row[old] != row[new]:
                            raise DomainError(f'数据包的表「{name}」同时包含字段「{old}」和「{new}」，且值不一致')
                        del row[old]
                    else:
                        row[new] = row.pop(old)
        foreign_keys = entry.get('foreign_keys')
        if isinstance(foreign_keys, list):
            for link in foreign_keys:
                if not isinstance(link, dict) or not all(isinstance(link.get(key), str) for key in ('from', 'table', 'to')):
                    continue
                if link['table'] not in definitions and link['table'] in table_aliases:
                    link['table'] = bindings[table_aliases[link['table']]]
                link['from'] = aliases.get(link['from'], link['from'])
                foreign_aliases = aliases_by_key.get(link['table'], {})
                link['to'] = foreign_aliases.get(link['to'], link['to'])
    return renamed_fields, table_renames


def read_bundle(payload, filename, *, prepare=None):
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
    if prepare:
        prepare(definitions)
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
        declared = set(columns)
        details.extend(discover_columns(rows, declared))
        columns = [field['name'] for field in details]
        types = [field['type'] for field in details]
        parsed = [[observed_value(row.get(field['name']), field) for field in details] for row in rows]
        title = label(entry.get('label'), 120, name) or name
        foreign_keys = entry.get('foreign_keys', [])
        if not isinstance(foreign_keys, list) or len(foreign_keys) > len(columns):
            raise DomainError('数据包的表关联格式不正确')
        for fk in foreign_keys:
            if (not isinstance(fk, dict) or set(fk) != {'from', 'table', 'to'}
                    or not all(isinstance(value, str) for value in fk.values()) or fk['from'] not in declared
                    or fk['table'] not in definitions):
                raise DomainError('数据包的表关联引用无效')
        tables[name] = (title, columns, types, parsed)
        metadata[name] = {'logical_label': title, 'column_details': details, 'foreign_keys': foreign_keys}
    for entry in metadata.values():
        for fk in entry['foreign_keys']:
            if not any(field['name'] == fk['to'] and not field.get('inferred')
                       for field in metadata[fk['table']]['column_details']):
                raise DomainError('数据包的表关联引用目标字段不存在')
    return tables, metadata
