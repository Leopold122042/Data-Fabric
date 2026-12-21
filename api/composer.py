import io
import json
import os
import time
import httpx
from concurrent.futures import ThreadPoolExecutor,as_completed
from fastapi.responses import Response
from platform_core.access import require_action
from platform_core.storage import DomainError,new_id
from execution import composer as c
from api import query_archive as archive, protected_access as access

def align_reads(steps,tables):
    """Resolve explicit branch dependencies before showing a model draft."""
    for read in steps:
        if read['op']!='read':
            continue
        table=tables[read['table']]
        available=table['fields']
        fields=list(dict.fromkeys(read.get('fields',[])))
        uses=[s for s in steps if str(s.get('input'))==str(read['id'])
              or (s['op']=='join' and str(s.get('right'))==str(read['id']))]
        needed=[]
        narrow=bool(uses) and not read.get('deliver') and not table.get('summary')
        for step in uses:
            if step['op'] not in ('aggregate','count','distinct_count','report','quality','select'):
                narrow=False
                continue
            cols=list(step.get('fields',[]))
            if step['op']=='aggregate':
                for metric in step.get('metrics',[]):
                    if metric['op']=='rows':
                        metric['fields']=[]
                    else:
                        cols.extend(metric.get('fields',[]))
            if not cols and step['op'] in ('quality','report'):
                narrow=False
            needed.extend(cols)
        if narrow and needed:
            fields=[f for f in fields if f in needed]
        fields=list(dict.fromkeys(fields+needed))
        missing=[f for f in fields if f not in available]
        if missing or not fields:
            name=table['source']+' / '+table['name']
            issue='没有字段 '+ '、'.join(missing) if missing else '未选择读取字段'
            return f"步骤 {read['id']} 的 {name} {issue}。请核对来源和字段。"
        read['fields']=fields
    return None


