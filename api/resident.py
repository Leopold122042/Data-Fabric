"""Reviewable, version-bound source jobs. Only checked aggregate products persist."""
import json
import logging
import threading
import time
import httpx
import os
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse
from platform_core.storage import DomainError,new_id
from platform_core.access import require_action
from platform_core.residency import MODES,POLICY
from execution import weave
from execution.resident import OPS,agent,aggregate,catalog,resolve,review

JOB='resident_product'
LOCK=threading.Lock()

def propose(goal,resources):
    if not isinstance(goal,str) or not 0<len(goal.strip())<=500:raise DomainError('请输入500字以内的任务')
    items=list(resources.items())
    if len(items)>100:raise DomainError('请先缩小来源范围')
    options={i:v['name'].split(' / ',1)[-1] for i,(k,v) in enumerate(items)}
    forecast_idx=next((i for i,(_,v) in enumerate(items) if v['name']=='city_health / visits'),None)
    task='选择唯一匹配的表或字段，count和forecast选表，其他选字段。只支持全表，无筛选或分组。forecast仅支持city_health visits未来7天。条件不支持或不明确时返回question，禁止生成SQL。op 取算法英文键，index 取目录编号。'
    if forecast_idx is not None:
        task+=f' 呼吸系统就诊量预测对应 forecast，表编号 {forecast_idx}，已内置呼吸系统筛选。'
    try:
        from platform_core.model_queue import slot as model_slot
        with model_slot(), httpx.Client(timeout=90,trust_env=False) as client:
            r=client.post('http://127.0.0.1:11434/api/chat',json={'model':os.environ.get('MEDFABRIC_OLLAMA_MODEL','gemma4:12b'),
                'think':False,'format':{'type':'object','properties':{'op':{'type':'string','enum':[*OPS,'question']},'index':{'type':'integer'}},'required':['op','index']},'stream':False,'options':{'temperature':0,'num_ctx':8192},
                'messages':[{'role':'system','content':task},{'role':'user','content':json.dumps(dict(算法=OPS,目录=options,用户需求=goal),ensure_ascii=False)}]})
            r.raise_for_status()
            choice=json.loads(r.json()['message']['content'])
            idx=choice['index']
            if type(idx)==int and 0<=idx<len(items) and choice['op'] in OPS and not choice.get('question'):
                return choice['op'],items[idx][0]
    except (httpx.HTTPError,KeyError,ValueError,TypeError):pass
    raise DomainError('无法确定完整任务，请选择资源和算法。只支持全表计算，不能自动忽略筛选条件。')

def check(runtime,user,job):
    if not user or user.get('must_change_password') or user['id']!=job['owner']:raise DomainError('无权访问此计划',403)
    require_action(user,'delivery.read')
    plan=job['plan']
    from platform_core.safeguards import resident
    if resident(runtime,plan,user)!=job.get('protection',{}):
        raise DomainError('来源许可版本变化，请重新规划数据产品',403)
    args=(weave.resolve_product(runtime,user,plan['op'],plan['key'],plan['params'])
          if plan['op'] in weave.RECIPES else resolve(runtime,user,plan['op'],plan['key']))
    if args[0]!=plan:raise DomainError('来源结构或使用策略已变化，请重新确认计划',409)
    return args

