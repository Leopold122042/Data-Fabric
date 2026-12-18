"""Schema-bound product recipes. Only allowlisted aggregate queries are executed."""
from datetime import date
import math
from platform_core.storage import DomainError
from platform_core.resource_acl import Scope, lineage
from platform_core.residency import POLICY

SKILLS={'govern':'智能数据治理','join':'多源数据融合','features':'科研特征构建','stats':'统计研究分析',
        'forecast':'时间序列预测','events':'异常事件分析','report':'智能研究报告','renew':'持续更新','discover':'数据价值发现'}
BASE='row_id business_id district_id observed_at'
EXTRA={'air':'pm25 unit','weather':'temp_c humidity','visits':'diagnosis','capacity':'beds occupied outpatients hospital_id',
       'population':'residents','maintenance':'duration_min','community':'sbp','geography':'latitude longitude'}
RECIPES={
 'audit':('原始数据质量治理报告',list(EXTRA),'govern events report','分表检查业务键、区码、日期和核心指标。统计各规则命中数，异常可能重叠。'),
 'fusion':('环境与健康科研数据集',['air','weather','visits'],'govern join features stats','按区日汇总，再关联同区前一自然日 PM2.5、当日气象和就诊量，仅保留完整配对。'),
 'association':('污染与呼吸系统就诊关联分析',['air','weather','visits'],'govern join features stats report','按区日计算前一天 PM2.5 与次日 J 类就诊占比的 Pearson 相关系数。未控制混杂因素，不能推断因果。'),
 'pollution':('PM2.5 七天预测',['air'],'govern features forecast report','预测各区日均浓度的全市等权平均值，单位 µg/m³。'),
 'load':('医疗资源与门诊负荷预测',['capacity'],'govern events features forecast report','按医院每天最后一次有效记录计算平均门诊负荷及床位占用率。预测单院平均负荷。'),
 'weekly':('公共健康与环境周报',['air','weather','visits'],'govern join stats events report','最近七个已结束自然日，按区日配对，按天汇总。比较日均浓度和呼吸系统就诊占比。'),
 'share':('呼吸系统就诊占比预测',['visits'],'govern features forecast report','按天统计 J 类诊断占比，单位 %。')}
PRED={'pollution','load','share'}
COLUMNS={'district':'区码','day':'日期','pm':'PM2.5 (µg/m³)','lag_pm':'前日 PM2.5','temp':'温度 °C','humidity':'湿度 %','visits':'就诊量','resp':'J 类就诊量','share':'J 类占比 %','rows':'原始行数','duplicates':'多余重复行','invalid':'无效行','usable':'有效去重行','coverage':'有效率 / 覆盖率 %','repeat':'重复率 %','corr':'相关系数','target':'观测值','occupancy':'床位占用率 %','estimate':'预测值','mae':'验证 MAE','days':'有效天数','converted':'单位换算行','normalized':'日期或区码规范行','source':'逻辑表','model':'方法','regions':'区数'}
COMMON='按业务键保留最小行号，规范日期及区码 D001–D008，剔除无效指标；仅处理已结束日期，原表保持不变。'
VALID={'air':"pm25>=0 AND unit IN ('ug/m3','mg/m3') AND pm25<'Infinity'::float",
 'weather':'temp_c BETWEEN -90 AND 65 AND humidity BETWEEN 0 AND 100',
 'visits':"nullif(trim(diagnosis),'') IS NOT NULL",
 'capacity':'beds>0 AND occupied BETWEEN 0 AND beds AND outpatients>=0 AND hospital_id IS NOT NULL',
 'population':'residents>0','maintenance':'duration_min>=0','community':'sbp BETWEEN 30 AND 300',
 'geography':'latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180'}
