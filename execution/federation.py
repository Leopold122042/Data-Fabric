"""Preview, confirm once, dispatch to two approved sites, combine masked sums."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPSConnection
import json
import math
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import time

from execution.federated_node import MOD, SCALE, LIMIT
from platform_core.storage import DomainError, new_id

KIND='federation_job'
METHODS={'summary':'联合描述统计','regression':'联邦一元线性回归'}


def configuration(runtime, principal, *, stopping=False):
    path=os.environ.get('MEDFABRIC_FEDERATION_CONFIG')
    if not path:
        if runtime.execution.store.environment!='demo':
            raise DomainError('未配置机构节点',409)
        return {'dataset':'demo-v1','label':'本机双节点演示 · 合成数据','x':'模拟输入 X','y':'模拟目标 Y',
                'methods':list(METHODS),'sites':{'A':{'name':'模拟机构 A'},'B':{'name':'模拟机构 B'}}}
    try:
        cfg=json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if (set(cfg['sites'])!={'A','B'} or not cfg['methods'] or not set(cfg['methods'])<=METHODS.keys()
                or not all(isinstance(cfg[k],str) and cfg[k].strip() for k in ('dataset','label','x','y','ca','key','cert'))
                or not isinstance(cfg['users'],list)
                or not all(s['name'] and s['host'] and type(s['port']) is int for s in cfg['sites'].values())):
            raise ValueError()
    except (ValueError, OSError, TypeError, KeyError, AttributeError):
        raise DomainError('机构配置无效，已停止调度',503) from None
    if not stopping and principal['id'] not in cfg['users']:
        raise DomainError('当前账户未获得跨机构计算授权',403)
    return cfg


def request_site(site, cfg, task, secret, *, cancel=False):
    if secret:
        proc=subprocess.run([sys.executable,'-I','-B',str(Path(__file__).with_name('federated_node.py').resolve())],
                            input=json.dumps([task,site,secret]).encode(),stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,timeout=12,check=True,
                            env={k:os.environ[k] for k in ('SystemRoot','WINDIR','TEMP','TMP') if k in os.environ},
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return json.loads(proc.stdout)
    spec=cfg['sites'][site]
    ctx=ssl.create_default_context(cafile=cfg['ca'])
    ctx.load_cert_chain(cfg['cert'],cfg['key'])
    conn=HTTPSConnection(spec['host'],spec['port'],context=ctx,timeout=12)
    try:
        conn.request('POST','/v1/cancel' if cancel else '/v1/compute',body=json.dumps(task).encode(),headers={'Content-Type':'application/json'})
        response=conn.getresponse()
        if response.status!=200:
            raise ValueError()
        return json.loads(response.read(2049))
    finally:
        conn.close()


def combine(task, responses):
    regression=task['method']=='regression'
    width=6 if regression else 3
    total=[0]*width
    if set(responses)!={'A','B'}:
        raise ValueError()
    for site,r in responses.items():
        if (set(r)!={'nonce','site','vector'} or r['nonce']!=task['nonce'] or r['site']!=site
                or not isinstance(r['vector'],list) or len(r['vector'])!=width
                or any(type(v) is not int or not 0<=v<MOD for v in r['vector'])):
            raise ValueError()
        total=[(a+b)%MOD for a,b in zip(total,r['vector'])]
    values=[v if v<MOD//2 else v-MOD for v in total]
    n,x,xx=values[:3]
    if not 0<=n<=2*LIMIT or any(abs(v)>n*10**24 for v in values[1:]):
        raise ValueError()
    if 0<n<5:raise DomainError('联合统计样本不足 5 条，已隐藏。')
    if not n:
        raise DomainError('两端都没有有效数值')
    dx=n*xx-x*x
    if dx<0:
        raise ValueError()
    metrics={'有效行数':n,'X 均值':x/(n*SCALE),'X 总体标准差':math.sqrt(dx)/(n*SCALE)}
    if regression:
        y,xy,yy=values[3:]
        dy=n*yy-y*y
        cross=n*xy-x*y
        if dy<0 or cross*cross>dx*dy:
            raise ValueError()
        if not dx:
            raise DomainError('X 没有变化，无法拟合斜率')
        metrics.update({'斜率':cross/dx,'截距':(y*dx-x*cross)/(n*dx*SCALE),
                        '训练集 RMSE':math.sqrt((dy*dx-cross*cross)/dx)/(n*SCALE)})
        if dy:
            metrics['训练集 R²']=cross*cross/(dx*dy)
    return metrics


def handle(runtime, principal, action, body):
    cfg=configuration(runtime,principal)
    store=runtime.execution.store
    owner=principal['id']
    demo='cert' not in cfg
    version=hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest()
    scope={'label':cfg['label'],'x':cfg['x'],'y':cfg['y'],'demo':demo,
           'sites':[cfg['sites'][k]['name'] for k in ('A','B')]}
    if action=='options':
        return {**scope,'methods':{k:METHODS[k] for k in cfg['methods']}}
    if action=='preview':
        method=body.get('method')
        if not isinstance(method,str) or method not in cfg['methods']:
            raise DomainError('请指定已授权的联合计算方法')
        terms=binding(runtime,cfg,owner,method)
        job=store.save(KIND,new_id('FED'),{'protection':terms,'owner':owner,'method':method,'state':'pending',
                       'scope':scope,'config':version,'until':time.time()+300},0,owner,'预览跨机构任务')
        return {**scope,'id':job['id'],'method':method,'title':METHODS[method]}
    if action!='run' or body.get('confirmed') is not True or not isinstance(body.get('id'),str):
        raise DomainError('请预览并确认任务')
    job=store.get(KIND,body['id'])
    if not job or job['owner']!=owner:
        raise DomainError('无权运行该任务',403)
    if job['state']!='pending' or job['until']<time.time() or job['config']!=version:
        raise DomainError('任务已使用、过期或配置有变化，请重新预览',409)
    terms=binding(runtime,cfg,owner,job['method'])
    if terms!=job.get('protection',{}):
        raise DomainError('机构许可已变化，请重新预览',409)
    task={'issued':int(time.time()),'nonce':secrets.token_hex(32),'dataset':cfg['dataset'],'method':job['method']}
    job=store.save(KIND,job['id'],{**job,'state':'running','nonce':task['nonce']},job['version'],owner,'确认并调度')
    try:
        secret=secrets.token_hex(32) if demo else None
        with ThreadPoolExecutor(max_workers=2) as pool:
            work={s:pool.submit(request_site,s,cfg,task,secret) for s in ('A','B')}
            metrics=combine(task,{s:f.result() for s,f in work.items()})
        if terms and metrics['有效行数']<terms['minimum']:
            raise DomainError('联合结果未达到提供方最低分组数',403)
        if cfg!=configuration(runtime,principal):
            raise DomainError('机构授权已变化，未交付结果',403)
    except Exception as exc:
        state='stopping' if terms else 'failed'
        store.save(KIND,job['id'],{**job,'state':state},job['version'],owner,'联合计算未交付')
        if isinstance(exc,DomainError):
            raise
        raise DomainError('节点不可用或返回校验失败，未交付部分结果。请核对节点、证书和配对密钥。',503) from None
    with runtime.execution.lock:
        if store.get('protection_case',job['id']) or binding(runtime,cfg,owner,job['method'])!=terms:
            raise DomainError('来源约定变化，已阻止交付',403)
        store.save(KIND,job['id'],{**job,'state':'completed'},job['version'],owner,'联合计算已完成')
        if terms:
            from platform_core.safeguards import audit
            audit(runtime,owner,'联合计算交付',job=job['id'],versions=terms['versions'])
    return {'id':job['id'],'metrics':metrics}


def binding(runtime,cfg,owner,method):
    from platform_core.safeguards import RULE,check_terms
    store=runtime.execution.store
    if 'cert' not in cfg:
        return {}
    sources={v.get('source') for v in cfg['sites'].values()}
    if sources=={None} and not store.list(RULE):
        return {}
    if not all(isinstance(k,str) and k for k in sources):
        raise DomainError('请先为各机构节点配置来源编号',403)
    terms=[store.get(RULE,k) for k in sources]
    if not all(terms):
        raise DomainError('参与联合计算的机构需要完整的来源许可',403)
    actions={'compute','join','sandbox'}
    if method=='regression':
        actions.add('model')
    return dict(check_terms(terms,owner,'跨机构计算',actions),sources=sorted(sources))


def stop_sites(cfg,job,prior):
    from platform_core.storage import now
    receipts=dict(prior)
    task=dict(nonce=job['nonce'],dataset=cfg['dataset'],method=job['method'],issued=int(time.time()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        work={s:pool.submit(request_site,s,cfg,task,None,cancel=True)
              for s in ('A','B') if not receipts.get(s)}
        for site,future in work.items():
            try:
                result=future.result()
                if result['site']==site and result['nonce']==task['nonce'] and result['stopped'] is True:
                    receipts[site]=now()
            except Exception:
                # No receipt on timeout or invalid reply.
                continue
    return receipts


def inspect_sites(runtime):
    from platform_core.safeguards import INCIDENT,audit
    store=runtime.execution.store
    for job in store.list(KIND):
        terms=job.get('protection')
        if not terms or job['state'] not in ('running','stopping'):
            continue
        previous=store.get(INCIDENT,job['id']) or {}
        if previous.get('state')=='contained' or previous.get('retry_at',0)>time.time():
            continue
        cfg=None
        try:
            cfg=configuration(runtime,None,stopping=True)
            if hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest()!=job['config']:
                cfg=None
            if (cfg and not previous and job['state']=='running' and time.time()<job['until']+30
                    and binding(runtime,cfg,job['owner'],job['method'])==terms):
                continue
        except DomainError:
            pass
        receipts=previous.get('receipts',{})
        if cfg:
            receipts=stop_sites(cfg,job,receipts)
        state='contained' if all(receipts.get(s) for s in ('A','B')) else 'pending'
        attempts=previous.get('attempts',0)+1
        case=dict(state=state,owner=job['owner'],sources=terms['sources'],receipts=receipts,
                  attempts=attempts,retry_at=time.time()+min(300,5*attempts),
                  reason='联合任务未交付，已向机构核实停止状态' if cfg else '节点配置已变化，请核查原节点')
        with store.atomic():
            store.save(INCIDENT,job['id'],case,previous.get('version',0),'monitor','核查联合计算节点')
            if not previous or previous['receipts']!=receipts:
                audit(runtime,'monitor',state,job=job['id'],**case)


def monitor_sites(execution):
    import logging
    while not execution.stop.wait(3):
        try:
            inspect_sites(execution.runtime)
        except Exception:
            logging.getLogger(__name__).exception('机构节点停止核查失败')
