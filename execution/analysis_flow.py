"""Compose fixed operations over an authorized query delivery."""

import json
import math
from threading import BoundedSemaphore

from execution.analysis_ops import OPS, require
from execution.aggregate_worker import dispatch
from execution.dataset_quality_product import context_for, fields_for
from execution.delivery import digest
from management.catalog.grading import permit
from management.intake.ollama import IntakeLLM
from platform_core.resource_acl import plan_rights
from platform_core.storage import DomainError, new_id

SLOTS = BoundedSemaphore(2)
MODELS = {"predict", "classify", "pca", "cluster", "importance", "text_group"}


def validate(steps, columns, limit=12):
    require(isinstance(steps, list) and 1 <= len(steps) <= limit, f"请规划1至{limit}个处理步骤")
    schemas = [list(columns)]
    for i, step in enumerate(steps, 1):
        require(
            isinstance(step, dict) and isinstance(step.get("op"), str) and step["op"] in OPS,
            f"第{i}步没有可执行的算子，请调整要求",
        )
        op = step["op"]
        label, low, high, _, output = OPS[op]
        parent = step.get("input")
        require(type(parent) is int and 0 <= parent < i, "每一步只能引用原结果或前面的步骤")
        if op in ("predict", "classify", "importance"):
            ancestor = parent
            while ancestor:
                prior = steps[ancestor - 1]
                require(
                    prior["op"]
                    not in ("scale", "median", "group_median", "cluster", "pca", "text_group", "outlier"),
                    "为避免测试集信息泄漏，请从全表拟合或填补前的步骤开始建模",
                )
                ancestor = prior["input"]
        available = schemas[parent]
        cols = step.get("fields")
        require(
            isinstance(cols, list)
            and low <= len(cols) <= high
            and all(isinstance(c, str) and c in available for c in cols)
            and len(set(cols)) == len(cols),
            f"第{i}步「{label}」字段不匹配，请检查输入及字段顺序",
        )
        allowed = {"op", "input", "fields"}
        if op == "compare":
            allowed.add("right")
            right = step.get("right", 0)
            require(type(right) is int and 0 <= right < i, "对照版本不可用")
        if op == "optimize":
            allowed.add("budget")
            budget = step.get("budget")
            require(
                type(budget) in (float, int) and 0 <= budget <= 1e12 and math.isfinite(budget),
                "请提供非负预算",
            )
        require(not set(step) - allowed, "步骤包含未支持的参数")
        if op in ("group", "count"):
            schema = (cols[:-1] if op == "group" else cols) + output.split()[1:]
        elif op == "remove_columns":
            schema = [c for c in available if c not in cols]
            require(schema, "不可移除全部字段")
        elif op in ("median", "group_median"):
            if op == "group_median":
                cols = cols[-1:]
            schema = available + [c + "_填补" for c in cols]
        elif output.startswith("+"):
            schema = available + output[1:].split()
        else:
            schema = output.split() or available
        require(len(set(schema)) == len(schema), f"第{i}步输出列重名")
        schemas.append(schema)
    return schemas


def authorize(runtime, principal, flow_id, delivery_id):
    require(isinstance(delivery_id, str) and delivery_id, "需要有效查询交付")
    ctx = context_for(runtime, flow_id, delivery_id, principal, processing=True)
    if ctx.flow.get("created_by") != principal["id"]:
        raise DomainError("仅能处理自己的查询结果", 403)
    grade = permit(runtime, ctx.plan, "sandbox", principal)["level"]
    rights = plan_rights(runtime, principal, ctx.plan, "compute")
    terms=runtime.execution.store.require('grant',ctx.delivery['grant_id']).get('protection')
    if terms and 'model' not in terms['actions']:
        rights=set(rights)-{'model'}
    # context_for has already required direct access and verified the projected columns.
    # Only the delivered aggregate is in scope; a restricted detail still needs the sandbox.
    if grade >= 3 and ctx.plan.get("output_mode") != "aggregate":
        raise DomainError("本次数据仅允许受控汇总，请使用科研沙箱中的授权方法", 403)
    require(
        len(ctx.result["rows"]) <= 10000
        and len(ctx.result["columns"]) <= 80
        and len(json.dumps(ctx.result, ensure_ascii=False).encode()) <= 8000000,
        "分析上限为一万行、80列和8 MB，请缩小查询范围",
    )
    return ctx, {k: v for k, v in OPS.items() if k not in MODELS or "model" in rights}


