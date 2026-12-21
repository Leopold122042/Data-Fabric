"""Registered synthetic multimodal recipe, delivered by the material library."""
import re,zipfile,threading,os,tempfile,json,httpx
from pathlib import Path
from execution import lung_product as product
from execution.composer import Directory
from management.catalog.directory_jobs import home,read
from platform_core.access import require_action
from platform_core.storage import DomainError
from platform_core.residency import RESTRICTED
from platform_core.safeguards import resident
from management.catalog.directory_inputs import github

lock=threading.Lock()
NAME='肺结节良恶性分类 · 多模态训练集'

def matches(goal):
    return bool(re.search('肺结节|肺部结节|肺腺癌|lung.?nodule',goal,re.I)
                and re.search('训练|数据集|分类模型|多模态|dataset',goal,re.I)
                and re.search('良恶|病理|分类|多模态|恶性|影像',goal))

def training_scope(scope,user,source,revision):
    from platform_core.grant_scope import scoped
    from platform_core.resource_acl import TEMP,expired
    binding=dict(recipe='lung-classification-v1',sid=source,revision=revision)
    history=[r for r in scope.store.list(TEMP) if r['owner']==user['id'] and r.get('training')==binding]
    history.sort(key=lambda r:r['updated_at'],reverse=True)
    request=next((r for r in history if r['status']=='待审批'),history[0] if history else {})
    pending={key:r['id'] for r in history if r['status']=='待审批' for key in r['resources']}
    audit=[dict(id=r['id'],approver=r.get('approver'),expires=r.get('expires'),approved_at=r['updated_at'])
           for r in history if r['status']=='已批准' and r.get('binding')==binding and not expired(r)]
    return scoped(scope,{'training':binding}),dict(binding=binding,approvals=audit,pending=pending,
        status='已过期' if expired(request) else request.get('status'),id=request.get('id'),reply=request.get('reply'))

def explicitly_allowed(scope,user,key,action):
    from platform_core.resource_acl import lineage,expired
    from platform_core.access import level_for
    for rid in lineage(scope,key):
        for entry in [*scope.grants.get((rid,user['id']),[]),
                      scope.rules.get((rid,'user:'+user['id'])),scope.rules.get((rid,'level:'+str(level_for(user))))]:
            if (entry and not entry.get('removed') and entry.get('mode','allow')=='allow'
                    and not expired(entry) and scope.valid(entry,key) and action in entry['actions']):
                return True
    return False

def resolve(rt,user,sid=None):
    catalog=rt.management.catalog
    d=Directory(rt,user)
    for source,reg in d.sources.items():
        if not reg.get('directory_job') or sid and sid!=source:continue
        snap=d.scope.store.get('scan',source) or {}
        names={v.get('logical_label'):k for k,v in snap.get('tables',{}).items()}
        if not set(product.LABELS.values())<=names.keys():continue
        cfg=read(home(catalog,source)/'config')
        if cfg.get('kind')!='github' or cfg.get('path')!=product.CONFIG['source']['path']:continue
        tables={k:names[product.LABELS[k]] for k in product.USED}
        from platform_core.resource_acl import verified_admin
        admin=verified_admin(rt,user)
        scope,access=training_scope(d.scope,user,source,reg['directory_revision'])
        sources=[];required={};missing=[];needs={}
        for key,name in tables.items():
            spec=product.CONFIG['tables'][product.LABELS[key]]
            t=next((v for v in d.tables.values() if v['source']==source and v['name']==name),None)
            if not t or not set(spec['fields'])<=t['fields'].keys():
                raise DomainError('缺少目录发现权限或字段已变更，请核对 '+spec['meaning'],403)
            sources.append(dict(key=key,name=spec['meaning'],table=name,fields=list(spec['fields']),
                                location=product.LABELS[key],rows=snap['tables'][name].get('rows')))
            for f in spec['fields']:
                oid=t['fields'][f]['id']
                actions=['compute','model','join']
                if key != 'specimen':actions+=['view','download']
                else:actions+=['product']
                required[oid]=actions
                gap=set(actions)-scope.rights(user,oid)
                if key in ('specimen','documents') and not admin and not explicitly_allowed(scope,user,oid,'model'):
                    gap.add('model')
                if gap:
                    missing.append(oid)
                    sources[-1].setdefault('resources',[]).append(oid)
                    sources[-1].setdefault('gaps',{})[f]=sorted(gap)
                    needs[oid]=sorted(gap|{'discover','overview'})
        if d.modes(required)&RESTRICTED:
            raise DomainError('来源仅允许受控计算，当前不能导出训练包。',403)
        terms=resident(rt,dict(op='dataset',source=source,table=' + '.join(tables.values())),user)
        if terms and not {'download','model'}<=set(terms['actions']):
            raise DomainError('来源授权不包含训练与下载',403)
        for src in sources:
            src['request_name']={'specimen':'病理标本表','documents':'病理诊断报告与病历索引'}.get(src['key'],src['name'])
        plan=dict(sid=source,revision=reg['directory_revision'],sources=sources,operations=product.STEPS,
                  required=required,missing=missing,name=NAME,needs=needs,access=access,
                  source_name=reg.get('name') or source,source_url=cfg['path'],updated=reg.get('updated_at'))
        return plan,tables,catalog.sources.resolve_path(reg['path']),cfg
    raise DomainError('未找到已发布的肺结节多模态目录，请在数据源管理中核对目录和版本。')

