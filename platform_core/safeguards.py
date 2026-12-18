"""Provider conditions narrow existing grants. Store no source values or bearer credentials."""
import hashlib
import hmac
import json
from datetime import datetime, timezone
from platform_core.storage import DomainError, now, new_id

RULE = 'provider_terms'
EVENT = 'protection_event'
INCIDENT = 'protection_case'
ACTIONS = {'compute':'计算','join':'关联','detail':'明细','sandbox':'二次加工',
           'model':'模型计算','download':'下载','qr':'扫码','token':'令牌'}
SYSTEM = {'id','version','updated_at','updated_by','change_reason','environment'}


def stamp(value):
    try:
        t = datetime.fromisoformat(value)
        if t.tzinfo is None:
            raise ValueError
        return t.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise DomainError('请填写带时区的有效截止时间') from None


def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def audit(rt, actor, action, **details):
    store = rt.execution.store
    with store.atomic():
        head = store.get('protection_head','main') or {}
        seq = head.get('seq',0)+1
        data = dict(seq=seq, at=now(), actor=actor, action=action, details=details, previous=head.get('mac',''))
        mac = hmac.digest(rt.execution.delivery.key, b'governance-v1:'+digest(data).encode(),'sha256').hex()
        store.save(EVENT,str(seq),dict(data,mac=mac),0,actor,'安全决策与使用记录')
        store.save('protection_head','main',dict(seq=seq,mac=mac),head.get('version',0),actor,'审计链')


def journal(rt):
    store = rt.execution.store
    with store.atomic():
        head = store.get('protection_head','main') or {}
        events = sorted(store.list(EVENT),key=lambda r:r['seq'])
    previous = ''
    valid = len(events)==head.get('seq',0)
    for i,event in enumerate(events,1):
        data = {k:v for k,v in event.items() if k not in SYSTEM and k!='mac'}
        mac = hmac.digest(rt.execution.delivery.key,b'governance-v1:'+digest(data).encode(),'sha256').hex()
        valid &= event['seq']==i and event['previous']==previous and hmac.compare_digest(event['mac'],mac)
        previous = mac
    return events[::-1], bool(valid and previous==head.get('mac',''))


def check_terms(terms, actor, purpose, actions):
    if not terms:
        return {}
    for rule in terms:
        if rule['state']!='active' or stamp(rule['expires'])<=datetime.now(timezone.utc):
            raise DomainError('来源许可未生效、已撤销或到期，请联系提供方重新授权。',403)
        if actor not in rule['subjects'] or purpose not in rule['purposes']:
            raise DomainError('提供方许可不覆盖当前账户或用途，请按原用途申请来源授权。',403)
    allowed=set.intersection(*(set(t['actions']) for t in terms))
    missing=set(actions)-allowed
    if missing:
        raise DomainError('来源使用约定不允许'+ '、'.join(ACTIONS[k] for k in sorted(missing))+'，需提供方调整约定。',403)
    return dict(purpose=purpose,actions=sorted(allowed),minimum=max(t['minimum'] for t in terms),
                expires=min(stamp(t['expires']) for t in terms).isoformat(),
                versions={t['id']:[t['version'],t['edition']] for t in terms})


def dependencies(rt,plan):
    from platform_core.resource_acl import plan_keys
    keys=set(plan_keys(rt,plan))
    for vid,version in (plan.get('view_versions') or {}).items():
        view=rt.execution.store.get('view',vid,version) or {}
        keys.update(view.get('field_versions') or {})
        keys.update(view.get('fields') or [])
    objects={}
    sources=set()
    from management.catalog.logical_tables import DESIGN,SOURCE
    catalog=rt.management.store
    while keys:
        key=keys.pop()
        if key in objects or not isinstance(key,str):
            continue
        o=catalog.get('object',key)
        if o and o.get('source_id'):
            sources.add(o['source_id'])
            objects[key]=o['version']
            if o['kind']=='field':
                objects['definition:'+key]=(catalog.get('field_definition',key) or {}).get('version')
                keys.add(o['parent_id'])
            if o['source_id']==SOURCE and o['kind']=='table':
                design=catalog.require(DESIGN,key)
                objects['design:'+key]=design['version']
                keys.update(design['view']['fields'])
                keys.update(design['view'].get('field_versions') or {})
    return sorted(sources),objects


