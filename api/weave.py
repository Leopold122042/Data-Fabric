"""Product planning and delivery share the resident job lifecycle."""
import io
import os
import json
import re
import httpx
from fastapi.responses import Response
from execution import weave as w
from platform_core.storage import DomainError,new_id
from platform_core.resource_acl import Scope
from api.resident import JOB,check,run

def requirements(goal):
    answer={}
    for k,label in [('coverage','完整率|覆盖率|有效率'),('repeat','重复率')]:
        if not re.search(label,goal):continue
        found=re.findall(r'(?:'+label+r')\s*(?:至少|至多|不低于|不高于|最高|最低|大于等于|小于等于|≥|≤|>=|<=|达到|为)?\s*(\d+(?:\.\d+)?)\s*[%％]',goal)
        if len(found)!=1:raise DomainError('请在验收条件中明确最低有效率或最大重复率，使用百分数。')
        answer[k]=float(found[0])
    days=re.search(r'(?:至少覆盖|覆盖至少|有效天数至少|最少覆盖)\s*(\d+)\s*天',goal)
    if days:answer['days']=int(days[1])
    if re.search(r'每天|每日|按日更新',goal):answer['period']=1
    if re.search(r'每周|按周更新',goal):
        if 'period' in answer:raise DomainError('请只选择一个更新周期')
        answer['period']=7
    if re.search(r'变化后|随源更新|数据变更时',goal):
        if 'period' in answer:raise DomainError('请只选择一个更新周期')
        answer['period']=-1
    if re.search(r'每月|每小时|每周[一二三四五六日]|每[0-9]+天',goal):raise DomainError('暂支持从确认时起每 24 小时或每 7 天更新。')
    return answer

def suggest(goal,available):
    if not isinstance(goal,str) or not 1<=len(goal.strip())<=600:raise DomainError('请填写 600 字以内的目标')
    params=requirements(goal)
    schema={'type':'object','properties':{'op':{'type':'string','enum':[*available,'question']}},'required':['op'],'additionalProperties':False}
    prompt='选择与研究目标匹配的一个产品。用户指定的质量阈值和更新频率由平台另行校验。筛选条件、数据范围或多个目标无法满足时返回question。'
    try:
        from platform_core.model_queue import slot as model_slot
        with model_slot(), httpx.Client(timeout=90,trust_env=False) as client:
            r=client.post('http://127.0.0.1:11434/api/chat',json={'model':os.getenv('MEDFABRIC_OLLAMA_MODEL','gemma4:12b'),
                'think':False,'stream':False,'format':schema,'options':{'temperature':0,'num_ctx':4096,'num_predict':40},
                'messages':[{'role':'system','content':prompt},{'role':'user','content':json.dumps({'可用产品':available,'需求':goal},ensure_ascii=False)}]})
            r.raise_for_status()
            data=json.loads(r.json()['message']['content'])
            op=data.pop('op')
            if op in available:return op,params
    except (ValueError,KeyError,TypeError,AttributeError,httpx.HTTPError):pass
    raise DomainError('未能完整匹配。请指定下方产品和条件，或改用普通查询。')

def options(rt,user):
    scope=Scope(rt)
    sources=[]
    for r in scope.store.list('source'):
        if r.get('managed_connector')!='postgresql' or not scope.visible(user,'source:'+r['id']):continue
        names={o['structure'].get('physical_name') for o in scope.store.list('object') if o.get('source_id')==r['id'] and o['kind']=='table' and o['status']=='active' and scope.visible(user,o['id'])}
        choices={}
        for op,(title,tables,steps,info) in w.RECIPES.items():
            if not set(tables)<=names:continue
            try:w.resolve_product(rt,user,op,r['id'])
            except DomainError:continue
            choices[op]=dict(title=title,inputs=tables,steps=[w.SKILLS[k] for k in steps.split()],info=info)
        if choices:sources.append(dict(id=r['id'],name=r['name'],choices=choices))
    return sources