def interpret(goal,provider):
    # Read the request only. No source records or file contents are sent.
    prompt='从用户的肺结节训练需求提取明确给出的参数，只输出JSON。ratios是训练、验证、测试的整数百分比数组；minimum是填补前完整率下限百分数；size是影像边长。没有明确要求的键不要输出。'
    messages=[dict(role='system',content=prompt),dict(role='user',content=goal)]
    try:
        if provider=='ollama':
            from platform_core.model_queue import slot
            with slot():
                r=httpx.post('http://127.0.0.1:11434/api/chat',json=dict(model=os.getenv('MEDFABRIC_OLLAMA_MODEL','gemma4:12b'),
                messages=messages,format='json',stream=False,think=False,options=dict(temperature=0,num_ctx=4096)),timeout=25,trust_env=False)
            r.raise_for_status()
            params=json.loads(r.json()['message']['content'])
        else:
            from management.intake.ollama import IntakeLLM
            params=IntakeLLM(provider=provider).complete_json(messages)
        return params if isinstance(params,dict) else {}
    except (httpx.HTTPError,KeyError,TypeError,ValueError,DomainError):
        return {}

def propose(rt,user,goal,provider=None,prior=None):
    plan=resolve(rt,user)[0]
    request=goal.rsplit('修改要求：',1)[-1]
    prior=prior if isinstance(prior,dict) else {}
    ratios=prior.get('ratios')
    if not isinstance(ratios,list) or len(ratios)!=3 or not all(type(n)==int and n>0 for n in ratios) or sum(ratios)!=100:
        ratios=[70,15,15]
    m=re.search(r'(\d+)\s*[%％]?\s*[:：/]\s*(\d+)\s*[%％]?\s*[:：/]\s*(\d+)',request)
    if m:
        nums=list(map(int,m.groups()))
        if min(nums)>0:
            ratios=[round(x*100/sum(nums)) for x in nums]
            ratios[-1]+=100-sum(ratios)
    rate=re.search(r'完整率\D{0,8}(\d{1,3})[%％]',request)
    split=re.search(r'训练集(?:比例)?[^0-9%％]{0,8}(\d{1,2})[%％]',request)
    edge=re.search(r'(?:影像|图片|图像|尺寸|边长)[^0-9]{0,10}(128|224|256)(?!\d)',request)
    params=interpret(request,provider) if provider and re.search(r'\d|七成|八成|九成',request) and not (m or split or rate or edge) else {}
    suggested=params.get('ratios')
    if not m and isinstance(suggested,list) and len(suggested)==3 and all(type(x)==int and x>0 for x in suggested) and sum(suggested)==100:ratios=suggested
    if split and not m and 0<int(split[1])<=98:
        n=int(split[1])
        v=max(1,min(99-n,round((100-n)*ratios[1]/sum(ratios[1:]))))
        ratios=[n,v,100-n-v]
    minimum=int(rate[1]) if rate else params.get('minimum',prior.get('minimum'))
    size=int(edge[1]) if edge else params.get('size',prior.get('size'))
    return dict(plan,goal=goal,ratios=ratios,minimum=minimum if type(minimum)==int and 0<minimum<=100 else 95,size=size if size in (128,224,256) else 224)

