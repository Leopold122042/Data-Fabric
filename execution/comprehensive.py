"""Bounded exploratory analysis of an already authorized table. Never choose a target."""

from collections import Counter, defaultdict
from datetime import date
from itertools import combinations
from math import sqrt, isfinite
from statistics import mean, median, quantiles, correlation
import re

from execution.security.output_policy import name_classification

SKILL = "smart-analysis"


def blank(v):
    return v is None or isinstance(v, str) and not v.strip()


def ranks(values):
    counts = Counter(values)
    pos = {}
    start = 0
    for value in sorted(counts):
        pos[value] = start + (counts[value] + 1) / 2
        start += counts[value]
    return [pos[v] for v in values]


def month(v):
    if not isinstance(v, str):
        return None
    try:
        return date.fromisoformat(v[:10]).isoformat()[:7]
    except ValueError:
        return None


def identifier(name):
    return name_classification(name) == "identifier" or re.search(
        r"(^|[._ ])(id|uuid|no|code|key|phone|email|zip|postcode|serial|index|number)($|[._ ])|编号|号码|证件|身份证|姓名|编码|手机号|邮箱|流水号|序号",
        name if not name.endswith(("Id","ID")) else name[:-2] + "_id",
        re.I,
    )


def association(a, b, kind, minimum):
    pairs = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    n = len(pairs)
    if n < max(8, minimum) or 0 < len(a) - n < minimum:
        return None
    x, y = zip(*pairs)
    if len(set(x)) < 2 or len(set(y)) < 2:
        return None
    if kind == "ρ":
        return correlation(ranks(x), ranks(y)), n
    cx = Counter(x)
    if min(cx.values()) < minimum:
        return None
    if kind == "η²":
        groups = defaultdict(list)
        for k, v in pairs:
            groups[k].append(v)
        center = mean(y)
        ss = sum((v - center) ** 2 for v in y)
        if not ss:
            return None
        return sum(len(g) * (mean(g) - center) ** 2 for g in groups.values()) / ss, n
    cy = Counter(y)
    joint = Counter(pairs)
    if min(joint.values()) < minimum:
        return None
    chi = 0
    for l, r in ((l, r) for l in cx for r in cy):
        expected = cx[l] * cy[r] / n
        if expected < minimum:
            return None
        chi += (joint[l, r] - expected) ** 2 / expected
    return sqrt(chi / (n * min(len(cx) - 1, len(cy) - 1))), n


def explore(table, minimum=5, *, controlled=False, allowed=None, aggregate=False, excluded=()):
    rows = table["rows"]
    n = len(rows)
    minimum = max(minimum, 5)
    result = {
        "scope": "分组结果，按组等权，不能推断原始记录分布" if aggregate else "当前版本的全部返回行",
        "stats": [],
        "relations": [],
        "groups": [],
        "trends": [],
        "notes": [],
        "suggestions": [],
    }
    notes = result["notes"]
    if n < minimum:
        notes.append("记录数未达到分析门槛，未计算整体指标。")
        return result
    if n > 20000 or len(table["columns"]) > 100 or n * len(table["columns"]) > 1000000:
        notes.append("超出整体分析容量，请缩小范围。")
        return result
    nums, cats, dates = {}, {}, {}
    for i, c in enumerate(table["columns"]):
        if c in excluded or identifier(c):
            continue
        col = [None if blank(row[i]) else row[i] for row in rows]
        vals = [v for v in col if v is not None]
        if len(vals) < minimum:
            continue
        if all(type(v) in (int, float) and abs(v) < 1e60 and isfinite(v) for v in vals):
            if allowed is not None and c not in allowed:
                continue
            q1, mid, q3 = quantiles(vals, n=4, method="inclusive")
            span = 1.5 * (q3 - q1)
            count = sum(v < q1 - span or v > q3 + span for v in vals)
            if controlled and 0 < n - len(vals) < minimum:
                continue
            result["stats"].append(
                {
                    "name": c,
                    "n": len(vals),
                    "mean": round(mean(vals), 5),
                    "median": round(mid, 5) if not controlled else None,
                    "outliers": (
                        count
                        if not controlled
                        and q1 < q3
                        and (not count or min(count, len(vals) - count) >= minimum)
                        else None
                    ),
                }
            )
            if len(set(vals)) > 1:
                nums[c] = col
        elif not controlled and all(isinstance(v, (str, bool)) for v in vals):
            if all(month(v) for v in vals):
                dates[c] = [month(v) for v in col]
                continue
            if max(map(lambda v: len(str(v)), vals)) > 60:
                continue
            counts = Counter(vals)
            if 2 <= len(counts) <= 15 and min(counts.values()) >= minimum and not 0 < n - len(vals) < minimum:
                cats[c] = col
                result["groups"].append({"name": c, "bins": [[str(k), v] for k, v in counts.most_common()]})
    if not aggregate:
        if len(nums) > 12 or len(cats) > 8:
            notes.append("关联分析按列顺序最多选 12 个数值字段和 8 个分类字段。")
        numeric = list(nums)[:12]
        categories = list(cats)[:8]
        for kind, pairs, left, right in [
            ("ρ", combinations(numeric, 2), nums, nums),
            ("V", combinations(categories, 2), cats, cats),
            ("η²", ((x, y) for x in categories for y in numeric), cats, nums),
        ]:
            values = []
            for x, y in pairs:
                score = association(left[x], right[y], kind, minimum)
                if score:
                    values.append(dict(left=x, right=y, metric=kind, value=round(score[0], 4), n=score[1]))
            result["relations"].extend(sorted(values, key=lambda v: -abs(v["value"]))[:6])
        for time, months in list(dates.items())[:2]:
            for col in numeric[:3]:
                grouped = defaultdict(list)
                for m, v in zip(months, nums[col]):
                    if m and v is not None:
                        grouped[m].append(v)
                series = [[m, round(mean(g), 5)] for m, g in sorted(grouped.items()) if len(g) >= minimum]
                if len(series) >= 2:
                    result["trends"].append(dict(time=time, name=col, points=series))
        if not controlled and len(numeric) >= 2 and n >= 20:
            features = [k for k in numeric if None not in nums[k]][:6]
            if len(features) >= 2:
                result["suggestions"] = [dict(op="cluster", fields=features), dict(op="pca", fields=features)]
        if not controlled and result["stats"]:
            for s in result["stats"]:
                if s["outliers"]:
                    result["suggestions"].append(dict(op="outlier", fields=[s["name"]]))
                    break
    if not result["stats"]:
        notes.append("没有符合要求的数值指标。")
    if not result["relations"] and not aggregate:
        notes.append("没有满足样本量、变异性和分组保护要求的字段对。")
    if controlled:
        notes.append("受控分析仅提供获准指标，省略原值、类别明细和异常行。")
    notes.append("关联仅用于探索，不代表因果或统计显著性。预测与影响因素分析需要先指定目标。")
    return result