def propose(d,goal,previous,provider='ollama',*,correction=''):
    tables=list(d.tables)
    labels={i:[d.tables[t]['source'],d.tables[t].get('label') or d.tables[t]['name'],[k if f['access']=='明细' else k+'('+f['access']+')' for k,f in d.tables[t]['fields'].items()]] for i,t in enumerate(tables)}
    spec={k:[v,c.ops.OPS[k][3] if k in c.ops.OPS else ''] for k,v in c.METHODS.items()}
    prompt="""根据用户需求规划可执行步骤，只返回 JSON 对象。所有查询都返回步骤，无法确定时返回 {"question":"具体需要确认的问题"}。修改已有步骤时仅改用户要求部分，保留其余。不要增加用户没要求的日期、筛选或验收。
返回 {"steps":[{"id":"1","op":"read","table":0,"fields":["字段原名"],"deliver":true}]}。只有明确要求质量检查才加quality。
read 选表编号和实际列。local_ 为源端计算，product_ 为已有产品，直接选对应表编号，不需要 input。其余操作用 input 引用前序 id；可分支，多成果分别设 deliver=true。join 还要 right 引用另一个步骤，fields 为左右键，method 为 inner 或 left。filter 用一个字段，method 取 = != > >= < <= contains，value 为比较值。sort 的 method 取 asc 或 desc。first 用 value 设置条数。math 两列或一列与常数 value，method 为 + - * /，name 为新列。future 选择日期和数值列，value 为用户指定天数，method 取 linear 或 mean。涉及排名先排序。按照操作说明填写字段。普通数据统计统一使用 aggregate。quality和report允许指定字段子集。不同交付目标并列引用同一输入，禁止遗漏步骤。字段后的(源端)为权限提示，使用local_原地计算，字段名不含权限提示。普通明细也编排为read、filter、select。条件字段只用于筛选时，最后select用户要求的列。"""
    if any(t.get('summary') for t in d.tables.values()):prompt+=' 标有(沙箱)的字段用read读取，在受控环境继续加工。固定汇总规则的subject必须随分组字段一起读取，统计记录数用count仅按dimensions分组，统计独立主体数用distinct_count依次填dimensions和subject。直接引用read。不可擅自修改用户条件。'
    if not any(t.get('summary') for t in d.tables.values()):
        for legacy in ('count','distinct_count','group'):spec.pop(legacy,None)
    prompt+=json.dumps({i:d.tables[t]['summary'] for i,t in enumerate(tables) if 'summary' in d.tables[t]},ensure_ascii=False)
    prompt+=' 普通数据优先用aggregate一步多指标，fields仅为分组维度，全局为[]，metrics必填如[{"op":"distinct","fields":["id"],"name":"人数"},{"op":"mean","fields":["age"],"name":"平均年龄","digits":2}]。支持'+','.join(c.flexible_stats.LABELS)+'，统计记录数、行数、次数必须使用 {"op":"rows","fields":[],"name":"记录数"} 以包含空值行；count仅统计某字段非空数。distinct可联合多个字段，quantile设置percent。不同结果用并列步骤deliver=true。select可带aliases映射。join字段左右键成对重复。partition按所选字段输出valid完整行或missing缺失行，impute填补方法auto数值中位数其他众数、median、mean、mode、constant，均使用method。沙箱固定汇总仍用原授权规则。'
    spec['split']=['按对象划分数据集','一个对象标识字段，value为验证集百分比，默认20']
    prompt+=' 同一输入同一维度统计多个指标只生成一个aggregate步骤，不能拆开再join。aggregate的输出列是分组字段和metrics中的name，不含原始明细。未要求不添加报告、质量检查或排序。示例：按类别统计客户数、记录数和均价，读取分类、编号、价格后直接返回{"id":"2","op":"aggregate","input":"1","fields":["分类"],"metrics":[{"op":"distinct","fields":["编号"],"name":"客户数"},{"op":"rows","fields":[],"name":"记录数"},{"op":"mean","fields":["价格"],"name":"均价","digits":1}],"deliver":true}。'
    prompt+=' 中间读取步骤必须设deliver=false，只有用户明确要求同时交付原始明细时才将read设为deliver=true。每个read只选该表目录中下游需要的原始列，不要混入其他表的字段。若同时需要分组记录数和指定字段质量报告，aggregate与quality都直接引用同一个read，quality.fields只填指定的检查列，两个分支均交付。'
    if correction:
        prompt+=' 上次草案的字段校验失败，请根据目录重新规划，保留全部需求。'+correction
    current=[]
    for s in previous:
        current.append({**s,'table':tables.index(s['table']) if s.get('table') in tables else None})
    prompt+=' 优先选择与需求主题一致的同一数据集。关联必须逐步核对左右输入的真实输出列，必要时读取中间表并保留关联键。不同来源的同名编号不代表同一对象。缺少标签、映射或加工能力时用question询问，不得用无关数据替代。'
    links=[[tables.index(a),x,tables.index(b),y] for (a,x),(b,y) in getattr(d,'links',[])]
    data=json.dumps(dict(操作=spec,目录=labels,已确认关联=links,已有方案=current,需求=goal),ensure_ascii=False,separators=(',',':'))
    try:
        messages=[{'role':'system','content':prompt},{'role':'user','content':data}]
        if provider!='ollama':
            from management.intake.ollama import IntakeLLM
            parsed=IntakeLLM(provider=provider).complete_json(messages)
        else:
            from platform_core.model_queue import slot as model_slot
            with model_slot(), httpx.Client(timeout=120,trust_env=False) as client:
                result=client.post('http://127.0.0.1:11434/api/chat',json={'model':os.getenv('MEDFABRIC_OLLAMA_MODEL','gemma4:12b'),
                    'format':'json','think':False,'stream':False,'options':{'temperature':0,'num_ctx':max(8192,len(data)+1600)},
                    'messages':[{'role':'system','content':prompt},{'role':'user','content':data}]})
                result.raise_for_status()
                parsed=json.loads(result.json()['message']['content'])
        if parsed.get('question'):raise DomainError(str(parsed['question']))
        steps=parsed['steps']
        if not isinstance(steps,list) or not steps:raise DomainError('未生成操作，请补充目标或选择数据表。')
        for s in steps:
            if s['op'] in c.ROOTS:
                idx=int(s['table'])
                if idx<0:raise ValueError()
                s['table']=tables[idx]
        steps=c.bridge_inputs(steps,getattr(d,'links',[]),d.tables)
        issue=align_reads(steps,d.tables)
        if issue:
            if correction:raise DomainError(issue)
            return propose(d,goal,previous,provider,correction=issue)
        return steps
    except DomainError:raise
    except (httpx.HTTPError,ValueError,KeyError,TypeError,IndexError,AttributeError):
        raise DomainError('模型未返回可编辑方案，请重试或手动组合操作。') from None

