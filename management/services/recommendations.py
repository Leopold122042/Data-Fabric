"""Text-only discovery suggestions. Never supply parameters to the query planner."""
import re


def as_direction(proposal, snapshot, ids):
    # Preserve field dependencies for visibility checks, even for old implicit inputs.
    refs = set(proposal['fields'])
    known = {field['ref'] for oid in ids for field in snapshot.fields[oid]}

    def collect(value):
        if isinstance(value, dict):
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)
        elif isinstance(value, str) and value in known:
            refs.add(value)

    collect(proposal)
    explicit = proposal['operation'] == 'recommendation'
    return {**proposal, 'fields': sorted(refs), 'intent': None, 'steps': [], 'distribution': None,
            'operation': 'recommendation', 'gap': '',
            'description': proposal['description'] if explicit else proposal['name']}


def question(proposal):
    if proposal['operation'] == 'recommendation' and proposal['description'] != proposal['name']:
        return proposal['description'].strip()
    title = proposal['name'].strip().rstrip('。？')
    if title.endswith('趋势分析'):
        return '我想了解' + title[:-4] + '随时间的变化趋势'
    return '我想了解' + title


def draft(row, card, snapshot):
    fields = [f for oid in row['table_ids'] for f in snapshot.fields[oid] if f['status'] == 'confirmed']
    refs = set(row['proposal']['fields'])
    fields.sort(key=lambda f: f['ref'] not in refs)
    groups = []
    labels = list(dict.fromkeys(f['label'] for f in fields if f.get('label')))
    if labels:
        groups.append({'label':'关注内容', 'options':labels, 'multiple':True})
    if any(re.search(r'date|time|时间|日期|年月', f['type']+' '+f['label'], re.I) for f in fields):
        groups.extend([{'label':'时间范围', 'options':['最近7天','最近30天','最近一年','全部时间']},
                       {'label':'时间粒度', 'options':['按小时','按天','按周','按月','按年']}])
    methods = ['统计数量','查看明细']
    if any(re.search(r'int|float|real|decimal|numeric|double|number', f['type'], re.I) for f in fields):
        methods.extend(['计算平均值','查看最大值','查看最小值','求和'])
    groups.append({'label':'分析方式', 'options':methods})
    return {'id':card['id'],'version':card['version'],'name':card['name'],
            'mode':'recommendation','text':question(row['proposal']),'suggestions':groups}
