"""Read-only encounter-level laboratory coverage and distributions."""

import bisect
import math
import json
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import date

from contracts.execution.constraints import QUERY_MAX_ROWS
from platform_core.storage import DomainError


COVERAGE_COLUMNS = {'statistic': 'string', 'value': 'number', 'unit': 'string'}
COVERAGE_COLUMN_LABELS = {'statistic': '统计项', 'value': '结果', 'unit': '单位'}
HBA1C_DATASET_COLUMNS = {'admission_time': 'string', 'dept': 'string', 'has_result': 'boolean',
                         'value_num': 'number', 'unit': 'string'}
HBA1C_DATASET_LABELS = {'admission_time': '就诊日期', 'dept': '就诊科室', 'has_result': '是否有有效 HbA1c 结果',
                        'value_num': 'HbA1c 结果数值', 'unit': '结果单位'}

_TOTAL = '入组就诊数'
_PEOPLE = '入组去重患者数'
_OBSERVED = '有有效结果的就诊数'
_OBSERVED_PEOPLE = '有有效结果的去重患者数'
_MISSING = '未取得有效结果的就诊数'
_MISSING_PEOPLE = '未取得有效结果的去重患者数'
_COVERAGE = '检验覆盖率'
_EMPTY = ('无符合条件的就诊', 0, '次')
_NO_VALUES = ('无有效数值可用于分布统计', None, '')
_PRIVATE_COHORT = ('入组患者未达最小分组门槛', None, '')
_PRIVATE_COVERAGE = ('有效结果或缺失结果组未达最小分组门槛', None, '')
_PRIVATE_UNITS = ('至少一个单位的结果未达最小分组门槛，分布已隐藏', None, '')
_UNKNOWN_UNITS = ('存在未确认的检验单位，分布已隐藏', None, '')
_PRIVATE_BANDS = ('分布区间未达最小分组门槛，区间计数已隐藏', None, '')

# Report unit labels come from this reviewed allowlist. Other source values
# can contribute to numeric coverage, and are withheld from distributions.
_UNITS = {
    '%': '%', 'mmol/mol': 'mmol/mol',
    'u/l': 'U/L', '10^9/l': '10^9/L', '10^12/l': '10^12/L',
    'g/l': 'g/L', 'mmol/l': 'mmol/L', 'umol/l': 'μmol/L',
    'μmol/l': 'μmol/L',
}
_KNOWN_UNITS = sorted(set(_UNITS.values()))
COVERAGE_UNITS = frozenset({'', '次', '人', *_KNOWN_UNITS})
_PERCENTILES = ('第25百分位数', '中位数', '第75百分位数')
_FINE_BANDS = ((5, 6, 7), ('低于 5%', '5% 至低于 6%', '6% 至低于 7%', '7% 及以上'))
_COARSE_BANDS = ((5, 6), ('低于 5%', '5% 至低于 6%', '6% 及以上'))
_BAND_LAYOUTS = (_FINE_BANDS, _COARSE_BANDS)

METRIC_LABELS = frozenset({
    _TOTAL, _PEOPLE, _OBSERVED, _OBSERVED_PEOPLE, _MISSING, _MISSING_PEOPLE, _COVERAGE,
    *[status[0] for status in (_EMPTY, _NO_VALUES, _PRIVATE_COHORT, _PRIVATE_COVERAGE,
                              _PRIVATE_UNITS, _UNKNOWN_UNITS, _PRIVATE_BANDS)],
    *_PERCENTILES,
    *[f'{label}（{unit}）' for label in ('分布纳入就诊数', '分布纳入去重患者数') for unit in _KNOWN_UNITS],
    *[f'{band}{label}' for _, bands in _BAND_LAYOUTS for band in bands
      for label in (' · 就诊数', ' · 去重患者数')],
})

_PARAMETERS = {'diagnosis_prefix', 'lab_code', 'start_date', 'end_date', 'department'}
_DATE_LABELS = {'start_date': '开始日期', 'end_date': '结束日期'}