def resolve_product(rt,user,op,sid,params=None):
    if not isinstance(op,str) or op not in RECIPES or not isinstance(sid,str):raise DomainError('请选择已登记的产品')
    scope=Scope(rt)
    s=scope.store
    reg=s.require('source',sid)
    if reg.get('managed_connector')!='postgresql' or reg.get('connector')!='managed_sql':raise DomainError('此模板需要 PostgreSQL 实时来源')
    title,names,steps,description=RECIPES[op]
    params={} if params is None else params
    if not isinstance(params,dict) or set(params)-{'coverage','repeat','days','period'}:raise DomainError('请核对验收条件')
    for k,x in params.items():
        if k=='period' and type(x)==int and x==-1:continue
        if type(x) not in (int,float) or not 0<=x<=(3650 if k=='days' else 100) or (k=='period' and x not in (0,1,7)):
            raise DomainError('验收阈值或更新周期无效')
    objs={o['id']:o for o in s.list('object') if o.get('status')=='active' and o.get('source_id')==sid}
    tables={o['structure'].get('physical_name'):o for o in objs.values() if o['kind']=='table'}
    inputs={}
    keys=[]
    for n in names:
        t=tables.get(n)
        if not t or t['id'] not in scope.resources:raise DomainError('缺少可用的逻辑表 '+n)
        fields={f['name']:f for f in objs.values() if f.get('parent_id')==t['id']}
        required=(BASE+' '+EXTRA[n]).split()
        if not set(required)<=fields.keys():raise DomainError('输入字段不完整，请重新扫描 '+n)
        fs=[fields[c] for c in required]
        if any(f['id'] not in scope.resources for f in fs):raise DomainError('输入字段尚未纳入分级',403)
        inputs[n]=(t,fs)
        keys.extend(f['id'] for f in fs)
    actions=['discover','compute']+(['join'] if len(names)>1 and op!='audit' else [])+(['model'] if op in PRED else [])+(['sandbox'] if op=='fusion' else [])
    for action in actions:scope.require(user,keys,action)
    chain={k for key in keys for k in lineage(scope,key)}
    rules={r['id']:r for r in s.list(POLICY) if r['id'] in chain}
    modes={r['mode'] for r in rules.values()}
    if 'protected' in modes:raise DomainError('请使用受控加工步骤，当前模板没有分组交付证明',403)
    if 'deny' in modes:raise DomainError('输入来源禁止使用',403)
    if 'sandbox' in modes:scope.require(user,keys,'sandbox')
    if op in PRED and modes & {'database','compute','sandbox'}:raise DomainError('此预测需要平台分析每日汇总值，当前策略禁止。请选择已部署的源端预测。',403)
    recipe=COMMON+(' PM2.5 统一为 µg/m³。' if 'air' in names else '')+description
    if op in PRED:recipe+=' 最近最多 180 天，留出末 14 天验证，按 MAE 选择方法；仅处理每日汇总。'
    return dict(op=op,key=sid,source=sid,table=' + '.join(names),algorithm=title,recipe=recipe,revision=1,
        params=params,steps=[SKILLS[k] for k in steps.split()]+([SKILLS['renew']] if params.get('period') else []),
        fields=[n+'.'+f['name'] for n,(t,fs) in inputs.items() for f in fs],
        versions={k:objs[k]['version'] for k in sorted(chain) if k in objs},
        rules={k:r['version'] for k,r in rules.items()},modes=sorted(modes),source_version=reg['version'],
        dependencies=[t['name'] for t,fs in inputs.values()],location='库内汇总 → 平台预测' if op in PRED else '数据库内部'),reg,inputs,keys

def cte(n,table):
    cols=','.join((BASE+' '+EXTRA[n]).split())
    return f"""
{n}_rank AS (SELECT {cols},upper(trim(district_id)) district,
 replace(left(observed_at,10),'/','-') dt,
 row_number() OVER(PARTITION BY business_id ORDER BY row_id) rn FROM {table}),
{n}_check AS MATERIALIZED (SELECT *,CASE WHEN dt ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$' AND pg_input_is_valid(dt,'date') THEN dt::date END AS day
 FROM {n}_rank),
{n}_valid AS (SELECT *,coalesce(nullif(trim(business_id),'') IS NOT NULL AND district ~ '^D00[1-8]$'
 AND day < (now() AT TIME ZONE 'Asia/Shanghai')::date AND ({VALID[n]}),false) ok FROM {n}_check),
{n}_clean AS (SELECT * FROM {n}_valid WHERE ok AND rn=1)"""

