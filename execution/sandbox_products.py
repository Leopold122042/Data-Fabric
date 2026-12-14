"""Replay private transformations from a signed result. Only release checked products."""

from platform_core.storage import DomainError, new_id
from execution.delivery import digest

KIND = "sandbox_version"
OPS = {
    "dedup": "整行去重",
    "trim": "清理空格",
    "drop_missing": "排除缺失",
    "median": "中位数填补",
    "scale": "标准化特征",
    "quality": "质量报告",
    "profile": "统计报告",
}
MINIMUM = 5


def protect(output, minimum=MINIMUM):
    metrics = output["metrics"]
    if any(metrics.get(key, minimum) < minimum for key in ("有效行数", "训练行数", "测试行数")):
        raise DomainError("有效样本或模型分组不足最小交付要求，已隐藏本次分析。", 403)
    table = output.get("table")
    if table:
        safe = [row[:-1] for row in table["rows"] if row[-2] >= minimum]
        if len(safe) != len(table["rows"]):
            output["metrics"] = {}
            output["table"] = {"columns": table["columns"][:-1], "rows": safe}
            output["notice"] = "已隐藏小分组及可反推数量的合计和占比。"
    for k, v in list(output["metrics"].items()):
        if k in ("最大值", "最小值") or (
            k.endswith(("行数", "数量", "标识数", "关联对数")) and 0 < v < minimum
        ):
            del output["metrics"][k]
    return output


def transform(result, steps):
    import pandas as pd
    from execution.analysis_ops import compute

    frame = pd.DataFrame(result["rows"], columns=result["columns"])
    for step in steps:
        frame = compute(frame, step)
        if len(frame) < MINIMUM:
            raise DomainError("处理后不足最小分组要求，无法交付。")
    import json

    split = json.loads(frame.to_json(orient="split", index=False, force_ascii=False))
    return {"columns": split["columns"], "rows": split["data"]}


