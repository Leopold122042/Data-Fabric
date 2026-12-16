import sqlite3
import unittest
from contextlib import closing
from tests.integration import test_resource_permissions
from execution.sandbox_products import protect
from platform_core.resource_acl import default, USE
from platform_core.storage import DomainError


class SandboxTest(unittest.TestCase):
    setUp = test_resource_permissions.PermissionsTest.setUp
    tearDown = test_resource_permissions.PermissionsTest.tearDown
    login = test_resource_permissions.PermissionsTest.login
    post = test_resource_permissions.PermissionsTest.post

    def test_scope(self):
        for account in (1, 2, 3, 4):
            for grade in (2, 3, 4):
                self.assertEqual(USE <= default(account, grade), account >= grade-2)
            self.assertNotIn("sandbox", default(account, 5))
        self.assertNotIn("view", default(1, 2))
        self.assertIn("view", default(4, 3))

    def test_minimum(self):
        with self.assertRaises(DomainError):
            protect({"metrics": {"有效行数": 4}})
        out = protect(
            {
                "metrics": {"有效行数": 9},
                "table": {"columns": ["类别", "行数", "占比"], "rows": [["A", 4, 44], ["B", 5, 56]]},
            }
        )
        self.assertEqual(out["table"]["rows"], [["B", 5]])
        self.assertFalse(out["metrics"])

    def test_product(self):
        with closing(sqlite3.connect(self.data / "his.db")) as db, db:
            db.executemany(
                "INSERT INTO observations VALUES ('A',?,'2026-01-01')", [(i,) for i in range(12, 22)]
            )
        member, _ = self.login(1)

        def run(path, **data):
            r = member.post("/api/portal/" + path, json=data)
            self.assertEqual(r.status_code, 200, r.text[:400])
            return r.json()

        f = run(
            "professional",
            sql="SELECT cohort,value FROM observations WHERE cohort='A' LIMIT 100",
            confirmed=True,
        )["flow"]
        path = "queries/" + f["id"]
        f = run(path + "/execute", confirmed=True, expected_version=f["version"])["flow"]
        job = self.e.run(self.e.store.require("job", f["job_id"]))
        self.assertEqual(job["state"], "success", job.get("error"))
        member.get("/api/portal/" + path)
        result = run(path + "/result")
        self.assertFalse(result["result"]["rows"])
        self.assertFalse(result["can_research"])
        choices={v["action"]:v for v in result["overview"]["access"]["choices"]}
        self.assertIn("summary",choices)
        req=run("permissions/apply",resources=choices["summary"]["resources"],
            actions=["discover","overview","summary"],reason="查看汇总")
        self.post("/api/portal/permissions/review",dict(id=req["id"],version=1,approve=True,
            resources=choices["summary"]["resources"],actions=["discover","overview","summary"],reason="批准汇总"))
        result=run(path+"/result")
        self.assertTrue(result["can_research"])
        src = dict(flow=f["id"], delivery=result["delivery_id"])
        revision = run("sandbox/options", **src)["revision"]
        spec = dict(**src, revision=revision, confirmed=True)
        smart=run("sandbox/run",**spec,method="skill:smart-analysis",fields=[])
        self.assertIn("insight",smart)
        self.assertNotIn("rows",smart)
        self.assertEqual(smart,run("sandbox/product",**spec,parent=smart["id"]))
        auto = run("sandbox/run", **spec, method="auto", fields=[])
        self.assertNotIn("rows", auto)
        self.assertEqual(auto, run("sandbox/product", **spec, parent=auto["id"]))
        self.assertEqual(run("sandbox/plan", **spec, goal="整行去重")["step"]["op"], "dedup")
        self.assertNotEqual(
            member.post(
                "/api/portal/" + path + "/version-table",
                json=dict(delivery_id=src["delivery"], product="", export=True),
            ).status_code,
            200,
        )
        v = run("sandbox/run", **spec, method="dedup", fields=[])
        self.assertNotIn("rows", v)
        self.assertFalse(v["can_export"])
        task = run("my-analysis/list")["items"][0]
        self.assertEqual(task["delivery"],src["delivery"])
        self.assertNotIn("rows",task)
        recipe = run("my-analysis/recipe",**src,kind="sandbox_version",run=v["id"])
        self.assertEqual(recipe["controlled"][0]["method"],"dedup")
        self.assertEqual(self.post("/api/portal/my-analysis/list",{})["items"],[])
        self.assertEqual(
            member.post("/api/portal/sandbox/export", json=dict(**spec, parent=v["id"])).status_code, 403
        )
        skill = next(k for k in run("sandbox/options", **src)["methods"] if k.startswith("skill:"))
        self.assertNotIn("rows", run("sandbox/run", **spec, parent=v["id"], method=skill, fields=[]))
        v2 = run("sandbox/run", **spec, parent=v["id"], method="summary", fields=["value"])
        self.assertIn("平均值", v2["metrics"])
        self.assertEqual(v2, run("sandbox/product", **spec, parent=v2["id"]))
        choices = {v["action"]: v for v in result["overview"]["access"]["choices"]}
        self.assertIn("view", choices)
        self.assertNotIn("sandbox", choices)
        resources = choices["product"]["resources"]
        actions = ["discover", "overview", "product"]
        request = run(
            "permissions/apply", flow=f["id"], resources=resources, actions=actions, reason="汇总报告"
        )
        self.post(
            "/api/portal/permissions/review",
            dict(
                id=request["id"],
                version=1,
                approve=True,
                resources=resources,
                actions=actions,
                reason="批准汇总产品",
            ),
        )
        self.assertNotIn(
            "product", [v["action"] for v in run(path + "/result")["overview"]["access"]["choices"]]
        )
        exported = run("sandbox/export", **spec, parent=v2["id"])
        self.assertEqual(v2["metrics"], exported["metrics"])
        self.assertFalse(run(path + "/result")["can_download"])
        self.post(
            "/api/portal/permissions/rule",
            dict(
                resource="source:his",
                subject="user:tester1",
                actions=["sandbox"],
                mode="deny",
                reason="测试撤销",
            ),
        )
        self.assertEqual(
            member.post("/api/portal/sandbox/product", json=dict(**spec, parent=v2["id"])).status_code, 403
        )