AIR="a AS MATERIALIZED (SELECT district,day,avg(pm25*CASE WHEN unit='mg/m3' THEN 1000 ELSE 1 END) pm FROM air_clean GROUP BY 1,2)"
VIS="v AS MATERIALIZED (SELECT district,day,count(*) visits,count(*) FILTER(WHERE diagnosis LIKE 'J%') resp FROM visits_clean GROUP BY 1,2)"
FUSED=AIR+','+VIS+""",w AS MATERIALIZED (SELECT district,day,avg(temp_c) temp,avg(humidity) humidity FROM weather_clean GROUP BY 1,2),
pairs AS (SELECT v.district,v.day,a.pm,b.pm lag_pm,temp,humidity,visits,resp,100.0*resp/visits AS share
 FROM v JOIN w USING(district,day) JOIN a USING(district,day)
 JOIN a b ON b.district=v.district AND b.day=v.day-1)"""
def statement(op,tables,detail=False):
    parts=','.join(cte(n,t) for n,t in tables.items())
    start='WITH '+parts
    if op=='audit':
        queries=[]
        for n in tables:
            converted="count(*) FILTER(WHERE unit='mg/m3' AND ok AND rn=1)" if n=='air' else '0'
            queries.append(f"""SELECT '{n}' AS source,count(*) AS rows,count(*) FILTER(WHERE rn>1) duplicates,
 count(*) FILTER(WHERE NOT ok) invalid,count(*) FILTER(WHERE ok AND rn=1) usable,
 count(*) FILTER(WHERE district<>district_id OR observed_at LIKE '%/%') normalized,{converted} converted,
 100.0*count(*) FILTER(WHERE ok AND rn=1)/nullif(count(*),0) coverage,
 100.0*count(*) FILTER(WHERE rn>1)/nullif(count(*),0) repeat,
 count(DISTINCT day) FILTER(WHERE ok AND rn=1) days FROM {n}_valid""")
        return start+' '+' UNION ALL '.join(queries)
    if op=='pollution':return start+','+AIR+' SELECT day,avg(pm) target FROM a GROUP BY day ORDER BY day DESC LIMIT 180'
    if op=='share':return start+','+VIS+' SELECT day,100.0*sum(resp)/sum(visits) target FROM v GROUP BY day ORDER BY day DESC LIMIT 180'
    if op=='load':return start+""",h AS (SELECT DISTINCT ON (hospital_id,day) * FROM capacity_clean
 ORDER BY hospital_id,day,replace(observed_at,'/','-') DESC,row_id DESC)
 SELECT day,avg(outpatients) target,100.0*sum(occupied)/sum(beds) occupancy FROM h GROUP BY day ORDER BY day DESC LIMIT 180"""
    start+=','+FUSED
    if detail:return start+""", signed AS (SELECT district,md5(string_agg(row_to_json(pairs)::text,chr(10) ORDER BY day)) digest FROM pairs GROUP BY district)
 SELECT pairs.*,signed.digest FROM pairs JOIN signed USING(district) ORDER BY day,district LIMIT 50001"""
    if op=='weekly':return start+""" SELECT day,count(*) regions,avg(pm) pm,avg(temp) temp,sum(visits) visits,sum(resp) resp,
 100.0*sum(resp)/sum(visits) share FROM pairs WHERE day >= (now() AT TIME ZONE 'Asia/Shanghai')::date-7 GROUP BY day ORDER BY day"""
    return start+""" SELECT district,count(*) AS rows,count(DISTINCT day) days,avg(pm) pm,avg(temp) temp,
 sum(visits) visits,sum(resp) resp,100.0*sum(resp)/sum(visits) share,corr(share,lag_pm) corr,
 100.0*count(*)/(max(day)-min(day)+1) coverage,0 AS repeat,md5(string_agg(row_to_json(pairs)::text,chr(10) ORDER BY day)) AS digest FROM pairs GROUP BY district ORDER BY district"""

