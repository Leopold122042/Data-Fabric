import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from fastapi.testclient import TestClient
from platform_core.bootstrap import create_app
from execution.composer import CACHE


class ProtectedFlow(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        app = create_app(tmp, start_runtime=False)
        rt = self.rt = app.state.runtime
        s = rt.management.store
        s.save("source", "demo", dict(connector="sqlite", name="测试"), 0)
        rt.management.catalog.ingest(
            "demo", {"tables": {"t": {"columns": ["pid", "area"]}}}
        )

        def login(name):
            creds = dict(username=name, password="Example-test-12345")
            app.state.accounts.register_account(*creds.values(), "tester")
            app.state.accounts.update_account(name, level=5)
            c = self.enterContext(TestClient(app, client=("127.0.0.1", 4050)))
            for prefix in ("", "admin/"):
                self.assertEqual(
                    c.post("/api/" + prefix + "auth/login", json=creds).status_code, 200
                )
            return c

        self.user = login("sandbox_user")
        self.admin = login("sandbox_admin")
        tid = next(iter(self.post("catalog").json()["tables"]))
        self.policy = dict(
            key=tid,
            mode="protected",
            subject="pid",
            dimensions=["area"],
            minimum=5,
            version=0,
        )
        r = self.admin.post("/api/admin/residency", json=self.policy)
        self.assertEqual(r.status_code, 200, r.text)
        self.steps = [
            dict(id="1", op="read", fields=["pid", "area"], table=tid, deliver=True),
            dict(id="2", op="count", input="1", fields=["area"], deliver=True),
            dict(
                id="3", op="chart", input="2", fields=["area", "记录数"], deliver=True
            ),
            dict(id="4", op="first", input="1", value="1", deliver=True),
        ]

    def post(self, action, **b):
        return self.user.post("/api/portal/resident/flow-" + action, json=b)

    def test_flow(self):
        self.steps.append(
            dict(
                id="5",
                op="distinct_count",
                input="1",
                fields=["area", "pid"],
                deliver=True,
            )
        )
        j = self.post("save", steps=self.steps, goal="测试").json()
        ref = dict(id=j["id"])
        df = pd.DataFrame(
            dict(pid=list(range(10)) + [99] * 12, area=["A"] * 10 + ["B"] * 12)
        )
        with patch("execution.composer.fetch_frame", return_value=df):
            r = self.post("execute", **ref, version=j["version"], confirmed=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "done", r.text)
        self.assertNotIn("rows", r.json()["records"]["1"])
        self.assertTrue(r.json()["saved"])
        CACHE.pop(j["id"])
        for k in ("1", "4"):
            for channel in ("preview", "download"):
                self.assertEqual(self.post(channel, **ref, key=k).status_code, 403)
        for k in ("2", "3", "5"):
            self.assertEqual(
                self.post("preview", **ref, key=k).json()["data"], [["A", 10]]
            )
        req = self.post(
            "request", **ref, key="1", channel="preview", purpose="核实"
        ).json()
        b = dict(request=req["id"], version=1, decision="已批准")
        path = "/api/admin/residency"
        self.assertEqual(self.user.post(path, json=b).status_code, 403)
        r = self.admin.post(path, json=b)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.post("preview", **ref, key="1").status_code, 200)
        self.assertEqual(self.post("download", **ref, key="1").status_code, 403)
        self.assertEqual(self.post("preview", **ref, key="4").status_code, 403)
        self.assertEqual(
            self.admin.post(
                path, json=dict(b, decision="已撤销", version=2)
            ).status_code,
            200,
        )
        self.assertEqual(self.post("preview", **ref, key="1").status_code, 403)
        download = self.post(
            "request", **ref, key="1", channel="download", purpose="复核"
        ).json()
        self.assertEqual(
            self.admin.post(path, json=dict(b, request=download["id"])).status_code, 200
        )
        self.assertEqual(self.post("download", **ref, key="1").status_code, 200)
        self.assertEqual(self.post("preview", **ref, key="1").status_code, 403)
        self.assertEqual(
            self.admin.post(
                path, json=dict(self.policy, version=1, minimum=12)
            ).status_code,
            200,
        )
        self.assertEqual(self.post("preview", **ref, key="2").status_code, 409)

    def test_real_demo(self):
        from execution.city_sandbox_demo import install, grant_demo
        from pathlib import Path

        root = self.enterContext(tempfile.TemporaryDirectory())
        self.rt.management.catalog.sources.root = Path(root).resolve()
        install(self.rt.management.catalog)
        grant_demo(self.rt)
        self.rt.account_store.update_account("sandbox_user", level=2)
        self.user.post(
            "/api/auth/login",
            json=dict(username="sandbox_user", password="Example-test-12345"),
        )
        tables = self.post("catalog").json()["tables"]

        def source(sid):
            return next(k for k, t in tables.items() if t["source"] == sid)

        steps = [
            dict(
                id="v",
                op="read",
                table=source("city_health"),
                fields=["person_key", "area_month"],
            ),
            dict(id="n", op="count", input="v", fields=["area_month"]),
            dict(
                id="p",
                op="read",
                table=source("city_demo_population"),
                fields=["area_month", "population"],
            ),
            dict(
                id="j",
                op="join",
                input="n",
                right="p",
                method="left",
                fields=["area_month", "area_month"],
            ),
            dict(
                id="r",
                op="math",
                input="j",
                fields=["记录数", "population"],
                method="/",
                name="rate",
                deliver=True,
            ),
        ]
        for i, (sid, fields) in enumerate(
            [
                ("city_demo_air", ["pm25_ug_m3"]),
                ("city_demo_weather", ["temp_c", "humidity_pct"]),
            ]
        ):
            prev = steps[-1]["id"]
            steps.extend(
                [
                    dict(
                        id="table" + str(i),
                        op="read",
                        table=source(sid),
                        fields=["area_month", *fields],
                    ),
                    dict(
                        id="joined" + str(i),
                        op="join",
                        input=prev,
                        right="table" + str(i),
                        method="left",
                        fields=["area_month", "area_month"],
                        deliver=True,
                    ),
                ]
            )
        j = self.post("save", steps=steps, goal="按区月统计").json()
        r = self.post("execute", id=j["id"], version=j["version"], confirmed=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "done", r.text)
        result = self.post("preview", id=j["id"], key="r").json()
        self.assertEqual(len(result["data"]), 47)
        self.assertNotIn("D004-2025-12", str(result))
        final = self.post("preview", id=j["id"], key="joined1").json()
        self.assertEqual(len(final["data"]), 47)
        self.assertIn("temp_c", final["columns"])
        self.assertEqual(
            self.post("download", id=j["id"], key="joined1").status_code, 403
        )
