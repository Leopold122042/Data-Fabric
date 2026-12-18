"""Saved references to signed deliveries and typed analysis recipes."""
import math
import random
import statistics as stats
from platform_core.storage import DomainError, new_id

from execution.research_types import EXTRA, capabilities, categories, analyze_extra

KIND = 'research_reference'
METHODS = {'summary':'描述统计', 'correlation':'皮尔逊相关', 'regression':'一元线性回归',
           'add':'两列相加', 'subtract':'两列相减', 'multiply':'两列相乘', 'divide':'两列相除', **EXTRA}


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError, OverflowError):
        return None


def analyze(method, pairs, rules=None):
    if method in EXTRA:
        return analyze_extra(method,pairs,rules)
    if method not in METHODS:
        raise DomainError('未登记的分析方法')
    valid = [(x,y) for x,y in pairs if x is not None and (method == 'summary' or y is not None)
             and not (method == 'divide' and y == 0)]
    if not valid:
        raise DomainError('没有可计算的数值，请检查缺失值和分母。')
    x,y = map(list, zip(*valid))
    out = {'有效行数':len(x), '排除行数':len(pairs)-len(x)}
    try:
        if method == 'regression':
            if len(valid) < 3:
                raise DomainError('训练至少需要两个点，另需独立的测试数据。')
            random.Random(42).shuffle(valid)
            split = min(len(valid)-1, int(len(valid)*.8))
            tx,ty = zip(*valid[:split])
            slope, intercept = stats.linear_regression(tx,ty)
            errors = [slope*a+intercept-b for a,b in valid[split:]]
            out.update({'训练行数':split,'测试行数':len(errors),'斜率':slope,'截距':intercept,
                        '测试集 MAE':stats.mean(map(abs,errors)),
                        '测试集 RMSE':math.sqrt(stats.mean(v*v for v in errors))})
        elif method == 'correlation':
            out['相关系数 r'] = stats.correlation(x,y)
        else:
            op = {'summary':lambda a,b:a,'add':lambda a,b:a+b,'subtract':lambda a,b:a-b,
                  'multiply':lambda a,b:a*b,'divide':lambda a,b:a/b}[method]
            values = [op(a,b) for a,b in valid]
            out.update({'平均值':stats.mean(values),'中位数':stats.median(values),
                        '最小值':min(values),'最大值':max(values),'总体标准差':stats.pstdev(values)})
        if not all(math.isfinite(v) for v in out.values()):
            raise OverflowError()
    except stats.StatisticsError:
        raise DomainError('无法计算，请检查有效数值数量和参与分析的列是否有变化。') from None
    except ArithmeticError:
        raise DomainError('数值超出计算范围') from None
    return out


