"""Grading administration, signed-delivery references and scoped data capabilities."""
from datetime import datetime,timedelta,timezone
import hashlib
import os
import secrets
import re
from urllib.parse import urlsplit

from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse

from execution import research
from execution.result_downloads import read_active_delivery, download_permissions, file_output_allowed, read_download
from execution.security.control import timestamp
from management.catalog import products, grading
from platform_core.access import level_for,require_action,project_result
from platform_core.storage import DomainError,new_id

TOKEN='dataset_capability'
REQUEST='restricted_access_request'


def reply(data):
    return JSONResponse(data,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


def metadata(r):
    return {k:r.get(k) for k in ('id','owner','mode','level','expires','remaining','revoked','project','updated_at')}


def current(runtime,who,flow_id,delivery_id):
    require_action(who,'delivery.read')
    if not isinstance(flow_id,str) or not isinstance(delivery_id,str):
        raise DomainError('缺少交付引用')
    flow=runtime.management.store.require('intake_flow',flow_id)
    if flow.get('created_by')!=who['id']:
        raise DomainError('只能使用本人发起的查询',403)
    plan,d,g=read_active_delivery(runtime,flow,delivery_id,who,controlled=True)
    from platform_core.resource_acl import plan_rights
    return plan,d,{**grading.decide(runtime,plan),'rights':plan_rights(runtime,who,plan)}


def issue(runtime,who,b):
    store=runtime.execution.store
    mode=b.get('mode')
    project=b.get('project')
    if mode in ('compute','model'):
        info=research.handle(runtime,who,'open',{'id':project})
        if mode=='model' and 'regression' not in info['methods']:
            raise DomainError('项目缺少可用于回归的数值字段')
        ref=store.require(research.KIND,project)
        flow,delivery=ref['flow'],ref['delivery']
    elif mode in ('read','qr'):
        project=None
        flow,delivery=b.get('flow'),b.get('delivery')
    else:
        raise DomainError('无效的令牌类型')
    plan,d,grade=current(runtime,who,flow,delivery)
    if mode=='model':
        from platform_core.safeguards import channel
        channel(runtime,plan,'model')
    if ('qr' if mode=='qr' else 'token') not in grade['rights']:raise DomainError('请申请对应的交付权限',403)
    grading.permit(runtime,plan,'qr' if mode=='qr' else 'token',who)
    from platform_core.resource_acl import verified_admin
    if grade['level']>=5 or (mode=='read' and grade['level']>2 and plan.get('output_mode')!='aggregate' and not verified_admin(runtime,who)):
        raise DomainError('当前交付不允许签发此类令牌',403)
    mins=b.get('minutes',15)
    calls=b.get('calls',1)
    if type(mins)!=int or type(calls)!=int or not 1<=mins<=1440 or not 1<=calls<=100:
        raise DomainError('有效期为 1 至 1440 分钟，使用次数为 1 至 100 次')
    if mode=='qr':
        mins,calls=15,1
    end=min(timestamp(d['receipt']['expires_at']),datetime.now(timezone.utc)+timedelta(minutes=mins))
    if mode in ('read','qr'):
        read_download(runtime,flow,delivery,who,account_qr=mode=='qr')
    secret=secrets.token_urlsafe(32)
    oid=new_id('QR') if mode=='qr' else hashlib.sha256(secret.encode()).hexdigest()
    obj=store.save(TOKEN,oid,{'owner':who['id'],'account_level':level_for(who),'mode':mode,
        'expires':end.isoformat(),'remaining':calls,'revoked':False,'level':grade['level'],
        'flow':flow,'delivery':delivery,'project':project,'digest':d['receipt']['result_digest']},0,who['id'],'签发受控访问凭证')
    from platform_core.safeguards import audit
    audit(runtime,who['id'],'签发凭证',delivery=delivery,mode=mode)
    return {**metadata(obj),**({'token':secret} if mode!='qr' else {})}


def use(runtime,oid,body,viewer=None):
    store=runtime.execution.store
    with runtime.execution.lock,runtime.management.store.lock:
        r=store.get(TOKEN,oid)
        if (not r or r['revoked'] or r['remaining']<=0 or timestamp(r['expires'])<=datetime.now(timezone.utc)
                or (r['mode']=='qr')!=(viewer is not None) or (viewer and viewer['id']!=r['owner'])):
            raise DomainError('访问凭证无效、已到期或不属于当前账户',403)
        who=runtime.account_store.account(r['owner'])
        if not who or who.get('must_change_password') or level_for(who)!=r['account_level']:
            raise DomainError('签发账户权限已变化',403)
        if r['mode']=='special':
            req=store.require(REQUEST,r['request'])
            if req.get('issued')!=oid or req.get('kind')!='token':
                raise DomainError('无效的专项令牌',403)
            result=execute_scope(runtime,who,req,body,bearer=True)
            store.save(TOKEN,oid,{**r,'remaining':r['remaining']-1},r['version'],who['id'],'核销专项令牌')
            return result
        plan,d,grade=current(runtime,who,r['flow'],r['delivery'])
        if ('qr' if viewer else 'token') not in grade['rights']:raise DomainError('访问权限已变化',403)
        grading.permit(runtime,plan,'qr' if viewer else 'token',who)
        if grade['level']!=r['level'] or d['receipt']['result_digest']!=r['digest']:
            raise DomainError('数据分级或内容已变化，请重新签发',403)
        method=body.get('method')
        if r['mode'] in ('model','compute') and ((method=='regression')!=(r['mode']=='model')):
            raise DomainError('令牌用途不匹配',403)
        store.save(TOKEN,oid,{**r,'remaining':r['remaining']-1},r['version'],who['id'],'核销访问次数')
        from platform_core.safeguards import audit
        audit(runtime,who['id'],'核销凭证',delivery=r['delivery'],mode=r['mode'])
        if viewer:
            read_download(runtime,r['flow'],r['delivery'],who,account_qr=True)
            return {'flow':r['flow'],'delivery':r['delivery']}
        if r['mode']=='read':
            _,result,_=read_download(runtime,r['flow'],r['delivery'],who)
            return {'columns':result['columns'],'rows':result['rows']}
        result=research.handle(runtime,who,'run',{**body,'id':r['project']})
        if grading.decide(runtime,plan)['level']!=r['level']:
            raise DomainError('数据分级已更新',403)
        return result


SPECIAL_DOWNLOAD = 'special_download'
SERVICES={SPECIAL_DOWNLOAD:'专项下载（JSON 文件）','preview':'专项在线查看（最多 200 行，不含下载）','view':'字段查看','sandbox':'科研沙箱','compute':'指定计算','token':'API 令牌','dataset':'数据集交付'}


def require_special_download(runtime, who, plan, delivery, scope, keys):
    require_action(who, 'delivery.download')
    from platform_core.residency import guard_plan
    guard_plan(runtime, plan, 'download')
    summary = plan['output_mode'] == 'aggregate'
    actions = {'summary', 'product', 'download'} if summary else {'view', 'download'}
    if not keys or any(not actions <= scope.rights(who, key, review_actions=actions) for key in keys):
        raise DomainError('当前资源的访问规则禁止本次专项下载。', 403)
    grant = runtime.execution.store.require('grant', delivery['grant_id'])
    if grant.get('contract_id') and (
            plan.get('circulation_mode') != 'download' or not file_output_allowed(plan)):
        raise DomainError('本次合约的交付范围不允许文件下载。', 403)


def scope_options(runtime,who,ref):
    plan,d,g=current(runtime,who,ref.get('flow'),ref.get('delivery'))
    level=g['level']
    flags={k:v and k in g['rights'] for k,v in grading.switches(runtime.management.store,level).items()}
    result=d['result']
    choices={}
    methods={}
    download_reason = ''
    catalog_result = (result.get('columns') and len(plan.get('nodes', [])) == 1
                      and plan['nodes'][0]['operation'] == 'view')
    if level >= 4 and catalog_result:
        from platform_core.resource_acl import current as acl, plan_keys
        from platform_core.safeguards import channel
        scope = acl(runtime)
        keys = plan_keys(runtime, plan)
        if plan['output_mode'] == 'object' and keys and all(
                'view' in scope.rights(who, key, review_actions=('view',)) for key in keys):
            try:
                channel(runtime, plan, 'detail')
            except DomainError:
                pass
            else:
                choices['preview'] = SERVICES['preview']
        if level == 5:
            try:
                require_special_download(runtime, who, plan, d, scope, keys)
            except DomainError as exc:
                download_reason = str(exc)
            else:
                choices[SPECIAL_DOWNLOAD] = SERVICES[SPECIAL_DOWNLOAD]
    elif level == 5:
        download_reason = '当前交付类型没有可供专项下载的查询结果。'
    if level<3:
        grant=runtime.execution.store.require('grant',d['grant_id'])
        result=project_result(result,who,grant['min_group_size'],authorized=True,
                              calculation=plan.get('execution_policy',{}).get('calculation'))
    if (level<3 and 'view' in g['rights'] and not result.get('suppressed')) or (level==3 and 'mask' in g['rights']):
        choices['view']=SERVICES['view']
    if level<5 and (flags['download'] or flags['product']):
        try:
            read_download(runtime,ref['flow'],d['id'],who)
            choices['dataset']=SERVICES['dataset']
        except DomainError:
            pass
    if level<5 and flags['sandbox']:
        try:
            info=research.handle(runtime,who,'open',{},scoped_ref=reference(ref,d))
            methods={k:{**v,'label':info['methods'][k]} for k,v in info['options'].items() if k!='classify'}
        except DomainError:
            pass
        if methods:
            choices.update(sandbox=SERVICES['sandbox'],compute=SERVICES['compute'])
    if flags['token'] and ('dataset' in choices or methods):
        choices['token']=SERVICES['token']
    return {'choices':choices,'columns':result['columns'],'methods':methods,'level':level,
            'expires':d['receipt']['expires_at'],'download_reason':download_reason},d,g,result


def reference(ref,d):
    return {'id':ref.get('id','preview'),'name':'专项分析','delivery':d['id'],'flow':ref['flow'],
            'digest':d['receipt']['result_digest'],'expires':d['receipt']['expires_at']}


def validate_scope(opt,b):
    kind=b.get('kind')
    fields=b.get('selected')
    if not isinstance(kind,str) or kind not in opt['choices']:
        raise DomainError('当前交付不支持该使用方式',403)
    if (not isinstance(fields,list) or not fields or
            not all(isinstance(k,str) and k in opt['columns'] for k in fields)
            or len(fields)!=len(set(fields))):
        raise DomainError('请选择本次交付中的字段')
    method=b.get('method')
    if kind=='sandbox':
        if not any(valid_pair(v,fields) for v in opt['methods'].values()):
            raise DomainError('所选字段不支持分析，请调整字段')
    elif kind=='compute' or (kind=='token' and method!='read'):
        rule=opt['methods'].get(method) if isinstance(method,str) else None
        if not rule or fields[0] not in rule['x'] or not (len(fields)==2 and fields[1] in rule['y']
                if rule['y'] else len(fields)==1):
            raise DomainError('方法与分析字段不匹配')
        return method,rule['label']
    elif kind=='token' and 'dataset' not in opt['choices']:
        raise DomainError('不允许读取明细',403)
    if kind=='view':
        if b.get('mask') not in ('hidden','plain') or (opt['level']>=3 and b['mask']!='hidden'):
            raise DomainError('请选择允许的脱敏方式',403)
        return None,'掩码' if b['mask']=='hidden' else '原交付展示'
    return ('read','读取') if kind=='token' else (None,'')


def valid_pair(rule,fields):
    return any(x in rule['x'] and (not rule['y'] or any(y!=x and y in rule['y'] for y in fields))
               for x in fields)


def check_scope(runtime,who,r):
    if (r['owner']!=who['id'] or r['account_level']!=level_for(who)
            or timestamp(r['expires'])<=datetime.now(timezone.utc) or r['remaining']<=0):
        raise DomainError('专项权限已过期、耗尽或不属于当前账户',403)
    opt,d,g,result=scope_options(runtime,who,r)
    if g['level']!=r['level'] or d['receipt']['result_digest']!=r['digest']:
        raise DomainError('分级或交付内容已变化，请重新申请',403)
    validate_scope(opt,r)
    return opt,d,result


def execute_scope(runtime,who,r,b,*,bearer=False):
    store=runtime.execution.store
    if r['status']!='已批准' or not r.get('kind') or r['approver']==who['id']:
        raise DomainError('需要有效专项授权',403)
    reviewer=runtime.account_store.account(r['approver'])
    if not reviewer or reviewer.get('must_change_password') or reviewer.get('role')!='platform' or level_for(reviewer)!=5:
        raise DomainError('审批账户已失效',403)
    opt,d,result=check_scope(runtime,who,r)
    kind=r['kind']
    from platform_core.safeguards import channel
    plan=runtime.execution.get(d['plan_id'],d['plan_version'])
    channel(runtime,plan,kind)
    if kind=='dataset' or (kind=='token' and r.get('method')=='read'):
        channel(runtime,plan,'download')
    if kind=='compute' or (kind=='token' and r.get('method')!='read'):
        channel(runtime,plan,'sandbox')
    fields=r['selected']
    if kind=='token' and not bearer:
        if r.get('issued'):
            raise DomainError('已签发，请勿重复领取',409)
        secret=secrets.token_urlsafe(32)
        key=hashlib.sha256(secret.encode()).hexdigest()
        store.save(TOKEN,key,{**{k:r[k] for k in ('owner','level','account_level','expires','remaining','flow','delivery','digest')},
            'mode':'special','request':r['id'],'revoked':False},0,who['id'],'签发专项令牌')
        store.save(REQUEST,r['id'],{**r,'issued':key},r['version'],who['id'],'领取专项令牌')
        return {'token':secret}
    if kind=='sandbox':
        options={}
        for k,v in opt['methods'].items():
            if valid_pair(v,fields):
                options[k]={**v,'x':[x for x in fields if x in v['x'] and valid_pair({**v,'x':[x]},fields)],
                            'y':[x for x in fields if x in v['y']]}
        if not b.get('method'):
            return {'methods':options}
        args={'method':b['method'],'selected':b.get('selected'),'kind':'compute'}
        validate_scope({**opt,'columns':fields},args)
        method,fields=args['method'],args['selected']
    else:
        method=r['method']
    if kind in ('preview', SPECIAL_DOWNLOAD):
        channel(runtime, plan, 'detail' if plan['output_mode'] == 'object' else 'compute')
        grant = store.require('grant', d['grant_id'])
        if kind == SPECIAL_DOWNLOAD and plan['output_mode'] == 'aggregate':
            minimum = products.rules(runtime.management.store, r['level'])['minimum']
            grant = {**grant, 'min_group_size': max(grant['min_group_size'], minimum)}
        if (d['receipt'].get('data_read') or {}).get('mode') == 'metadata_only':
            from execution.constraints import compile_node
            from execution.query.fallback import read_view
            node = plan['nodes'][0]
            view = runtime.execution.get_view(plan, node)
            constraints = compile_node(plan['execution_policy'], node, view)
            if constraints != node.get('query_constraints'):
                raise DomainError('原查询范围已变化，请重新申请', 409)
            result, _ = read_view(runtime.execution, view, plan, grant, constraints, fresh=True)
            if result['columns'] != opt['columns']:
                raise DomainError('结果字段已变化，请重新申请', 409)
        if kind == SPECIAL_DOWNLOAD:
            protected = products.enforce(result, plan, grant['min_group_size'])
            # Enforced results can include UI-only status and explanation fields.
            result = {k: v for k, v in protected.items() if k not in ('suppressed', 'message')}
            runtime.execution.delivery.require_checks(result, plan, grant)
            if len(result['rows']) > grant['max_rows']:
                raise DomainError('交付行数超出授权', 403)
    if kind=='dataset' or method=='read':
        _,result,_=read_download(runtime,r['flow'],r['delivery'],who)
    if kind in ('dataset','view','preview',SPECIAL_DOWNLOAD) or method=='read':
        if kind=='preview':
            result={**result,'rows':result['rows'][:200]}
        ix=[result['columns'].index(k) for k in fields]
        hidden=kind=='view' and r['mask']=='hidden'
        out={'columns':fields,'rows':[[('—' if row[i] is None else '•••') if hidden else row[i]
                                     for i in ix] for row in result['rows']]}
    else:
        out=research.handle(runtime,who,'run',{'method':method,'x':fields[0],
              'y':fields[1] if len(fields)>1 else None},scoped_ref=reference(r,d))
    check_scope(runtime,who,r)
    with store.atomic():
        if kind == SPECIAL_DOWNLOAD and plan['output_mode'] == 'aggregate':
            products.protect_difference(store, who['id'], plan, grading.decide(runtime, plan),
                                        result, grant['min_group_size'])
        store.save(REQUEST,r['id'],{**r,'remaining':r['remaining']-1,
            'status':'已用完' if r['remaining']==1 else '已批准'},r['version'],who['id'],'专项使用 '+r['service'])
    return out


def create_router(runtime,identity):
    router=APIRouter()
    store=runtime.management.store
    external=runtime.execution.store

    @router.post('/data-access/v1/use')
    def external_call(request:Request,body:dict):
        if request.url.scheme!='https' and (not request.client or request.client.host not in ('127.0.0.1','::1','testclient')):
            raise DomainError('远程调用需要 HTTPS',403)
        auth=request.headers.get('Authorization','')
        if not re.fullmatch(r'Bearer [A-Za-z0-9_-]{43}',auth):
            raise DomainError('请提供有效的数据令牌',401)
        return reply(use(runtime,hashlib.sha256(auth[7:].encode()).hexdigest(),body))

    @router.post('/api/admin/data-access/{action}')
    @router.post('/api/portal/data-access/{action}')
    def access(action:str,request:Request,body:dict):
        who=identity.principal(request)
        require_action(who,'delivery.read')
        admin=level_for(who)==5 and who.get('role')=='platform' and (action!='revoke' or request.url.path.startswith('/api/admin/'))
        oid=body.get('id')
        if action=='issue':
            with runtime.execution.lock,store.lock:
                issued=issue(runtime,who,body)
                if issued['mode']=='qr':
                    origin=os.getenv('MEDFABRIC_PORTAL_ORIGIN','').rstrip('/')
                    if urlsplit(origin).scheme!='https':
                        origin=''
                    issued['origin']=origin
                return reply(issued)
        if action=='list':
            from api import protected_access
            plans=[dict(id=r['id'],kind='plan',selected=r['fields'],service='方案专项使用',reason=r['purpose'],reply=r.get('reply'),expires=r['expires'],
                        status='待复核' if r['status']=='待审批' else r['status'])
                   for r in protected_access.queue(store) if r['channel']=='plan' and r['owner']==who['id']]
            return reply({'items':[metadata(r) for r in external.list(TOKEN) if r['owner']==who['id']],
                          'requests':[r for r in external.list(REQUEST) if r['owner']==who['id']]+plans})
        if action=='scan' and isinstance(oid,str):
            return reply(use(runtime,oid,{},who))
        if action=='revoke' and isinstance(oid,str):
            with runtime.execution.lock:
                rec=external.require(TOKEN,oid)
                if rec['owner']!=who['id'] and not admin:
                    raise DomainError('无法撤销其他账户的令牌',403)
                external.save(TOKEN,oid,{**rec,'revoked':True},rec['version'],who['id'],'撤销访问凭证')
                if rec.get('request'):
                    q=external.require(REQUEST,rec['request'])
                    if q['status']=='已批准':
                        external.save(REQUEST,q['id'],{**q,'status':'已撤销'},q['version'],who['id'],'关联令牌已撤销')
                return reply({'revoked':True})
        if action=='source-count' and isinstance(oid,str):
            from execution.source_count import run
            with runtime.execution.lock,store.lock:
                item=external.require(REQUEST,oid)
                if (item['owner']!=who['id'] or item.get('status')!='已批准单次计数'
                        or item.get('approver')==who['id'] or not item.get('count_requested')):
                    raise DomainError('需要本人有效的单次计数授权',403)
                approver=runtime.account_store.account(item['approver'])
                if not approver or approver.get('must_change_password') or level_for(approver)!=5:
                    raise DomainError('复核账户已失效，请重新申请',403)
                plan,d,grade=current(runtime,who,item['flow'],item['delivery'])
                if grade['level']!=item['level'] or timestamp(item['expires'])<=datetime.now(timezone.utc):
                    raise DomainError('授权范围已变更或过期',403)
                count=run(runtime,plan)
                current(runtime,who,item['flow'],item['delivery'])
                external.save(REQUEST,oid,{**item,'status':'计数已使用'},item['version'],who['id'],'使用专项单次计数')
                minimum=products.rules(store,grade['level'])['minimum']
                return reply({'count':count if count>=minimum else None,'suppressed':count<minimum})
        if action=='options':
            with runtime.execution.lock,store.lock:
                return reply(scope_options(runtime,who,body)[0])
        if action in ('exercise', 'special-download') and isinstance(oid, str):
            with runtime.execution.lock, store.lock:
                item = external.require(REQUEST, oid)
                download = action == 'special-download'
                if download != (item.get('kind') == SPECIAL_DOWNLOAD):
                    raise DomainError('请从该申请对应的操作入口使用授权', 403)
                result = execute_scope(runtime, who, item, body)
                if download:
                    return JSONResponse(result, headers={
                        'Cache-Control': 'no-store',
                        'Referrer-Policy': 'no-referrer',
                        'Content-Disposition': f'attachment; filename="{item["id"]}.json"',
                    })
                return reply(result)
        if action=='request':
            plan,d,grade=current(runtime,who,body.get('flow'),body.get('delivery'))
            reason=body.get('reason')
            if not isinstance(reason,str) or not 1<=len(reason.strip())<=300:
                raise DomainError('请说明研究用途和希望使用的服务')
            from execution.source_count import recipe
            requested=body.get('count') is True
            if requested and (grade['level']!=5 or not recipe(runtime,plan)):
                raise DomainError('当前组合不支持单表源端计数',409)
            extra={}
            if body.get('kind'):
                if requested:
                    raise DomainError('每次只能申请一种用途')
                with runtime.execution.lock,store.lock:
                    opt,d,grade,_=scope_options(runtime,who,body)
                    method,label=validate_scope(opt,body)
                mins,calls=body.get('minutes',15),body.get('calls',1)
                if type(mins)!=int or not 1<=mins<=1440 or type(calls)!=int or not 1<=calls<=100:
                    raise DomainError('有效期 1 至 1440 分钟，次数 1 至 100')
                extra=dict(kind=body['kind'],service=SERVICES[body['kind']]+' '+label,
                           selected=body['selected'],method=method,mask='hidden' if body.get('mask')=='hidden' else 'plain',
                           minutes=mins,remaining=calls,account_level=level_for(who),digest=d['receipt']['result_digest'])
            item=external.save(REQUEST,new_id('REQ'),{**extra,'owner':who['id'],'delivery':d['id'],
                 'flow':body['flow'],'count_requested':requested,'expires':d['receipt']['expires_at'],
                 'sources':grade['sources'],'fields':grade['fields'],
                 'level':grade['level'],'reason':reason.strip(),'status':'待复核'},0,who['id'],'提交专项使用申请')
            return reply({'id':item['id']})
        if not admin:
            raise DomainError('仅平台管理员可以管理分级',403)
        require_action(who,'object.annotate')
        from api import protected_access as special
        plan = store.get(special.KIND,oid) if isinstance(oid,str) and oid.startswith('SBR') else None
        if plan and plan['channel']=='plan':
            if action=='history':
                return reply({'items':[dict(version=x['version'],updated_at=x['updated_at'],updated_by=x['updated_by'],
                    change_reason=x['change_reason'],manual=x.get('reply',''),level=5) for x in store.history(special.KIND,oid)]})
            if action in ('review','withdraw'):
                decision='已撤销' if action=='withdraw' else '已批准' if body.get('approve') is True else '已拒绝'
                return reply(special.decide(runtime,who,dict(request=oid,version=body.get('version',plan['version']),
                    decision=decision,message=body.get('message',''))))
        if action=='floor':
            source,table=body.get('source'),body.get('table','')
            level=body.get('level')
            if type(level)!=int or level not in range(1,6) or not isinstance(table,str) or not isinstance(source,str):
                raise DomainError('请选择数据源、逻辑表和最低等级。')
            if not any(r['meta']['source']==source and (not table or r['meta']['table']==table) for r in grading.catalog_rows(store)):
                raise DomainError('目录范围已变化，请刷新后重试。',409)
            store.save('grade_floor',grading.digest([source,table]),dict(source=source,table=table,level=level),
                       body.get('version',0),who['id'],f'调整 {source} {table} 最低分级为 L{level}')
            return reply({'ok':True})
        if action=='policy':
            level=body.get('level')
            if type(level)!=int or level not in range(1,6):
                raise DomainError('等级无效')
            limits={'product':level<5,'download':level<5,'qr':level<5,'sandbox':level<5,'token':level<5}
            flags=body.get('flags')
            if isinstance(flags,dict) and set(flags)==set(limits)-{'product'}:
                flags={**flags,'product':grading.switches(store,level)['product']}
            if not isinstance(flags,dict) or flags.keys()!=limits.keys() or any(
                    type(v)!=bool or v and not limits[k] for k,v in flags.items()):
                raise DomainError('不能超出本等级的交付权限')
            from management.catalog.products import validate,rules
            previous=rules(store,level)
            previous.pop('version')
            settings=validate(level,body.get('products',previous))
            store.save('grade_switches',str(level),{**flags,**settings},body.get('version'),who['id'],'调整 L'+str(level)+' 交付策略')
            return reply({'ok':True})
        if action=='center':
            grading.refresh(store)
            rows=grading.catalog_rows(store)
            tables={}
            for r in rows:
                key=(r['meta']['source'],r['meta']['table'])
                tables[key]=max(tables.get(key,1),r['level'])
            tokens=external.list(TOKEN)
            return reply({'fields':rows,'tables':[{'source':k[0],'table':k[1],'level':v,'sourceFloor':grading.scope_floor(store,k[0]),'tableFloor':grading.scope_floor(store,*k)} for k,v in tables.items()],
                          'tokens':[metadata(r) for r in tokens],'requests':external.list(REQUEST)+[
                              dict(r,status='待复核' if r['status']=='待审批' else r['status'],kind='plan',
                                   delivery=r['job'],service='方案专项使用',reason=r['purpose'],selected=r['fields'])
                              for r in special.queue(store) if r['channel']=='plan'],
                          'audit':sorted([{'id':r['id'],'actor':r['updated_by'],'time':r['updated_at'],'reason':r['change_reason']}
                                          for r in tokens+external.list('research_run')+store.list(grading.KIND)+external.list(REQUEST)+store.list('grade_switches')+store.list('product_decision')+store.list('grade_floor')],
                                         key=lambda e:e['time'],reverse=True)[:100],
                          'routes':grading.ROUTES,'labels':grading.LABELS,
                          'policies':{n:{'flags':grading.switches(store,n),'products':products.rules(store,n),'version':(store.get('grade_switches',str(n)) or {}).get('version',0)} for n in range(1,6)}})
        if action=='withdraw' and isinstance(oid,str):
            with runtime.execution.lock:
                old=external.require(REQUEST,oid)
                if old['status'] not in ('已批准','已批准单次计数'):
                    raise DomainError('该授权不可撤销',409)
                external.save(REQUEST,oid,{**old,'status':'已撤销'},old['version'],who['id'],'撤销专项授权')
                if old.get('issued'):
                    t=external.require(TOKEN,old['issued'])
                    external.save(TOKEN,t['id'],{**t,'revoked':True},t['version'],who['id'],'撤销关联专项令牌')
                return reply({'ok':True})
        if action=='review' and isinstance(oid,str):
            old=external.require(REQUEST,oid)
            message=body.get('message')
            if not isinstance(message,str) or not 1<=len(message.strip())<=300:
                raise DomainError('请填写处理说明')
            if old['status']!='待复核':
                raise DomainError('申请已处理',409)
            if old.get('kind') or body.get('approve') is True:
                if not old.get('kind') or old['owner']==who['id']:
                    raise DomainError('需由其他管理员审核',403)
                approve=body.get('approve') is True
                with runtime.execution.lock,store.lock:
                    if approve:
                        owner=runtime.account_store.account(old['owner'])
                        if not owner or owner.get('must_change_password'):
                            raise DomainError('申请账户已失效',403)
                        check_scope(runtime,owner,old)
                        old['expires']=min(timestamp(old['expires']),datetime.now(timezone.utc)+timedelta(minutes=old['minutes'])).isoformat()
                    external.save(REQUEST,oid,{**old,'status':'已批准' if approve else '已拒绝',
                        'reply':message.strip(),'approver':who['id']},old['version'],who['id'],'批准专项使用' if approve else '拒绝专项使用')
                    return reply({'ok':True})
            approve=body.get('approve_count') is True
            if approve and (not old.get('count_requested') or old['owner']==who['id']
                   or old['status']!='待复核' or timestamp(old['expires'])<=datetime.now(timezone.utc)):
                raise DomainError('仅另一名管理员可批准有效的单次计数申请',403)
            external.save(REQUEST,oid,{**old,'status':'已批准单次计数' if approve else '已回复','reply':message,
                       'approver':who['id']},old['version'],who['id'],'专项计数审批' if approve else '专项申请回复')
            return reply({'ok':True})
        if action=='history' and isinstance(oid,str):
            token=body.get('token') is True
            records=(external.history(REQUEST,oid) if body.get('request') is True else
                     (external if token else store).history(TOKEN if token else grading.KIND,oid))
            return reply({'items':[{k:r.get(k) for k in ('version','updated_at','updated_by','change_reason','level','manual','model','remaining')} for r in records]})
        if action=='change' and isinstance(oid,str):
            old=store.require(grading.KIND,oid)
            level=body.get('level')
            note=body.get('note')
            if type(level)!=int or level not in range(1,6) or not isinstance(note,str) or not 1<=len(note.strip())<=200:
                raise DomainError('请选择等级并填写调整依据')
            if level<old['base'] and old['base']>=4:
                raise DomainError('敏感字段不可直接降级，请先核实并修订来源定义',403)
            if body.get('version')!=old['version']:
                raise DomainError('分级有更新，请刷新后重试',409)
            store.save(grading.KIND,oid,{**old,'manual':note,'level':level,'review':False},old['version'],who['id'],'管理员调整分级')
            return reply({'ok':True})
        raise DomainError('未知操作',404)
    return router
