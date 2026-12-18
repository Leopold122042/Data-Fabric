"""Common risk assessment. No client-provided grade or service name is trusted."""

from platform_core.access import level_for
from platform_core.storage import DomainError

VERSION = 1
MINIMUM = (0, 0, 0, 5, 10, 20)
TOTAL = (0, 1, 2, 2, 2, 3)
GROUP = (0, 1, 2, 3, 3, 4)


def rules(store, level):
    saved = store.get("grade_switches", str(level)) or {}
    return dict(
        minimum=max(MINIMUM[level], saved.get("minimum", 0)),
        total=max(TOTAL[level], saved.get("total", 0)),
        grouped=max(GROUP[level], saved.get("grouped", 0)),
        version=saved.get("version", 0),
    )


def validate(level, fields):
    if (
        type(fields) != dict
        or fields.keys() != {"minimum", "total", "grouped"}
        or any(type(v) != int for v in fields.values())
    ):
        raise DomainError("请填写整数形式的分组门槛、总量等级和分组等级。")
    if not MINIMUM[level] <= fields["minimum"] <= 100000:
        raise DomainError(f"该来源最小分组须在 {MINIMUM[level]} 到 100000 之间。")
    if not TOTAL[level] <= fields["total"] <= fields["grouped"] <= 5 or fields["grouped"] < GROUP[level]:
        raise DomainError(f"总量至少 L{TOTAL[level]}，分组至少 L{GROUP[level]} 且不能低于总量等级。")
    return fields


def assess(runtime, plan, grade, rights, user, *, sandbox=False, grouped=False):
    from management.catalog.grading import grouped_product, switches
    from platform_core.resource_acl import explicit_view

    level = grade["level"]
    policy = rules(runtime.management.store, level)
    account = level_for(user)
    aggregate = plan.get("output_mode") == "aggregate"
    calc = (plan.get("execution_policy") or {}).get("calculation") or {}
    fields = calc.get("groups") or []
    grouped = (
        grouped
        or bool(fields or calc.get("measures"))
        or (aggregate and len((plan.get("output_policy") or {}).get("columns", {})) > 1)
    )
    known = aggregate and grouped_product(runtime, plan, grade, rights)
    reduced = sandbox or known
    kind = "grouped" if grouped else "total"
    product = policy[kind] if reduced else level
    if level >= 5 or grade.get("manual_restriction") or grade.get("identity") or grade.get("unverified"):
        product = max(level, product)
    elif reduced and (grade.get("filtered") or len(grade.get("sources", [])) > 1):
        product = max(product, min(level, 3))
    minimum = policy["minimum"]
    from platform_core.safeguards import RULE, dependencies
    terms=runtime.execution.store.list(RULE) if hasattr(runtime,"execution") else []
    if terms:
        sources,_=dependencies(runtime,plan)
        minimum=max([minimum]+[r['minimum'] for r in terms if r['id'] in sources])
    base = dict(
        source_level=level,
        product_level=product,
        minimum=minimum,
        policy_version=policy["version"],
        engine=VERSION,
        kind=kind if reduced else "inherited",
    )

    def verdict(code, message, allowed=False, action=None):
        return dict(**base, code=code, message=message, allowed=allowed, action=action)

    if level >= 5 or product >= 5:
        return verdict("special", "该组合需要专项审批。请减少身份或敏感字段，或说明用途申请专项使用。")
    if sandbox or aggregate:
        if not {"compute"} <= rights:
            return verdict("permission", "缺少统计计算权限，请申请对应数据的计算权限。", action="compute")
        if level >= 3 and not switches(runtime.management.store, level)["sandbox"]:
            return verdict("policy", "管理员已关闭该等级的受控计算，请联系管理员核对交付策略。")
        if level >= 3 and "sandbox" not in rights:
            return verdict("permission", "缺少受控计算权限，请申请数据沙箱使用范围。", action="sandbox")
        if level >= 3 and not reduced:
            return verdict("unsupported", "当前计算没有通过汇总输出校验。请改用已确认字段的计数或分组统计。")
        if account < product and "summary" not in rights:
            return verdict(
                "permission",
                f"计算已获准。查看未授权的 L{product} 汇总结果需要申请汇总查看权限。",
                action="summary",
            )
        return verdict("summary", f"允许查看 L{product} 汇总产品。", True)
    visible = "view" in rights and (level < 3 or explicit_view(runtime, user, plan))
    if visible:
        return verdict("detail", "可查看本次授权的交付明细。标识字段仍按交付约定处理。", True)
    if "sandbox" in rights and switches(runtime.management.store, level)["sandbox"]:
        return verdict("sandbox", "未开放原始明细，可直接进行受控分析，或申请查看明细。", action="view")
    return verdict("permission", "未开放明细和受控分析，请按用途申请查看明细或受控分析。", action="view")