def workbook(job,detail=None):
    from openpyxl import Workbook
    book=Workbook()
    book.remove(book.active)
    result=job['result']
    for field,title in [('summary','汇总'),('forecast','预测'),('validation','验证'),('detail','区日数据')]:
        rows=detail if field=='detail' else result.get(field)
        if not rows:continue
        sheet=book.create_sheet(title)
        cols=list(rows[0])
        sheet.append([w.COLUMNS[k] for k in cols])
        for row in rows:sheet.append([row[k] for k in cols])
        sheet.freeze_panes='A2'
        sheet.auto_filter.ref=sheet.dimensions
        for col in sheet.columns:sheet.column_dimensions[col[0].column_letter].width=22
    sheet=book.create_sheet('使用说明')
    for v in [job['id'],'版本 '+str(job['edition']),job['plan']['algorithm'],job['plan']['recipe'],result.get('note',''),
              '模拟场景分析，相关性不代表因果。',*job['plan']['fields']]:
        sheet.append([v])
    out=io.BytesIO()
    book.save(out)
    return Response(out.getvalue(),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':'attachment; filename="product-v'+str(job['edition'])+'.xlsx"','Cache-Control':'no-store'})

def handle_product(rt,user,action,b,reply):
    s=rt.management.store
    uid=user['id']
    if action=='skills':return reply(w.SKILLS)
    if action=='list':
        jobs=[]
        for j in sorted(s.list(JOB),key=lambda x:x['updated_at'],reverse=True):
            if j['owner']!=uid or j['plan']['op'] not in w.RECIPES:continue
            try:args=check(rt,user,j)
            except DomainError:
                jobs.append(dict(id=j['id'],status='stale',updated_at=j['updated_at']))
                continue
            jobs.append(dict(j,export=w.exportable(rt,user,args) and 'download' in j.get('protection',{}).get('actions',['download'])))
        return reply(dict(sources=options(rt,user),jobs=jobs,columns=w.COLUMNS,skills=w.SKILLS))
    if action=='plan':
        sid=b.get('source')
        op=b.get('op')
        params=b.get('params',{})
        if not isinstance(params,dict):raise DomainError('请检查产品条件')
        if op=='auto':
            choices=next((x['choices'] for x in options(rt,user) if x['id']==sid),{})
            skill=b.get('skill')
            if skill and skill not in ('discover','renew'):
                choices={k:v for k,v in choices.items() if w.SKILLS.get(skill) in v['steps']}
            if not choices:raise DomainError("没有符合权限的模板")
            op,parsed=suggest(b.get('goal'),choices)
            params={**parsed,**params}
        plan=w.resolve_product(rt,user,op,sid,params)[0]
        if op in w.PRED|{'weekly'} and set(params)&{'coverage','repeat'}:raise DomainError('此产品按有效天数验收，请移除有效率和重复率条件。')
        origin=None
        if b.get('origin'):
            parent=s.require(JOB,b['origin'])
            if (op!='association' or parent['owner']!=uid or parent['status']!='ready' or parent['plan']['op']!='fusion'
                or parent['plan']['source']!=sid or b.get('edition')!=parent.get('edition')):raise DomainError('上游版本已变化',409)
            check(rt,user,parent)
            origin={'id':parent['id'],'edition':parent['edition']}
        from platform_core.safeguards import resident
        return reply(s.save(JOB,new_id('PRODUCT'),dict(owner=uid,protection=resident(rt,plan,user),status='pending',plan=plan,origin=origin,daily=bool(params.get('period'))),0,uid,'待确认加工方案'))
    j=s.require(JOB,b.get('id',''))
    if j['owner']!=uid or j['plan']['op'] not in w.RECIPES or j['version']!=b.get('version'):raise DomainError('产品已变化或不可访问',409)
    args=check(rt,user,j)
    if action=='execute' and b.get('confirmed') is True:return reply(run(rt,user,j))
    if action=='favorite':
        return reply(s.save(JOB,j['id'],dict(j,favorite=not j.get('favorite')),j['version'],uid,'收藏状态变更'))
    if action=='export' and j['status']=='ready':
        if 'download' not in j.get('protection',{}).get('actions',['download']):
            raise DomainError('提供方禁止下载此产品',403)
        if not w.exportable(rt,user,args):raise DomainError('当前仅允许受控查看',403)
        detail=None
        if j['plan']['op']=='fusion' and b.get('format')!='docx':
            detail=w.read(rt,args,True)
            signatures={r['district']:r.pop('digest') for r in detail}
            if [signatures[k] for k in sorted(signatures)]!=j['result'].get('signature') or len(detail)!=sum(r['rows'] for r in j['result']['summary']):
                raise DomainError('实时来源已变化，请刷新产品再导出',409)
        fresh=rt.account_store.account(uid)
        if not w.exportable(rt,fresh,check(rt,fresh,j)):raise DomainError('权限已变化',403)
        s.save('resident_audit',new_id('AUD'),dict(job=j['id'],status='export'),0,uid,'导出加工产品')
        if b.get('format')=='docx':
            from execution.weave_doc import document
            return Response(document(j),media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                headers={'Content-Disposition':'attachment; filename="research.docx"','Cache-Control':'no-store'})
        return workbook(j,detail)
    raise DomainError('请先确认加工方案')
