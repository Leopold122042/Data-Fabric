"""Named metrics for editable workflows, independent of source schema."""
import pandas as pd
from platform_core.storage import DomainError

LABELS={'rows':'记录数','distinct':'去重数','count':'非空数','missing':'缺失数','coverage':'完整率%',
        'sum':'合计','mean':'平均值','median':'中位数','min':'最小值','max':'最大值',
        'std':'标准差','var':'方差','quantile':'百分位数'}


def validate(groups,metrics):
    if not isinstance(metrics,list) or not metrics or len(set(groups))!=len(groups):
        raise DomainError('请至少添加一项指标，分组字段不能重复')
    names=set(groups)
    output=[]
    for item in metrics:
        if not isinstance(item,dict):raise DomainError('请检查指标设置')
        op=item.get('op')
        fields=item.get('fields',[])
        if not isinstance(op,str) or op not in LABELS or not isinstance(fields,list) or not all(isinstance(k,str) and k for k in fields):
            raise DomainError('请检查指标类型和字段')
        if op=='rows':fields=[]
        elif not fields or (op!='distinct' and len(fields)!=1):
            raise DomainError('请选择'+LABELS[op]+'的统计字段')
        name=str(item.get('name') or '').strip() or '·'.join(fields+[LABELS[op]])
        if name in names:raise DomainError('请区分重复输出列名：'+name)
        names.add(name)
        m=dict(op=op,fields=fields,name=name)
        if op=='quantile':
            try:q=float(item.get('percent',50))
            except (ValueError,TypeError):q=-1
            if not 0<=q<=100:raise DomainError('百分位请填写 0 到 100')
            m['percent']=q
        if item.get('digits') not in (None,''):
            if not str(item['digits']).isdigit() or not 0<=int(item['digits'])<=15:raise DomainError('小数位应为 0 到 15')
            m['digits']=int(item['digits'])
        output.append(m)
    return output


def aggregate(df,groups,metrics):
    required=set(groups).union(*(m['fields'] for m in metrics))
    if not required<=set(df.columns):raise DomainError('上游结果缺少字段：'+'、'.join(sorted(required-set(df.columns))))
    def evaluate(frame,m):
        op,cols=m['op'],m['fields']
        if op=='rows':return len(frame)
        if op=='distinct':return len(frame[cols].dropna().drop_duplicates())
        x=frame[cols[0]]
        if op=='count':return x.count()
        if op=='missing':return x.isna().sum()
        if op=='coverage':return x.notna().mean()*100
        try:x=pd.to_numeric(x,errors='raise')
        except (ValueError,TypeError):raise DomainError(cols[0]+' 含非数值，请先清洗或更换统计字段')
        if op=='quantile':return x.quantile(m['percent']/100)
        if op=='sum':return x.sum(min_count=1)
        return getattr(x,op)()
    parts=df.groupby(groups,dropna=False,sort=False,observed=True) if groups else [((),df)]
    rows=[]
    for keys,frame in parts:
        row=list(keys if isinstance(keys,tuple) else (keys,))
        for m in metrics:
            v=evaluate(frame,m)
            row.append(round(v,m['digits']) if 'digits' in m and pd.notna(v) else v)
        rows.append(row)
    return pd.DataFrame(rows,columns=groups+[m['name'] for m in metrics])

