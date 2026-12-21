"""B local execution plane: immutable plans, guarded jobs, bounded scheduling and evidence."""
import json,threading,time
from datetime import datetime,timezone
from platform_core.storage import DomainError,new_id,now
from platform_core.accounts import BOOTSTRAP_ACCOUNTS
from execution.security.control import Security,timestamp
from execution.delivery import Delivery, DeliveryQualityError
from execution.query.engine import Queries
from execution.query import fallback
from management.catalog.sources import SourceUnavailable
from execution.medical import aggregate
from contracts.execution.constraints import fingerprint,normalize
from execution.constraints import compile_node,verify_plan_policy,metadata_result
from execution.security.output_policy import medical_output_policy,metadata_output_policy,view_output_policy,sensitive_output_allowed


class Execution:
    def __init__(self,runtime):
        self.runtime=runtime;self.management=runtime.management
        self.evidence=self.management.evidence;self.store=self.evidence.store
        self.security=Security(self.store,catalog_store=self.management.store);self.delivery=Delivery(self.store,self.security);self.delivery.runtime=runtime;self.queries=Queries(self.management,self.store)
        self.lock=threading.RLock();self.security.lock=self.lock;self.stop=threading.Event();self.workers=[];self.ready=threading.Event()
        self.security.plan_validator=self.current
        self.security.protection_runtime=runtime
    def start(self):
        for job in self.store.list('job'):
            if job['state']=='running':self.update('job',job,{'state':'interrupted','error':'进程重启，需人工重试'})
        for i in range(2):
            t=threading.Thread(target=self.loop,daemon=True,name='execution-worker-'+str(i));self.workers.append(t);t.start()
        from execution.federation import monitor_sites
        sites=threading.Thread(target=monitor_sites,args=(self,),daemon=True,name='site-monitor')
        self.workers.append(sites)
        sites.start()
        monitor=threading.Thread(target=self.monitor,daemon=True,name='execution-control-monitor');self.workers.append(monitor);monitor.start()
    def close(self):
        self.stop.set();self.ready.set()
        for t in self.workers:t.join(timeout=6)
    def update(self,kind,obj,changes,actor='execution'):
        return self.store.save(kind,obj['id'],{**obj,**changes},obj['version'],actor,'执行状态更新')
    def get(self,plan_id,version):return self.store.require('plan',plan_id,version)
    def snapshot(self,kind,obj,dependencies):
        return self.management.register_design({'object_kind':kind,'object_id':obj['id'],'object_version':obj['version'],
            'environment':self.store.environment,'definition':obj,'dependencies':dependencies})
    def plan(self,body,actor,*,dataset_service=None):
        sid=body.get('spec_id');spec=None
        if sid:
            spec=self.management.store.require('spec',sid,body.get('spec_version'))
            if not spec['confirmed']:raise DomainError('规格未人工确认')
            demand=self.management.store.require('demand',spec['demand_id'])
            requester_owner=demand.get('requester_id') or ('demo-requester' if demand.get('created_by')=='demo-platform' else None)
            if actor not in (demand.get('created_by'),requester_owner,'demo-platform'):
                raise DomainError('无权使用他人的任务规格',403)
        elif body.get('scenario')!='medical':raise DomainError('需选择A侧已确认规格')
        if sid and body.get('scenario')=='medical':raise DomainError('医疗快捷样例不能替代已确认规格的执行条件')
        policy=normalize(spec['specification']) if spec else None
        if (policy and policy.get('quality_verification')=='unverified'
                and not (spec.get('quality_review') or {}).get('acknowledged')):
            raise DomainError('任务规格尚未记录对未自动验证质量要求的确认，需重新确认规格',409)
        mode=body.get('output_mode',policy['output_mode'] if policy else 'aggregate')
        if policy and mode!=policy['output_mode']:raise DomainError('方案输出粒度与确认规格不一致',403)
        if mode not in ('aggregate','object'):raise DomainError('输出粒度非法')
        nodes=body.get('nodes',[])
        service_chain = policy is not None and policy['scope']['kind'] == 'service_chain'
        if service_chain:
            from execution.service_chain import require_service_source, service_chain_output_policy, validate_service_steps

            if 'nodes' in body and validate_service_steps(nodes) != policy['service_steps']:
                raise DomainError('服务方案与已确认的步骤不一致', 403)
            nodes = policy['service_steps']
            if body.get('output_node', nodes[-1]['id']) != nodes[-1]['id']:
                raise DomainError('服务方案不能修改已确认的交付步骤', 403)
        if body.get('scenario')=='medical':
            if mode!='aggregate':raise DomainError('医疗示例仅允许汇总查询',403)
            nodes=[{'id':'medical-summary','operation':'medical','depends_on':[],'params':{}}]
        if not nodes and spec:
            nodes=[{'id':'service-'+str(i+1),'operation':'service','service_id':sid,'depends_on':[],'params':{}} for i,sid in enumerate(spec['specification'].get('service_ids') or [])]
        if not isinstance(nodes,list) or not 1<=len(nodes)<=20:raise DomainError('方案需1至20个节点')
        ids=[n.get('id') for n in nodes]
        if any(not isinstance(i,str) or not i for i in ids) or len(set(ids))!=len(ids):raise DomainError('节点编号为空或重复')
        services={};views={};compiled=[];output_policies={}
        complete_dataset = bool(policy and policy.get('complete_dataset') is True)
        if dataset_service is not None or complete_dataset:
            service_ids = (spec['specification'].get('service_ids') or []) if spec else []
            if dataset_service is not None:
                if not complete_dataset or service_ids != [dataset_service['id']] or len(nodes) != 1:
                    raise DomainError('数据集服务依赖与已确认规格不一致',403)
                service = self.management.store.require('service',dataset_service['id'])
                if (service.get('version') != dataset_service['version']
                        or service.get('lifecycle') != 'published' or not service.get('dataset_definition')):
                    raise DomainError('数据集服务版本已变化或退出，请重新确认服务',409)
                from management.services.datasets import check_dataset_definition

                check_dataset_definition(self.management.store, service)
                services[service['id']] = service['version']
            elif service_ids:
                raise DomainError('完整数据集方案缺少对应的已确认服务版本',403)
        for n in nodes:
            service=view=None
            op=n.get('operation')
            if op not in ('service','view','medical'):raise DomainError('未知节点操作')
            if op=='medical' and body.get('scenario')!='medical':raise DomainError('医疗示例只能使用独立虚构场景')
            refs=n.get('inputs',{})
            if not isinstance(refs,dict):raise DomainError('节点输入需为参数名到上游节点的映射')
            deps=n['depends_on'] if service_chain else list(dict.fromkeys(n.get('depends_on',[])+list(refs.values())))
            if any(d not in ids or d==n['id'] for d in deps):raise DomainError('节点依赖非法')
            if op=='service':
                service=(require_service_source(self.management.store, n['service_id']) if service_chain
                         else self.management.store.require('service',n.get('service_id','')))
                if service['lifecycle']!='published':raise DomainError('服务尚未发布',409)
                if service.get('visibility')=='specified' and actor not in service.get('allowed_subjects',[]):raise DomainError('服务不对当前主体开放',403)
                if service.get('visibility')=='approval':raise DomainError('审批型服务缺少外部审批适配器',503)
                services[service['id']]=service['version']
            if op=='view':
                view=self.store.require('view',n.get('view_id',''))
                self.queries.sources(view,verify_only=True)
                if view['output_mode']!=mode:raise DomainError('视图与方案粒度不一致')
                views[view['id']]=view['version']
            params=n.get('params',{})
            if not isinstance(params,dict):raise DomainError('节点参数需为对象')
            if service_chain:
                node={**n,'retries':0}
            else:
                node={'id':n['id'],'operation':op,'service_id':n.get('service_id'),'view_id':n.get('view_id'),
                    'depends_on':deps,'inputs':refs,'params':params,'retries':min(3,max(0,int(n.get('retries',0))))}
            if policy:node['query_constraints']=compile_node(policy,node,view,service)
            if op=='view':output_policies[n['id']]=view_output_policy(view,{fid:self.management.store.require('object',fid,v) for fid,v in view['field_versions'].items()})
            elif op=='medical':output_policies[n['id']]=medical_output_policy()
            elif not service_chain:output_policies[n['id']]=metadata_output_policy()
            compiled.append(node)
        if service_chain:
            ordered = ids
            output_policies[ordered[-1]] = service_chain_output_policy(nodes, self.management.store)
        else:
            ordered=[];pending=compiled.copy()
            while pending:
                ready=[n for n in pending if set(n['depends_on'])<=set(ordered)]
                if not ready:raise DomainError('流程包含依赖环')
                for n in ready:ordered.append(n['id']);pending.remove(n)
        output=body.get('output_node',ordered[-1])
        if output not in ids:raise DomainError('交付节点不存在')
        if policy and policy.get('identifier_output')=='pseudonymized':
            output_columns=output_policies[output].get('columns',{})
            if (set(output_columns)!={'patient_token'}
                    or output_columns['patient_token'].get('transform')!='hmac_sha256_v1'):
                raise DomainError('已确认规格要求只输出经HMAC处理的患者伪名ID',403)
        if policy and policy.get('field_output'):
            output_columns=output_policies[output].get('columns',{})
            if len(output_columns)!=1:
                raise DomainError('普通字段精确查询必须只输出一个字段',403)
            output_rule=next(iter(output_columns.values()))
            sources=output_rule.get('source_fields') or []
            if (len(sources)!=1 or sources[0].get('id')!=policy['field_output']
                    or output_rule.get('transform')):
                raise DomainError('方案输出字段与确认规格不一致',403)
        if policy and policy.get('field_outputs'):
            output_columns=output_policies[output].get('columns',{})
            output_sources=[]
            for output_name,output_rule in output_columns.items():
                sources=output_rule.get('source_fields') or []
                if (len(sources)!=1 or output_rule.get('transform')
                        or output_name!=sources[0].get('name')):
                    raise DomainError('多字段方案仅允许直接输出已登记目录字段',403)
                output_sources.append(sources[0].get('id'))
            if (len(output_columns)!=len(policy['field_outputs'])
                    or set(output_sources)!=set(policy['field_outputs'])):
                raise DomainError('方案输出字段与已确认规格不一致',403)
        if not sensitive_output_allowed({'columns':list(output_policies[output]['columns']),'rows':[]},
                {'output_policy':output_policies[output]},allow_health_plan=True):
            raise DomainError('输出包含未确认或受限字段，请确认目录分类并改为允许的输出',403)
        if spec and spec['specification'].get('service_ids') and not set(services)<=set(spec['specification']['service_ids']):
            raise DomainError('方案调用了规格未选择的服务',403)
        oid=body.get('id') or new_id('PLAN');old=self.store.get('plan',oid)
        if old and old['created_by']!=actor and actor!='demo-platform':raise DomainError('不能修改他人方案',403)
        purpose=(spec or {}).get('specification',{}).get('purpose') or '统计研究'
        if policy is None:
            policy={'version':1,'scope':{'kind':'medical'},'window_kind':'fixture','deadline_at':'9999-01-01T00:00:00+00:00',
                    'purpose':purpose,'output_mode':'aggregate','circulation_modes':['controlled_compute','api','download'],
                    'quality_min_complete':1,'max_rows':200,'min_group_size':0}
        definition={'name':body.get('name') or '本地方案','created_by':(old or {}).get('created_by',actor),'scenario':body.get('scenario','custom'),
            'workflow_id':'WF-'+oid,'workflow_version':(old or {}).get('version',0)+1,
            'spec_id':sid,'spec_version':spec['version'] if spec else None,'purpose':purpose,'output_mode':mode,'nodes':compiled,'order':ordered,
            'output_node':output,'service_versions':services,'view_versions':views,'parameters':body.get('parameters') or {'output_mode':mode},
            'quality_min_complete':float(body.get('quality_min_complete',policy['quality_min_complete'])),
            'circulation_mode':body.get('circulation_mode',policy['circulation_modes'][0]),'execution_location':'本地执行器',
            'execution_policy':policy,'execution_policy_digest':fingerprint(policy),'output_policy':output_policies[output],
            'difference':{'added_nodes':sorted(set(ids)-{n['id'] for n in (old or {}).get('nodes',[])}),'removed_nodes':sorted({n['id'] for n in (old or {}).get('nodes',[])}-set(ids)),
                          'changed_nodes':[n['id'] for n in compiled if old and n not in old['nodes']]}}
        if definition['circulation_mode'] not in ('controlled_compute','api','download'):raise DomainError('流通模式非法')
        from contracts.execution.constraints import number
        number(definition['quality_min_complete'],'完整率',0,1)
        verify_plan_policy(definition,spec['specification'] if spec else None,catalog_store=self.management.store)
        plan=self.store.save('plan',oid,definition,body.get('expected_version',0),actor,'生成待确认方案；不自动执行')
        flow=self.store.save('workflow',plan['workflow_id'],{'name':definition['name']+' · 执行流程','created_by':definition['created_by'],'plan_id':oid,'plan_version':plan['version'],'nodes':compiled,'order':ordered,'max_workers':2,'failure_strategy':'block_downstream'},(old or {}).get('version',0),actor,'编译固定版本执行DAG')
        self.snapshot('workflow',flow,list(services)+list(views))
        state=self.store.get('plan_state',oid)
        self.store.save('plan_state',oid,{'plan_version':plan['version'],'status':'draft'},state['version'] if state else 0,actor,'新版本需重新确认')
        self.snapshot('plan',plan,list(services)+list(views)+([sid] if sid else []));return plan
    def current(self,plan):
        latest=self.store.require('plan',plan['id']);state=self.store.require('plan_state',plan['id'])
        registered=self.store.require('plan',plan['id'],plan['version'])
        if plan!=registered:raise DomainError('方案定义与登记版本不一致',409)
        if latest['version']!=plan['version'] or state['plan_version']!=plan['version'] or state['status']!='confirmed':raise DomainError('方案未确认、已暂停或版本已失效',409)
        if plan.get('spec_id'):
            spec=self.management.store.require('spec',plan['spec_id']);demand=self.management.store.require('demand',spec['demand_id'])
            if spec['version']!=plan['spec_version'] or demand['state']!='confirmed' or demand.get('spec_version')!=spec['version']:raise DomainError('需求或规格变化，需重新生成并确认方案',409)
            verify_plan_policy(plan,spec['specification'],catalog_store=self.management.store)
        else:verify_plan_policy(plan,catalog_store=self.management.store)
        service_chain = plan['execution_policy']['scope']['kind'] == 'service_chain'
        if service_chain:
            from execution.service_chain import require_service_source

        for sid,version in plan['service_versions'].items():
            s=(require_service_source(self.management.store,sid) if service_chain
               else self.management.store.require('service',sid))
            if s['version']!=version or s['lifecycle']!='published':raise DomainError('服务版本已变化或退出',409)
        for vid,version in plan['view_versions'].items():
            v=self.store.require('view',vid)
            if v['version']!=version:raise DomainError('视图版本变化',409)
            self.queries.sources(v,verify_only=True)
    def confirm(self,oid,version,actor):
        plan=self.store.require('plan',oid)
        if plan['version']!=version:raise DomainError('方案版本变化',409)
        allowed_actor=plan['created_by']=='demo-platform' and actor=='demo-requester'
        if plan['spec_id'] and actor not in (plan['created_by'],'demo-platform'):
            spec=self.management.store.get('spec',plan['spec_id'],plan.get('spec_version'))
            demand=self.management.store.get('demand',(spec or {}).get('demand_id',''))
            requester_owner=(demand or {}).get('requester_id') or (
                'demo-requester' if (demand or {}).get('created_by')=='demo-platform' else None)
            allowed_actor=actor==requester_owner
        if plan['created_by']!=actor and actor!='demo-platform' and not allowed_actor:
            raise DomainError('仅方案创建者、关联需求方或平台方可确认',403)
        state=self.store.require('plan_state',oid)
        return self.update('plan_state',state,{'status':'confirmed','confirmed_by':actor,'confirmed_at':now()},actor)
    def submit(self,oid,version,grant_id,actor,retry_of=None,priority=0):
        if type(version) is not int or version<1:raise DomainError('必须指定方案版本')
        plan=self.get(oid,version);self.current(plan)
        self.security.check(grant_id,plan,actor,plan['purpose'],'submission')
        if sum(j['state'] in ('queued','running') and j['actor']==actor for j in self.store.list('job'))>=20:raise DomainError('当前主体排队配额已满',429)
        if retry_of:
            prior=self.store.require('job',retry_of)
            if (prior['actor'],prior['plan_id'],prior['plan_version'])!=(actor,oid,version) or prior['state'] not in ('failed','interrupted','cancelled'):raise DomainError('仅能重试本人同版本失败任务')
        result=self.store.save('job',new_id('JOB'),{'plan_id':oid,'plan_version':version,'grant_id':grant_id,'actor':actor,'purpose':plan['purpose'],
            'state':'queued','priority':min(9,max(0,int(priority))),'retry_of':retry_of,'nodes':{},'timeline':[{'stage':'submitted','time':now()}]},0,actor,'任务入队')
        self.ready.set()
        return result
    def cancel(self,oid,actor):
        with self.lock:
            job=self.store.require('job',oid)
            if actor!=job['actor'] and actor!='demo-platform':raise DomainError('无权取消',403)
            if any(d['receipt']['run_id']==oid for d in self.store.list('delivery')):raise DomainError('结果已经交付，不能取消已提交的交付',409)
            if job['state'] not in ('queued','running'):raise DomainError('任务已经结束',409)
            return self.update('job',job,{'cancel_requested':True,'state':'cancelled' if job['state']=='queued' else 'running'},actor)
    def guard(self,job,plan,stage):
        latest=self.store.require('job',job['id'])
        if self.stop.is_set() or latest.get('cancel_requested'):raise DomainError(latest.get('cancel_reason') or '任务已中止',409)
        self.current(plan)
        accounts=getattr(self.runtime,'account_store',None)
        if accounts:
            account=accounts.account(job.get('actor',''),include_disabled=True)
            if account:
                if not account.get('enabled'):raise DomainError('提交任务的账户已停用，任务被阻止',403)
                from platform_core.access import require_plan_scope
                require_plan_scope(account,self.runtime,plan)
                grant=self.store.get('grant',job.get('grant_id','')) or {}
                if (grant.get('authorization_basis')=='account_level'
                        and grant.get('account_level')!=account.get('level')):
                    raise DomainError('提交后账户权限等级已变化；请按当前等级重新确认并执行',403)
            elif job.get('actor') not in ('demo-platform','demo-requester','demo-provider','demo-auditor'):
                raise DomainError('提交任务的账户不存在，任务被阻止',403)
            else:
                from execution.security.identity import DEMO_USERS
                from platform_core.access import require_plan_scope
                legacy=next((value for value in DEMO_USERS.values() if value['id']==job.get('actor')),None)
                if legacy:require_plan_scope(legacy,self.runtime,plan)
        return self.security.check(job['grant_id'],plan,job['actor'],job['purpose'],stage)[0]
    def run(self,job):
        start=time.perf_counter();plan=self.get(job['plan_id'],job['plan_version']);results={};node_states={};delivery=None;error=None
        error_kind=None
        data_read=None
        comparison=None
        service_chain=(plan.get('execution_policy') or {}).get('scope',{}).get('kind')=='service_chain'
        service_snapshot=None
        if service_chain:
            from execution.service_chain import combined_service_result, require_service_source, resolve_service_arguments
            from execution.service_tools import invoke_tool, tool_descriptor

        timeline=list(job['timeline']);previous=self.store.get('job',job.get('retry_of','')) if job.get('retry_of') else None
        try:
            grant=self.guard(job,plan,'begin_read')
            from management.catalog.grading import decide
            grade=decide(self.runtime,plan)
            from management.catalog.products import rules, enforce
            minimum=rules(self.runtime.management.store,grade['level'])['minimum'] if plan['output_mode']=='aggregate' else 0
            minimum=max(minimum,grant.get('protection',{}).get('minimum',0)) if plan['output_mode']=='aggregate' else minimum
            grant={**grant,'min_group_size':max(minimum,grant['min_group_size'])}
            metadata_only=grade['level']==5 and (plan.get('output_policy') or {}).get('origin')=='catalog'
            if grade['level']==5 and not metadata_only:
                raise DomainError('该服务依赖高度敏感字段，需专项审批或源端计算。未读取记录。',403)
            live_key=None if metadata_only or grant.get("protection") else fallback.version_key(self,plan,grant)
            failure=None
            if metadata_only:
                data_read={'mode':'metadata_only','read_at':now()}
                timeline.append({'stage':'metadata_only','time':now()})
                for nid in plan['order']:
                    node_states[nid]={'status':'skipped','reason':'仅提供资源说明，未读取来源明细'}
            for nid in ([] if metadata_only else plan['order']):
                node=next(n for n in plan['nodes'] if n['id']==nid);grant=self.guard(job,plan,'node:'+nid)
                grant={**grant,'min_group_size':max(minimum,grant['min_group_size'])}
                timeline.append({'stage':'node_started','node':nid,'time':now()})
                node_status='success'
                prior=(previous or {}).get('nodes',{}).get(nid)
                # Retry may reuse only the immutable medical fixture. Views and
                # services read their own current source again.
                if prior and prior['status']=='success' and node['operation']=='medical' and self.store.get('node_result',previous['id']+':'+nid):
                    result=self.store.require('node_result',previous['id']+':'+nid)['result'];trace={'reused_completed_node':True}
                else:
                    for attempt in range(node['retries']+1):
                        self.guard(job,plan,'attempt:'+nid)
                        try:
                            if service_chain:
                                service_id=node['service_id']
                                service=require_service_source(self.management.store,service_id)
                                compile_node(plan['execution_policy'],node,service=service)
                                params,skip_reason=resolve_service_arguments(node,results)
                                trace={'service_id':service_id,'service_version':plan['service_versions'][service_id]}
                                if skip_reason:
                                    result=None
                                    node_status='skipped'
                                    trace.update(row_count=0,skipped_reason=skip_reason)
                                    timeline.append({'stage':'node_skipped','node':nid,'time':now()})
                                else:
                                    timeline.append({'stage':'service_invoked','node':nid,'service_id':service_id,
                                                     'attempt':attempt+1,'time':now()})
                                    result=invoke_tool(self.runtime,service_id,params,
                                                       min_group_size=grant['min_group_size'])
                                    synced_at=result.get('synced_at')
                                    descriptor=tool_descriptor(service_id)
                                    if (not synced_at and descriptor['output_mode']=='object'
                                            and not descriptor.get('dataset_builtin')):
                                        raise DomainError('OpenAlex 返回的快照更新时间无法核对',503)
                                    if service_snapshot and synced_at!=service_snapshot:
                                        raise DomainError('执行期间 OpenAlex 快照已更新，请重新运行整条流程',409)
                                    service_snapshot=synced_at or service_snapshot
                                    trace.update(scope=result.get('scope'),synced_at=synced_at,
                                                 row_count=len(result['rows']))
                            elif node['operation']=='medical':result=aggregate(grant['min_group_size']);trace={'fixture':'reconstructed-fictional','suppression':bool(grant['min_group_size'])}
                            elif node['operation']=='view':
                                view=self.get_view(plan,node)
                                constraints=compile_node(plan['execution_policy'],node,view)
                                if constraints!=node.get('query_constraints'):raise DomainError('节点执行范围与确认规格不一致',403)
                                result,trace=fallback.read_view(self,view,plan,grant,constraints,fresh=True)
                            else:
                                params={**node['params'],**{k:results[v] for k,v in node['inputs'].items()}}
                                service=self.management.store.require('service',node['service_id'])
                                compile_node(plan['execution_policy'],node,service=service)
                                if set(params)-{'previous'}:raise DomainError('运行输入试图覆盖受控参数',403)
                                # Entering a node is not evidence of a service call:
                                # attempt authorization and parameter guards run first.
                                timeline.append({'stage':'service_invoked','node':nid,'service_id':node['service_id'],
                                                 'attempt':attempt+1,'time':now()})
                                result=self.runtime._dispatch(node['service_id'],params)
                                result=metadata_result(result)
                                trace={'service_id':node['service_id'],'service_version':plan['service_versions'][node['service_id']]}
                            break
                        except SourceUnavailable as exc:
                            failure=exc
                            break
                        except DomainError:raise
                        except Exception:
                            if attempt==node['retries']:raise DomainError('节点执行失败；请检查参数、来源及服务可达性',502)
                            if self.stop.wait(.2):raise DomainError('执行器已停止',503)
                if failure:
                    break
                self.guard(job,plan,'node_completed:'+nid)
                if node['operation']=='medical':
                    self.store.save('node_result',job['id']+':'+nid,{'result':result,'expires_epoch':time.time()+60},0,'execution','短期保留已完成虚构节点，供局部重试')
                results[nid]=result;node_states[nid]={'status':node_status,'trace':trace,'finished_at':now()}
                with self.lock:
                    active=self.store.require('job',job['id']);self.update('job',active,{'nodes':node_states,'timeline':timeline})
            if failure and not live_key:
                raise failure
            if metadata_only:
                output={'columns':grade['fields'],'rows':[]}
                if plan['execution_policy'].get('complete_dataset'):
                    from contracts.execution.constraints import COMPLETE_DATASET_NOTICE
                    output['notice']=COMPLETE_DATASET_NOTICE
            elif failure:
                self.guard(job,plan,'fallback_read')
                previous_delivery=fallback.prior(self,live_key,job['actor'])
                output,trace,data_read=fallback.recover(self,plan,grant,previous_delivery,failure)
                node_states={plan['output_node']:{'status':'success','trace':trace,'finished_at':now()}}
                timeline.append({'stage':'fallback_read','time':now(),'data_read':data_read})
            else:
                output=(combined_service_result(plan['nodes'],results,grant['max_rows']) if service_chain
                        else results[plan['output_node']])
                if live_key:
                    data_read={'mode':'live','read_at':now()}
                    if not output['rows'] or output['columns']==['count'] and output['rows']==[[0]]:
                        previous_delivery=fallback.prior(self,live_key,job['actor'])
                        if previous_delivery:
                            comparison=previous_delivery['id']
            if not isinstance(output,dict) or 'columns' not in output:raise DomainError('服务未提供受控表格交付适配器，不能直接交付原始对象',409)
            output={**output,'rows':enforce(output,plan,minimum)['rows']}
            self.guard(job,plan,'before_delivery')
            with self.lock,self.management.store.lock:
                self.guard(job,plan,'delivery_commit')
                with self.store.atomic():
                    from management.catalog.products import protect_difference
                    protect_difference(self.store,job['actor'],plan,grade,output,minimum)
                    delivery=self.delivery.create(output,plan,job['grant_id'],job['actor'],job['id'],
                                                  data_read=data_read,comparison_delivery_id=comparison)
                    if grant.get('protection'):
                        from platform_core.safeguards import audit
                        audit(self.runtime,job['actor'],'delivery',grant=grant['id'],job=job['id'],
                              delivery=delivery['id'],plan=plan['id'],grade=grade['level'],minimum=minimum,
                              operations=[n.get('operation') for n in plan['nodes']],
                              read_mode=(data_read or {}).get('mode'),
                              digest=delivery['receipt']['result_digest'])
                    if live_key and not failure:
                        fallback.remember(self,live_key,delivery)
            state='success';timeline.append({'stage':'delivered','time':now(),'delivery_id':delivery['id']})
        except DomainError as exc:
            state='failed';error=str(exc)
            if isinstance(exc,DeliveryQualityError):error_kind='delivery_quality'
            elif isinstance(exc,SourceUnavailable) or service_chain and exc.status in (502,503):error_kind='source_unavailable'
            elif service_chain and exc.status==403:error_kind='permission_denied'
        except Exception:state='failed';error='执行异常，未交付结果'
        for node in plan['nodes']:
            if node['id'] not in node_states:node_states[node['id']]={'status':'blocked','reason':error}
        timeline.append({'stage':state,'time':now()})
        evidence={'id':job['id'],'object_kind':'plan','object_id':plan['id'],'object_version':plan['version'],'plan_id':plan['id'],'plan_version':plan['version'],
            'execution_policy_digest':plan.get('execution_policy_digest'),
            'environment':self.store.environment,'status':state,'task_scope':'plan:'+plan['id'],'actor':job['actor'],'latency_ms':round((time.perf_counter()-start)*1000,3),
            'authorization':'allowed' if delivery else 'not_delivered','delivered':delivery is not None,'quality_passed':True if delivery else None,
            'delivery_id':delivery['id'] if delivery else None,'error':error,'error_kind':error_kind,'nodes':node_states}
        if delivery:
            evidence.update(delivered_at=delivery['receipt']['issued_at'],authorized_until=delivery['receipt']['expires_at'])
            if data_read:
                evidence['data_read']=data_read
        self.evidence.record(evidence)
        with self.lock:
            active=self.store.require('job',job['id'])
            if active.get('cancel_requested') and not delivery:
                active={**active,'stop_receipt':{'worker':threading.current_thread().name,'at':now(),
                        'scope':'本地执行器已退出计算，不代表外部节点已停止'}}
                state='cancelled'
            return self.update('job',active,{'state':state,'error':error,'error_kind':error_kind,'nodes':node_states,'timeline':timeline,'delivery_id':evidence['delivery_id']})
    def get_view(self,plan,node):return self.store.require('view',node['view_id'],plan['view_versions'][node['view_id']])
    def loop(self):
        while not self.stop.is_set():
            self.ready.clear()
            try:
                with self.lock:
                    queued=sorted((j for j in self.store.list('job') if j['state']=='queued'),key=lambda j:(-j['priority'],j['updated_at']))
                    job=self.update('job',queued[0],{'state':'running'}) if queued else None
                if job:
                    if len(queued)>1:self.ready.set()
                    self.run(job)
                else:
                    self.ready.wait(5)
            except Exception:self.stop.wait(1)  # Stored jobs stay inspectable; a restart marks interrupted work.
    def consume_events(self):
        with self.lock:
            cursor=self.store.get('cursor','management')
            events=self.management.store.events((cursor or {}).get('after',0))
            if events:
                for p in self.store.list('plan'):
                    state=self.store.require('plan_state',p['id'])
                    if state['status']=='confirmed':
                        try:self.current(p)
                        except DomainError:self.update('plan_state',state,{'status':'invalidated','reason':'依赖版本或有效状态变化'})
                self.store.save('cursor','management',{'after':events[-1]['seq']},cursor['version'] if cursor else 0,'execution','A事件消费游标')
    def control(self,command):
        with self.lock,self.store.atomic():
            existing=self.store.get('command',command['command_id'])
            if existing:return existing
            plan=self.store.get('plan',command['object_id'])
            if not plan:raise DomainError('本地控制仅支持已登记方案，请人工处理其他对象',409)
            if command.get('case_id') and (type(command.get('object_version')) is not int or command['object_version']!=plan['version']):
                raise DomainError('偏差工单关联的方案版本已变化，请重新核验后处置',409)
            if command['action']=='pause':
                self.update('plan_state',self.store.require('plan_state',plan['id']),{'status':'paused'})
                result={'status':'applied','reason':'后续节点及交付入口已阻断'}
            elif command['action']=='local_fix':
                failed=[j for j in self.store.list('job') if j['plan_id']==plan['id'] and j['state']=='failed']
                if not failed:raise DomainError('没有可局部重试的失败任务',409)
                old=sorted(failed,key=lambda j:j['updated_at'])[-1]
                job=self.submit(plan['id'],plan['version'],old['grant_id'],old['actor'],old['id']);result={'status':'queued','job_id':job['id']}
            else:raise DomainError('不支持的控制命令')
            return self.store.save('command',command['command_id'],{**command,**result},0,'reconciliation','执行控制回执')

    def trigger(self,body,actor):
        p=self.get(body.get('plan_id',''),body.get('plan_version'));self.current(p)
        self.security.check(body.get('grant_id',''),p,actor,p['purpose'],'trigger_registration')
        kind=body.get('kind')
        if kind not in ('interval','metadata_change','task_completed'):raise DomainError('触发类型非法')
        if kind=='task_completed':
            if body.get('source_plan')==p['id']:raise DomainError('不能用本方案完成事件递归触发自身')
            self.store.require('plan',body.get('source_plan',''))
        cursor=0
        while True:
            events=self.management.store.events(cursor,500)
            if not events:break
            cursor=events[-1]['seq']
        return self.store.save('trigger',new_id('TRIGGER'),{'actor':actor,'plan_id':p['id'],'plan_version':p['version'],'grant_id':body['grant_id'],
            'kind':kind,'interval':max(5,int(body.get('interval',60))),'source_plan':body.get('source_plan'),'enabled':True,'next_at':time.time()+max(5,int(body.get('interval',60))),
            'event_after':cursor,'job_after':now()},0,actor,'登记显式触发器')
    def tick_triggers(self):
        with self.lock:
            for trigger in self.store.list('trigger'):
                if not trigger['enabled']:continue
                due=False;changes={}
                if trigger['kind']=='interval' and time.time()>=trigger['next_at']:
                    due=True;changes['next_at']=time.time()+trigger['interval']
                elif trigger['kind']=='metadata_change':
                    events=self.management.store.events(trigger['event_after'])
                    if events:
                        due=any(x['kind']=='object' for x in events);changes['event_after']=events[-1]['seq']
                elif trigger['kind']=='task_completed':
                    jobs=[j for j in self.store.list('job') if j['state']=='success' and j['plan_id']==trigger.get('source_plan') and j['updated_at']>trigger['job_after']]
                    if jobs:due=True;changes['job_after']=max(j['updated_at'] for j in jobs)
                if due:
                    try:
                        job=self.submit(trigger['plan_id'],trigger['plan_version'],trigger['grant_id'],trigger['actor']);changes['last_job_id']=job['id'];changes['last_error']=None
                    except DomainError as exc:changes.update(last_error=str(exc),enabled=False)
                if changes:self.update('trigger',trigger,changes)

    def cleanup(self):
        with self.lock,self.store.atomic():
            for kind in ('materialization','node_result'):
                for item in self.store.list(kind):
                    if item.get('expires_epoch',0)<time.time():
                        with self.store.connection() as con:
                            con.execute('DELETE FROM versions WHERE kind=? AND id=? AND environment=?',(kind,item['id'],self.store.environment))
            for item in self.store.list(fallback.KIND):
                if timestamp(item['expires_at'])<=datetime.now(timezone.utc):
                    with self.store.connection() as con:
                        con.execute('DELETE FROM versions WHERE kind=? AND id=? AND environment=?',
                                    (fallback.KIND,item['id'],self.store.environment))
            for d in self.store.list('delivery'):
                if d['state']=='available' and timestamp(d['receipt']['expires_at'])<=datetime.now(timezone.utc):
                    self.delivery.destroy(d['id'],'demo-platform')

    def monitor(self):
        last_check=last_cleanup=0
        revision=None
        running=[]
        while not self.stop.wait(.25):
            try:
                with self.lock:
                    current=self.store.revision('job')
                    if current!=revision:
                        running=[j for j in self.store.list('job') if j['state']=='running' and not j.get('cancel_requested')]
                        revision=current
                    for job in running:
                        if job['state']=='running' and not job.get('cancel_requested'):
                            grant=self.store.get('grant',job['grant_id'])
                            if not grant or grant['status']!='active' or timestamp(grant['expires_at'])<=datetime.now(timezone.utc):
                                self.update('job',job,{'cancel_requested':True,'cancel_reason':'授权已撤销或到期','blocked_observed_at':now()})
                if time.monotonic()-last_check>=5:
                    from platform_core.safeguards import reconcile
                    last_check=time.monotonic()
                    reconcile(self.runtime)
                self.consume_events();self.tick_triggers()
                if time.monotonic()-last_cleanup>=60:
                    self.cleanup()
                    last_cleanup=time.monotonic()
            except Exception:
                import logging
                logging.getLogger(__name__).exception("执行监控检查失败")
                # No authorization decision falls back to allow. Guards recheck synchronously.
                continue