def bind(rt,plan,actor,purpose):
    store=rt.execution.store
    if not store.list(RULE):
        return {}
    sources,objects=dependencies(rt,plan)
    terms=[t for sid in sources if (t:=store.get(RULE,sid))]
    if not terms:
        return {}
    actions={'compute'}
    if plan.get('output_mode')!='aggregate':
        actions.add('detail')
    if len(sources)>1 or sum((rt.management.store.get('object',k) or {}).get('kind')=='table' for k in objects)>1 or any(n.get('operation')=='join' for n in plan.get('nodes',[])):
        actions.add('join')
    result=check_terms(terms,actor,purpose,actions)
    result.update(sources=sources,objects=objects)
    return result


def verify(rt,plan,grant,stage,actor):
    saved=grant.get('protection',{})
    current=bind(rt,plan,actor,grant['purpose'])
    if saved!=current:
        raise DomainError('来源许可、数据版本或字段已变化，请重新确认查询并取得新授权。',403)
    if current and stage in ('submission','delivery_commit','retrieve'):
        audit(rt,actor,stage,grant=grant['id'],plan=plan['id'],sources=current['sources'],
              versions=current['versions'],purpose=current['purpose'])


def channel(rt,plan,action):
    if action not in ACTIONS:
        return
    records=rt.execution.store.list(RULE)
    if not records:
        return
    sources,_=dependencies(rt,plan)
    for r in records:
        if r['id'] in sources and (r['state']!='active' or action not in r['actions']
                                   or stamp(r['expires'])<=datetime.now(timezone.utc)):
            raise DomainError('来源使用约定当前不允许'+ACTIONS[action]+'，请联系提供方核对。',403)


def resident(rt,plan,user):
    rule=rt.execution.store.get(RULE,plan.get('source',''))
    if not rule:
        return {}
    actions={'compute','sandbox'}
    if plan.get('op')=='dataset':
        actions.add('detail')
    if ' + ' in plan.get('table',''):
        actions.add('join')
    from execution.weave import PRED
    if plan.get('op') in PRED or plan.get('op')=='forecast':
        actions.add('model')
    # Existing recipes have no generic group-size proof.
    if rule['minimum']>1:
        raise DomainError('该源端产品尚不能验证提供方的最小分组要求，请使用支持分组保护的统计查询。',403)
    return check_terms([rule],user['id'],'数据产品加工',actions)