def run(runtime,user,job,scheduled=False):
    store=runtime.management.store
    with LOCK:
        current=store.require(JOB,job['id'])
        if current['version']!=job['version']:raise DomainError('任务已变化',409)
        if scheduled and not current.get('daily'):return
        plan,reg,t,fs=check(runtime,user,current)
        require_action(user,'demand.confirm')
        try:
            if plan['op'] in weave.RECIPES:
                if current.get('origin'):
                    parent=store.require(JOB,current['origin']['id'])
                    check(runtime,user,parent)
                    if parent.get('edition')!=current['origin']['edition']:raise DomainError('上游已更新，请基于新版重新生成',409)
                    result=parent['result']
                else:
                    result=weave.compute(runtime,(plan,reg,t,fs))
            else:
                raw=agent(runtime,reg) if plan['op']=='forecast' else aggregate(runtime,plan,reg,t,fs)
                result=review(plan['op'],raw)
        except DomainError:
            store.save('resident_audit',new_id('AUD'),dict(job=job['id'],status='failed'),0,user['id'],'源端计算失败')
            raise
        except Exception:
            store.save('resident_audit',new_id('AUD'),dict(job=job['id'],status='failed'),0,user['id'],'源端任务失败，未交付')
            raise DomainError('源端计算未完成，请检查节点、字段类型或数据质量。未回退到明细查询。',409) from None
        with store.atomic():
            account=runtime.account_store.account(user['id'])
            check(runtime,account,current)
            period=plan.get('params',{}).get('period',1)
            product={**current,'next':time.time()+86400*max(1,period)}
            if period==-1:product['checked_at']=time.time()
            product.pop('warning',None)
            if plan['op'] in weave.RECIPES:
                changed=result!=current.get('result') and not result.get('gaps')
                product['edition']=current.get('edition',0)+int(changed)
                product['changed_at']=time.time() if changed else current.get('changed_at')
            if result.get('gaps'):
                product.update(warning=result['gaps'])
                if current['status']!='ready':
                    product.update(status='rejected',result=result,daily=False)
            else:
                product.update(result=result,status='ready')
            return store.save(JOB,job['id'],product,
                current['version'],user['id'],'质量未达标' if product.get('warning') else '源端定时更新' if scheduled else '确认执行，结果通过结构审核')

def due(runtime,job):
    if not job.get('daily') or job.get('status')!='ready':return False
    now=time.time()
    if job['next']<=now:return True
    plan=job['plan']
    if plan.get('params',{}).get('period')!=-1 or now-job.get('checked_at',0)<300:return False
    from datetime import datetime
    history=runtime.management.catalog.source_changes.history(plan['source'])
    for event in history:
        if datetime.fromisoformat(event['detected_at']).timestamp()<=job.get('checked_at',0):break
        if event['state'] in ('published','removed') and any(c['table'] in plan['dependencies'] for c in event['changes']):return True
    return False

def refresh(runtime,stop):
    while not stop.wait(60):
        try:
            store=runtime.management.store
            from api.materials import refresh as refresh_materials
            refresh_materials(runtime)
            for job in store.list(JOB):
                if due(runtime,job):
                    try:run(runtime,runtime.account_store.account(job['owner']),job,True)
                    except DomainError:
                        store.save(JOB,job['id'],{**job,'daily':False,'paused':True},job['version'],'scheduler','权限或执行异常，暂停刷新')
        except Exception:logging.exception('源端产品更新失败')

