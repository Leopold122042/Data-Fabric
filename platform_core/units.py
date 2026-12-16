"""Bounded measurement units. Never parse user expressions with the registry."""
import math
import re
from functools import lru_cache
from platform_core.storage import DomainError

GROUPS = {
    '长度':'µm mm cm m km in ft', '面积':'mm² cm² m² km² ha',
    '质量':'ng µg mg g kg t lb', '体积':'µL mL L cm³ m³',
    '温度':'°C °F K', '时长':'ms s min h d', '压力':'Pa hPa kPa MPa mmHg atm bar',
    '速度':'m/s km/h', '质量浓度':'ng/mL µg/L µg/mL mg/L mg/dL mg/mL g/L g/dL mg/m³ µg/m³ kg/m³',
    '物质的量浓度':'nmol/L µmol/L mmol/L mol/L', '能量':'J kJ MJ Wh kWh kcal',
    '比例':'1 % ‰', '容量':'B kB MB GB TB KiB MiB GiB TiB',
    '频率':'Hz kHz MHz GHz', '功率':'W kW MW', '面密度':'kg/m²', '剂量率':'mg/kg/d µg/kg/d g/kg/d',
}
ALIASES = dict(zip('米 厘米 毫米 千米 公里 英寸 克 千克 公斤 毫克 微克 升 毫升 微升 摄氏度 华氏度 秒 分钟 小时 天 百分比 比例 字节'.split(),
                   'm cm mm km km in g kg kg mg µg L mL µL °C °F s min h d % 1 B'.split()))
ALIASES.update({'℃':'°C','℉':'°F','degC':'°C','degF':'°F','KB':'kB','ml':'mL',
                'mg/(kg·d)':'mg/kg/d','µg/(kg·d)':'µg/kg/d','[degF]':'°F','Cel':'°C',
                'mm[Hg]':'mmHg','[in_i]':'in','[ft_i]':'ft','m.s-1':'m/s','km.h-1':'km/h'})
TOKENS = {u:k for k,v in GROUPS.items() for u in v.split()}
PINT = {'°C':'degC','°F':'degF','1':'dimensionless','%':'percent','‰':'permille',
        'in':'inch','t':'metric_ton','B':'byte','d':'day'}
PINT.update({s:s[:-1]+'byte' for s in GROUPS['容量'].split() if s!='B'})
VALUE = re.compile(r'([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*)')

def symbol(value):
    if not isinstance(value,str) or len(value)>64:
        raise DomainError('单位缺失或格式不正确，请核对单位列')
    s=value.strip().replace('μ','µ').replace('^2','²').replace('^3','³')
    s=re.sub(r'([cm])([23])\b',lambda m:m[1]+('²' if m[2]=='2' else '³'),s)
    s=re.sub(r'\bu(?=[gmL])','µ',s)
    s=re.sub(r'\s*/\s*','/',s)
    s=ALIASES.get(s,s)
    if s not in TOKENS:
        raise DomainError('单位缺失或未登记，请保留原值并按原单位分组，或调整单位设置')
    return s

@lru_cache(maxsize=1)
def registry():
    import pint
    return pint.UnitRegistry()

@lru_cache(maxsize=1024)
def factors(src,dst):
    src,dst=symbol(src),symbol(dst)
    if TOKENS[src]!=TOKENS[dst]:
        raise DomainError(f'{src} 与 {dst} 不可直接换算，请分开统计或核对指标及换算依据')
    if src==dst:return 1.,0.
    reg=registry()
    a,b=[PINT.get(u,u) for u in (src,dst)]
    try:
        offset=reg.Quantity(0,a).to(b).magnitude
        ratio=(reg.Quantity(100,a).to(b).magnitude-offset)/100
    except (ValueError,KeyError,TypeError) as exc:
        raise DomainError('这两个单位不支持直接换算，请核对物理量') from exc
    return ratio,offset

def convert(value,src,dst):
    a,b=factors(src,dst)
    try:
        x=float(value)
        y=x*a+b
        if isinstance(value,bool) or not math.isfinite(y):raise ValueError()
    except (ValueError,TypeError,OverflowError):
        raise DomainError('测量值不是有限数值，请检查源数据') from None
    if a==1 and not b:return x
    if b and abs(y)<1e-12:return 0.
    return float(format(y,'.14g'))

def split(value):
    match=VALUE.fullmatch(str(value).strip())
    if not match:raise DomainError('无法拆分测量值和单位，请检查源数据格式')
    return match.groups()

def threshold(raw,target):
    if isinstance(raw,list):return [threshold(v,target) for v in raw]
    if raw is None or not isinstance(raw,str):return raw
    number,unit=split(raw)
    return str(convert(number,unit,target)) if unit else number

def normalize_rows(rows,fields,rules,types):
    index={f['id']:i for i,f in enumerate(fields)}
    plans=[]
    for oid,rule in rules.items():
        if oid not in index:continue
        pos=index[oid]
        types[pos]='number'
        unit_index=index.get(rule.get('field'))
        if rule['mode']=='column' and unit_index is None:
            raise DomainError('查询缺少已绑定的单位字段，请重新发布逻辑表',409)
        plans.append((pos,unit_index,rule))
    if not plans:return rows
    output=[]
    for row in rows:
        normalized=list(row)
        for pos,other,rule in plans:
            val=row[pos]
            if val is None or val=='':normalized[pos]=None;continue
            try:
                unit=row[other] if other is not None else rule.get('source')
                if rule['mode']=='embedded':val,unit=split(val)
                normalized[pos]=convert(val,symbol(unit),rule['target'])
            except DomainError as exc:
                raise DomainError(f'字段 {fields[pos]["name"]} 无法统一为 {rule["target"]}。{exc}。本次未混合计算。') from None
        output.append(normalized)
    return output


def annotate(result,policy,fields):
    units={}
    for name in result['columns']:
        rule=policy['columns'].get(name,{})
        sources=rule.get('source_fields',[])
        if len(sources)!=1 or rule.get('transform') in ('analysis_count_distinct','count','hmac_sha256_v1'):
            continue
        field=fields.get(sources[0]['id'],{})
        structure=field.get('structure',{})
        unit=structure.get('unit')
        if not unit:continue
        try:unit=symbol(unit)
        except DomainError:continue
        conversion=structure.get('conversion',{})
        units[name]={'unit':unit,'mode':conversion.get('mode','original')}
        if conversion.get('source'):units[name]['source']=conversion['source']
    if units:result['units']=units


def unit_hint(name,comment=''):
    """A suffix is evidence for review only, never an automatic conversion."""
    for text in (name,comment):
        match=re.search(r'(?:[_（(\[])([^（）()\[\]_]{1,30})[）)\]]?$',text or '')
        if match:
            try:return symbol(match[1])
            except DomainError:pass
    return ''
