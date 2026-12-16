"""Serialize projected query results and their authorized workbook summaries."""

from collections import Counter
from collections.abc import Mapping
from io import BytesIO
from math import isfinite
import re

from platform_core.storage import DomainError


_INVALID_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


def _write_cell(cell, value):
    if isinstance(value, str):
        value = _INVALID_XML.sub('\ufffd', value)
        if len(value) > 32767:
            raise DomainError('结果中有单元格文本超过 Excel 的长度限制', 422)
        cell.value = value
        # openpyxl initially infers formulas and Excel errors from some strings.
        # Store all text as a literal, including column headers.
        cell.data_type = 's'
    elif value is None or type(value) in (bool, int) or type(value) is float and isfinite(value):
        cell.value = value
    else:
        raise DomainError('结果包含无法写入 Excel 的值', 422)


def result_workbook(result, *, labels: Mapping[str, str] | None = None, dataset=None, summary=None,
                    report=None, cleaning=None, data_read=None) -> bytes:
    """Encode the table already projected for the caller's account."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    if not isinstance(result, Mapping):
        raise DomainError('查询结果不是可下载的表格', 422)
    columns, rows = result.get('columns'), result.get('rows')
    if (not isinstance(columns, list) or not 1 <= len(columns) <= 16384
            or any(not isinstance(name, str) for name in columns)
            or not isinstance(rows, list) or len(rows) > 1048575
            or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
        raise DomainError('查询结果不符合 Excel 表格结构', 422)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = '清洗后数据' if cleaning else '数据集' if dataset else '查询结果'
    sheet.freeze_panes = 'A2'
    heading_font = Font(bold=True, color='FFFFFF')
    heading_fill = PatternFill(fill_type='solid', fgColor='224869')
    def header(name):
        label = labels.get(name) if labels else None
        title=label if isinstance(label, str) and label else name
        unit=result.get('units',{}).get(name,{}).get('unit')
        return f'{title}（{unit}）' if unit and not title.endswith(f'（{unit}）') else title

    headings = Counter(header(name).casefold() for name in columns)
    for index, name in enumerate(columns, 1):
        label = header(name)
        if dataset and headings[label.casefold()] > 1:
            label = f'{label}（{name}）'
        cell = sheet.cell(1, index)
        _write_cell(cell, label)
        cell.font = heading_font
        cell.fill = heading_fill
        sheet.column_dimensions[get_column_letter(index)].width = min(40, max(16, len(label) * 2 + 2))
    for row_index, row in enumerate(rows, 2):
        for column_index, value in enumerate(row, 1):
            _write_cell(sheet.cell(row_index, column_index), value)
        if all(value is None for value in row):
            # A literal blank cell retains an otherwise entirely empty row.
            _write_cell(sheet.cell(row_index, 1), '')

    if rows:
        sheet.auto_filter.ref = sheet.dimensions
    if (data_read or {}).get('mode')=='fallback':
        source_note=workbook.create_sheet('数据版本')
        for index,(label,value) in enumerate((
            ('读取方式','已使用上一版数据'),
            ('数据时间',data_read['read_at']),
            ('回退原因',data_read['reason']),
        ),1):
            _write_cell(source_note.cell(index,1),label)
            _write_cell(source_note.cell(index,2),value)
        source_note.column_dimensions['A'].width=18
        source_note.column_dimensions['B'].width=70
    if summary:
        grouped = workbook.create_sheet('分组汇总')
        grouped.freeze_panes = 'A3'
        _write_cell(grouped.cell(1,1), summary['note'])
        for index,name in enumerate(summary['columns'],1):
            cell = grouped.cell(2,index)
            _write_cell(cell, header(name))
            cell.font, cell.fill = heading_font, heading_fill
            grouped.column_dimensions[get_column_letter(index)].width = 24
        for index,row in enumerate(summary['rows'],3):
            for column,value in enumerate(row,1):
                _write_cell(grouped.cell(index,column), value)
    if dataset:
        notes = workbook.create_sheet('取数说明')
        notes.freeze_panes = 'B2'
        notes.column_dimensions['A'].width = 22
        notes.column_dimensions['B'].width = 96
        joins = dataset.get('joins', [])
        filters = dataset.get('filters', [])
        metadata_rows = [
            ('项目', '内容'),
            ('数据集', dataset['name']),
            ('服务版本', dataset.get('version')),
            ('生成时间', dataset.get('issued_at')),
            ('结果行数', len(rows)),
            ('数据粒度', dataset['grain']),
            ('数据来源', '、'.join(dataset.get('sources', []))),
            ('关联规则', '\n'.join(
                link if isinstance(link, str) else
                f'{link["from_table"]}.{link["from_field"]} = {link["to_table"]}.{link["to_field"]}'
                for link in joins)),
            ('筛选条件', '\n'.join(f'{item["field"]} {item["op"]} {item["value"]}' for item in filters)),
            ('空值处理', dataset.get('missing_values')),
        ]
        metadata_rows.extend((f'{column["label"]}（{column["name"]}）', ' · '.join(value for value in
                              (column.get('definition'), column.get('type'), column.get('source')) if value))
                             for column in dataset.get('columns', []) if column['name'] in columns)
        from openpyxl.styles import Alignment

        for row_index, values in enumerate(metadata_rows, 1):
            for column_index, value in enumerate(values, 1):
                cell = notes.cell(row_index, column_index)
                _write_cell(cell, value)
                cell.alignment = Alignment(vertical='top', wrap_text=True)
                if row_index == 1:
                    cell.font = heading_font
                    cell.fill = heading_fill
    if report is not None:
        add_skill_sheets(workbook, report, header)
    if cleaning is not None:
        add_cleaning_sheets(workbook, cleaning, header)
    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()


def add_skill_sheets(workbook, report, header):
    from openpyxl.chart import BarChart, Reference

    insight = report.get('insight')
    if insight:
        sheet = workbook.create_sheet('智能综合分析')
        sheet.freeze_panes = 'A2'
        lines = [('分析范围', insight['scope'])]
        lines.extend(('说明', note) for note in insight['notes'])
        lines.append(('指标', '有效数', '均值', '中位数', '异常候选'))
        lines.extend((header(v['name']), v['n'], v['mean'], v['median'], v['outliers']) for v in insight['stats'])
        lines.append(('字段一', '字段二', '方法', '系数', '有效数'))
        lines.extend((header(v['left']), header(v['right']), v['metric'], v['value'], v['n']) for v in insight['relations'])
        lines.append(('字段', '类别', '数量'))
        lines.extend((header(v['name']), k, n) for v in insight['groups'] for k, n in v['bins'])
        lines.append(('时间列', '指标', '月份', '均值'))
        lines.extend((header(v['time']), header(v['name']), k, n) for v in insight['trends'] for k, n in v['points'])
        for row, line in enumerate(lines, 1):
            for col, value in enumerate(line, 1):
                _write_cell(sheet.cell(row, col), value)
        for key in 'ABCDE':
            sheet.column_dimensions[key].width = 24

    if report['profile'] is not None:
        sheet = workbook.create_sheet('数据体检')
        sheet.freeze_panes = 'A2'
        headings = ('字段', '缺失数', '缺失率', '不同值数量', '有效数值数', '最小值', '最大值')
        for index, title in enumerate(headings, 1):
            _write_cell(sheet.cell(1, index), title)
        row_count = report['row_count']
        for index, field in enumerate(report['profile'], 2):
            ratio = field['missing'] / row_count if row_count else None
            values = (header(field['column']), field['missing'], ratio, field['distinct'],
                      field['numeric_count'], field['min'], field['max'])
            for column, value in enumerate(values, 1):
                _write_cell(sheet.cell(index, column), value)
            sheet.cell(index, 3).number_format = '0.0%'

    if report['charts'] is not None:
        grouped = any(chart.get('kind')=='grouped' for chart in report['charts'])
        sheet = workbook.create_sheet('分组图表' if grouped else '数值分布')
        sheet.column_dimensions['A'].width = 35
        if not report['charts']:
            _write_cell(sheet.cell(1, 1), '暂无可展示的数值分布。每个区间至少需要 5 条有效记录。')
        start = 1
        for distribution in report['charts']:
            name = header(distribution['column'])
            _write_cell(sheet.cell(start, 1), name)
            group_chart = distribution.get('kind')=='grouped'
            category, metric = ('分组',name) if group_chart else ('数值区间','记录数')
            _write_cell(sheet.cell(start + 1, 1), category)
            _write_cell(sheet.cell(start + 1, 2), metric)
            for index, bucket in enumerate(distribution['bins'], start + 2):
                _write_cell(sheet.cell(index, 1), bucket['label'])
                _write_cell(sheet.cell(index, 2), bucket['count'])
            end = start + 1 + len(distribution['bins'])
            chart = BarChart()
            chart.title = name
            chart.x_axis.title = category
            chart.y_axis.title = metric
            chart.legend = None
            chart.add_data(Reference(sheet, min_col=2, min_row=start + 1, max_row=end), titles_from_data=True)
            chart.set_categories(Reference(sheet, min_col=1, min_row=start + 2, max_row=end))
            sheet.add_chart(chart, f'D{start}')
            start = max(start + 18, end + 2)

    notes = workbook['取数说明'] if '取数说明' in workbook else workbook.create_sheet('取数说明')
    if notes.max_row == 1 and notes.cell(1, 1).value is None:
        _write_cell(notes.cell(1, 1), '项目')
        _write_cell(notes.cell(1, 2), '内容')
        notes.column_dimensions['A'].width = 22
        notes.column_dimensions['B'].width = 56
    for row, (key, value) in enumerate((
        ('Skill', report['skill_name']), ('Skill 版本', report['skill_version']),
        ('查询编号', report['flow_id']), ('执行方案版本', report['plan_version']),
        ('交付时间', report['issued_at']), ('本次交付记录数', report['row_count']),
    ), notes.max_row + 1):
        _write_cell(notes.cell(row, 1), key)
        _write_cell(notes.cell(row, 2), value)


def add_cleaning_sheets(workbook, report, header):
    from json import dumps
    from openpyxl.utils import get_column_letter

    def write_sheet(name, rows):
        sheet = workbook.create_sheet(name)
        for i, row in enumerate(rows, 1):
            for j, value in enumerate(row, 1):
                _write_cell(sheet.cell(i, j), value)
                sheet.column_dimensions[get_column_letter(j)].width = 26
        sheet.freeze_panes = 'A2'

    write_sheet('清洗影响', [
        ['指标','本次结果'], ['原交付编号',report['original_delivery']],
        ['清洗结果编号',report['id']], ['原始交付摘要',report['source_digest']],
        ['清洗规则版本',report['version']], ['生成时间',report['created_at']],
        ['原结果行数',report['input_rows']], ['清洗后行数',report['output_rows']],
        ['删除缺失行',report['deleted_missing']], ['删除整行重复',report['deduplicated_rows']],
        ['变更行数',report['changed_rows']], ['质量标记行数',report['flagged_rows']], [],
        ['字段','清洗前缺失','清洗后缺失'],
        *[[header(column['name']),column['missing_before'],column['missing_after']] for column in report['columns']],
    ])
    write_sheet('清洗规则', [
        ['字段','方式','参数','命中行数'],
        *[[header(rule['field']),effect['label'],
            dumps({key:val for key,val in rule.items() if key not in ('field','op')}, ensure_ascii=False),effect['affected']]
          for rule,effect in zip(report['options']['rules'], report['rules'])],
        *([['全部输出列','整行去重','逐列比较',report['deduplicated_rows']]] if report['options']['deduplicate'] else []),
    ])
    write_sheet('异常与变更', [
        ['原查询结果行号','字段','处理方式'],
        *[[item['row'],header(item['field']) if item['field'] else '全部输出列',item['action']]
          for item in report['audit']],
    ])
