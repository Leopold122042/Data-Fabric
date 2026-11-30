"""Serialize a projected query result to one Excel worksheet."""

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


def result_workbook(result, *, labels: Mapping[str, str] | None = None) -> bytes:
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
    sheet.title = '查询结果'
    sheet.freeze_panes = 'A2'
    heading_font = Font(bold=True, color='FFFFFF')
    heading_fill = PatternFill(fill_type='solid', fgColor='224869')
    for index, name in enumerate(columns, 1):
        label = labels.get(name) if labels else None
        label = label if isinstance(label, str) and label else name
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
    with BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