def change(rt,user,body):
    store=rt.execution.store
    sid=body.get('source')
    op=body.get('op')
    if not isinstance(sid,str) or not sid:
        raise DomainError('请选择来源')
    actor=user['id']
    from platform_core.access import level_for
    with rt.execution.lock,store.atomic():
        old=store.get(RULE,sid) or {}
        if body.get('version')!=old.get('version',0):
            raise DomainError('约定版本已更新，请刷新',409)
        if op=='propose':
            if level_for(user)!=5:
                raise DomainError('仅管理员可登记约定',403)
            if sid not in sources_for(rt):
                raise DomainError('该来源未登记')
            if old.get('state')=='active':
                raise DomainError('请先撤销现行版本并核对影响范围',409)
            data={}
            for key in ('subjects','purposes','actions'):
                values=body.get(key)
                if not isinstance(values,list) or not 1<=len(values)<=100 or any(
                    not isinstance(v,str) or not v.strip() or len(v)>200 for v in values):
                    raise DomainError('请完整填写主体、用途及允许操作')
                data[key]=sorted({v.strip() for v in values})
            if set(data['actions'])-ACTIONS.keys() or 'compute' not in data['actions']:
                raise DomainError('请至少允许计算，并核对操作范围')
            for key in ('provider','edition'):
                value=body.get(key)
                if not isinstance(value,str) or not 1<=len(value.strip())<=100:
                    raise DomainError('请填写提供方审批账号和来源版本')
                data[key]=value.strip()
            if data['provider']==actor or data['provider'] in data['subjects']:
                raise DomainError('提供方审批人应独立于登记人和使用人')
            if not rt.account_store.account(data['provider']):
                raise DomainError('提供方审批账户不可用')
            end=stamp(body.get('expires'))
            minimum=body.get('minimum')
            if end<=datetime.now(timezone.utc) or type(minimum)!=int or not 1<=minimum<=100000:
                raise DomainError('请核对期限和最小分组数')
            data.update(minimum=minimum,expires=end.isoformat(),state='pending',registered=actor)
        else:
            if not old or op not in ('approve','revoke','reject'):
                raise DomainError('请检查操作')
            if actor!=old['provider'] and not (op=='revoke' and level_for(user)==5):
                raise DomainError('仅指定提供方可审核',403)
            if old['state']!=('active' if op=='revoke' else 'pending'):
                raise DomainError('约定状态已变化',409)
            if op=='approve' and stamp(old['expires'])<=datetime.now(timezone.utc):
                raise DomainError('约定已过期')
            data=dict(old,state={'approve':'active','reject':'rejected','revoke':'revoked'}[op])
        row=store.save(RULE,sid,data,old.get('version',0),actor,'来源使用约定')
        audit(rt,actor,op,source=sid,version=row['version'],edition=row['edition'])
    reconcile(rt)
    return row


def reconcile(rt):
    """Freeze affected capabilities immediately. Only workers can attest to completion."""
    e=rt.execution
    store=e.store
    if not store.list(RULE):
        return
    with e.lock,store.atomic():
        for rule in store.list(RULE):
            if rule['state']=='active' and stamp(rule['expires'])<=datetime.now(timezone.utc):
                store.save(RULE,rule['id'],dict(rule,state='expired'),rule['version'],'monitor','许可到期')
                audit(rt,'monitor','expired',source=rule['id'])
        affected={}
        for grant in store.list('grant'):
            protection=grant.get('protection')
            issue=store.get(INCIDENT,grant['id'])
            if issue and issue['state']=='contained':
                continue
            if not protection:
                plan=store.get('plan',grant['plan_id'],grant['plan_version'])
                if not plan or stamp(grant['expires_at'])<=datetime.now(timezone.utc):
                    continue
                try:
                    sources,_=dependencies(rt,plan)
                except DomainError:
                    continue
                if not any(store.get(RULE,s) for s in sources):
                    continue
                protection={'sources':sources}
            try:
                if grant['status']!='active' or stamp(grant['expires_at'])<=datetime.now(timezone.utc):
                    raise DomainError('任务许可已失效')
                verify(rt,e.get(grant['plan_id'],grant['plan_version']),grant,'monitor',grant['subject'])
            except DomainError as error:
                affected[grant['id']]=(grant,str(error),issue)
        if not affected:
            return
        jobs=store.list('job')
        caps=store.list('dataset_capability')
        links=store.list('query_file_link')
        for gid,(grant,reason,last) in affected.items():
            records=[]
            deliveries=[]
            for job in jobs:
                if job['grant_id']!=gid:
                    continue
                state=job['state']
                if job.get('delivery_id'):
                    deliveries.append(job['delivery_id'])
                if state in ('running','queued') and not job.get('cancel_requested'):
                    state='cancelled' if state=='queued' else state
                    job=e.update('job',job,dict(cancel_requested=True,cancel_reason=reason,state=state))
                records.append(dict(job=job['id'],status=state,receipt=job.get('stop_receipt'),
                    nodes={k:v.get('status') for k,v in job.get('nodes',{}).items()}))
            for cap in caps:
                if cap.get('delivery') in deliveries and not cap.get('revoked'):
                    store.save('dataset_capability',cap['id'],dict(cap,revoked=True),cap['version'],'monitor','来源许可失效')
            for link in links:
                if link.get('delivery_id') in deliveries and not link.get('revoked'):
                    store.save('query_file_link',link['id'],dict(link,revoked=True),link['version'],'monitor','来源许可失效')
            state='pending' if any(r['status'] in ('running','interrupted') and not r['receipt']
                                   for r in records) else 'contained'
            if not last or last['jobs']!=records:
                case=dict(reason=reason, jobs=records, deliveries=deliveries, state=state,
                          sources=protection['sources'],owner=grant['subject'])
                store.save(INCIDENT,gid,case,(last or {}).get('version',0),'monitor','许可变化处置')
                audit(rt,'monitor',state,grant=gid,**case)


