"""Prepare editable alternatives only. Execution always goes through normal query review."""
import re


def is_identifier(name):
    return bool(re.search(r'编号|标识符|唯一标识|(?:^|_)id$', str(name), re.I))


def alternatives(flow):
    from sqlglot import parse, exp
    from sqlglot.errors import SqlglotError

    try:
        trees = parse(flow.get('query_draft') or '')
    except (SqlglotError, TypeError, ValueError):
        return {}
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        return {}
    tree = trees[0]
    if any(v and k not in ('expressions','from','from_','joins','where','group','limit')
           for k,v in tree.args.items()) or len(list(tree.find_all(exp.Select))) != 1:
        return {}
    group = tree.args.get('group')
    groups = group.expressions if group else []
    if group and any(v and k != 'expressions' for k,v in group.args.items()):
        return {}
    cols = tree.expressions
    n = len(groups)
    if cols[:n] != groups or len(cols) <= n+1 or not all(isinstance(c,exp.Column) for c in groups):
        return {}
    count = cols[n]
    if not (isinstance(count,exp.Alias) and count.alias == 'count'
            and isinstance(count.this,exp.Count) and isinstance(count.this.this,exp.Star)):
        return {}
    for col in cols[n+1:]:
        if not isinstance(col,exp.Alias) or not isinstance(col.this,(exp.Max,exp.Min,exp.Avg,exp.Sum)):
            return {}
        field = col.this.this
        if not isinstance(field,exp.Column) or field.is_star:
            return {}
    tree.set('expressions',cols[:n+1])
    return {'count':tree.sql()}


def explain(columns):
    extrema = [str(c.get('label') or c['name']) for c in columns if c.get('operation') in ('max','min')]
    if extrema:
        return ('当前受控汇总不能展示' + '、'.join(extrema) + '。极值可能暴露单条记录。'
                + ('编号用于区分记录，不能代表测量值。' if any(is_identifier(s.split(' · ')[0]) for s in extrema) else '')
                + '可改用计数，或修改统计指标。')
    return '当前分组或指标未通过汇总校验。请核对字段定义、分组和计算方式，或提交管理员复核。'