def handle(runtime, principal, action, body, *, scoped_ref=None):
    from execution.dataset_quality_product import context_for
    from execution.aggregate_worker import dispatch
    from execution.result_downloads import download_permissions
    from execution.security.output_policy import policy_for, field_classification
    store = runtime.execution.store
    owner = principal['id']
    if action == 'list':
        return {'items':[{'id':r['id'],'name':r['name'],'expires':r['expires']}
                         for r in store.list(KIND) if r['owner']==owner and not r.get('archived')]}
    direct = action in ('analysis-options','analysis-run')
    if direct:
        if action=='analysis-run' and body.get('confirmed') is not True:
            raise DomainError('请先确认分析方法和字段')
        ref={'owner':owner,'flow':body.get('flow'),'delivery':body.get('delivery'),
             'name':'复杂分析 · 受控沙箱','id':None}
    elif scoped_ref is not None and action in ('open','run'):
        ref=scoped_ref
    elif action == 'save':
        name = body.get('name')
        if not isinstance(name,str) or not 1 <= len(name.strip()) <= 60:
            raise DomainError('请输入 1 至 60 字的项目名称')
        ref = {'owner':owner, 'flow':body.get('flow'), 'delivery':body.get('delivery'), 'name':name.strip()}
    elif action in ('open','run','export','archive'):
        key = body.get('id')
        ref = store.get(KIND,key) if isinstance(key,str) else None
        if not ref or ref['owner']!=owner or ref.get('archived'):
            raise DomainError('项目不存在或无权访问',403)
        if action=='archive':
            store.save(KIND,key,{**ref,'archived':True},ref['version'],owner,'移除科研引用')
            return {'archived':True}
    else:
        raise DomainError('不支持的科研操作')
    if not all(isinstance(ref[k],str) and ref[k] for k in ('flow','delivery')):
        raise DomainError('请指定有效的查询交付')
    ctx = context_for(runtime,ref['flow'],ref['delivery'],principal,sandbox=True)
    if ctx.flow.get('created_by') != owner:
        raise DomainError('只能使用本人创建的查询',403)
    from platform_core.safeguards import channel
    if body.get('method')=='regression':channel(runtime,ctx.plan,'model')
    if action=='export':channel(runtime,ctx.plan,'download')
    result = ctx.result
    from management.catalog.products import assess,audit
    from management.catalog.grading import decide
    from platform_core.resource_acl import plan_rights
    def evaluate(grouped):
        return assess(runtime,ctx.plan,decide(runtime,ctx.plan),plan_rights(runtime,principal,ctx.plan),principal,sandbox=True,grouped=grouped)
    decision=evaluate(False)
    if not decision['allowed']:raise DomainError(decision['message'],403)
    minimum=max(5,decision['minimum'],store.require('grant',ctx.delivery['grant_id'])['min_group_size'])
    from management.catalog.products import check_subjects
    check_subjects(result,minimum)
    if len(result['rows'])<minimum:
        raise DomainError(f'本次少于 {minimum} 条，已隐藏分析结果。请扩大查询范围。',403)
    rules = policy_for(ctx.plan)['columns']
    fields = {name:i for i,name in enumerate(result['columns'])}
    types, options = capabilities(result,rules,METHODS)
    receipt = ctx.delivery['receipt']
    if direct:
        ref.update(expires=receipt['expires_at'],digest=receipt['result_digest'])
    if action=='save':
        ref.update(expires=receipt['expires_at'], digest=receipt['result_digest'])
        ref = store.save(KIND,new_id('RS'),ref,0,owner,'保存科研引用')
    if ref['digest'] != receipt['result_digest']:
        raise DomainError('交付内容已变化，请重新创建项目',410)
    from management.catalog.grading import decide,switches
    grade=decide(runtime,ctx.plan)['level']
    from platform_core.resource_acl import plan_rights
    if grade>=3 or 'view' not in plan_rights(runtime,principal,ctx.plan):
        for method in ('frequency','cross','keywords'):
            options.pop(method,None)
    if grade>=4:
        options.pop('classify',None)
    from platform_core.resource_acl import plan_rights
    rights=plan_rights(runtime,principal,ctx.plan)
    if 'model' not in rights:options.pop('regression',None)
    if 'compute' not in rights:options={k:v for k,v in options.items() if k=='regression'}
    channels={k:v and k in rights for k,v in switches(runtime.management.store,grade).items()}
    from execution.result_downloads import release
    export_policy=release(runtime,ctx.plan,principal,sandbox=True,grouped=True,grant=store.require('grant',ctx.delivery['grant_id']))
    can_export=export_policy['can_download']
    if direct:
        from execution.delivery import digest
        revision=digest([owner,ref['flow'],ref['delivery'],ref['digest'],grade,options])
        if action=='analysis-run':
            if body.get('revision')!=revision:
                raise DomainError('交付或授权已变化，请重新打开复杂分析',409)
            action='run'
    if direct and action=='analysis-options':
        if not options:
            if not {'model','compute'} & rights:raise DomainError('缺少统计或模型计算权限，请申请对应权限。',403)
            raise DomainError('当前字段类型或样本量不适合更多统计方法，请添加数值字段或扩大范围。',422)
        return {'name':ref['name'],'fields':list(fields),'rows':len(result['rows']),
                'expires':ref['expires'],'methods':{k:METHODS[k] for k in options},
                'types':types,'options':options,'revision':revision,'level':grade,
                'can_token':False,'can_export':False}
    if action in ('save','open'):
        return {'id':ref['id'],'name':ref['name'],'fields':list(fields),'rows':len(result['rows']),
                'expires':ref['expires'],'methods':{k:METHODS[k] for k in options},
                'types':types,'options':options,'can_token':channels['token'],'can_export':can_export,'export_reason':export_policy['download_reason']}
    if action=='export' and not can_export:
        raise DomainError(export_policy['download_reason'],403)
    method,x,y = (body.get(k) for k in ('method','x','y'))
    if not isinstance(method,str) or method not in options or x not in options[method]['x']:
        raise DomainError('当前字段不支持所选分析方法')
    if not options[method]['y']:
        y=None
    elif y not in options[method]['y'] or x==y:
        raise DomainError('请选择两个不同且类型适用的字段')
    pairs = [[row[fields[x]], row[fields[y]] if y else None] for row in result['rows']]
    if method not in EXTRA:
        pairs = [[numeric(a),numeric(b)] for a,b in pairs]
    params={'method':method,'pairs':pairs}
    if method=='classify':
        params['rules']=categories(body.get('rules'))
    if method in ('keywords','classify') and sum(len(str(a)) for a,_ in pairs)>200000:
        raise DomainError('文本分析每次最多处理 20 万字，请缩小查询范围')
    decision=evaluate(method in ('frequency','classify','keywords','cross'))
    if not decision['allowed']:raise DomainError(decision['message'],403)
    output = dispatch(['research',[],params,0,None])
    if method not in EXTRA:
        output={'metrics':output}
    context_for(runtime,ref['flow'],ref['delivery'],principal,sandbox=True)
    if decide(runtime,ctx.plan)['level']!=grade or (action=='export' and not release(runtime,ctx.plan,principal,sandbox=True,grouped=True,grant=store.require('grant',ctx.delivery['grant_id']))['can_download']):
        raise DomainError('交付策略已变化，请刷新项目后重试',409)
    spec = {'project':ref['id'],'method':method,'x':x,'y':y,'action':action}
    if direct:
        spec.update(flow=ref['flow'],delivery=ref['delivery'])
    store.save('research_run',new_id('RUN'),spec,0,owner,'科研分析' if action=='run' else '科研成果导出')
    from execution.sandbox_products import protect
    if decision!=evaluate(method in ('frequency','classify','keywords','cross')):
        raise DomainError('分级或授权已变更，请重新选择分析方法。',409)
    protected=protect(output,minimum)
    audit(runtime,principal,ctx.delivery['id'],decision)
    return {**spec,'decision':decision,'label':METHODS[method],**protected}