def sources_for(rt):
    result={s['id']:s.get('name') or s['id'] for s in rt.management.store.list('source')}
    for obj in rt.management.store.list('object'):
        if obj.get('kind')=='table' and obj.get('status')=='active':
            result.setdefault(obj['source_id'],obj['source_id'])
    return result


def overview(rt,user):
    from platform_core.access import level_for
    store=rt.execution.store
    rules=store.list(RULE)
    if level_for(user)!=5:
        return dict(viewer=user['id'],terms=[r for r in rules if r['provider']==user['id']],actions=ACTIONS,admin=False)
    reconcile(rt)
    events,valid=journal(rt)
    flows=[]
    jobs={}
    products_by_delivery={}
    for job in store.list('job'):
        jobs.setdefault(job['grant_id'],[]).append(dict(id=job['id'],state=job['state'],
            delivery=job.get('delivery_id'),nodes={k:v.get('status') for k,v in job.get('nodes',{}).items()}))
    for kind in ('analysis_run','analysis_task','analysis_report','cleaning_product','dataset_quality_product',
                 'sandbox_version','research_reference','query_file_link','dataset_capability'):
        for item in store.list(kind):
            did=item.get('delivery_id') or item.get('delivery')
            if not isinstance(did,str):
                continue
            oid=item['id']
            if kind in ('dataset_capability','query_file_link'):
                oid=digest(oid)[:12]
            products_by_delivery.setdefault(did,[]).append(dict(kind=kind,id=oid,time=item['updated_at'],
                actor=item.get('owner') or item['updated_by'],revoked=item.get('revoked'),
                parent=item.get('parent') or item.get('run_id') or did))
    for group in jobs.values():
        for job in group:
            job['derived']=products_by_delivery.get(job['delivery'],[])
    for g in store.list('grant'):
        if not g.get('protection'):
            continue
        flows.append(dict(grant=g['id'],actor=g['subject'],plan=g['plan_id'],version=g['plan_version'],
                          jobs=jobs.get(g['id'],[]),protection=g['protection'],
                          state='已冻结' if store.get(INCIDENT,g['id']) else g['status']))
    for joint in store.list('federation_job'):
        if joint.get('protection'):
            incident=store.get(INCIDENT,joint['id'])
            flows.append(dict(plan=joint['id'],actor=joint['owner'],protection=joint['protection'],
                              method=joint['method'],state=incident['state'] if incident else joint['state']))
    products=[dict(id=p['id'],source=p['plan']['source'],owner=p['owner'],version=p.get('edition'),
                   state=p['status'],origin=p.get('origin'),protection=p.get('protection'))
              for p in rt.management.store.list('resident_product') if p.get('protection')]
    for product in products:
        try:
            if resident(rt,{'source':product['source']},{'id':product['owner']})!=product['protection']:
                product['state']='已冻结'
        except DomainError:
            product['state']='已冻结'
    return dict(viewer=user['id'],terms=store.list(RULE),actions=ACTIONS,admin=True,valid=valid,events=events,
                flows=flows,products=products,incidents=store.list(INCIDENT),
                sources=[dict(id=k,name=v) for k,v in sources_for(rt).items()],
                purposes=sorted({p['purpose'] for p in store.list('plan')}|{'数据产品加工','跨机构计算'}))
