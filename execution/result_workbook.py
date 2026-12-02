"""Serialize a projected query result to one Excel worksheet."""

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


def result_workbook(result, *, labels: Mapping[str, str] | None = None, dataset=None, summary=None) -> bytes:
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
    sheet.title = '数据集' if dataset else '查询结果'
    sheet.freeze_panes = 'A2'
    heading_font = Font(bold=True, color='FFFFFF')
    heading_fill = PatternFill(fill_type='solid', fgColor='224869')
    def header(name):
        label = labels.get(name) if labels else None
        return label if isinstance(label, str) and label else name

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
    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