def fresh(rt,user):
    u=rt.account_store.account(user['id'])
    if not u or u.get('must_change_password'):raise DomainError('账号状态已变化',403)
    require_action(u,'delivery.read')
    return u

def checked(rt,user,j,key,d=None,bindings=None):
    if d is None:d=c.Directory(rt,fresh(rt,user))
    access.attach_review(d,j)
    if bindings is None:bindings={}
    def visit(k):
        if k in bindings:return bindings[k]
        s=next(x for x in j['steps'] if x['id']==k)
        if j['bindings'][k].get('blocked'):raise DomainError(j['bindings'][k]['blocked'],403)
        original=j['bindings'][k]['keys']
        if 'deny' in d.modes(original) or any('discover' not in d.scope.rights(user,x) for x in original):
            raise DomainError('数据使用权限已经变化',403)
        b=d.bind(s,[visit(dep) for dep in s['deps']])
        if b!=j['bindings'][k]:raise DomainError('输入版本或权限变化，请重新核对该分支',409)
        bindings[k]=b
        return b
    return visit(key)

def execute(rt,user,j):
    store=rt.management.store
    jid=j['id']
    # Confirmation executes only the caller's own plan. Each step is rebound
    # against current grants by checked() before it can read or release data.
    if j['owner']!=user['id']:raise DomainError('只能执行自己的编织方案',403)
    require_action(user,'demand.create')
    require_action(user,'demand.sandbox')
    pending={s['id']:s for s in j['steps']}
    frames={}
    reused={}
    if j.get('resume'):
        prior=store.require(c.KIND,j['resume'])
        if prior['owner']==user['id'] and prior['status']=='partial':
            stamp,previous=c.CACHE.get(prior['id'],(0,{}))
            if time.time()-stamp<=3600:
                old={x['id']:x for x in prior['steps']}
                for s in j['steps']:
                    k=s['id']
                    if (k in previous and old.get(k)==s and prior['bindings'][k]==j['bindings'][k]
                        and all(a in reused for a in s['deps'])):
                        reused[k]=(previous[k],prior['records'][k])
    if j.get('auto_resume'):
        completed={k for k,r in prior['records'].items() if r['status']=='done'}
        if not completed<=reused.keys():
            raise DomainError('已完成分支的版本或权限已变化，请重新确认方案',409)
    records={}
    with c.LOCK:
        j=store.save(c.KIND,jid,dict(j,status='running',records={}),j['version'],user['id'],'确认执行')
    directory_versions={}
    directory_lock=c.threading.Lock()
    def work(s):
        start=time.monotonic()
        key=s['id']
        b=checked(rt,user,j,key)
        if s['op']=='read':
            sid=b['plans'][0]['source']
            reg=store.get('source',sid) or {}
            if reg.get('directory_job') or reg.get('origin'):
                from management.catalog.directory_jobs import fresh as refresh_directory
                from management.catalog.source_uploads import refresh_public_query
                from management.catalog.sources import SourceUnavailable
                refresh=refresh_directory if reg.get('directory_job') else refresh_public_query
                with directory_lock:
                    if sid not in directory_versions:
                        try:
                            directory_versions[sid]=(refresh(rt.management.catalog,reg),'实时检查')
                        except SourceUnavailable:
                            directory_versions[sid]=(reg,'使用上一次完整版本')
                    version,mode=directory_versions[sid]
                b=checked(rt,user,j,key)
                b=dict(b,directory_version=version,directory_mode=mode)
        if key in reused:
            frame,record=reused[key]
            return frame,dict(record,reused=j['resume'])
        if s['deps']:
            inputs=[frames[k] for k in s['deps']]
            if b.get('protected'):
                df=c.protected.apply(s,inputs,b,lambda:checked(rt,user,j,key))
            else:df=c.apply_step(s,inputs)
        else:df=c.fetch_frame(rt,user,s,b)
        if not df.columns.is_unique:raise DomainError('结果列重名，请调整输入列')
        rec=dict(id=key,columns=list(df.columns),rows=len(df),ms=round(1000*(time.monotonic()-start)),
                 lineage=c.lineage_for(s,df,[records[k] for k in s['deps']],b),status='done')
        if b.get('protected'):
            checked(rt,user,j,key)
            from platform_core.safeguards import audit
            audit(rt,user['id'],'受控计算完成',workflow=jid,step=key,operation=s['op'],sources=b['sources'],
                  policies=b['policies'],visible=b['visible'],minimum=b['minimum'])
            if not b['visible']:
                rec.pop('rows',None)
                rec.pop('ms',None)
                if s['op']!='read':
                    rec['columns']=[]
                    rec['lineage']={'受控结果':s['deps']}
        if b.get('directory_version'):
            rec.update(directory_revision=b['directory_version'].get('directory_revision') or b['directory_version'].get('origin_digest'),directory_mode=b['directory_mode'])
        if s['op']=='impute' and not b.get('protected'):rec['imputation']=df.attrs.get('imputation',{})
        return df,rec
    with ThreadPoolExecutor() as pool:
        while pending:
            batch=[s for s in pending.values() if all(k in records for k in s['deps'])]
            tasks={}
            for s in batch:
                key=s['id']
                del pending[key]
                if any(k not in frames for k in s['deps']):
                    records[key]=dict(status='skipped',error='上游未完成')
                else:tasks[pool.submit(work,s)]=key
            active={**records,**{k:dict(status='running') for k in tasks.values()}}
            j=store.save(c.KIND,jid,dict(j,records=active),j['version'],user['id'],'开始处理步骤')
            for f in as_completed(tasks):
                k=tasks[f]
                try:frames[k],records[k]=f.result()
                except Exception as ex:
                    records[k]=dict(status='failed',error=str(ex) if isinstance(ex,DomainError) else '请核对字段、数据类型和操作参数')
                active[k]=records[k]
                j=store.save(c.KIND,jid,dict(j,records=active),j['version'],user['id'],'更新步骤进度')
    outputs={s['id']:frames[s['id']] for s in j['steps'] if s['deliver'] and s['id'] in frames}
    with c.LOCK:
        for old,(stamp,_) in list(c.CACHE.items()):
            if stamp<time.time()-3600:c.CACHE.pop(old,None)
        c.CACHE[jid]=(time.time(),frames if len(frames)!=len(records) else outputs)
    def evict():
        with c.LOCK:c.CACHE.pop(jid,None)
    from threading import Timer
    timer=Timer(3600,evict)
    timer.daemon=True
    timer.start()
    return store.save(c.KIND,jid,dict(j,status='done' if len(frames)==len(records) else 'partial'),j['version'],user['id'],'记录实际执行血缘')

