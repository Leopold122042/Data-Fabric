from contextvars import ContextVar
from datetime import datetime, timezone
from platform_core.storage import DomainError

POLICY='resource_rule'
TEMP='resource_request'
ACTIONS={'discover':'资源发现','overview':'数据总览','view':'原交付明细','mask':'脱敏查看','compute':'统计计算',
         'sandbox':'数据沙箱','model':'模型计算','summary':'汇总产品查看','product':'汇总产品下载','download':'数据下载','qr':'二维码','token':'API 令牌','join':'组合查询'}
ALL=set(ACTIONS)
BASIC={'discover','overview'}
ANALYSIS=BASIC|{'compute','sandbox','model','join','token'}
USE=BASIC|{'compute','sandbox','model','join'}
TEMPLATES={'受控计算与汇总查看':sorted(USE|{'summary'}),'沙箱与汇总产品下载':sorted(USE|{'summary','product'}),'沙箱使用（无明细）':sorted(USE),'查看脱敏数据':sorted(USE|{'mask'}),
           '查看明细（不含下载）':sorted(USE|{'view'}),'仅发现':['discover'],'总览':sorted(BASIC),'可用不可见':sorted(ANALYSIS),
           '脱敏使用':sorted(ANALYSIS|{'mask'}),'完整使用':sorted(ALL)}
state=ContextVar('resource_permissions',default=None)


def default(level,grade):
    if level not in range(1,6) or grade not in range(1,6):return set()
    if level==5 or grade==1 or (grade==2 and level>=2):return ALL.copy()
    if grade==5:return {'discover'} if level>=3 else set()
    if grade==4 and level==1:return set()
    if level==4 and grade==3:return ANALYSIS|{'view','mask','qr'}
    if level>=grade:return ANALYSIS|{'mask','qr'}
    return USE.copy()


def expired(entry):
    return bool(entry.get('expires') and datetime.fromisoformat(entry['expires'])<=datetime.now(timezone.utc))


def current(runtime=None):
    ctx=state.get()
    if not ctx or (runtime and ctx['runtime'] is not runtime):
        return Scope(runtime) if runtime else None
    if 'scope' not in ctx:ctx['scope']=Scope(ctx['runtime'])
    return ctx['scope']


