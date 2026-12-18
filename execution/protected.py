"""Release contracts for trusted, registered dataframe operators."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from platform_core.storage import DomainError

MODE = "protected"


def configure(body, resource, resources):
    if body["mode"] != MODE:
        return {}
    minimum = body.get("minimum", 5)
    if type(minimum) is not int or not 5 <= minimum <= 1000000:
        raise DomainError("最小分组请填写 5 到 1000000 的整数")
    dims = body.get("dimensions", [])
    subject = body.get("subject", "")
    if (
        not isinstance(dims, list)
        or not all(isinstance(x, str) for x in dims)
        or not isinstance(subject, str)
    ):
        raise DomainError("请从目录选择分组字段和主体标识")
    names = {
        r["column"]
        for r in resources.values()
        if r["kind"] == "field" and r["parent"] == body["key"]
    }
    if dims or subject:
        if (
            resource["kind"] != "table"
            or not 1 <= len(dims) <= 4
            or len(set(dims)) != len(dims)
            or not set(dims) <= names
            or subject not in names
            or subject in dims
        ):
            raise DomainError("请选择独立的主体标识和 1 至 4 个固定分组字段")
    return dict(
        minimum=minimum,
        dimensions=dims,
        subject=subject,
        review=body.get("review", True) is True,
    )


def bind(directory, step, parents, keys, plans, dependencies, terms, rights):
    from management.catalog.grading import switches
    from management.catalog.products import rules as grade_rules

    store = directory.scope.store
    levels = {directory.scope.resources[k]["grade"] for k in keys}
    grades = [grade_rules(store, n) for n in sorted(levels)]
    if any(
        (store.get("grade_switches", str(n)) or {}).get("sandbox") is False
        for n in levels
    ):
        raise DomainError("管理员已关闭该等级的受控计算", 403)
    rules = [directory.rules[k] for k in dependencies if k in directory.rules]
    policies = [r for r in rules if r["mode"] == MODE]
    minimum = max(
        [5]
        + [g["minimum"] for g in grades]
        + [r.get("minimum", 5) for r in policies]
        + [t.get("minimum", 1) for t in terms]
    )
    contract = {}
    released = False
    op = step["op"]
    if op == "read":
        rule = directory.rules.get(step["table"], {})
        if rule.get("mode") == MODE and rule.get("dimensions"):
            contract = dict(dimensions=rule["dimensions"], subject=rule["subject"])
    elif (
        op in ("count", "distinct_count")
        and len(parents) == 1
        and parents[0].get("contract")
        and not parents[0].get("released")
    ):
        rule = parents[0]["contract"]
        dims = step["fields"] if op == "count" else step["fields"][:-1]
        released = (
            set(dims) == set(rule["dimensions"])
            and (op == "count" or step["fields"][-1] == rule["subject"])
            and rule["subject"] in parents[0]["fields"]
            and len(dims) == len(rule["dimensions"])
        )
        if released:
            contract = rule
    if parents and all(
        p.get("released") or (not p.get("protected") and p["visible"]) for p in parents
    ):
        # All values are already releasable. No operator gets access to the raw parent.
        released = all(
            not p.get("protected") or p["minimum"] >= minimum for p in parents
        )
    # Only a checked, already reduced input may feed a public downstream product.
    if any(g["grouped"] >= 5 for g in grades) or 5 in levels:
        released = False
    allowed = released and "summary" in rights
    download_policy = all(switches(store, n)["product"] for n in levels)
    review = all(r.get("review", True) for r in policies) and all(
        not t or "detail" in t["actions"] for t in terms
    )
    return dict(
        protected=True,
        grade_versions=grades,
        download_policy=download_policy,
        released=released,
        minimum=minimum,
        contract=contract,
        review=review,
        visible=allowed,
        location="受控计算",
        raw_export=review
        and all(
            (store.get("grade_switches", str(n)) or {}).get("download") is not False
            for n in levels
        )
        and all(r["mode"] in ("open", MODE) for r in rules)
        and all(not t or "download" in t["actions"] for t in terms),
    )


def apply(step, frames, binding, recheck=None):
    # Arrow streams only. No serialized Python objects, user code or inherited API keys.
    import pandas as pd

    cmd = [sys.executable, "-IB", str(Path(__file__).resolve())]
    if sys.platform == "darwin":
        cmd = [
            "/usr/bin/sandbox-exec",
            "-p",
            "(version 1)(allow default)(deny network*)(deny file-write*)",
            *cmd,
        ]
    env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "LANG") if k in os.environ}
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    data = io.BytesIO()
    data.write(
        (json.dumps([step, binding["contract"], binding["minimum"]]) + "\n").encode()
    )
    for df in frames:
        buf = io.BytesIO()
        df.reset_index(drop=True).to_feather(buf)
        buf = buf.getvalue()
        data.write(len(buf).to_bytes(8, "big"))
        data.write(buf)
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    ) as proc:
        deadline = time.monotonic() + 120
        payload = data.getvalue()
        try:
            while True:
                try:
                    result, _ = proc.communicate(payload, timeout=3)
                    break
                except subprocess.TimeoutExpired:
                    payload = None
                    if time.monotonic() >= deadline:
                        raise DomainError("受控计算超过 120 秒，请缩小输入范围")
                    if recheck:
                        recheck()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode:
            raise DomainError("受控计算失败，请检查输入字段、类型及运行环境")
    return pd.read_feather(io.BytesIO(result))


def worker():
    import pandas as pd
    from execution.composer import apply_step

    def restrict(event, args):
        if event == "open" and args[2] & (
            os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC
        ):
            raise PermissionError("Read only")
        if event in (
            "socket.connect",
            "socket.bind",
            "subprocess.Popen",
            "os.system",
            "os.exec",
            "os.fork",
        ):
            raise PermissionError("Restricted worker")

    sys.addaudithook(restrict)
    stream = sys.stdin.buffer
    step, contract, minimum = json.loads(stream.readline())
    frames = [
        pd.read_feather(io.BytesIO(stream.read(int.from_bytes(stream.read(8), "big"))))
        for _ in step["deps"]
    ]
    if step["op"] in ("count", "distinct_count") and contract:
        df = frames[0]
        distinct = step["op"] == "distinct_count"
        dims = step["fields"][:-1] if distinct else step["fields"]
        grouped = df.groupby(dims, dropna=False, sort=False, observed=True)
        counts = grouped.size()
        support = grouped[contract["subject"]].nunique()
        out = (support if distinct else counts)[support >= minimum].reset_index(
            name="去重数" if distinct else "记录数"
        )
    else:
        out = apply_step(step, frames)
    out.reset_index(drop=True).to_feather(sys.stdout.buffer)


if __name__ == "__main__":
    worker()
