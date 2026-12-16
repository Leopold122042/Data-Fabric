"""UTF-8 bytes of current catalog definitions, excluding history and source files."""
import json


def table_sizes(store, objects, at=None):
    def size(row):
        payload = {k: v for k, v in row.items() if k not in {
            'id', 'version', 'environment', 'updated_at', 'updated_by', 'change_reason'}}
        return len(json.dumps(payload, ensure_ascii=False).encode('utf-8'))

    active = [o for o in objects if o.get('status') != 'deleted']
    totals = {o['id']: size(o) for o in active if o['kind'] == 'table'}
    owner = {key: key for key in totals}
    for obj in active:
        if obj['kind'] == 'field' and obj.get('parent_id') in totals:
            owner[obj['id']] = obj['parent_id']
            totals[obj['parent_id']] += size(obj)
    for kind, key in [('field_definition', 'field_id'), ('logical_table_design', 'id')]:
        for row in store.list(kind, at):
            table = owner.get(row.get(key))
            if table and row.get('status') != 'retired':
                totals[table] += size(row)
    # Attribute shared edges once, to the referencing table.
    for edge in store.list('relation', at):
        if (edge.get('source') in owner and edge.get('target') in owner
                and edge.get('status') not in ('deleted', 'retired', 'revoked', 'disabled')):
            totals[owner[edge['source']]] += size(edge)
    return totals