class Scope:
    def __init__(self,runtime):
        from management.catalog.grading import catalog_rows
        store=runtime.management.store
        self.store=store
        self.resources={}
        self.children={}
        self.rules={}
        self.grants={}
        self.all_grants={}
        self.index={}
        self.confirmed={d['id'] for d in store.list('field_definition') if d.get('status')=='confirmed'}
        grades={f['id']:f for f in catalog_rows(store)}
        sources={s['id']:s.get('name') or s['id'] for s in store.list('source')}
        objects=[o for o in store.list('object') if o.get('status')=='active']
        for t in objects:
            if t.get('kind')!='table':continue
            sid=t.get('source_id')
            if not sid:continue
            key='source:'+sid
            label=sources.get(sid,sid)
            self.resources.setdefault(key,dict(id=key,name=label,kind='source',grade=1,parent=None))
            name=t.get('table') or t['name']
            self.resources[t['id']]=dict(id=t['id'],name=label+' / '+name,kind='table',grade=1,parent=key)
            self.index[(sid,name)]=t['id']
            self.children[t['id']]=[]
        for f in objects:
            tid=f.get('parent_id')
            if f['id'] not in grades or tid not in self.children:continue
            row=grades[f['id']]
            grade=row['level']
            table=self.resources[tid]
            self.resources[f['id']]=dict(id=f['id'],name=table['name']+' / '+f['name'],kind='field',
                parent=tid,grade=grade,signature=row['signature'],review=row['review'],manual=row['manual'],reason=row['reason'])
            self.children[tid].append(f['id'])
            table['grade']=max(table['grade'],grade)
            src=self.resources[table['parent']]
            src['grade']=max(src['grade'],grade)
        for tid,fields in self.children.items():
            if not fields:
                self.resources[tid]['grade']=5
                self.resources[self.resources[tid]['parent']]['grade']=5
        for rule in store.list(POLICY):
            self.rules[(rule['resource'],rule['subject'])]=rule
        for req in store.list(TEMP):
            if req['status']=='已批准':
                for key in req['approved']:
                    grant={**req,'actions':req['granted_fields'].get(key,[])} if 'granted_fields' in req else req
                    self.all_grants.setdefault((key,req['owner']),[]).append(grant)
                    if req.get('scope','resource')=='resource':
                        self.grants.setdefault((key,req['owner']),[]).append(grant)

    def resolve(self,obj):
        if isinstance(obj,str):return obj if obj in self.resources else None
        if not isinstance(obj,dict):return None
        if obj.get('id') in self.resources:return obj['id']
        return self.index.get((obj.get('source_id') or obj.get('source'),obj.get('table') or obj.get('name')))

    def rights(self,user,key,*,review_actions=()):
        from platform_core.access import level_for
        level=level_for(user)
        obj=self.resources.get(key)
        if not obj:return set()
        uid=user.get('id','')
        chain=[key]
        while self.resources[chain[-1]]['parent']:
            chain.append(self.resources[chain[-1]]['parent'])
        base=default(level,obj['grade'])
        if level<5 and obj.get('review') and obj['grade']>=3:
            # An automated grade disagreement must not imply a raw-view grant.
            eligible=(obj['grade']<5 and key in self.confirmed
                      and not obj.get('manual') and obj.get('reason')!='来源或业务语义未明确')
            base &= USE if eligible else BASIC
        grants=set()
        denies=set()
        for rid in reversed(chain):
            for subject in ('level:'+str(level),'user:'+uid):
                rule=self.rules.get((rid,subject))
                if not rule or rule.get('removed') or expired(rule):continue
                if rule['mode']=='deny':denies.update(rule['actions'])
                elif self.valid(rule,key):
                    if subject.startswith('level:'):base=set(rule['actions'])
                    else:grants.update(rule['actions'])
                else:base &= BASIC
            for req in self.grants.get((rid,uid),[]):
                if not expired(req) and self.valid(req,key):grants.update(req['actions'])
        # Resolve legacy grants at read time, without editing signed approval records.
        effective=base|grants
        if 'sandbox' in effective:
            effective |= USE
        if review_actions and 'discover' in effective:
            effective=effective|set(review_actions)
        rights=effective-denies
        if 'download' in denies:rights.discard('product')
        return rights if 'discover' in rights else set()

    def valid(self,rule,key):
        item=self.resources[key]
        if item['kind']!='field':return True
        saved=rule.get('baseline',{}).get(key)
        return bool(saved and item['grade']<=saved[0] and item['signature']==saved[1])

    def baseline(self,ids):
        selected=set(ids)
        return {k:[v['grade'],v['signature']] for k,v in self.resources.items() if v['kind']=='field'
                and (k in selected or v['parent'] in selected or self.resources[v['parent']]['parent'] in selected)}

    def visible(self,user,key):
        obj=self.resources.get(key)
        if not obj:return False
        if obj['kind']=='source':
            return any(self.visible(user,t) for t in self.children if self.resources[t]['parent']==key)
        if obj['kind']=='table' and self.children.get(key):
            return any(self.visible(user,f) for f in self.children[key])
        rights=self.rights(user,key)
        return BASIC<=rights and bool(rights & {'sandbox','compute','mask','view'})

    def discoverable(self,user,key):
        return ('discover' in self.rights(user,key) or
                any('discover' in self.rights(user,f) for f in self.children.get(key,[])))

    def require(self,user,keys,action):
        denied=[k for k in keys if action not in self.rights(user,k)]
        if denied:raise Missing(self,user,denied,action)


class Missing(DomainError):
    def __init__(self,scope,user,keys,action):
        self.resources=[k for k in dict.fromkeys(keys) if scope.discoverable(user,k)]
        self.action=action
        super().__init__('当前资源已不在可用范围内，请刷新列表或按用途申请。' if action=='discover' else
                         '缺少'+ACTIONS[action]+'权限，请申请本次数据范围。' if action in USE-BASIC else
                         '当前账户缺少'+ACTIONS[action]+'权限，可向管理员申请。',403)


def plan_keys(runtime,plan):
    ids=set()
    for node in plan.get('nodes',[]):
        if node.get('operation')=='view':
            view=runtime.execution.store.get('view',node['view_id']) or {}
            ids.update(view.get('fields',[]))
            for f in view.get('filters') or []:
                if isinstance(f,dict) and (f.get('field_id') or f.get('field')):ids.add(f.get('field_id') or f['field'])
        if node.get('operation')=='service':
            s=runtime.management.store.get('service',node.get('service_id','')) or {}
            ids.update(s.get('source_objects',[]))
    policy=plan.get('output_policy') or {}
    for c in (policy.get('columns',{}) if policy.get('origin')=='catalog' else {}).values():
        ids.update(f['id'] for f in c.get('source_fields',[]) if f.get('id'))
    for f in ((plan.get('execution_policy') or {}).get('scope') or {}).get('filters') or []:
        if isinstance(f,dict) and (f.get('field_id') or f.get('field')):ids.add(f.get('field_id') or f['field'])
    return ids


def explicit_view(runtime,user,plan):
    # Never promote a composite just because its individual inputs are public.
    from platform_core.access import level_for
    if level_for(user)==5:return verified_admin(runtime,user)
    scope=current(runtime)
    keys=plan_keys(runtime,plan)
    if not keys or not all('view' in scope.rights(user,k) for k in keys):return False
    from management.catalog.grading import decide
    if level_for(user)==4 and decide(runtime,plan)['level']<=3:return True
    return all(has_explicit_view(scope,user,k) for k in keys)


