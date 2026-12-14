"""Read-only assessment of the rows already projected for this account."""

from bisect import bisect_right
from math import isfinite

from execution.security.output_policy import name_classification
from management.intake.skillhub import HTML_SKILLS
from platform_core.access import level_for


PROFILE_SKILLS = {'smart-analysis','data-quality', 'xlsx', 'excel-data-cleaner-hpy'} | HTML_SKILLS
CHART_SKILLS = {'smart-analysis','scientific-visualization', 'xlsx'} | HTML_SKILLS


def number(value):
    if type(value) is int:
        return -(2**63) <= value < 2**63
    return type(value) is float and isfinite(value)


def histogram(values):
    low, high = min(values), max(values)
    if low == high:
        return [{'label': format(low, '.12g'), 'count': len(values)}]
    parts = min(8, len(set(values)))
    internal = {low * (1 - i / parts) + high * (i / parts) for i in range(1, parts)}
    cuts = sorted(cut for cut in internal if low < cut < high)
    totals = [0] * (len(cuts) + 1)
    for value in values:
        totals[bisect_right(cuts, value)] += 1
    boundaries = [low, *cuts, high]
    return [
        {'label': f"[{start:.12g}, {end:.12g}{']' if i == len(totals) - 1 else ')'}", 'count': count}
        for i, (start, end, count) in enumerate(zip(boundaries, boundaries[1:], totals))
    ]


def build_skill_report(flow, result, principal):
    skill = flow.get('skill') or {}
    skill_id = skill.get('id')
    if skill_id not in PROFILE_SKILLS | CHART_SKILLS or level_for(principal) < 2 or result.get('suppressed'):
        return None
    columns, rows = result.get('columns'), result.get('rows')
    if (not isinstance(columns, list) or not isinstance(rows, list)
            or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
        return None
    report = {
        'row_count': len(rows),
        'profile': [] if skill_id in PROFILE_SKILLS else None,
        'charts': [] if skill_id in CHART_SKILLS else None,
        'skill_name': skill['name'],
        'skill_version': skill['version'],
        **({'skill_id': skill_id} if skill_id in HTML_SKILLS else {}),
    }
    binding = flow.get('candidate_query')
    dimensions = []
    if binding or skill_id in HTML_SKILLS or result.get('calculation')=='analysis':
        preview = flow.get('professional_preview') or {}
        dimensions = [item['name'] for item in preview.get('analysis_columns',[]) if item.get('field')]
        dimensions = dimensions or (binding or {}).get('group_columns',[])
        if not all(name in columns for name in dimensions):
            dimensions = []
    group_indices = [columns.index(name) for name in dimensions]
    from execution.comprehensive import identifier as is_identifier
    threshold=max(5,result.get('minimum_group') or 5)
    for index, name in enumerate(columns):
        values = [row[index] for row in rows
                  if row[index] is not None and (not isinstance(row[index], str) or row[index].strip())]
        identifier = name_classification(name) == 'identifier'
        if skill_id=='smart-analysis':
            identifier = is_identifier(name) or name in flow.get('excluded_metrics',())
        numeric = [] if identifier else [value for value in values if number(value)]
        if report['profile'] is not None:
            distinct = None if identifier else len({value for value in values if type(value) in (str, bool) or number(value)})
            report['profile'].append({
                'column': name, 'missing': len(rows) - len(values), 'distinct': distinct,
                'numeric_count': len(numeric),
                'min': min(numeric) if numeric else None, 'max': max(numeric) if numeric else None,
            })
        if report['charts'] is not None and numeric and len(numeric) == len(values) and name not in dimensions:
            chart = {'column': name, 'numeric_count': len(numeric)}
            if group_indices:
                chart.update(kind='grouped', bins=[
                    {'label': ' / '.join(str(row[i]) if row[i] is not None else '空值' for i in group_indices),
                     'count': row[index]}
                    for row in rows if number(row[index])
                ])
            else:
                chart['bins'] = [b for b in histogram(numeric) if b['count']>=threshold]
                if not chart['bins']:continue
            report['charts'].append(chart)
    if skill_id=='smart-analysis':
        from execution.comprehensive import explore
        report['insight']=explore(result, max(5,result.get('minimum_group') or 5),
                                  aggregate=bool(result.get('calculation') or dimensions),
                                  excluded=flow.get('excluded_metrics',()))
    return report
