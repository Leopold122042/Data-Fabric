"""Resource defaults, person-specific overrides, requests and decision history."""
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse
from platform_core import resource_acl as acl
from platform_core.access import level_for
from platform_core.storage import DomainError,new_id

TEMPLATE='resource_template'


def text(body,key,limit=300):
    value=body.get(key)
    if not isinstance(value,str) or not 1<=len(value.strip())<=limit:
        raise DomainError('请填写有效的名称、用途或处理说明')
    return value.strip()


def subset(values,allowed,empty=False):
    if not isinstance(values,list) or (not values and not empty) or not all(isinstance(x,str) and x in allowed for x in values):
        raise DomainError('请选择有效的资源与操作')
    return list(dict.fromkeys(values))


def expiry(days):
    if type(days)!=int or not 0<=days<=3650:raise DomainError('期限应在 0 至 3650 天之间')
    return (datetime.now(timezone.utc)+timedelta(days=days)).isoformat() if days else None


def public(r):
    return {**{k:v for k,v in r.items() if k!='baseline'},'expired':acl.expired(r)}


def create_router(runtime,identity):
    router=APIRouter()
    store=runtime.management.store
    @router.post('/api/portal/permissions/{action}')
    def route(action:str,request:Request,body:dict):
        who=identity.principal(request)
        uid=who['id']
        admin=level_for(who)==5 and who.get('role')=='platform'
        if action=='notice':
            requests=[q for q in store.list(acl.TEMP) if q['owner']==uid]
            if isinstance(body.get('flow'),str) and body['flow']:
                return {'requests':[{k:q.get(k) for k in ('id','version','status','expires','reply')}
                        for q in requests if q.get('flow')==body['flow']]}
            return {'level':level_for(who),'pending':sum(q['status']=='待审批' for q in requests),
                    'recent':sum(q['status']!='待审批' and datetime.fromisoformat(q['updated_at'])>
                        datetime.now(timezone.utc)-timedelta(days=1) for q in requests)}
        if not admin and action not in ('mine','apply','withdraw'):
            raise DomainError('仅五级管理员可进行此操作',403)
        with store.atomic():
            data=handle(action,body,who,uid,admin)
        return JSONResponse(data,headers={'Cache-Control':'no-store'})

    def handle(action,b,who,uid,admin):
        scope=acl.Scope(runtime)
        res=scope.resources
        accounts=runtime.account_store
        oid=b.get('id')
        if action in ('mine','center'):
            target=who
            if action=='center' and b.get('account'):
                target=accounts.account(text(b,'account',40),include_disabled=True)
                if not target:raise DomainError('账号不存在')
            rows=[]
            for key,v in res.items():
                rights=scope.rights(target,key)
                if action=='mine' and not scope.discoverable(who,key):continue
                item={k:v[k] for k in ('id','name','kind','parent','grade')}
                if action=='center':
                    item.update(review=v.get('review',False),reason=v.get('reason',''),
                         suggested={str(n):sorted(acl.default(n,v['grade'])) for n in range(1,6)})
                rows.append({**item,'rights':sorted(rights)})
            requests=[public(r) for r in store.list(acl.TEMP) if action=='center' or r['owner']==uid]
            rules=[public(r) for r in scope.rules.values() if not r.get('removed') and
                   (action=='center' or r['subject']=='user:'+uid and scope.discoverable(who,r['resource']))]
            if action=='mine' and b.get('picker') is not True:
                keep={k for q in requests for k in q.get('resources',[])+q.get('approved',[])}
                for row in rows:
                    if row['kind']=='field' and set(row['rights'])-{'discover'}:
                        keep.update([row['id'],row['parent']])
                rows=[r for r in rows if r['id'] in keep]
                rules=[r for r in rules if r['resource'] in keep and r.get('mode')=='allow' and not r['expired']]
            result=dict(resources=rows,requests=requests,rules=rules,actions=acl.ACTIONS,
                        level=level_for(who),templates={**acl.TEMPLATES,**{r['name']:r['actions'] for r in store.list(TEMPLATE)}})
            if action=='center':
                result['accounts']=[{**a,'id':a['username']} for a in accounts.list_accounts()]
                result['audit']=sorted([{'actor':r['updated_by'],'time':r['updated_at'],'event':r['change_reason'],
                    'id':r['id'],'kind':kind} for kind in (acl.POLICY,acl.TEMP,TEMPLATE) for r in store.list(kind)],
                    key=lambda x:x['time'],reverse=True)
            return result
        if action=='history':
            kind=b.get('kind')
            if kind not in (acl.POLICY,acl.TEMP,TEMPLATE):raise DomainError('未知记录')
            return {'items':[public(r) for r in store.history(kind,text(b,'id',120))]}
        if action=='template':
            name=text(b,'name',30)
            if name in acl.TEMPLATES:raise DomainError('请选择新的模板名称')
            actions=subset(b.get('actions'),acl.ACTIONS)
            store.save(TEMPLATE,new_id('TPL'),{'name':name,'actions':actions},0,uid,'新增权限模板 '+name)
            return {'ok':True}
        if action=='rule':
            rid=text(b,'resource',500)
            subject=text(b,'subject',80)
            mode=b.get('mode')
            if rid not in res or mode not in ('allow','deny','inherit'):raise DomainError('请选择资源和操作')
            if subject=='level:5' and mode=='allow':
                raise DomainError('五级默认按交付策略授权，仅支持明确禁止或恢复继承')
            if subject not in ('level:1','level:2','level:3','level:4','level:5'):
                account=accounts.account(subject[5:],include_disabled=True) if subject.startswith('user:') else None
                if not account or level_for(account)==5:raise DomainError('请选择一至四级账号')
            operations=subset(b.get('actions'),acl.ACTIONS,mode=='inherit')
            if mode=='allow' and 'discover' not in operations:raise DomainError('授权时需同时勾选资源发现')
            key=sha256((rid+'\0'+subject).encode()).hexdigest()
            old=scope.rules.get((rid,subject),{})
            if b.get('version',0)!=old.get('version',0) and not old.get('removed'):raise DomainError('权限已更新，请刷新',409)
            store.save(acl.POLICY,key,dict(resource=rid,subject=subject,actions=operations,mode=mode,
                removed=mode=='inherit',baseline=scope.baseline([rid]),expires=expiry(b.get('days',0)),reason=text(b,'reason')),
                old.get('version',0),uid,'调整资源权限 '+subject+' '+res[rid]['name'])
            return {'ok':True}
        if action=='apply':
            if admin:raise DomainError('五级管理员无需申请')
            training=None
            if b.get('training') is not None:
                from api.lung_training import resolve
                plan=resolve(runtime,who,text(b,'sid',160))[0]
                training=plan['access']['binding']
                if training!=b['training'] or not plan['needs']:
                    raise DomainError('授权或来源已变化，请刷新方案',409)
                groups={s['key']:s for s in plan['sources'] if s.get('resources')}
                selected=subset(b.get('groups',list(groups)),groups)
                requested={k for group in selected for k in groups[group]['resources']}
                fields={k:v for k,v in plan['needs'].items() if k in requested and k not in plan['access']['pending']}
                if not fields:
                    return {'id':plan['access']['pending'][next(iter(requested))],'pending':True}
                datasets=[dict(name=groups[group]['request_name'],fields=keys)
                          for group in selected if (keys:=[k for k in groups[group]['resources'] if k in fields])]
                b=dict(resources=list(fields),requested_fields=fields,days=b.get('days',7),
                       actions=sorted({a for ops in fields.values() for a in ops}),
                       reason='肺结节良恶性分类训练 · '+plan['source_name']+' · 病理标本与报告仅用于核验和提取标签，交付训练包，不交付病理原文。')
            ids=subset(b.get('resources'),res,True)
            if not all(scope.discoverable(who,k) for k in ids):raise DomainError('请选择可发现资源或按用途申请',403)
            actions=subset(b.get('actions'),acl.ACTIONS)
            if 'discover' not in actions or (set(actions)-acl.BASIC and 'overview' not in actions):
                raise DomainError('请同时申请资源发现和所需的数据总览权限')
            requested_fields=b.get('requested_fields')
            if requested_fields is not None:
                if not isinstance(requested_fields,dict) or set(requested_fields)!=set(ids):
                    raise DomainError('请核对申请字段')
                requested_fields={k:subset(v,actions) for k,v in requested_fields.items()}
                if (any(not acl.BASIC<=set(v) for v in requested_fields.values())
                    or {a for v in requested_fields.values() for a in v}!=set(actions)):
                    raise DomainError('请核对字段与权限的对应关系')
            days=b.get('days',7)
            expiry(days)
            flow=b.get('flow')
            if flow and (not isinstance(flow,str) or store.require('intake_flow',flow).get('created_by')!=uid):
                raise DomainError('该查询不属于当前账户',403)
            draft=b.get('draft','')
            if not isinstance(draft,str) or len(draft)>12000:raise DomainError('查询过长')
            # This is only a resume link. The draft endpoint rechecks scope and version.
            candidate=b.get('candidate')
            if candidate is not None:
                import re
                if (flow or draft or not isinstance(candidate,dict) or set(candidate)!={'id','version'}
                        or not isinstance(candidate['id'],str) or not re.fullmatch(r'CAND-[a-fA-F0-9]{24}',candidate['id'])
                        or type(candidate['version']) is not int or candidate['version']<1):
                    raise DomainError('请返回服务列表重新选择查询')
            if flow or candidate or training:
                for existing in store.list(acl.TEMP):
                    if (existing['owner']==uid and existing.get('training')==training and existing.get('flow')==flow and existing.get('candidate')==candidate and existing['status']=='待审批'
                            and existing.get('requested_fields')==requested_fields and set(existing['resources'])==set(ids) and set(existing['requested'])==set(actions)):
                        return {'id':existing['id'],'pending':True}
            obj=store.save(acl.TEMP,new_id('PERM'),dict(owner=uid,resources=ids,requested=actions,
                days=days,reason=text(b,'reason'),flow=flow,candidate=candidate,draft=draft,sql=b.get('sql') is True,
                status='待审批',baseline=scope.baseline(ids),**({'training':training,'datasets':datasets} if training else {}),**({'requested_fields':requested_fields} if requested_fields else {})),0,uid,'提交资源申请')
            return {'id':obj['id']}
        if action=='withdraw':
            r=store.require(acl.TEMP,text(b,'id',120))
            if r['owner']!=uid:raise DomainError('只能撤回自己的申请',403)
            if r['status']!='待审批':raise DomainError('申请状态已变化，请刷新查看',409)
            store.save(acl.TEMP,r['id'],{**r,'status':'已撤回'},r['version'],uid,'本人撤回申请')
            return {'status':'已撤回'}
        if action=='preview':
            from platform_core.grant_scope import review_context
            r=store.require(acl.TEMP,text(b,'id',120))
            if r['status']!='待审批' or b.get('version')!=r['version']:
                raise DomainError('审批状态已变化，请刷新',409)
            account=accounts.account(r['owner'])
            if not account:raise DomainError('申请账户已停用')
            return review_context(scope,r,account,b)
        if action in ('review','revoke'):
            r=store.require(acl.TEMP,text(b,'id',120))
            if b.get('version')!=r['version']:raise DomainError('状态已变化，请刷新',409)
            note=text(b,'reason')
            if action=='revoke':
                if r['status']!='已批准':raise DomainError('无有效授权')
                if b.get('remove'):
                    remove=set(subset(b['remove'],r['actions']))
                    if remove & acl.BASIC:raise DomainError('基础权限请整笔撤销')
                    fields={k:[a for a in r.get('granted_fields',{}).get(k,r['actions']) if a not in remove] for k in r['approved']}
                    ops=sorted({a for v in fields.values() for a in v})
                    r.update(actions=ops,granted_fields=fields)
                    if not set(ops)-acl.BASIC:r.update(status='已撤销')
                else:r.update(status='已撤销')
            else:
                if r['status']!='待审批':raise DomainError('申请已处理')
                if b.get('approve') is True:
                    if uid==r['owner']:raise DomainError('请由其他管理员审批本人的申请',403)
                    if not accounts.account(r['owner']):raise DomainError('申请账户已停用')
                    ids=subset(b.get('resources'),r['resources'] or res)
                    if not set(ids)<=res.keys():raise DomainError('资源已变化，请重新申请')
                    baseline=scope.baseline(ids)
                    if r['resources'] and any(r['baseline'].get(k)!=v for k,v in baseline.items()):
                        raise DomainError('资源结构或分级已变化，请重新申请',409)
                    ops=subset(b.get('actions'),acl.ACTIONS)
                    if 'discover' not in ops or (set(ops)-acl.BASIC and 'overview' not in ops):
                        raise DomainError('请同时保留资源发现和所需的数据总览权限')
                    from platform_core.grant_scope import context,allocation
                    grants=allocation(r,ids,ops,b)
                    if any('discover' not in v or (set(v)-acl.BASIC and 'overview' not in v) for v in grants.values()):
                        raise DomainError('每项资源均需保留发现和必要的总览权限')
                    ops=sorted({a for v in grants.values() for a in v})
                    extras={k:sorted(set(v)-set(r.get('requested_fields',{}).get(k,r['requested']))) for k,v in grants.items()}
                    extras={k:v for k,v in extras.items() if v}
                    if r.get('training'):
                        reg=store.require('source',r['training']['sid'])
                        if reg.get('directory_revision')!=r['training']['revision']:
                            raise DomainError('训练目录已更新，请拒绝旧申请并重新申请',409)
                        if extras:raise DomainError('训练专项只能批准本次申请范围')
                    options=context(store,r)
                    kind=b.get('scope',next(iter(options)))
                    if kind=='resource' and not b.get('scope') and (r.get('flow') or r.get('candidate')):
                        raise DomainError('请明确确认是否授权整个数据资源',409)
                    if not isinstance(kind,str) or kind not in options or ('binding' in b and b['binding']!=options[kind]):
                        raise DomainError('授权范围、查询结果或服务版本已变化，请刷新审批页',409)
                    r.update(status='已批准',scope=kind,binding=options[kind],approved=ids,actions=ops,granted_fields=grants,extra_actions=extras,expires=expiry(b.get('days',r['days'])),baseline=baseline)
                else:r.update(status='已拒绝')
            r.update(reply=note,approver=uid)
            store.save(acl.TEMP,r['id'],r,r['version'],uid,'资源申请'+r['status']+' '+r['owner'])
            return {'ok':True}
        raise DomainError('未知权限操作',404)
    return router
