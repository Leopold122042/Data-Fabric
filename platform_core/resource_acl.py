from contextvars import ContextVar
from datetime import datetime, timezone
from platform_core.storage import DomainError

POLICY='resource_rule'
TEMP='resource_request'
ACTIONS={'discover':'资源发现','overview':'数据总览','view':'原交付明细','mask':'脱敏查看','compute':'统计计算',
         'sandbox':'科研沙箱','model':'模型计算','download':'数据下载','qr':'二维码','token':'API 令牌','join':'组合查询'}
ALL=set(ACTIONS)
BASIC={'discover','overview'}
ANALYSIS=BASIC|{'compute','sandbox','model','join','token'}
TEMPLATES={'仅发现':['discover'],'总览':sorted(BASIC),'可用不可见':sorted(ANALYSIS),
           '脱敏使用':sorted(ANALYSIS|{'mask'}),'完整使用':sorted(ALL)}
state=ContextVar('resource_permissions',default=None)


def default(level,grade):
    if level==5 or grade==1:return ALL.copy()
    if level==1:return set()
    if grade==2:return ALL.copy()
    if grade==3:return BASIC.copy() if level==2 else ANALYSIS|{'mask','qr'}
    if grade==4:return set() if level==2 else ANALYSIS|{'qr'}
    return {'discover'} if level>=3 else set()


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
        self.index={}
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
                parent=tid,grade=grade,signature=row['signature'],review=row['review'],reason=row['reason'])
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
                    self.grants.setdefault((key,req['owner']),[]).append(req)

    def resolve(self,obj):
        if isinstance(obj,str):return obj if obj in self.resources else None
        if not isinstance(obj,dict):return None
        if obj.get('id') in self.resources:return obj['id']
        return self.index.get((obj.get('source_id') or obj.get('source'),obj.get('table') or obj.get('name')))

    def rights(self,user,key):
        from platform_core.access import level_for
        level=level_for(user)
        if level==5:return ALL.copy()
        obj=self.resources.get(key)
        if not obj:return set()
        uid=user.get('id','')
        chain=[key]
        while self.resources[chain[-1]]['parent']:
            chain.append(self.resources[chain[-1]]['parent'])
        base=default(level,obj['grade'])
        if obj.get('review') and obj['grade']>=3:base &= BASIC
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
        rights=(base|grants)-denies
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
        return ('discover' in self.rights(user,key) or
                any('discover' in self.rights(user,f) for f in self.children.get(key,[])))

    def require(self,user,keys,action):
        denied=[k for k in keys if action not in self.rights(user,k)]
        if denied:raise Missing(self,user,denied,action)


class Missing(DomainError):
    def __init__(self,scope,user,keys,action):
        self.resources=[k for k in dict.fromkeys(keys) if scope.visible(user,k)]
        self.action=action
        super().__init__('当前账户缺少'+ACTIONS[action]+'权限，可向管理员申请。',403)


def plan_keys(runtime,plan):
    ids=set()
    for node in plan.get('nodes',[]):
        if node.get('operation')=='view':
            view=runtime.execution.store.get('view',node['view_id']) or {}
            ids.update(view.get('fields',[]))
            for f in view.get('filters') or []:
                if isinstance(f,dict) and f.get('field_id'):ids.add(f['field_id'])
        if node.get('operation')=='service':
            s=runtime.management.store.get('service',node.get('service_id','')) or {}
            ids.update(s.get('source_objects',[]))
    policy=plan.get('output_policy') or {}
    for c in (policy.get('columns',{}) if policy.get('origin')=='catalog' else {}).values():
        ids.update(f['id'] for f in c.get('source_fields',[]) if f.get('id'))
    for f in ((plan.get('execution_policy') or {}).get('scope') or {}).get('filters') or []:
        if isinstance(f,dict) and f.get('field_id'):ids.add(f['field_id'])
    return ids


def explicit_view(runtime,user,plan):
    # Never promote a composite just because its individual inputs are public.
    from platform_core.access import level_for
    if level_for(user)==5:return verified_admin(runtime,user)
    scope=current(runtime)
    keys=plan_keys(runtime,plan)
    if not keys or not all('view' in scope.rights(user,k) for k in keys):return False
    return all(any(scope.valid(rule,k) and 'view' in rule.get('actions',[]) and not expired(rule)
                   and rule.get('mode','allow')=='allow' and not rule.get('removed')
                   for rid in lineage(scope,k)
                   for rule in [scope.rules.get((rid,'level:'+str(level_for(user)))),
                                scope.rules.get((rid,'user:'+user['id'])),
                                *scope.grants.get((rid,user['id']),[])] if rule)
               for k in keys)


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
    from platform_core.access import level_for
    if level_for(user)==5:return ALL.copy()
    scope=current(runtime)
    keys=plan_keys(runtime,plan)
    if not keys:raise Missing(scope,user,[],'discover')
    if action:scope.require(user,keys,action)
    tables={scope.resources[k]['parent'] if scope.resources[k]['kind']=='field' else k
            for k in keys if k in scope.resources}
    if len(tables)>1:scope.require(user,keys,'join')
    return set.intersection(*(scope.rights(user,k) for k in keys))