def enforce(result, plan, minimum):
    """Recheck historical results too. Never convert hidden counts into a zero."""
    if plan.get("output_mode") != "aggregate" or not minimum:
        return result
    cols = result.get("columns") or []
    if "count" not in cols:
        if (plan.get("output_policy") or {}).get("origin") == "builtin:cohort_coverage":
            from execution.cohort_coverage import validate_coverage_result

            if not validate_coverage_result(result, minimum):
                raise DomainError("汇总结果不满足当前分组保护，请扩大范围并重新查询。", 409)
        return result
    index = cols.index("count")
    calc = (plan.get("execution_policy") or {}).get("calculation") or {}
    counts = [index] + [
        cols.index(f"metric_{i}")
        for i, m in enumerate(calc.get("measures", []), 1)
        if m.get("op") == "count_distinct" and f"metric_{i}" in cols
    ]
    rows = result.get("rows") or []
    safe = [
        row for row in rows if all(len(row) > i and type(row[i]) == int and row[i] >= minimum for i in counts)
    ]
    if len(safe) == len(rows) and safe:
        return result
    if len(safe) == len(rows) - 1 and safe:
        safe = safe[1:]
    message = (
        f"已应用最小分组保护（{minimum}）。小分组及可能反推出其数量的分组不展示。"
        if rows
        else f"没有可交付的统计结果。可能没有匹配记录，或分组不足 {minimum}，可扩大范围重试。"
    )
    return {**result, "rows": safe, "suppressed": not safe, "message": message}


def audit(runtime, user, delivery, decision):
    from management.catalog.grading import digest

    store = runtime.management.store
    oid = "PD-" + digest([user["id"], delivery, decision])[:28]
    with store.lock:
        if not store.get("product_decision", oid):
            reason = (
                f"L{decision['source_level']} → L{decision['product_level']} · {decision['kind']} · 门槛 {decision['minimum']} · "
                + decision["message"]
            )
            store.save(
                "product_decision", oid, dict(decision=decision, delivery=delivery), 0, user["id"], reason
            )


def protect_difference(store, actor, plan, grade, result, minimum):
    """Atomic with the delivery. Compare only like-for-like group cells for one account."""
    if (
        not minimum
        or plan.get("output_mode") != "aggregate"
        or "count" not in result["columns"]
        or not result["rows"]
    ):
        return result
    from management.catalog.grading import digest

    calc = (plan.get("execution_policy") or {}).get("calculation") or {}
    if calc.get("kind") != "analysis" or not calc.get("table"):
        return result
    cols = result["columns"]
    index = cols.index("count")
    key = digest([actor, calc["table"], grade.get("sources"), sorted(calc.get("groups", []))])
    old = store.get("release_counts", key) or {}
    seen = dict(old.get("cells", {}))
    safe = []
    for row in result["rows"]:
        group = digest(sorted(zip(cols[:index], row[:index])))
        n = row[index]
        history = seen.get(group, [])
        if any(0 < abs(n - prior) < minimum for prior in history):
            continue
        safe.append(row)
        seen[group] = list(dict.fromkeys([n, *history]))[:50]
    if len(safe) != len(result["rows"]):
        raise DomainError(
            "与同一账户近期统计的差异过小，可能推算出受保护的数量。请扩大分组或调整查询范围。", 409
        )
    if seen != old.get("cells"):
        store.save(
            "release_counts", key, dict(cells=seen), old.get("version", 0), actor, "复核同口径计数差异"
        )
    return result


def check_subjects(result, minimum):
    """A bound subject identifier takes precedence over repeated observations."""
    for i, name in enumerate(result["columns"]):
        if name.lower() in {
            "patient_id",
            "person_id",
            "patient_token",
            "subject_id",
            "participant_id",
            "患者编号",
            "人员编号",
        }:
            subjects = {str(r[i]).strip() for r in result["rows"] if r[i] is not None}
            if len(subjects - {""}) < minimum:
                exc = DomainError(f"独立主体少于 {minimum}，重复观测不能代替人数。请扩大范围。", 403)
                exc.small_subjects = True
                raise exc
