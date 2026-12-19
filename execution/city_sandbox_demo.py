"""Install synthetic sources only in a demo workspace. Never replace an existing source."""

from contextlib import closing
from hashlib import sha256
import sqlite3
import os


def data():
    visits, air, weather, population = [], [], [], []
    for district in range(1, 5):
        for month in range(1, 13):
            key = f"D{district:03}-2025-{month:02}"
            pm = 16 + 3 * district + abs(month - 7) * 4
            air.append((key, pm))
            weather.append((key, 29 - abs(month - 7) * 4, 50 + month))
            population.append((key, 9000 + district * 200))
            # One group deliberately has multiple visits by only two people.
            n = 2 if (district, month) == (4, 12) else 8 + pm // 3
            for person in range(n):
                for repeat in range(4 if n == 2 else 1 + (person % 6 == 0)):
                    visits.append(
                        (
                            key,
                            f"SIM-{district}-{person:03}",
                            f"2025-{month:02}-{person%24+1+repeat:02}",
                            20 + person * 2,
                        )
                    )
    return {
        "city_health": (
            "城市健康 · 合成沙箱",
            "respiratory_visits",
            "area_month TEXT, person_key TEXT, visit_day TEXT, age_years INTEGER",
            visits,
        ),
        "city_demo_air": (
            "空气监测 · 合成",
            "air",
            "area_month TEXT, pm25_ug_m3 REAL",
            air,
        ),
        "city_demo_weather": (
            "气象观测 · 合成",
            "weather",
            "area_month TEXT, temp_c REAL, humidity_pct REAL",
            weather,
        ),
        "city_demo_population": (
            "人口基数 · 合成",
            "population",
            "area_month TEXT, population INTEGER",
            population,
        ),
    }


def grant_demo(runtime):
    from platform_core.resource_acl import POLICY, Scope, USE

    scope = Scope(runtime)
    store = scope.store
    if store.environment != "demo":
        raise RuntimeError("仅限 demo 环境")
    with store.atomic():
        for sid in data():
            source = store.require("source", sid)
            if (
                source.get("path") not in ("city_sandbox_demo/" + sid + ".sqlite", os.path.join("city_sandbox_demo", sid + ".sqlite"))
                or source["version"] != 1
            ):
                raise RuntimeError("仅允许初始合成演示来源")
            rid = "source:" + sid
            actions = USE | {"summary"}
            if sid != "city_health":
                actions = actions | {"view", "mask"}
            for level in range(1, 5):
                subject = "level:" + str(level)
                key = sha256((rid + "\0" + subject).encode()).hexdigest()
                store.save(
                    POLICY,
                    key,
                    dict(
                        resource=rid,
                        subject=subject,
                        actions=sorted(actions),
                        mode="allow",
                        removed=False,
                        baseline=scope.baseline([rid]),
                        expires=None,
                        reason="合成数据研究演示",
                    ),
                    0,
                    "demo_setup",
                    "允许受控加工及汇总查看",
                )


def install(catalog):
    from management.catalog.sources import SQLiteSource

    registry = catalog.sources
    store = registry.store
    if store.environment != "demo":
        raise RuntimeError("仅限 demo 环境")
    sources = data()
    folder = registry.root / "city_sandbox_demo"
    if any(store.get("source", sid) for sid in sources) or folder.exists():
        raise RuntimeError("已存在同名来源或目录，未覆盖")
    folder.mkdir(parents=True)
    with store.atomic():
        for sid, (name, table, schema, rows) in sources.items():
            path = folder / (sid + ".sqlite")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f"CREATE TABLE {table} ({schema})")
                db.executemany(
                    f'INSERT INTO {table} VALUES ({",".join("?" for _ in rows[0])})',
                    rows,
                )
            registry.register(
                dict(
                    source_id=sid,
                    path=str(path.relative_to(registry.root)),
                    connector="sqlite",
                    name=name,
                ),
                "demo_setup",
            )
            catalog.ingest(sid, SQLiteSource(path).snapshot())
        tid = next(
            t["id"]
            for t in store.list("object")
            if t.get("source_id") == "city_health" and t.get("kind") == "table"
        )
        policy = dict(mode="protected", source="city_health", minimum=5, review=True)
        store.save(
            "residency_rule", "source:city_health", policy, 0, "demo_setup", "沙箱保护"
        )
        store.save(
            "residency_rule",
            tid,
            dict(policy, subject="person_key", dimensions=["area_month"]),
            0,
            "demo_setup",
            "独立主体门槛",
        )


if __name__ == "__main__":
    from platform_core.bootstrap import create_app

    runtime = create_app(start_runtime=False).state.runtime
    install(runtime.management.catalog)
    grant_demo(runtime)
