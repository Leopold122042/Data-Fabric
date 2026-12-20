"""Reusable descriptions authored in the user workbench."""

from platform_core.access import require_object_scope
from platform_core.storage import DomainError, new_id


KIND = 'custom_service'


def text_value(body, key, label, maximum, *, optional=False):
    raw = body.get(key, '') if optional else body.get(key)
    if not isinstance(raw,str) or len(raw.strip()) > maximum or (not optional and not raw.strip()):
        raise DomainError(f'请填写{label}，最多 {maximum} 字')
    return raw.strip()


def save_query(store, body, principal):
    if not isinstance(body,dict):
        raise DomainError('请填写服务名称和查询语句')
    name = text_value(body,'name','服务名称',100)
    description = text_value(body,'description','查询语句',4000)
    service_id = body.get('id')
    version = 0
    if service_id is not None:
        if not isinstance(service_id,str) or not service_id or len(service_id)>100:
            raise DomainError('自定义服务编号无效')
        service = store.require(KIND,service_id)
        if service['owner'] != principal['id']:
            raise DomainError('只有创建者可以修改这项服务',403)
        version = body.get('expected_version')
        if type(version) is not int or version != service['version']:
            raise DomainError('服务说明已更新，请刷新后再修改',409)
    return store.save(KIND,service_id or new_id('CUSTOM'),dict(owner=principal['id'],
                      name=name,description=description),version,principal['id'],'保存查询语句')


def require_service_scope(store, service, principal):
    if service['owner'] != principal['id'] and not service.get('shared'):
        raise DomainError('当前账户无法使用这项自定义服务',403)
    if service.get('source_objects'):
        require_object_scope(principal,store,service['source_objects'])


def current_service(store, context, principal):
    service = store.get(KIND,context['id'])
    if context['version'] != (service or {}).get('version',0):
        raise DomainError('服务说明已更新，请重新准备运行方案',409)
    if context['trial']:
        if service and service['owner'] != principal['id']:
            raise DomainError('只有创建者可以修改这项服务',403)
    elif service:
        require_service_scope(store,service,principal)
    else:
        raise DomainError('自定义服务已不可用',409)
    return service


def service_card(store, service, principal):
    owner = service['owner']==principal['id']
    if not owner:
        try:
            require_service_scope(store,service,principal)
        except DomainError:
            return None
    shared=bool(service.get('shared'))
    return {key:service[key] for key in ('id','version','name','description')} | {
        'category':'自定义服务','custom_service':True,'editable':owner,'shared':shared,
        'status':'工作台共享' if shared else '仅自己可用',
    }