def router(runtime,identity):
    routes=APIRouter()
    store=runtime.management.store
    def reply(data):return JSONResponse(data,headers={'Cache-Control':'no-store'})

    @routes.post('/api/admin/residency')
    def admin(request:Request,body:dict):
        who=identity.principal(request)
        if who.get('level')!=5:raise DomainError('仅管理员可配置',403)
        if body.get('materials') in ('demo','schedule','simulation'):
            from api.materials import handle as material
            if body['materials']=='simulation':
                from execution.materials import DOMAINS
                return reply(dict(domains=list(DOMAINS),daily=[r['domain'] for r in store.list('material_refresh') if r['owner']==who['id'] and r['active']]))
            return material(runtime,who,body['materials'],body,reply)
        if body.get('materials'):
            import importlib.util,os
            cfg=store.get('material_config','default') or {}
            if body.get('materials')=='save':
                model=str(body.get('model','')).strip()
                if not model or len(model)>150:raise DomainError('请输入已安装的 Ollama 模型名称')
                cfg=store.save('material_config','default',dict(model=model),body.get('version',0),who['id'],'修改文档抽取与方案模型')
            packages=['pymupdf','docx','rapidocr_onnxruntime','PIL','pyarrow','soundfile','cv2','netCDF4','h5py','pydicom','nibabel','sklearn']
            return reply(dict(model=cfg.get('model') or os.getenv('MEDFABRIC_OLLAMA_MODEL','gemma4:12b'),version=cfg.get('version',0),
                    missing=[p for p in packages if not importlib.util.find_spec(p)],active=sum(bool(j['active']) for j in store.list('material_refresh'))))
        if 'exercise' in body:
            if store.environment!='demo':raise DomainError('仅演示环境可运行模拟评测',403)
            from execution.weave_demo import evaluate
            result=evaluate(body['exercise'])
            store.save('resident_audit',new_id('AUD'),dict(status='exercise',case=body['exercise']),0,who['id'],'模拟数据评测')
            return reply(result)
        from api import protected_access
        from execution.protected import configure
        if body.get('decision'):
            return reply(protected_access.decide(runtime,who,body))
        resources=catalog(runtime,who,True)
        if 'key' in body:
            key=body['key']
            mode=body.get('mode')
            if not isinstance(key,str) or not isinstance(mode,str) or key not in resources or mode not in MODES:raise DomainError('资源或策略无效')
            with LOCK:
                store.save(POLICY,key,dict(mode=mode,source=resources[key]['source'],**configure(body,resources[key],resources)),body.get('version'),who['id'],'修改出库限制')
            resources=catalog(runtime,who,True)
        audit=[dict(id=j['id'],owner=j['owner'],status=j['status'],plan=j['plan'],at=j['updated_at']) for j in store.list(JOB)]
        return reply(dict(requests=[r for r in protected_access.queue(store) if r["channel"]!="plan"],resources=resources,modes=MODES,audit=sorted(audit,key=lambda j:j['at'],reverse=True)[:50]))

    @routes.post('/api/portal/resident/{action}')
    def handle(action:str,request:Request,body:dict):
        who=identity.principal(request)
        uid=who['id']
        require_action(who,'delivery.read')
        if action in ('plan','product-plan'):
            require_action(who,'demand.create')
            if body.get('op')=='auto':require_action(who,'demand.understand')
        if action.startswith('material-'):
            from api.materials import handle as material
            try:return material(runtime,who,action[9:],body,reply)
            except DomainError:raise
            except Exception as exc:
                from api.materials import log_failure
                log_failure(action,exc)
                raise DomainError('文件处理失败，请检查运行环境和平台日志。') from exc
        if action.startswith('flow-'):
            from api.composer import handle as compose
            return compose(runtime,who,action[5:],body,reply)
        if action.startswith('product-'):
            from api.weave import handle_product
            return handle_product(runtime,who,action[8:],body,reply)
        if action=='list':
            products=[]
            for j in store.list(JOB):
                if j['owner']!=uid or j['status']!='ready' or j['plan']['op'] in weave.RECIPES:continue
                try:check(runtime,who,j)
                except DomainError:continue
                products.append(j)
            return reply(dict(resources=catalog(runtime,who),ops=OPS,products=sorted(products,key=lambda j:j['updated_at'],reverse=True)))
        if action=='plan':
            op,key=body.get('op'),body.get('key')
            if op=='auto':
                choices={k:v for k,v in catalog(runtime,who).items() if v['source']==body.get('source') and v['kind']!='source'}
                op,key=propose(body.get('goal'),choices)
            plan=resolve(runtime,who,op,key)[0]
            from platform_core.safeguards import resident
            return reply(store.save(JOB,new_id('SRCJOB'),dict(owner=uid,plan=plan,protection=resident(runtime,plan,who),status='pending',daily=body.get('daily') is True),
                0,uid,'规划源端计算，等待确认'))
        j=store.require(JOB,body.get('id',''))
        if j['owner']!=uid or j['version']!=body.get('version'):raise DomainError('任务已变化或不可访问',409)
        if action=='pause':
            return reply({'ok':bool(store.save(JOB,j['id'],{**j,'daily':False},j['version'],uid,'停止定时更新'))})
        if action=='execute' and body.get('confirmed') is True:return reply(run(runtime,who,j))
        if action=='history':
            check(runtime,who,j)
            versions=[v for v in store.history(JOB,j['id']) if v['status']=='ready']
            if j['plan']['op'] in weave.RECIPES:
                versions=list({v['edition']:v for v in versions}.values())
            if body.get('lineage_only') is True:
                return reply({'items':[dict(edition=v.get('edition'),updated_at=v['updated_at'],
                                            plan=v['plan']) for v in versions]})
            return reply({'items':versions[:30]})
        raise DomainError('请先确认执行计划')
    return routes
