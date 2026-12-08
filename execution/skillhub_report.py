"""Offline SkillHub reports over an authorized result projection."""
from html import escape
import json
import re

from management.intake import skillhub
from platform_core.storage import DomainError


REPORT_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
              "base-uri 'none'; form-action 'none'")
_CHART_JS = 'assets/chart.umd.min.js'
_REPORT_SCRIPT = 'scripts/generate_report.py'
_REPORT_CDN = '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>'


def require_html_report(delivery):
    report = delivery.get('skill_report') or {}
    if report.get('skill_id') not in skillhub.HTML_SKILLS:
        raise DomainError('当前结果没有可下载的 HTML 图表报告', 422)
    return report


def _renderer(root, skill_id, file):
    # Only the two reviewed, checksum-pinned, in-memory renderers are loaded.
    namespace = {'__name__': 'skillhub_renderer'}
    source = skillhub.read_member(root, skill_id, file)
    exec(compile(source, f'{skill_id}/{file}', 'exec'), namespace)
    return namespace


def _charts(report, labels):
    charts = []
    for chart in report['charts'][:8]:
        name = labels.get(chart['column']) or chart['column']
        caption = '分组指标' if chart.get('kind') == 'grouped' else '区间记录数'
        bins = chart['bins']
        if len(bins) > 20:
            caption += f' · 显示前 20 / {len(bins)} 项'
        shown = bins[:20]
        charts.append({
            'title': f'{name} · {caption}',
            'labels': [str(item['label']) for item in shown],
            'values': [item['count'] for item in shown],
        })
    return charts


def _quality_table(report, labels):
    headings = ('字段', '缺失数', '不同值数量', '最小值', '最大值')
    rows = []
    for field in report['profile']:
        name = labels.get(field['column']) or field['column']
        values = (name, field['missing'], field['distinct'], field['min'], field['max'])
        rows.append({title: escape(str(value)) if value is not None else '—'
                     for title, value in zip(headings, values)})
    return {'title': '字段概览', 'columns': headings, 'data': rows}


def _chart_library(root):
    text = skillhub.read_member(root, 'data-visualization', _CHART_JS)
    return re.sub(r'(?m)^//[#@] sourceMappingURL=.*$', '', text)


def _script_json(data):
    return json.dumps(data, ensure_ascii=True, allow_nan=False).replace('<', r'\u003c')


def build_html(root, report, labels):
    skill_id = report['skill_id']
    # Check the exact installed archive even when all rendering is handled by the platform.
    skillhub.read_member(root, skill_id, 'SKILL.md')
    charts = _charts(report, labels)
    profile = _quality_table(report, labels)
    title = escape(report['skill_name'])
    scope = f"依据本次交付的 {report['row_count']} 条记录计算，报告共展示 {len(charts)} 张图。"
    if not charts:
        scope += '本次结果没有可绘制的数值字段。'
    csp = f'<meta http-equiv="Content-Security-Policy" content="{REPORT_CSP}">'
    if skill_id == 'generate-report123':
        renderer = _renderer(root, skill_id, _REPORT_SCRIPT)
        config = [{
            'title': escape(chart['title']), 'labels': [label.replace('<', '＜') for label in chart['labels']],
            'datasets': [{'data': chart['values']}],
        } for chart in charts]
        doc = renderer['build_report'](title, scope, kpis=[
            {'label': '交付记录', 'value': report['row_count']},
            {'label': '结果字段', 'value': len(report['profile'])},
        ], charts=config, tables=[profile], footer='灵织平台 · SkillHub 1.0.0')
        if _REPORT_CDN not in doc:
            raise DomainError('报告模板的本地资源位置已变化', 503)
        return doc.replace('<head>', '<head>' + csp, 1).replace(
            _REPORT_CDN, '<script>' + _chart_library(root) + '</script>', 1).encode()

    scripts = ''
    if skill_id == 'shuju-viz':
        renderer = _renderer(root, skill_id, 'scripts/chart_svg.py')
        figures_list = []
        for chart in charts:
            values = chart['values']
            # The upstream bar renderer only supports nonnegative values.
            draw = renderer['bar_chart'] if min(values) >= 0 else renderer['line_chart']
            figures_list.append('<figure>' + draw(chart['title'], chart['labels'], values) + '</figure>')
        figures = ''.join(figures_list)
    else:
        figures = ''.join(
            f'<figure><figcaption>{escape(chart["title"])}</figcaption><canvas></canvas></figure>'
            for chart in charts
        )
        if charts:
            scripts = f"""<script>{_chart_library(root)}</script><script>
            const charts = {_script_json(charts)};
            document.querySelectorAll('canvas').forEach((canvas, index) => {{
                const chart = charts[index];
                new Chart(canvas, {{type:'bar',data:{{labels:chart.labels,datasets:[
                    {{label:chart.title,data:chart.values,backgroundColor:'#1b718e'}}
                ]}}, options:{{plugins:{{legend:{{display:false}}}}}}}});
            }});
            </script>"""
    headings = ''.join(f'<th scope="col">{name}</th>' for name in profile['columns'])
    rows = ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row.values()) + '</tr>'
                   for row in profile['data'])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">{csp}
    <meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
    <style>
    body{{margin:0 auto;padding:2rem;max-width:82rem;color:#172e3d;background:#edf3f6;font:1rem system-ui}}
    h1{{margin-bottom:.65rem}} p{{color:#496577}} section,figure{{background:#fff;border-radius:.85rem;padding:1.25rem;margin:0}}
    section{{overflow:auto}} .charts{{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(100%, 24rem),1fr));margin-top:1rem}}
    figcaption{{font-weight:650;margin-bottom:.65rem}} svg{{display:block;width:100%;height:auto}}
    table{{border-collapse:collapse;width:100%;text-align:left}} th,td{{border-bottom:1px solid #d6e3ed;padding:.7rem}}
    </style></head><body><h1>{title}</h1><p>{scope}</p>
    <section><h2>字段概览</h2><table><thead><tr>{headings}</tr></thead><tbody>{rows}</tbody></table></section>
    <div class="charts">{figures}</div>{scripts}</body></html>""".encode()