def has_explicit_view(scope,user,k):
    from platform_core.access import level_for
    return any(scope.valid(rule,k) and 'view' in rule.get('actions',[]) and not expired(rule)
                   and rule.get('mode','allow')=='allow' and not rule.get('removed')
                   for rid in lineage(scope,k)
                   for rule in [scope.rules.get((rid,'level:'+str(level_for(user)))),
                                scope.rules.get((rid,'user:'+user['id'])),
                                *scope.grants.get((rid,user['id']),[])] if rule)


def lineage(scope,key):
    while key in scope.resources:
        yield key
        key=scope.resources[key]['parent']


def verified_admin(runtime,user):
    from platform_core.access import level_for
    if not user or level_for(user)!=5 or user.get('role')!='platform':return False
    account=runtime.account_store.account(user['id'])
    return bool(account and level_for(account)==5 and not account.get('must_change_password'))


def plan_rights(runtime,user,plan,action=None):
    from platform_core.residency import guard_plan
    guard_plan(runtime,plan,action)
    from platform_core.access import level_for
    scope=current(runtime)
    keys=plan_keys(runtime,plan)
    if not keys:
        if level_for(user)==5 and (plan.get('output_policy') or {}).get('origin')!='catalog':
            return ALL.copy()
        raise Missing(scope,user,[],'discover')
    if action:scope.require(user,keys,action)
    tables={scope.resources[k]['parent'] if scope.resources[k]['kind']=='field' else k
            for k in keys if k in scope.resources}
    if len(tables)>1:scope.require(user,keys,'join')
    return set.intersection(*(scope.rights(user,k) for k in keys))


def delivery_access(runtime,user,plan,grade,eligible,metadata,small,flow_id=None):
    """Explain only resources already in this delivery, without enlarging its scope."""
    from platform_core.access import level_for
    from management.catalog.grading import switches
    from platform_core.residency import guard_plan
    scope=current(runtime)
    keys=sorted(plan_keys(runtime,plan))
    choices=[]
    notes=[]
    info=dict(choices=choices,notes=notes)
    if metadata or grade['level']==5:
        notes.append('本次交付仅提供结构信息，普通授权不能解锁本次明细。')
        return info
    if level_for(user)==5:
        notes.append('当前为最高账户等级。分组保护、汇总校验和资源禁用策略仍然生效。')
        return info
    if not keys or any(k not in scope.resources or not scope.discoverable(user,k) for k in keys):
        notes.append('本次结果无法按资源追加授权，请联系管理员核对交付范围。')
        return info
    rights={k:scope.rights(user,k) for k in keys}
    channels=switches(runtime.management.store,grade['level'])
    pending=[q for q in runtime.management.store.list(TEMP) if q['owner']==user['id']
             and q.get('flow')==flow_id and q['status']=='待审批'] if flow_id else []
    def add(action,effect,explicit=False):
        ids=[k for k in keys if action not in rights[k] or (explicit and not has_explicit_view(scope,user,k))]
        if not ids:return
        for k in ids:
            for rid in lineage(scope,k):
                for subject in ('user:'+user['id'],'level:'+str(level_for(user))):
                    rule=scope.rules.get((rid,subject))
                    if rule and not rule.get('removed') and not expired(rule) and rule['mode']=='deny' and (
                        action in rule['actions'] or action=='product' and 'download' in rule['actions']
                        or action=='sandbox' and 'compute' in rule['actions']):
                        notes.append(ACTIONS[action]+'已被明确禁止，需管理员先调整资源策略。')
                        return
        waiting=all(any(k in q['resources'] and action in q.get('requested_fields',{}).get(k,q['requested']) for q in pending) for k in ids)
        choices.append(dict(action=action,pending=waiting,label=ACTIONS[action],effect=effect,resources=ids,
                            names=[scope.resources[k]['name'] for k in ids]))
    if plan.get('output_mode')!='aggregate':
        add('view','仅允许在线查看本次授权范围，标识字段仍受交付约定限制，不含下载。',grade['level']>=3)
        if not small:add('mask','仅显示掩码样例，不显示原值。')
    required=grade.get('decision',{}).get('action')
    if required=='compute' and channels['sandbox']:
        add('compute','允许统计计算。查看汇总仍须通过输出校验。')
    if required=='summary' and not small:
        add('summary','允许在线查看本次数据范围内通过校验的汇总产品。下载权限单独核对。')
    if small:notes.append('未达到最小分组要求，不能通过申请取消分组保护。')
    elif not channels['sandbox']:notes.append('当前分级策略未开放数据沙箱。')
    elif not eligible and (plan.get('output_mode')!='aggregate' or required in ('sandbox','compute')):
        add('sandbox','允许在沙箱中处理数据，不开放原始明细。')
    if eligible:
        export=channels['product']
        try:guard_plan(runtime,plan,'download')
        except DomainError:export=False
        if not export:notes.append('分级或交付策略限制下载，普通授权不能解除。')
        elif not all('product' in r for r in rights.values()):
            add('product','仅下载通过分组保护的沙箱汇总产品，不含原始数据。')
    return info