def authorize(rt,user,ref):
    require_action(user,'delivery.download')
    current=resolve(rt,user,ref['sid'])
    plan=current[0]
    if plan['revision']!=ref['revision']:raise DomainError('来源版本已变更，请重新生成方案',409)
    if plan['missing']:raise DomainError('仍缺少必要权限，请申请后重新核对',403)
    return current

def run(rt,user,b,save,progress=lambda *args,**kwargs:None):
    require_action(user,'demand.create')
    require_action(user,'demand.sandbox')
    if b.get('confirmed') is not True:raise DomainError('请确认加工方案')
    plan,tables,db,cfg=authorize(rt,user,b)
    ratios=b.get('ratios',[])
    minimum=b.get('minimum')
    size=b.get('size')
    if (len(ratios)!=3 or not all(type(n)==int and 1<=n<=98 for n in ratios)
            or sum(ratios)!=100 or type(minimum)!=int or not 0<=minimum<=100 or size not in (128,224,256)):
        raise DomainError('请核对完整率、影像尺寸及三组整数百分比，划分之和须为 100。')
    root=home(rt.management.catalog,plan['sid']).parent.parent
    archive=root/('lung-'+product.CONFIG['manifest_sha256']+'.zip')
    with lock:
        from api.composer import fresh
        plan,tables,db,cfg=authorize(rt,fresh(rt,user),plan)
        progress('source',0,0,plan={k:plan[k] for k in ('sources','sid','revision','source_name','source_url')})
        from execution.lung_reports import reader
        try:
            import pyarrow,openpyxl,sklearn
        except ImportError as exc:
            raise DomainError('训练集打包或划分依赖加载失败，请在平台环境执行 python -m pip install -r requirements.txt 后重启。',503) from exc
        reader()
        expected=product.read_tables(db,tables)['index']
        ensure_archive(archive,cfg,dict(zip(expected.file,expected.sha256)))
        raw,report=product.build(db,tables,archive,root/'lung-ocr',ratios,minimum,size,progress)
        plan=authorize(rt,fresh(rt,user),plan)[0]
        ref=dict(sid=plan['sid'],revision=plan['revision'])
        plan.pop('required');plan.pop('missing')
        plan['ratios']=ratios
        plan['size']=size
        plan['minimum']=minimum
        return save('product',dict(name=NAME,lung=ref,plan=plan,report=report,rows=report['accepted'],
                    sha=product.sha(raw),refs=[],goal=str(b.get('goal',''))[:1500]),raw)


def ensure_archive(archive,cfg,hashes):
    """Verify the complete registered inventory even on a warm start."""
    import tarfile,time,uuid
    if archive.exists():
        try:
            with zipfile.ZipFile(archive) as src:
                if (len(src.filelist)==len(hashes) and set(src.namelist())==hashes.keys()
                        and all(product.sha(src.read(k))==v for k,v in hashes.items())):
                    return
        except (zipfile.BadZipFile,EOFError):
            pass
        archive.rename(archive.with_suffix('.invalid-'+uuid.uuid4().hex))
    for attempt in range(2):
        try:
            with tempfile.TemporaryDirectory(dir=archive.parent) as tmp:
                path=Path(tmp)/'source.zip'
                remaining=dict(hashes)
                with zipfile.ZipFile(path,'w') as z:
                    for name,data in github(cfg):
                        if name not in remaining or product.sha(data)!=remaining.pop(name):
                            raise DomainError('源文件版本与目录不一致，请重新扫描并核对来源版本。',409)
                        z.writestr(name,data)
                if remaining:raise DomainError('目录中缺少已登记文件，请重新扫描并核对来源版本。',409)
                os.replace(path,archive)
                return
        except (httpx.TransportError,tarfile.TarError,EOFError) as exc:
            if attempt:
                raise DomainError('GitHub 原始归档下载中断或不完整，请检查 codeload.github.com 的网络和证书后重试。',503) from exc
            time.sleep(1)