def handle(runtime, user, action, body):
    from execution.dataset_quality_product import context_for
    from execution.aggregate_worker import dispatch
    from execution.analysis_flow import validate
    from platform_core.resource_acl import plan_rights
    from management.catalog.grading import decide, switches
    from execution.security.output_policy import policy_for
    from execution.research_types import capabilities
    from execution.research import METHODS, numeric

    owner = user["id"]
    store = runtime.execution.store
    flow, delivery = body.get("flow"), body.get("delivery")
    if not all(isinstance(x, str) and x for x in (flow, delivery)):
        raise DomainError("需要有效交付")
    from management.intake.skills import definitions
    from execution.skill_report import PROFILE_SKILLS, CHART_SKILLS, build_skill_report

    skills = {
        "skill:" + s["id"]: s
        for s in definitions(runtime.management.store)
        if s["id"] in PROFILE_SKILLS | CHART_SKILLS
    }

    def resolve():
        ctx = context_for(runtime, flow, delivery, user, sandbox=True)
        if ctx.flow.get("created_by") != owner:
            raise DomainError("仅允许处理本人的交付", 403)
        rights = plan_rights(runtime, user, ctx.plan, "compute")
        level = decide(runtime, ctx.plan)["level"]
        return (
            ctx,
            rights,
            digest(
                [
                    owner,
                    flow,
                    delivery,
                    {k: v["version"] for k, v in skills.items()},
                    ctx.delivery["receipt"]["result_digest"],
                    level,
                    sorted(rights - {"product", "download", "qr", "token"}),
                ]
            ),
        )

    ctx, rights, key = resolve()
    rows, cols = ctx.result["rows"], ctx.result["columns"]
    if len(rows) < MINIMUM:
        raise DomainError("有效记录少于 5 条，已隐藏统计产品。", 403)
    import json

    if len(json.dumps(ctx.result, ensure_ascii=False).encode()) > 8000000:
        raise DomainError("沙箱输入超过 8 MB")
    if len(rows) > 10000 or len(cols) > 80:
        raise DomainError("沙箱单次处理上限为一万行、80列。")
    versions = [v for v in store.list(KIND) if v["binding"] == key and v["owner"] == owner]
    parent = body.get("parent", "")
    prior = next((v for v in versions if v["id"] == parent), None)
    if parent and not prior:
        raise DomainError("版本或授权已变化，请重新打开。", 409)
    steps = list(prior["steps"]) if prior else []
    rules = policy_for(ctx.plan)["columns"]
    _, opts = capabilities(ctx.result, rules, METHODS)
    numeric_cols = opts.get("summary", {}).get("x", [])
    methods = {**OPS, "summary": "描述统计", "correlation": "相关分析", "regression": "回归模型"}
    methods.update({k: "Skill · " + v["name"] for k, v in skills.items()})

    def fields(steps):
        return list(cols) + (["标准分"] if any(s["op"] == "scale" for s in steps) else [])

    numbers = numeric_cols + [k for k in fields(steps) if k not in cols]
    if "model" not in rights or len(rows) < 21 or any(s["op"] in ("median", "scale") for s in steps):
        methods.pop("regression")
    if not numbers:
        for op in ("summary", "scale", "median"):
            methods.pop(op, None)
    if len(numbers) < 2:
        for op in ("correlation", "regression"):
            methods.pop(op, None)
    if "标准分" in fields(steps):
        methods.pop("scale", None)
    if action == "options":
        return dict(
            revision=key,
            versions=[{k: v[k] for k in ("id", "parent", "label")} for v in versions],
            methods=methods,
            columns=fields(steps),
            numbers=numbers,
        )
    if body.get("revision") != key:
        raise DomainError("交付或权限变化，请重新进入。", 409)
    if action in ("product", "export") and prior:
        method, selected = prior["method"], prior["selected"]
    elif action == "run" and body.get("confirmed") is True:
        method, selected = body.get("method"), body.get("fields")
        if not isinstance(method, str) or method not in methods:
            raise DomainError("当前数据不支持该处理")
        size = (
            0
            if method in skills or method in ("dedup", "quality", "profile")
            else 2 if method in ("correlation", "regression") else 1
        )
        allowed = cols if method in ("trim", "drop_missing") else numbers
        if (
            not isinstance(selected, list)
            or len(selected) != size
            or not all(x in allowed for x in selected)
            or len(set(selected)) != size
        ):
            raise DomainError("请核对分析字段")
        if method in OPS and method not in ("quality", "profile"):
            steps.append(dict(input=len(steps), op=method, fields=selected))
            validate(steps, cols)
    else:
        raise DomainError("请确认本次处理")
    data = (
        dispatch(["sandbox", [], dict(result=dict(columns=cols, rows=rows), steps=steps), 0, None])
        if steps
        else ctx.result
    )
    if method in skills:
        # Run presentation Skills on approved derived metrics only. No source labels or rows.
        summary = []
        for c in numbers:
            vals = [v for row in data["rows"] if (v := numeric(row[data["columns"].index(c)])) is not None]
            if len(vals) >= MINIMUM:
                summary.append([c, sum(vals) / len(vals)])
        summary = summary or [["有效记录", len(data["rows"])]]
        projected = {"columns": ["指标", "统计量"], "rows": summary}
        report = build_skill_report(
            {"skill": skills[method], "candidate_query": {"group_columns": ["指标"]}},
            projected,
            {**user, "level": max(2, user.get("level", 1))},
        )
        metrics = {"有效行数": len(data["rows"])}
        if report and report.get("charts"):
            metrics.update({c + " · 均值": v for c, v in summary if c != "有效记录"})
        if report and report.get("profile") is not None:
            metrics["输出指标数"] = len(summary)
    elif method in OPS:
        metrics = {"有效行数": len(data["rows"]), "字段数": len(data["columns"])}
        for i, c in enumerate(data["columns"]):
            missing = sum(r[i] is None or r[i] == "" for r in data["rows"])
            if min(missing, len(data["rows"]) - missing) >= MINIMUM:
                metrics[c + " · 缺失数"] = missing
            if method == "profile" and c in numbers:
                values = [v for row in data["rows"] if (v := numeric(row[i])) is not None]
                if len(values) >= MINIMUM:
                    metrics[c + " · 均值"] = sum(values) / len(values)
        if method in ("quality", "profile"):
            complete = sum(all(v is not None and v != "" for v in row) for row in data["rows"])
            if min(complete, len(data["rows"]) - complete) >= MINIMUM:
                metrics["完整记录数"] = complete
    else:
        indexes = [data["columns"].index(c) for c in selected]
        pairs = [
            [numeric(r[indexes[0]]), numeric(r[indexes[1]]) if len(indexes) > 1 else None]
            for r in data["rows"]
        ]
        metrics = protect({"metrics": dispatch(["research", [], dict(method=method, pairs=pairs), 0, None])})[
            "metrics"
        ]
    if resolve()[2] != key:
        raise DomainError("授权已变化", 409)
    if action == "run":
        prior = store.save(
            KIND,
            new_id("SV"),
            dict(
                owner=owner,
                binding=key,
                parent=parent,
                steps=steps,
                method=method,
                selected=selected,
                label=methods[method],
            ),
            0,
            owner,
            "生成受控产品",
        )
    from platform_core.residency import guard_plan
    from execution.result_downloads import download_permissions

    exportable = download_permissions(ctx.plan, user)["can_download"]
    channel = switches(runtime.management.store, decide(runtime, ctx.plan)["level"])["download"]
    exportable = channel and exportable and ("product" in rights or {"download", "view"} <= rights)
    if exportable:
        try:
            guard_plan(runtime, ctx.plan, "download")
        except DomainError:
            exportable = False
    if action == "export":
        if not exportable:
            raise DomainError("当前数据仅允许在线使用产品", 403)
        store.save(
            "sandbox_export",
            new_id("SE"),
            dict(owner=owner, version_id=prior["id"]),
            0,
            owner,
            "下载汇总产品",
        )
    return dict(id=prior["id"], label=prior["label"], metrics=metrics, can_export=exportable)