def op_is_pair(plan):
    return plan['op'] in ('fusion','association')

def read(rt,args,detail=False):
    plan,reg,inputs,keys=args
    from sqlalchemy import text
    dbs={n:rt.management.catalog.connected.sql(reg,t['name'],fs) for n,(t,fs) in inputs.items()}
    with next(iter(dbs.values())).connection() as conn:
        names={}
        for n,db in dbs.items():
            t=db.table(conn,n,inputs[n][1])
            names[n]=conn.dialect.identifier_preparer.format_table(t)
        conn.exec_driver_sql('SET LOCAL statement_timeout=60000')
        conn.exec_driver_sql('SET LOCAL enable_nestloop=off')
        rows=conn.execute(text(statement(plan['op'],names,detail))).mappings().all()
    if not rows or len(rows)>(50000 if detail else 180):raise DomainError('没有可用观测或超出交付上限，请核对来源和日期',409)
    out=[]
    for row in rows:
        record={}
        for k,v in row.items():
            if k=='digest' and op_is_pair(plan):
                record[k]=v
                continue
            if k not in COLUMNS:raise DomainError('未登记的输出',403)
            if k=='day' and type(v)==date:v=v.isoformat()
            elif k=='district' and v in ['D%03d'%i for i in range(1,9)]:pass
            elif k=='source' and v in EXTRA:pass
            elif v is not None:
                if isinstance(v,(bool,str)) or not math.isfinite(float(v)):raise DomainError('无效汇总值',403)
                v=round(float(v),6) if type(v)!=int else v
            record[k]=v
        out.append(record)
    return out


def compute(rt,args):
    from execution.weave_models import predict
    rows=read(rt,args)
    p=args[0]
    op=p['op']
    limits=p['params']
    checks={'coverage':min((r['coverage'] for r in rows if 'coverage' in r),default=None),
            'repeat':max((r['repeat'] for r in rows if 'repeat' in r),default=None),
            'days':min((r['days'] for r in rows if 'days' in r),default=len(rows))}
    gaps=[]
    for k in ('coverage','repeat','days'):
        if k not in limits:continue
        v=checks[k]
        if v is None or (v>limits[k] if k=='repeat' else v<limits[k]):
            gaps.append(f'{COLUMNS[k]} 实测 {v}，要求 '+('≤' if k=='repeat' else '≥')+str(limits[k]))
    if op in ('fusion','association') and len(rows)!=8:gaps.append('八区未全部匹配')
    if op=='weekly' and (len(rows)!=7 or any(r['regions']!=8 for r in rows)):gaps.append('最近七日未覆盖全部八区')
    if op=='audit' and any(not r['usable'] for r in rows):gaps.append('存在无有效记录的表')
    if op=='association' and any(r['corr'] is None for r in rows):gaps.append('存在无法计算相关系数的区域')
    result=dict(summary=rows,checks=checks,gaps=gaps)
    if op_is_pair(p):result['signature']=[r.pop('digest') for r in rows]
    if op in PRED:
        result.update(predict(rows,op=='share'))
        result['summary']=list(reversed(rows[:14]))
    if op=='audit':
        worst=min(rows,key=lambda r:r['coverage'])
        result['note']=f"有效率最低的表为 {worst['source']}，有效率 {worst['coverage']:.2f}%。日期或区码格式可以规范化；缺失与无法验证的值不自动填造。"
    if op=='weekly':
        peak=max(rows,key=lambda r:r['pm'])
        result['note']=f"{peak['day']} 区均 PM2.5 最高，达到 {peak['pm']:.2f} µg/m³。"
    if op in ('association','fusion'):
        result['note']='区日覆盖率为各区配对天数除以本区首末配对日间隔（含两端）。缺少任一必需观测的区日不进入样本。重复率按区日键计算。'
    return result

def exportable(rt,user,args):
    from platform_core.access import require_action
    try:require_action(user,'delivery.download')
    except DomainError:return False
    if set(args[0]['modes'])-{'open'}:return False
    scope=Scope(rt)
    return all({'view','download'}<=scope.rights(user,k) for k in args[3])
