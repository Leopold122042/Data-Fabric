"""Opt-in metadata bridge. Never copies cloud credentials, paths or data rows."""
import json
import re
from management.store import DomainError


def sync(catalog):
    with catalog.store.atomic():
        return _sync(catalog)


def _sync(catalog):
    import external_discovery as discovery
    changes=[]
    for registration in catalog.store.list('external_registration'):
        source_id = registration['id']
        if catalog.source_removed(source_id):
            continue
        published = set(registration['table_ids']) - catalog.hidden_tables(source_id)
        owner=registration['owner_hash']
        if not re.fullmatch(r'[a-f0-9]{64}',owner):
            continue
        path=discovery.DIRECTORY/(owner+'.json')
        with discovery.LOCK:
            records=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        tables={}
        for key in sorted(published):
            row=records.get(key)
            if row is None:continue
            columns=row.get('columns',[])
            types=row.get('types',[])
            tables[key]={'columns':columns,'column_details':[{'name':c,'type':types[i] if i<len(types) else 'unknown'} for i,c in enumerate(columns)]}
        if set(tables) != published:
            continue
        changes.extend(catalog.ingest(source_id,{'tables':tables,'domain':'外部数据'}))
        catalog.record_scan(source_id, {'status':'success','tables':tables})
        for obj in catalog.objects(source_id=source_id,status='active'):
            record=records.get(obj['table'])
            if record and obj['kind']=='table' and not obj.get('meaning'):
                catalog.annotate(obj['id'],{'meaning':record.get('name',obj['name']),'domain':'外部数据','expected_version':obj['version']},'external-metadata-sync')
    return changes


def publish(catalog, username, table_ids, actor):
    import external_discovery as discovery
    if not isinstance(table_ids,list) or not table_ids or any(not isinstance(x,str) for x in table_ids):
        raise DomainError('请至少选择一张已保存的来源表')
    with discovery.LOCK:
        records=discovery.read_registry(username)
    if any(key not in records for key in table_ids):raise DomainError('包含不属于当前云盘账户的来源表',403)
    owner=discovery.owner(username);sid='cloud-'+owner[:24]
    with catalog.store.atomic():
        if catalog.source_removed(sid):
            raise DomainError('该云盘数据源已从平台目录移除', 409)
        if set(table_ids) & catalog.hidden_tables(sid):
            raise DomainError('选中的表已从平台目录移除，请重新选择', 409)
        old=catalog.store.get('external_registration',sid)
        ids=list(dict.fromkeys((old or {}).get('table_ids',[])+table_ids))
        catalog.store.save('external_registration',sid,{'owner_hash':owner,'table_ids':ids},old['version'] if old else 0,actor,'确认将选中表结构纳入平台目录')
        changes=sync(catalog)
    return {'source_id':sid,'registered_tables':len(ids),'changes':changes,
            'message':'表结构已纳入平台目录，可用于概念映射、血缘和服务来源。未复制数据或授予查询权限。'}