CLEAN = {
    "remove_columns",
    "dedup",
    "trim",
    "drop_missing",
    "median",
    "outlier",
    "fusion",
    "date_iso",
    "group_median",
    "latest",
}


def clean_plan(goal, fields, operations, provider):
    if isinstance(goal, str) and goal.strip() in ("整行去重", "去重", "删除完全重复的行", "删除完全重复记录"):
        return [dict(op="dedup", fields=[], input=0)]
    steps = propose(goal, fields, operations, provider)
    require(all(s["input"] == i for i, s in enumerate(steps)), "请将清洗要求拆分成按顺序执行的步骤")
    return steps


def propose(goal, fields, operations, provider):
    require(isinstance(goal, str) and 1 <= len(goal.strip()) <= 1200, "请描述要完成的分析")
    prompt = """你是数据工作流规划器。按用户目标逐项选择算子，生成完整的JSON计划，先列出全部子目标，再输出steps。
示例：如果要求先清洗空格，再分别统计类别并去重，输出
{"goals":["清洗空格","统计类别","去重"],"steps":[{"op":"trim","input":0,"fields":["city"]},{"op":"count","input":1,"fields":["city"]},{"op":"dedup","input":1,"fields":[]}]}。
input=0默认使用最近的预处理结果，没有预处理时使用原表，正整数引用已完成步骤序号，从1开始。只有必须跳过预处理使用原始数据时才设input=-1。分支使用共同的上游步骤。检查某一步的数据质量时，input必须指向被检查的那一步。统计汇总改变粒度，除非明确要求检查汇总表，否则质量检查应引用汇总前的表。
每步仅含op、input、fields，预算优化还需budget。只能使用给定列名和算子。质量检查和整行去重的fields为空。
不得遗漏条件或擅自填补，建模前避免数据泄漏。仅能处理已有交付范围。
无法完成时通过question说明缺失的字段或方法。"""
    catalog = {k: f'{v[0]}，{v[1]}至{v[2]}列，{v[3]}。输出：{v[4] or "原列"}' for k, v in operations.items()}
    payload = json.dumps({"算子": catalog, "输入字段": fields, "用户目标": goal}, ensure_ascii=False)
    client = IntakeLLM(provider=provider)
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": payload}]
    schema = {
        "type": "object",
        "properties": {
            "goals": {"type": "array", "items": {"type": "string"}},
            "steps": {
                "type": "array",
                "maxItems": 12,
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": list(operations)},
                        "input": {"type": "integer", "minimum": -1},
                        "fields": {"type": "array", "items": {"type": "string"}},
                        "budget": {"type": "number"},
                    },
                    "required": ["op", "input", "fields"],
                    "additionalProperties": False,
                },
            },
            "question": {"type": "string"},
        },
        "required": ["goals", "steps"],
        "additionalProperties": False,
    }
    for attempt in range(2):
        answer = client.complete_json(
            messages, schema=schema, options={"temperature": 0, "num_predict": 1800, "num_ctx": 8192}
        )
        require(isinstance(answer, dict), "模型未返回有效计划")
        if answer.get("question"):
            raise DomainError(str(answer["question"])[:400])
        steps = answer.get("steps")
        try:
            if isinstance(steps, list):
                prepared = 0
                for index, item in enumerate(steps, 1):
                    if not isinstance(item, dict) or not isinstance(item.get("op"), str):
                        break
                    if item.get("input") == 0:
                        item["input"] = prepared
                    elif item.get("input") == -1:
                        item["input"] = 0
                    if item["op"] in CLEAN:
                        prepared = index
            validate(steps, fields)
            require(all(step["op"] in operations for step in steps), "请仅选择已授权的方法")
            goals = answer.get("goals", [])
            require(isinstance(goals, list) and len(goals) <= len(steps), "缺少部分子任务")
            return steps
        except DomainError as exc:
            if attempt:
                raise
            messages.extend(
                [
                    {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
                    {
                        "role": "user",
                        "content": f"计划校验失败：{exc}。请逐项对照原始目标修正并返回完整JSON。",
                    },
                ]
            )


def handle(runtime, principal, flow_id, action, body):
    delivery_id = body.get("delivery_id")
    ctx, operations = authorize(runtime, principal, flow_id, delivery_id)
    metadata = fields_for(ctx)
    fields = {
        k: {key: v[key] for key in ("label", "type", "unit", "definition")} for k, v in metadata.items()
    }
    store = runtime.execution.store
    owner = principal["id"]
    product = body.get("product") or ""
    require(isinstance(product, str), "数据集版本无效")
    source = ctx.result
    if product:
        require(ctx.plan.get("output_mode") == "object", "汇总结果不支持载入明细版本")
        from execution.dataset_quality_product import read_product

        _, source, _ = read_product(ctx, product)
    columns = source["columns"]
    for name,info in source.get('units',{}).items():
        if name in fields:fields[name]['unit']=info['unit']
    fields = {key: fields.get(key, {"label": key, "type": "unknown"}) for key in columns}

    def version(key):
        item = store.require("analysis_run", key)
        require(
            item.get("owner") == owner
            and item["delivery"] == delivery_id
            and item.get("product", "") == product,
            "此版本不属于当前交付",
        )
        return item

    from management.intake.skills import definitions
    from execution.skill_report import PROFILE_SKILLS, CHART_SKILLS, build_skill_report

    skills = {
        s["id"]: s for s in definitions(runtime.management.store) if s["id"] in PROFILE_SKILLS | CHART_SKILLS
    }

    def apply_skill(table):
        if body.get("export_report") is True:
            from execution.result_downloads import read_download
            read_download(runtime,flow_id,delivery_id,principal)
        skill = skills.get(body.get("skill"))
        require(skill and skill["version"] == body.get("skill_version"), "可用 Skill 已变化，请重新打开")
        from execution.comprehensive import identifier
        excluded = [k for k,field in metadata.items() if field.get("classification")=="identifier" or identifier(field.get("label") or k)]
        grant=store.require("grant",ctx.delivery["grant_id"])
        from management.catalog.products import rules
        from management.catalog.grading import decide
        minimum=max(grant.get('min_group_size',5),rules(runtime.management.store,decide(runtime,ctx.plan)['level'])['minimum'])
        summary=ctx.plan.get("output_mode")=="aggregate"
        if body.get("run_id"):
            summary=summary or any(s["op"] in ("group","count","report","quality","monthly","describe") for s in version(body["run_id"])["steps"])
        report = build_skill_report({"skill": skill, "excluded_metrics":excluded},
            {**table,"minimum_group":minimum,"calculation":"analysis" if summary else None}, principal)
        require(report is not None, "当前结果不支持该报告")
        store.save(
            "analysis_report",
            new_id("REPORT"),
            dict(
                delivery=delivery_id,
                product=product,
                run_id=body.get("run_id"),
                skill=skill["id"],
                skill_version=skill["version"],
            ),
            0,
            owner,
            "下载当前版本报告" if body.get("export_report") is True else "按当前版本生成报告",
        )
        return report

    if action == "skill" and not body.get("run_id"):
        return apply_skill(source)
    if action == "options":
        from execution.dataset_quality_product import KIND

        history = [
            {k: v[k] for k in ("id", "steps", "parent", "metrics", "updated_at", "revision")}
            for v in store.list("analysis_run")
            if v.get("owner") == owner and v["delivery"] == delivery_id and v.get("product", "") == product
        ]
        recipes = [
            {"name": v["name"], "steps": v["steps"], "id": v["id"]}
            for v in store.list("processing_recipe")
            if v["owner"] == owner and v["columns"] == columns
        ]
        products = [
            {"id": v["id"], "rows": v["rows"], "updated_at": v["updated_at"]}
            for v in ctx.store.list(KIND)
            if v["actor"] == owner and v["delivery_id"] == delivery_id
        ]
        rows = source["rows"]
        tips = []
        if rows:
            gaps = sum(x is None for row in rows for x in row)
            repeats = len(rows) - len({json.dumps(r, sort_keys=True) for r in rows})
            if repeats:
                tips.append(["dedup", f"{repeats} 条整行重复"])
            if gaps:
                tips.append(["quality", f"{gaps} 个空值"])
            numeric = [c for i, c in enumerate(columns) if any(type(r[i]) in (int, float) for r in rows)]
            if numeric:
                tips.append(["describe", "描述统计", numeric[:3]])
                varying = [
                    c
                    for c in numeric
                    if len({v for row in rows if type(v := row[columns.index(c)]) in (int, float)}) > 1
                ]
                if len(varying) >= 2 and len(rows) >= 5:
                    tips.append(["correlation", "相关性分析", varying[:2]])
            tips.append(["report", "生成数据概况"])
        return dict(
            skills=[{k: s[k] for k in ("name", "id", "version")} for s in skills.values()],
            operations=operations,
            fields=fields,
            columns=columns,
            rows=len(rows),
            history=history,
            services=recipes,
            products=products,
            tips=tips[:3],
        )
    require(action in ("plan", "skill", "impact", "run", "export", "save", "page"), "未知分析操作")
    export = action == "export"
    saved = None
    if action in ("export", "save", "page", "skill"):
        run_id = body.get("run_id")
        require(isinstance(run_id, str), "请选择加工版本")
        saved = version(run_id)
        if export:
            from execution.result_downloads import read_download

            read_download(runtime, flow_id, delivery_id, principal)
            require(saved["revision"] == body.get("revision"), "请使用已执行的方案")
    parent = saved["parent"] if saved else body.get("parent") or ""
    require(isinstance(parent, str), "输入版本无效")
    ancestor = version(parent) if parent else None
    prior = ancestor["steps"] if ancestor else []
    expected = (saved or ancestor or {}).get("hashes", [])
    schemas = validate(prior, columns, 48) if prior else [columns]
    steps = saved["steps"] if saved else body.get("steps")
    if action == "plan":
        if steps is None and body.get("cleaning"):
            allowed = {k: v for k, v in operations.items() if k in CLEAN}
            import re

            goal = body.get("goal")
            threshold = (
                re.fullmatch(
                    r"\s*(?:删除|移除)缺失率(?:大于|超过)\s*(\d{1,3}(?:\.\d+)?)\s*[%％]的?(?:字段|列)[。 ]*",
                    goal or "",
                )
                if isinstance(goal, str)
                else None
            )
            if threshold:
                from execution.cleaning_product import missing

                pct = float(threshold[1])
                require(pct <= 100, "缺失率应在 0% 至 100% 之间")
                table = (
                    source
                    if not parent
                    else handle(runtime, principal, flow_id, "page", {**body, "run_id": parent, "page": 0})
                )
                count = table["rows"] if parent else len(source["rows"])
                gaps = (
                    table["gaps"]
                    if parent
                    else [sum(missing(row[i]) for row in source["rows"]) for i in range(len(columns))]
                )
                selected = [c for i, c in enumerate(table["columns"]) if 100 * gaps[i] > pct * count]
                require(selected, "没有达到该缺失率的字段，已保留当前版本")
                steps = [dict(op="remove_columns", input=0, fields=selected)]
            else:
                require(
                    not (
                        isinstance(goal, str)
                        and "缺失率" in goal
                        and any(w in goal for w in ("删除", "移除"))
                    ),
                    "请按“删除缺失率超过30%的字段”描述，或手动选择字段",
                )
                steps = clean_plan(
                    goal, {k: fields.get(k, {"label": k}) for k in schemas[-1]}, allowed, body.get("provider")
                )
        if steps is None:
            steps = propose(
                body.get("goal"),
                {k: fields.get(k, {"label": k, "type": "unknown"}) for k in schemas[-1]},
                operations,
                body.get("provider"),
            )
        validate(steps, schemas[-1], 48 if not prior else 12)
        steps = prior + [
            {
                **step,
                "input": step["input"] + len(prior),
                **({"right": step.get("right", 0) + len(prior)} if step["op"] == "compare" else {}),
            }
            for step in steps
        ]
    schemas = validate(steps, columns, 48)
    require(steps[: len(prior)] == prior, "上游版本不一致")
    if any(s["op"] not in operations for s in steps):
        raise DomainError("当前授权范围不包含该模型计算", 403)
    binding = digest(
        [
            flow_id,
            delivery_id,
            principal["id"],
            ctx.delivery["receipt"]["result_digest"],
            steps,
            parent,
            product,
            fields,
            operations,
        ]
    )
    if action == "plan":
        return {"steps": steps, "schemas": schemas, "revision": binding}
    if saved:
        if binding != saved["revision"] and not any(
            s["op"] in ("date_iso", "latest", "group_median", "remove_columns") for s in steps
        ):
            old = {
                k: v
                for k, v in operations.items()
                if k not in ("date_iso", "latest", "group_median", "remove_columns")
            }
            original = digest(
                [
                    flow_id,
                    delivery_id,
                    principal["id"],
                    ctx.delivery["receipt"]["result_digest"],
                    steps,
                    parent,
                    product,
                    fields,
                    old,
                ]
            )
            if original == saved["revision"]:
                binding = original
        require(binding == saved["revision"], "处理方法或权限已变化，请重新生成")
    if action == "save":
        name = body.get("name")
        require(isinstance(name, str) and 0 < len(name.strip()) <= 60, "服务名称须为1至60字")
        item = store.save(
            "processing_recipe",
            new_id("RECIPE"),
            dict(owner=owner, name=name.strip(), columns=columns, steps=steps),
            0,
            owner,
            "保存个人处理服务",
        )
        return {"id": item["id"]}
    page = body.get("page", 0) if action == "page" else None
    require(action != "page" or type(page) is int and 0 <= page < 4, "仅可预览前 200 条，完整版本请下载")
    if action == "impact":
        require(
            binding == body.get("revision") and all(s["op"] in CLEAN for s in steps[len(prior) :]),
            "请重新生成清洗方案",
        )
    elif action not in ("page", "skill"):
        require(
            body.get("confirmed") is True and body.get("revision") == binding, "请重新核对并确认当前处理方案"
        )
    if not SLOTS.acquire(blocking=False):
        raise DomainError("分析任务正在排队，请稍后重试", 429)
    try:
        records = dispatch(
            [
                "analysis",
                [],
                {
                    "result": {"columns": columns, "rows": source["rows"], "units": source.get("units",{})},
                    "steps": steps,
                    "export": (
                        "table"
                        if action == "skill"
                        else (
                            (body.get("format") if body.get("format") in ("table", "last") else True)
                            if export
                            else False
                        )
                    ),
                    "page": page,
                    "expected": expected,
                },
                0,
                None,
            ]
        )
    finally:
        SLOTS.release()
    latest, current = authorize(runtime, principal, flow_id, delivery_id)
    require(
        current == operations
        and latest.delivery["receipt"]["result_digest"] == ctx.delivery["receipt"]["result_digest"],
        "交付或权限已变化，请重新规划",
    )
    if action == "skill":
        return apply_skill(records)
    if action == "impact":
        return {
            "before": len(source["rows"]) if not prior else records[len(prior) - 1]["rows"],
            "after": records[-1]["rows"],
            "columns": records[-1]["columns"],
        }
    if action == "page":
        return records
    if export:
        read_download(runtime, flow_id, delivery_id, principal)
        runtime.execution.store.save(
            "analysis_export", new_id("EXPORT"), {"run": run_id}, 0, principal["id"], "导出分析工作簿"
        )
        return records
    run_id = new_id("ANALYSIS")
    runtime.execution.store.save(
        "analysis_run",
        run_id,
        {
            "delivery": delivery_id,
            "owner": owner,
            "product": product,
            "parent": parent,
            "steps": steps,
            "revision": binding,
            "hashes": [r.pop("hash") for r in records],
            "metrics": [{k: r[k] for k in ("rows", "ms")} for r in records],
        },
        0,
        principal["id"],
        "复杂分析完成",
    )
    return {"records": records, "id": run_id}
