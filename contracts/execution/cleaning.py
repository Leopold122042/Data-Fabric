"""A field-bound, read-only cleaning vocabulary shared by planning and execution."""
import math

from platform_core.storage import DomainError


OPERATIONS = {
    'trim': ('去除首尾空白', set()),
    'drop_missing': ('删除该列为空的行', set()),
    'date_iso': ('统一日期为 YYYY-MM-DD', set()),
    'fill_missing': ('填补空值', {'value'}),
    'scale': ('按指定倍数换算', {'factor'}),
    'missing_report': ('检查缺失值', set()),
    'flag_outliers': ('标记范围外数值', {'min', 'max'}),
}
REPORTS = {'missing_report', 'flag_outliers'}


def finite(value):
    return type(value) in (float, int) and abs(value) <= 1e100 and math.isfinite(value)


def normalize_cleaning(rules, fields=None):
    if not isinstance(rules, list) or len(rules) > 30:
        raise DomainError('清洗规则应为列表，最多 30 项')
    if fields is not None:
        from execution.security.output_policy import field_classification, field_type
    seen = set()
    normalized = []
    for rule in rules:
        operation = rule.get('op') if isinstance(rule, dict) else None
        if not isinstance(operation, str) or operation not in OPERATIONS:
            raise DomainError('清洗操作不受支持，请选择已登记的清洗方式')
        _, parameters = OPERATIONS[operation]
        field = rule.get('field')
        if set(rule) != {'op', 'field'} | parameters or not isinstance(field, str) or not field:
            raise DomainError('每项清洗需要明确字段和该操作的全部参数')
        if (field, operation) in seen or (operation in ('fill_missing', 'drop_missing')
                and any((field, op) in seen for op in ('fill_missing', 'drop_missing'))):
            raise DomainError('同一列的清洗规则重复，填补与删除空值只能选择一种')
        seen.add((field, operation))
        if operation == 'flag_outliers':
            low, high = rule['min'], rule['max']
            if not finite(low) or not finite(high) or low > high:
                raise DomainError('异常检查需要明确的数值下限与上限')
        if operation == 'scale' and (not finite(rule['factor']) or rule['factor'] <= 0):
            raise DomainError('换算需要明确的正数倍数')
        if operation == 'fill_missing':
            value = rule['value']
            if not (type(value) is bool or finite(value)
                    or isinstance(value, str) and 0 < len(value.strip()) <= 200
                    and len(value) <= 200):
                raise DomainError('填补空值时请提供明确的文本、数值或布尔常量')
        if fields is not None:
            if field not in fields:
                raise DomainError('清洗只能作用于本次输出或用于分组、计算的字段')
            obj = fields[field]
            dtype = field_type(obj)
            label = obj['name']
            if operation not in REPORTS and field_classification(obj) == 'identifier':
                raise DomainError('标识字段不能做值转换或删除，可用于缺失值检查和匹配', 403)
            if operation in ('trim', 'date_iso') and dtype != 'string':
                raise DomainError(f'「{label}」不是文本字段，无法应用所选清洗规则')
            if operation == 'scale' and dtype != 'number':
                raise DomainError(f'「{label}」需为小数型数值字段才可以换算')
            if operation == 'flag_outliers' and dtype not in ('number', 'integer'):
                raise DomainError(f'「{label}」需要数值字段才能按范围标记异常')
            if operation == 'fill_missing' and not {
                'string': isinstance(value, str), 'boolean': type(value) is bool,
                'integer': type(value) is int and -(2**63) <= value < 2**63,
                'number': finite(value),
            }.get(dtype, False):
                raise DomainError(f'「{label}」的填充值必须与字段类型一致')
        normalized.append(dict(rule))
    operations = {op: index for index, op in enumerate(OPERATIONS)}
    return sorted(normalized, key=lambda rule: (operations[rule['op']], rule['field']))