# Both products preserve the cohort, including visits without results. The query
# variants below explicitly project the fields permitted for each product.
_VISIT_CTES = """
WITH cohort AS (
    SELECT visit_id, patient_id, date(admission_time) AS admission_day, dept
    FROM main.visit
    WHERE EXISTS (SELECT 1 FROM json_each(:diagnosis_prefix) d
                  WHERE substr(upper(trim(diagnosis_code)), 1, length(d.value)) = d.value)
      AND (:department IS NULL OR dept IN (SELECT value FROM json_each(:department)))
      AND (:start_date IS NULL OR date(admission_time) >= :start_date)
      AND (:end_date IS NULL OR date(admission_time) <= :end_date)
), candidates AS (
    SELECT c.visit_id, r.value_num, r.unit,
           row_number() OVER (
               PARTITION BY c.visit_id
               ORDER BY julianday(o.report_time) DESC, r.result_id DESC
           ) AS preference
    FROM cohort AS c
    JOIN lis.test_order AS o ON o.visit_id = c.visit_id AND o.patient_id = c.patient_id
    JOIN lis.result AS r ON r.test_no = o.test_no
    WHERE upper(trim(r.item_code)) = :lab_code
      AND julianday(o.report_time) IS NOT NULL
      AND typeof(r.value_num) IN ('integer', 'real')
      AND r.value_num BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308
)
"""
_QUERY = _VISIT_CTES + """
SELECT CASE WHEN trim(c.patient_id) <> '' THEN dense_rank() OVER (ORDER BY c.patient_id) END,
       r.value_num, r.unit
FROM cohort AS c
LEFT JOIN candidates AS r ON r.visit_id = c.visit_id AND r.preference = 1
"""
_DATASET_QUERY = _VISIT_CTES + """
SELECT c.admission_day, c.dept, r.value_num IS NOT NULL, r.value_num, r.unit
FROM cohort AS c
LEFT JOIN candidates AS r ON r.visit_id = c.visit_id AND r.preference = 1
ORDER BY c.admission_day, c.visit_id
LIMIT :row_budget
"""


def validate_coverage_params(params):
    if not isinstance(params, dict) or set(params) - _PARAMETERS:
        raise DomainError('就诊检验统计包含未登记的参数')
    lists = {key:value for key,value in params.items() if key in ('diagnosis_prefix','department','lab_code') and isinstance(value,list)}
    if lists:
        if any(not value or len(value)>30 for value in lists.values()):
            raise DomainError('请选择 1 至 30 个筛选值')
        checked = validate_coverage_params({key:(value[0] if key in lists else value) for key,value in params.items()})
        for key,items in lists.items():
            checked[key] = list(dict.fromkeys(validate_coverage_params({**checked,key:item,
                **{other:checked[other][0] for other in lists if other!=key and isinstance(checked[other],list)}})[key] for item in items))
        return checked
    diagnosis = params.get('diagnosis_prefix')
    lab = params.get('lab_code')
    if not isinstance(diagnosis, str) or not re.fullmatch(
            r'[A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{1,6})?', diagnosis.strip().upper()):
        raise DomainError('请提供一个诊断编码前缀，例如 E11')
    if not isinstance(lab, str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9_.-]{0,31}', lab.strip().upper()):
        raise DomainError('请提供一个检验项目编码，例如 HBA1C')
    normalized = {'diagnosis_prefix': diagnosis.strip().upper(), 'lab_code': lab.strip().upper()}
    for key, label in _DATE_LABELS.items():
        if key not in params:
            continue
        value = params[key]
        try:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                raise ValueError
            normalized[key] = date.fromisoformat(value).isoformat()
        except ValueError:
            raise DomainError(f'{label}须为有效的 YYYY-MM-DD 日期') from None
    if normalized.get('start_date', '') > normalized.get('end_date', '9999-12-31'):
        raise DomainError('开始日期须早于或等于结束日期')
    if 'department' in params:
        department = params['department']
        if (not isinstance(department, str) or not 1 <= len(department.strip()) <= 80
                or not department.isprintable()):
            raise DomainError('科室须填写一个有效的目录科室名称')
        normalized['department'] = department.strip()
    return normalized


def validate_hba1c_dataset_params(params):
    if not isinstance(params, dict) or set(params) - {'start_date', 'end_date', 'department'}:
        raise DomainError('HbA1c 数据集只接受已登记的日期和科室条件')
    checked = validate_coverage_params({**params, 'diagnosis_prefix': 'E11', 'lab_code': 'HBA1C'})
    return {name: checked[name] for name in params}


def _source_paths(runtime):
    sources = runtime.management.catalog.sources
    try:
        his_path = sources.resolve_path('his.db')
        lis_path = sources.resolve_path('lis.db')
    except (DomainError, OSError):
        raise DomainError('HIS 或 LIS 本机数据源不可用，请核对已登记来源', 503) from None
    return his_path, lis_path