def handle(rt,user,action,b,reply):
    store=rt.management.store
    owner=user['id']
    if action=='catalog':
        d=c.Directory(rt,user)
        products={}
        for tid,table in d.tables.items():
            siblings={t['name']:t for t in d.tables.values() if t['source']==table['source']}
            for code,(_,names,_,_) in c.weave.RECIPES.items():
                if table['name'] not in names:continue
                try:
                    keys=[siblings[n]['fields'][f]['id'] for n in names for f in (c.weave.BASE+' '+c.weave.EXTRA[n]).split()]
                except KeyError:
                    continue
                actions=['compute']
                if len(names)>1 and code!='audit':actions.append('join')
                if code in c.weave.PRED:actions.append('model')
                if code=='fusion' or 'sandbox' in d.modes(keys):actions.append('sandbox')
                products.setdefault(tid,{})['product_'+code]=dict(keys=keys,actions=actions)
        return reply(dict(tables=d.tables,products=products,models=sorted(c.MODELS),forecast=sorted(c.source.REQUIRED),metrics=c.flexible_stats.LABELS,outputs={k:v[4] for k,v in c.ops.OPS.items()},methods=c.METHODS,roots=sorted(c.ROOTS),hints={**{k:v[3] for k,v in c.ops.OPS.items()},'split':'按唯一对象划分，同一对象只属于一个子集','count':'不选维度时统计全部行数','quality':'不选择时检查全部列','report':'不选择时分析全部列','dedup':'按选中字段去重，默认整行比较'}))
    if action=='saved':
        saved=archive.entries(rt.execution.store,owner)
        jobs={j['id']:j for j in store.list(c.KIND) if j['owner']==owner}
        return reply(dict(items=[dict(id=k,goal=jobs[k]['goal'],**v) for k,v in saved.items() if k in jobs]))
    if action=='list':
        return reply(dict(items=[dict(id=j['id'],goal=j['goal'],edition=j.get('edition',1),parent=j.get('parent'),status=j['status'],at=j['updated_at']) for j in sorted(store.list(c.KIND),key=lambda i:i['updated_at'],reverse=True) if j['owner']==owner]))
    if action in ('suggest','save'):
        require_action(user,'demand.create')
        d=c.Directory(rt,user)
        if action=='suggest':
            require_action(user,'demand.understand')
            from api import lung_training
            if lung_training.matches(b['goal']):
                return reply(dict(training=lung_training.propose(rt,user,b['goal'],b.get('provider','ollama'),b.get('prior'))))
            return reply(dict(steps=propose(d,b['goal'],b.get('steps',[]),b.get('provider','ollama'))))
        steps=c.normalize(b['steps'])
        bindings=c.bind_all(d,steps)
        resume=b.get('resume')
        if resume and store.require(c.KIND,resume)['owner']!=owner:raise DomainError('无权复用该任务',403)
        parent=b.get('parent')
        if b.get('refresh_of'):parent=store.require(c.KIND,b['refresh_of']).get('parent')
        prior=store.require(c.KIND,parent) if parent else {}
        if prior and prior['owner']!=owner:raise DomainError('无权引用此版本',403)
        job=dict(parent=parent,edition=prior.get('edition',1)+1 if prior else 1,owner=owner,resume=resume,goal=b['goal'],steps=steps,bindings=bindings,status='pending',records={},issues=c.input_issues(steps))
        if b.get('refresh_of'):
            old=store.require(c.KIND,b['refresh_of'])
            if old['owner']!=owner:raise DomainError('无权刷新此方案',403)
            if old['status']!='pending' or old['version']!=b.get('version'):
                raise DomainError('方案已更新，请重新打开',409)
            if old['goal']!=job['goal'] or old.get('resume')!=resume:
                raise DomainError('请另存修改后的方案')
            if old['steps']==steps:
                access.attach_review(d,old)
                job['bindings']=bindings=c.bind_all(d,steps)
                if old['bindings']==bindings:return reply(old)
            return reply(store.save(c.KIND,old['id'],job,old['version'],owner,'重新核对待确认方案权限'))
        return reply(store.save(c.KIND,new_id('FLOW'),job,0,owner,'保存待确认方案'))
    j=store.require(c.KIND,b.get('id',''))
    if j['owner']!=owner:raise DomainError('无权查看此方案',403)
    if action=='request' and b.get('channel')=='plan':
        return reply(access.plan_request(rt,user,j,b))
    if action in ('request','grants'):
        return reply(access.request(rt,user,j,b,action,checked))
    if action=='persist':return reply(archive.persist(rt,user,j,c.CACHE,checked))
    if action=='delete-saved':
        if b.get('confirmed') is not True:raise DomainError('请确认删除保存的结果')
        with c.LOCK:c.CACHE.pop(j['id'],None)
        return reply(archive.remove(rt.execution.store,owner,j['id']))
    if action=='continue':
        if j['status']!='partial' or b.get('version')!=j['version']:
            raise DomainError('任务已变化，请重新打开',409)
        old=j['bindings']
        waiting={k for k,v in old.items() if v.get('blocked')}
        if not waiting or any(k not in waiting and r['status']!='done' for k,r in j['records'].items()):
            raise DomainError('请先检查未完成步骤',409)
        d=c.Directory(rt,user)
        bindings=c.bind_all(d,j['steps'])
        if any(bindings[k]!=v for k,v in old.items() if k not in waiting):
            raise DomainError('已完成分支的版本或权限已变化，请重新确认方案',409)
        if not any(not bindings[k].get('blocked') for k in waiting):
            return reply({'waiting':True})
        # Keep the original delivery and its approval history intact.
        with store.atomic():
            prior=store.require(c.KIND,j['id'])
            if prior['version']!=j['version']:raise DomainError('任务已变化，请重新打开',409)
            if prior.get('continuation'):return handle(rt,user,'get',dict(id=prior['continuation']),reply)
            child=store.save(c.KIND,new_id('FLOW'),dict(owner=owner,steps=j['steps'],goal=j['goal'],
                parent=j['id'],edition=j.get('edition',1)+1,resume=j['id'],auto_resume=True,
                bindings=bindings,status='pending',records={},issues=c.input_issues(j['steps'])),0,owner,'按原方案继续已授权分支')
            store.save(c.KIND,j['id'],dict(j,continuation=child['id']),j['version'],owner,'关联续执行版本')
        j=child
    if action in ('execute','continue'):
        if action=='execute' and (j['status']!='pending' or j['version']!=b.get('version') or b.get('confirmed') is not True):raise DomainError('请重新确认当前方案',409)
        issues=c.input_issues(j['steps'])
        for step in j['steps']:
            if step['op']=='join' and step['id'] in issues:
                raise DomainError('关联步骤 '+step['id']+' 无法执行。'+issues[step['id']])
        execute(rt,user,j)
        j=store.require(c.KIND,j['id'])
        if j['status'] in ('done','partial') and any(j['bindings'][s['id']].get('protected') and s['deliver'] and j['records'].get(s['id'],{}).get('status')=='done' for s in j['steps']):
            archive.persist(rt,user,j,c.CACHE,checked)
    if action in ('get','execute','continue'):
        d=c.Directory(rt,user)
        verified={}
        for k,info in j['bindings'].items():
            if any('discover' not in d.scope.rights(user,x) for x in info['keys']) or 'deny' in d.modes(info['keys']):raise DomainError('方案目录权限已变化',403)
            if info.get('blocked'):continue
            if info.get('special_plan'):
                try:checked(rt,user,j,k,d,verified)
                except DomainError:
                    info.update(visible=False,download=False,blocked='专项审批已失效，请刷新权限后重新申请。')
                    j['records'].get(k,{}).pop('rows',None)
            if info.get('protected'):
                if j['status'] in ('done','partial'):
                    try:checked(rt,user,j,k,d,verified)
                    except DomainError:
                        info.update(visible=False,download=False,review=False,blocked='策略或数据版本变化，请重新核对方案')
                        j['records'].pop(k,None)
                if not info.get('visible'):j['records'].get(k,{}).pop('rows',None)
                continue
            rights=set.intersection(*(d.scope.rights(user,x) for x in info['keys']))
            if not info['visible'] or (not any(p.get('masked') for p in info['plans']) and 'view' not in rights and ('summary' not in rights or any(p.get('op')=='dataset' and 'location' not in p for p in info['plans']))):
                info.update(visible=False,download=False)
                j['records'].get(k,{}).pop('rows',None)
        return reply(dict(j,issues=c.input_issues(j['steps']),grants=access.mine(store,j),saved=bool(archive.entries(rt.execution.store,owner,j['id']))))
    if action not in ('preview','download'):raise DomainError('未知交付操作')
    key=b.get('key')
    if not any(s['id']==key and s['deliver'] for s in j['steps']):raise DomainError('请选择交付项')
    binding=checked(rt,user,j,key)
    special=binding.get('protected') and not binding['visible']
    if special:access.authorize(rt,user,j,key,action,binding)
    elif not binding['visible']:raise DomainError('请申请相应数据的查看权限',403)
    stamp,outputs=c.CACHE.get(j['id'],(0,{}))
    df=outputs[key] if time.time()-stamp<=3600 and key in outputs else archive.read(rt.execution.store,owner,j['id'],key,rt if binding.get('protected') else None)
    if binding.get('protected'):
        from platform_core.safeguards import audit
        audit(rt,owner,'沙箱交付请求',workflow=j['id'],step=key,channel=action,special=special)
    if action=='download':
        if not special and not binding['download']:raise DomainError('没有此成果的下载权限',403)
        from csv import QUOTE_ALL
        def excel_text(v):
            return "'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v
        export=df.copy()
        export.columns=[excel_text(v) for v in export.columns]
        for col in export.columns:export[col]=export[col].map(excel_text)
        data=export.to_csv(index=False,quoting=QUOTE_ALL).encode('utf-8-sig')
        checked(rt,user,j,key)
        if special:access.authorize(rt,user,j,key,action,binding,True)
        return Response(data,media_type='text/csv',headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="result.csv"'})
    offset=max(0,int(b.get('offset',0)))
    if binding.get('protected') and offset>=200:raise DomainError('在线预览限前 200 条',403)
    if special:access.authorize(rt,user,j,key,action,binding,True)
    checked(rt,user,j,key)
    return reply(json.loads(df.iloc[offset:min(200,offset+100) if binding.get('protected') else offset+100].to_json(orient='split',index=False,date_format='iso')))