def _read_paths(his_path, lis_path, params, query=_QUERY):
    deadline = time.monotonic() + 6
    try:
        with closing(sqlite3.connect(his_path.as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
            db.execute('ATTACH DATABASE ? AS lis', (lis_path.as_uri() + '?mode=ro',))
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            args = dict.fromkeys(_PARAMETERS) | params
            for key in ('diagnosis_prefix','department'):
                if args.get(key) is not None:
                    args[key] = json.dumps(args[key] if isinstance(args[key],list) else [args[key]])
            return db.execute(query, args).fetchall()
    except sqlite3.Error:
        raise DomainError('就诊检验数据无法读取，请核对源表结构或缩小统计范围', 503) from None


def run_hba1c_dataset(runtime, params):
    checked = validate_hba1c_dataset_params(params)
    records = _read_paths(*_source_paths(runtime), {**checked, 'diagnosis_prefix': 'E11', 'lab_code': 'HBA1C',
                                     'row_budget': QUERY_MAX_ROWS + 1}, _DATASET_QUERY)
    if len(records) > QUERY_MAX_ROWS:
        raise DomainError(f'符合条件的就诊超过 {QUERY_MAX_ROWS} 次，请缩小日期范围或指定科室后再生成完整数据集', 409)
    rows = [[admission_day, dept, bool(present), value, unit]
            for admission_day, dept, present, value, unit in records]
    return {'columns': list(HBA1C_DATASET_COLUMNS), 'rows': rows,
            'scope': '本地合成 HIS 与 LIS · 2 型糖尿病就诊 · 同次最新有效 HbA1c', 'synced_at': None}


def _people(records):
    return len({r[0] for r in records if r[0] is not None})


def _count_is_safe(records, minimum):
    return not records or _people(records) >= minimum


def _band_rows(records, minimum):
    for edges, labels in _BAND_LAYOUTS:
        groups = [[] for _ in labels]
        for record in records:
            groups[bisect.bisect_right(edges, record[1])].append(record)
        if all(_count_is_safe(group, minimum) for group in groups):
            return [row for label, group in zip(labels, groups) for row in (
                (f'{label} · 就诊数', len(group), '次'),
                (f'{label} · 去重患者数', _people(group), '人'),
            )]
    return [_PRIVATE_BANDS]


def _quartiles(values):
    values = sorted(values)
    last_index = len(values) - 1
    for part in (1, 2, 3):
        index, remainder = divmod(part * last_index, 4)
        weight = remainder / 4
        yield values[index] if remainder == 0 else values[index] * (1 - weight) + values[index + 1] * weight


def _distribution_rows(observed, lab_code, minimum):
    if not observed:
        return [_NO_VALUES]
    groups = defaultdict(list)
    for record in observed:
        raw_unit = record[2]
        unit = _UNITS.get(raw_unit.strip().casefold()) if isinstance(raw_unit, str) else None
        if unit is None:
            return [_UNKNOWN_UNITS]
        groups[unit].append(record)
    if any(not _count_is_safe(group, minimum) for group in groups.values()):
        return [_PRIVATE_UNITS]
    rows = []
    for unit, group in sorted(groups.items()):
        rows.extend([
            (f'分布纳入就诊数（{unit}）', len(group), '次'),
            (f'分布纳入去重患者数（{unit}）', _people(group), '人'),
        ])
        values = [record[1] for record in group]
        rows.extend((label, round(value, 2), unit) for label, value in zip(_PERCENTILES, _quartiles(values)))
    if lab_code == 'HBA1C' and '%' in groups:
        rows.extend(_band_rows(groups['%'], minimum))
    return rows


def run_coverage(runtime, params, *, min_group_size):
    """Return protected statistics with one selected numeric result at most per visit."""
    checked = validate_coverage_params(params)
    if isinstance(checked['lab_code'], list):
        reports = [(code, run_coverage(runtime, {**checked, 'lab_code':code},
                                     min_group_size=min_group_size)) for code in checked['lab_code']]
        return {'columns': list(COVERAGE_COLUMNS),
                'rows': [[f'{code} · {label}', value, unit]
                         for code, report in reports for label, value, unit in report['rows']],
                'scope': 'HIS 就诊 × LIS 同次检验 · 每次就诊取最新有效报告',
                'synced_at': None}
    minimum = max(0, min_group_size)
    from execution.aggregate_worker import compute
    return compute('coverage', _source_paths(runtime), checked, minimum)


def compute_coverage(paths, checked, minimum):
    visits = _read_paths(*paths, checked)
    total = len(visits)
    patients = _people(visits)
    if total == 0:
        rows = [_EMPTY]
    elif patients < minimum:
        rows = [_PRIVATE_COHORT]
    else:
        rows = [(_TOTAL, total, '次'), (_PEOPLE, patients, '人')]
        observed = [visit for visit in visits if visit[1] is not None]
        missing = [visit for visit in visits if visit[1] is None]
        if _count_is_safe(observed, minimum) and _count_is_safe(missing, minimum):
            matched = len(observed)
            rows.extend([
                (_OBSERVED, matched, '次'),
                (_OBSERVED_PEOPLE, _people(observed), '人'),
                (_MISSING, len(missing), '次'),
                (_MISSING_PEOPLE, _people(missing), '人'),
                (_COVERAGE, round(100 * matched / total, 1), '%'),
            ])
            rows.extend(_distribution_rows(observed, checked['lab_code'], minimum))
        else:
            # Suppress the complementary group and distribution together to
            # prevent reconstructing a small count from the visible total.
            rows.append(_PRIVATE_COVERAGE)
    return {
        'columns': list(COVERAGE_COLUMNS),
        'rows': [list(row) for row in rows],
        'scope': 'HIS 就诊 × LIS 同次检验 · 每次就诊取最新有效报告',
        'synced_at': None,
    }


def _stat(row, label, unit, dtype):
    name, value, actual_unit = row
    if name != label or actual_unit != unit or type(value) not in dtype or not math.isfinite(value):
        raise ValueError
    return value


def _count_pair(rows, visits_label, people_label, minimum):
    visits = _stat(rows[0], visits_label, '次', (int,))
    people = _stat(rows[1], people_label, '人', (int,))
    if not 0 <= people <= visits or (visits > 0 and people < minimum):
        raise ValueError
    return visits, people


def _bands_valid(rows, n, patients, minimum):
    if not rows:
        return True
    if n is None:
        return False
    if rows == [_PRIVATE_BANDS]:
        return True
    for _, labels in _BAND_LAYOUTS:
        if len(rows) != 2 * len(labels):
            continue
        groups = [_count_pair(rows[index:index + 2], f'{label} · 就诊数',
                              f'{label} · 去重患者数', minimum)
                  for index, label in zip(range(0, len(rows), 2), labels)]
        return sum(v for v, _ in groups) == n and max(p for _, p in groups) <= patients <= sum(p for _, p in groups)
    return False


def _distribution_valid(rows, matched, matched_people, minimum):
    if matched == 0:
        return rows == [_NO_VALUES]
    if rows in ([_PRIVATE_UNITS], [_UNKNOWN_UNITS]):
        return True
    groups = []
    percent_visits = percent_patients = None
    for unit in _KNOWN_UNITS:
        visits_label = f'分布纳入就诊数（{unit}）'
        if not rows or rows[0][0] != visits_label:
            continue
        visits, people = _count_pair(rows[:2], visits_label, f'分布纳入去重患者数（{unit}）', minimum)
        values = [_stat(rows[index], label, unit, (int, float))
                  for index, label in enumerate(_PERCENTILES, start=2)]
        if not visits or people > matched_people or values != sorted(values):
            return False
        groups.append((visits, people))
        if unit == '%':
            percent_visits, percent_patients = visits, people
        rows = rows[5:]
    return (sum(visits for visits, _ in groups) == matched
            and matched_people <= sum(people for _, people in groups)
            and _bands_valid(rows, percent_visits, percent_patients, minimum))


def validate_coverage_result(result, min_group_size):
    """Recheck the complete delivery projection and the published group counts."""
    if (type(min_group_size) is not int or min_group_size < 0 or not isinstance(result, dict)
            or result.get('columns') != list(COVERAGE_COLUMNS)):
        return False
    rows = result.get('rows')
    if not isinstance(rows, list) or not rows or any(not isinstance(row, list) or len(row) != 3 for row in rows):
        return False
    if any(re.match(r'^[A-Z0-9][A-Z0-9_.-]{0,31} · ', row[0]) for row in rows if isinstance(row[0], str)):
        groups = {}
        for label, value, unit in rows:
            if not isinstance(label, str) or ' · ' not in label:
                return False
            code, metric = label.split(' · ', 1)
            if not re.fullmatch(r'[A-Z0-9][A-Z0-9_.-]{0,31}', code):
                return False
            groups.setdefault(code, []).append([metric, value, unit])
        return len(groups) <= 30 and all(validate_coverage_result(
            {'columns': list(COVERAGE_COLUMNS), 'rows': group}, min_group_size) for group in groups.values())
    rows = [tuple(row) for row in rows]
    if rows == [_EMPTY]:
        return type(rows[0][1]) is int
    if rows == [_PRIVATE_COHORT]:
        return True
    minimum = max(0, min_group_size)
    try:
        total, patients = _count_pair(rows[:2], _TOTAL, _PEOPLE, minimum)
        if total == 0:
            return False
        if rows[2:] == [_PRIVATE_COVERAGE]:
            return True
        matched, matched_people = _count_pair(rows[2:4], _OBSERVED, _OBSERVED_PEOPLE, minimum)
        missing, missing_people = _count_pair(rows[4:6], _MISSING, _MISSING_PEOPLE, minimum)
        percentage = _stat(rows[6], _COVERAGE, '%', (int, float))
        if (matched + missing != total or not max(matched_people, missing_people) <= patients
                <= matched_people + missing_people or percentage != round(100 * matched / total, 1)):
            return False
        return _distribution_valid(rows[7:], matched, matched_people, minimum)
    except (IndexError, OverflowError, TypeError, ValueError):
        return False
